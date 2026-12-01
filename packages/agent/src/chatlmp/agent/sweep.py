"""Sweeps: a design of scenarios, each a real solve, run on the worker pool into Parquet and queried with DuckDB
(docs/agents.md, "Sweeps").

A sweep run lives in its job directory:

    sweep.json              the spec, the design, the selector -> column map
    parts/                  rows as they finish (`scenarios-<n>.parquet`, `<table>_<col>-<n>.parquet`): a cancel or
                            a crash keeps them, and a resume skips every scenario already there
    scenarios.parquet       one row per scenario (consolidated from the parts at the end or on cancel)
    <table>_<col>.parquet   one long table per recorded array: (scenario, <bus|branch|gen>, key, value); the id is
                            the bus number or the case row (null for an element an edit added), `key` its name

Each scenario is cached by its own run hash (`ops.evaluate`), so a resumed or re-run sweep re-solves nothing it
has solved before.
"""
from __future__ import annotations

import json
import math
import os
import re
import shutil
import time
from collections import Counter
from concurrent.futures import FIRST_COMPLETED, wait
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import numpy as np
import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .. import brand
from . import bundled_examples, designs, store, testhooks
from .errors import AgentError
from .frame import arrow
from .selectors import check_selectors
from .scenario import parameters_used, run_scenario, substitute

RESERVED = ("scenario", "status", "relaxed_limits", "status_label", "error", "hash", "state", "cached", "ms", "__part__")
RELAXED_NOTE = ("relaxed: scenarios whose dispatch balanced only by relaxing branch limits at their penalty, so their "
                "prices carry that penalty (`relaxed_limits` counts the limits, `status_label` is the command's own "
                "status); they are counted apart from ok")
FLUSH_S = 2.0
_RECORD = re.compile(r"^[A-Za-z_]\w*\.[A-Za-z_][^\[\]()]*$")  # a column can carry a name (`lodf_8-9-1`)
_NAME = re.compile(r"^[A-Za-z_]\w*$")


# ---- the spec --------------------------------------------------------------------------------------------
class Spec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = None
    case: str | None = None
    snapshot: str | None = None
    command: str
    inputs: dict = Field(default_factory=dict)
    edits: list[dict | str] = Field(default_factory=list)
    parameters: dict[str, dict] = Field(default_factory=dict)
    design: Literal["grid", "random", "lhs", "montecarlo"] = "grid"
    samples: int | None = Field(None, ge=1)
    seed: int | None = None
    metrics: list[str] = Field(default_factory=list)
    record: list[str] = Field(default_factory=list)
    cache: bool = True
    max_scenarios: int = Field(20000, ge=1)


class _Loader(yaml.SafeLoader):
    """YAML 1.2 booleans: `on`, `off`, `yes` and `no` stay strings (`{op: branch_status, on: false}` has a key `on`)."""


_Loader.yaml_implicit_resolvers = {k: [r for r in v if r[0] != "tag:yaml.org,2002:bool"]
                                   for k, v in yaml.SafeLoader.yaml_implicit_resolvers.items()}
_Loader.add_implicit_resolver("tag:yaml.org,2002:bool", re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$"),
                              list("tTfF"))


def load_spec(v) -> dict:
    """A spec from a mapping, a YAML/JSON file path (relative to the current directory) or inline YAML/JSON text,
    checked and normalised (so stored job inputs hold the content, never a path)."""
    if isinstance(v, str):
        text = v
        if not bundled_examples.inline(v):  # a path, not inline YAML/JSON
            p = bundled_examples.resolve(Path(v).expanduser())
            if p is None:
                raise AgentError("not_found", f"no sweep spec file {v!r}", "give a YAML or JSON file path, or the spec "
                                 "itself as a mapping (docs/agents.md, \"Sweeps\")")
            try:
                text = p.read_text()
            except (OSError, UnicodeDecodeError):
                raise AgentError("invalid_input", f"sweep spec file {v!r} is not readable text",
                                 "give a YAML or JSON file you can read") from None
        try:
            v = yaml.load(text, Loader=_Loader)
        except yaml.YAMLError as e:
            raise AgentError("invalid_input", f"the sweep spec is not valid YAML/JSON: {e}") from None
    if not isinstance(v, dict):
        raise AgentError("invalid_input", "a sweep spec is a mapping (name, case, command, parameters, …)",
                         "see docs/agents.md, \"Sweeps\", or examples/sweeps/corridor.yaml")
    try:
        spec = Spec.model_validate(v)
    except ValidationError as ex:
        errs = "; ".join(f"{'.'.join(map(str, e['loc'])) or 'spec'}: {e['msg']}" for e in ex.errors()[:6])
        raise AgentError("invalid_input", f"sweep spec: {errs}", "see docs/agents.md, \"Sweeps\"") from None
    from .patch import fold_spec

    d = spec.model_dump(mode="json")
    d = fold_spec({**d, "edits": [_template_edit(e) for e in d["edits"]]})  # inputs.edits_file, read into edits
    d["edits"] = [_template_edit(e) for e in d["edits"]]  # the file's shorthand edits too
    plan(d)
    return d


def _template_edit(e) -> dict:
    """An edit as a dict before parameters are filled in (`"load_scale area=5 factor=$west"` works too)."""
    from .target import _value

    if isinstance(e, dict):
        return e
    s = e.strip()
    if not s:
        raise AgentError("invalid_input", "an edit is empty", 'e.g. "load_scale area=5 factor=$west"')
    if s.startswith("{"):
        try:
            return json.loads(s)
        except json.JSONDecodeError as ex:
            raise AgentError("invalid_input", f"edit {s!r} is not valid JSON: {ex}") from None
    op, *kvs = s.split()
    out: dict = {"op": op}
    for kv in kvs:
        k, eq, val = kv.partition("=")
        if not eq:
            raise AgentError("invalid_input", f"edit {s!r}: {kv!r} is not key=value",
                             'e.g. "load_scale area=5 factor=$west"')
        out[k] = _value(val)
    return out


def column_name(selector: str) -> str:
    """opf.lambda -> opf_lambda, bus.lmp[5001] -> bus_lmp_5001, max(branch.loading) -> max_branch_loading."""
    return re.sub(r"[^0-9A-Za-z]+", "_", selector).strip("_").lower() or "metric"


@dataclass
class Plan:
    spec: dict
    op: object
    params: list[designs.Param]
    points: list[dict]
    columns: dict  # metric selector -> scenarios column
    records: dict  # record selector -> table (view) name

    @property
    def n(self) -> int:
        return len(self.points)

    def task(self, i: int, use_cache: bool, d: Path | None = None) -> dict:
        s, p = self.spec, self.points[i]
        t = {"command": self.op.name, "case": s["case"], "snapshot": s["snapshot"], "edits": substitute(s["edits"], p),
             "inputs": substitute(s["inputs"], p), "metrics": s["metrics"], "record": s["record"],
             "use_cache": use_cache, "write_cache": bool(s["cache"])}  # --no-cache refreshes; `cache: false` writes nothing
        if d is not None:  # in a sweep's run: the scenario's own directory and the sweep's cancel
            t.update(dir=str(d / "scenarios" / str(i)), job=str(d))
        return t


def plan(spec: dict) -> Plan:
    """Check a normalised spec and lay out its scenarios. Raises invalid_input with a fix for anything wrong."""
    from .ops import batchable, validate
    from .scenario import spec_op
    from .target import parse_edit

    op = spec_op(spec["command"])
    why = batchable(op)
    if why:
        raise AgentError("invalid_input", f"{op.name!r} cannot be swept: {why}",
                         "command: a solve (dc, ac, opf, n1, ptdf, lodf, otdf, …)")
    if not op.targeted and (spec["edits"] or spec["case"] or spec["snapshot"]):
        raise AgentError("invalid_input", f"{op.name} takes no case, snapshot or edits",
                         "put its parameters in `inputs` (see `chatlmp schema " + op.name.replace(".", " ") + "`)")
    clash = {"case", "snapshot", "edits"} & set(spec["inputs"])
    if clash:
        raise AgentError("invalid_input", f"inputs: {sorted(clash)} belong at the top level of the spec",
                         "move case, snapshot and edits out of `inputs`")
    if op.targeted and not (spec["case"] or spec["snapshot"]):
        from .target import no_case

        e = no_case()
        raise AgentError("invalid_input", "the spec names no case: add `case:` (or `snapshot:`)", e.fix)
    params = designs.parse_params(spec["parameters"])
    for p in params:
        if not _NAME.match(p.name) or p.name in RESERVED:
            raise AgentError("invalid_input", f"parameter name {p.name!r} is not usable as a column",
                             f"use an identifier other than {', '.join(RESERVED)}")
    declared = {p.name for p in params}
    used = parameters_used(spec["edits"]) | parameters_used(spec["inputs"])
    if used - declared:
        raise AgentError("invalid_input", f"undeclared parameters: {', '.join('$' + x for x in sorted(used - declared))}",
                         "declare each under `parameters:` (e.g. rating: {values: [300, 400]})")
    if declared - used:
        raise AgentError("invalid_input", f"parameters never used: {', '.join(sorted(declared - used))}",
                         "reference each as $name in `edits` or `inputs`, or remove it")
    n = designs.size(params, spec["design"], spec["samples"])
    if n > spec["max_scenarios"]:
        raise AgentError("invalid_input", f"the design has {n} scenarios, over max_scenarios {spec['max_scenarios']}",
                         "fewer values or samples, or raise `max_scenarios`")
    pts = designs.points(params, spec["design"], spec["samples"], spec["seed"])
    # the first scenario's edits and inputs must be well formed: a typo fails here, not in every scenario
    first = pts[0] if pts else {}
    try:
        for e in substitute(spec["edits"], first):
            parse_edit(e)
        inputs = dict(substitute(spec["inputs"], first))
        if op.targeted:
            inputs.update({k: spec[k] for k in ("case", "snapshot") if spec[k]})
        validate(op, inputs)
    except AgentError as e:
        e.message = f"scenario 0: {e.message}"
        raise
    columns: dict = {}
    taken = set(RESERVED) | declared
    for sel in dict.fromkeys(spec["metrics"]):
        _check_selector(sel)
        col, k = column_name(sel), 2
        while col in taken:
            col, k = f"{column_name(sel)}_{k}", k + 1
        taken.add(col)
        columns[sel] = col
    records: dict = {}
    for sel in dict.fromkeys(spec["record"]):
        if not _RECORD.match(sel):
            raise AgentError("invalid_input", f"record {sel!r} is not a whole column",
                             "record takes table.column, e.g. bus.lmp, branch.loading, gen.p")
        name, k = re.sub(r"\W+", "_", sel).strip("_"), 2  # a file and SQL view name
        while name in records.values():
            name, k = f"{re.sub(r'[^0-9A-Za-z]+', '_', sel).strip('_')}_{k}", k + 1
        records[sel] = name
    if "scenarios" in records.values():
        raise AgentError("invalid_input", "a record named scenarios clashes with the scenario table")
    return Plan(spec, op, params, pts, columns, records)


def _check_selector(sel: str) -> None:
    from .frame import SELECTOR_HELP, _SEL

    if not _SEL.match(sel):
        raise AgentError("invalid_input", f"bad metric selector {sel!r}", f"use {SELECTOR_HELP}")


def check_elements(pl: "Plan") -> None:
    """A new sweep's metrics name elements of the base network or ones its edits add: a misspelled element fails
    before any solve, not as a null in every scenario. Only a new run is checked: a stored sweep (compare, the Runs
    page, `jobs results`, a resume) loads whatever a rebuild has since renamed."""
    if pl.op.targeted:
        adds = [e for pt in (pl.points or [{}]) for e in substitute(pl.spec["edits"], pt)
                if (e.get("op") if isinstance(e, dict) else str(e).split(" ", 1)[0]).startswith("add_")]
        check_selectors(pl.spec["metrics"], base_target(pl.spec), adds)


def base_target(spec: dict) -> dict:
    return {"case": spec.get("case"), "snapshot": spec.get("snapshot")}


def case_id(spec: dict) -> str | None:
    """The case a sweep's artefacts belong to (an upload's stay under that upload)."""
    from .ops import get

    if not get(spec["command"]).targeted:
        return None
    if spec.get("snapshot"):
        return store.load_snapshot(spec["snapshot"])["case"]
    return spec.get("case")


def case_fp(spec: dict) -> str | None:
    from .ops import get
    from .target import resolve

    if not get(spec["command"]).targeted:
        return None
    return resolve(base_target(spec)).case_fp


# ---- running ---------------------------------------------------------------------------------------------
def run_chunk(items: list[tuple[int, dict]]) -> list[tuple[int, dict]]:
    """Solve a chunk of scenarios (a worker process, or this one)."""
    return [(i, run_scenario(t)) for i, t in items]


def run(spec: dict, ctx, no_cache: bool = False, limit: int = 5) -> dict:
    from ..engine import parallel

    t0 = time.perf_counter()
    pl = plan(spec)
    d = Path(ctx.run_dir) if ctx.run_dir else store.runs_dir(case_id(spec)) / f"sw-{(ctx.run_hash or 'adhoc')[:12]}"
    if not (d / "sweep.json").is_file():
        check_elements(pl)
    d.mkdir(parents=True, exist_ok=True)
    if no_cache:  # a forced re-run starts over
        _clear(d)
    _write_meta(d, pl)
    sink = _Sink(d, pl)
    have = sink.existing()
    todo = [i for i in range(pl.n) if i not in have]
    use_cache = spec["cache"] and not no_cache
    hits = 0
    errors: Counter = Counter()  # this run's scenario failures, (code, message, fix): every failed row is one of them
    progress = ctx.progress or (lambda *a, **k: None)
    progress(len(have), pl.n, cache_hits=0)

    def take(results):
        nonlocal hits
        sink.add(results)
        hits += sum(1 for _, r in results if r["cached"])
        errors.update((r["error"]["code"], r["error"]["message"], r["error"].get("fix"))
                      for _, r in results if r["status"] == "failed" and r.get("error"))
        sink.flush()
        progress(len(have) + sink.added, pl.n, cache_hits=hits)
        testhooks.at("sweep.took")

    if todo and not have:  # the first scenario here: the spec's own mistake fails now, not after every solve
        i0 = todo.pop(0)
        r0 = run_scenario(pl.task(i0, use_cache, d))
        err = r0.get("error") or {}
        selector = (err.get("details") or {}).get("selector")
        # a selector the results lack, an invalid input or an element that does not exist (an edit naming area 99):
        # the spec's fault, which every other scenario repeats
        if r0["status"] == "failed" and (selector or err.get("code") in ("invalid_input", "not_found")):
            _clear(d)
            raise AgentError("invalid_input" if selector else err["code"], f"scenario {i0}: {err['message']}",
                             err.get("fix") or "fix the selector in metrics or record", err.get("details"))
        take([(i0, r0)])
    nw = parallel.workers()
    # a long command (an N-1, a SCOPF) one scenario per chunk, so a cancel lands after one, not sixteen
    size = 1 if pl.op.long or not todo else int(np.clip(math.ceil(len(todo) / (nw * 4)), 1, 16))
    chunks = [todo[i:i + size] for i in range(0, len(todo), size)]
    try:
        _solve(pl, chunks, nw, use_cache, ctx, take, d)
    finally:  # a crash keeps what finished
        sink.flush(force=True)
    consolidate(d)
    solved = sink.added  # a scenario the cancel cut short is not solved: the run is partial and a resume solves it
    partial = len(have) + solved < pl.n
    elapsed = time.perf_counter() - t0
    out = _report(d, pl, limit)
    if not partial and out["failed"] and not (out["ok"] or out["relaxed"] or out["diverged"]):
        # nothing solved: the run is an error (its exit code the commonest failure's), not `ok: 0` and exit 0; the
        # failed rows stay for `sweep results`
        code, message, fix = errors.most_common(1)[0][0] if errors else ("solve_failed", "see the error column", None)
        raise AgentError(code, f"every scenario failed ({out['failed']} of {pl.n}); the commonest error: {message}",
                         fix, {"run": d.name, "failed": out["failed"], "errors": out.get("errors", [])})
    out.update(cache_hits=hits, resumed=len(have), elapsed_s=round(elapsed, 2),
               scenarios_per_s=round(solved / elapsed, 2) if elapsed > 0 else None, partial=partial)
    if partial:
        out["next"].insert(0, f"{brand.COMMAND} jobs resume {d.name}")
    out["_prov"] = {"seed": spec["seed"], "case": {"id": case_id(spec), "fingerprint": case_fp(spec)}}
    return out


def _solve(pl: Plan, chunks: list[list[int]], nw: int, use_cache: bool, ctx, take, d: Path | None = None) -> None:
    from ..engine import parallel

    if nw > 1 and sum(map(len, chunks)) > 1:
        # bounded feeding (as N1Job._run_pool): progress stays smooth and a cancel lands within about one chunk
        pool, queue, pending = parallel.pool(), iter(chunks), set()

        def feed():
            while len(pending) < nw + 2 and not ctx.cancelled():
                ch = next(queue, None)
                if ch is None:
                    return
                pending.add(pool.submit(run_chunk, [(i, pl.task(i, use_cache, d)) for i in ch]))

        feed()
        while pending:
            done, pending = wait(pending, timeout=0.25, return_when=FIRST_COMPLETED)
            for f in done:
                if not f.cancelled():
                    take(f.result())
            if ctx.cancelled():
                for f in pending:
                    f.cancel()
            else:
                feed()
    else:
        for ch in chunks:
            for i in ch:
                if ctx.cancelled():
                    break
                take(run_chunk([(i, pl.task(i, use_cache, d))]))


def _clear(d: Path) -> None:
    shutil.rmtree(d / "parts", ignore_errors=True)
    for p in d.glob("*.parquet"):
        p.unlink()
    (d / "result.json").unlink(missing_ok=True)


def _write_meta(d: Path, pl: Plan) -> None:
    from ..cases import notice

    p = d / "sweep.json"
    case = case_id(pl.spec)
    text = notice(case) if case else None  # the case's notice travels with the files, read without the tool
    with store.locked(d):
        created = json.loads(p.read_text()).get("created") if p.is_file() else None
        s = pl.spec
        doc = {"id": d.name, "name": s["name"], "case": s["case"], "snapshot": s["snapshot"], "command": pl.op.name,
               **({"notice": text} if text else {}),
               "spec": s, "design": design_view(pl), "columns": pl.columns,
               "records": {sel: f"{t}.parquet" for sel, t in pl.records.items()}, "created": created or time.time()}
        store.atomic_write(p, json.dumps(doc, indent=1, default=str))


def design_view(pl: Plan) -> dict:
    s = pl.spec
    return {"kind": s["design"], "scenarios": pl.n, "samples": s["samples"], "seed": s["seed"],
            "parameters": [{"name": p.name, "column": p.name, "type": p.dtype, "spec": s["parameters"][p.name]}
                           for p in pl.params]}


_ARROW = {"float": "float64", "int": "int64", "bool": "bool_", "string": "string"}


class _Sink:
    """Finished scenarios, appended to `parts/` every FLUSH_S (records before rows, so a row implies its records)."""

    def __init__(self, d: Path, pl: Plan):
        import pyarrow as pa

        self.d, self.pl, self.parts = d, pl, d / "parts"
        self.parts.mkdir(exist_ok=True)
        self.rows: list[dict] = []
        self.recs: dict = {sel: [] for sel in pl.records}
        self.added = 0
        self.last = time.time()
        fields = [pa.field("scenario", pa.int64())]
        fields += [pa.field(p.name, getattr(pa, _ARROW[p.dtype])()) for p in pl.params]
        fields += [pa.field(c, pa.float64()) for c in pl.columns.values()]
        fields += [pa.field("status", pa.string()), pa.field("relaxed_limits", pa.int64()),
                   pa.field("status_label", pa.string()), pa.field("error", pa.string()), pa.field("hash", pa.string()),
                   pa.field("state", pa.string()), pa.field("cached", pa.bool_()), pa.field("ms", pa.float64())]
        self.schema = pa.schema(fields)

    def existing(self) -> set[int]:
        """Scenario indices already solved (consolidated or in parts; a failed one is solved again on resume, and its
        new row replaces the failure); orphan record parts are dropped."""
        import pyarrow.parquet as pq

        valid = {_part_no(p) for p in self.parts.glob("scenarios-*.parquet")}
        for p in self.parts.glob("*.parquet"):
            if not p.stem.startswith("scenarios-") and _part_no(p) not in valid:
                p.unlink()
        have: set[int] = set()
        files = [self.d / "scenarios.parquet"] + sorted(self.parts.glob("scenarios-*.parquet"))
        for p in files:
            if p.is_file():
                t = pq.read_table(p, columns=["scenario", "status"]).to_pydict()
                have.update(i for i, st in zip(t["scenario"], t["status"]) if st not in ("failed", "cancelled"))
        nos = [_part_no(p) for p in self.parts.glob("*.parquet")]
        self.next_no = max(nos, default=0) + 1
        return have

    def add(self, results) -> None:
        pl = self.pl
        for i, r in results:
            pt = pl.points[i]
            row = {"scenario": i}
            for p in pl.params:
                v = pt[p.name]
                row[p.name] = (str(v) if p.dtype == "string" else float(v) if p.dtype == "float" else v)
            for sel, col in pl.columns.items():
                v = r["metrics"].get(sel)
                row[col] = None if v is None else float(v)
            err = r.get("error")
            row.update(status=r["status"], relaxed_limits=r.get("relaxed_limits"), status_label=r.get("status_label"),
                       error=_error_text(err) if err else None, hash=r["hash"],
                       state=r["state"], cached=bool(r["cached"]), ms=round(float(r["ms"]), 2))
            self.rows.append(row)
            for sel, (ids, vals, keys, idcol) in r["records"].items():
                if sel in self.recs:
                    self.recs[sel].append((i, ids, vals, keys, idcol))
        self.added += sum(1 for _, r in results if r["status"] != "cancelled")

    def flush(self, force: bool = False) -> None:
        import pyarrow as pa

        if not self.rows or (not force and time.time() - self.last < FLUSH_S):
            return
        n = self.next_no
        for sel, items in self.recs.items():
            if not items:
                continue
            table = self.pl.records[sel]
            idcol = items[0][4]  # bus, branch or gen: the element each row is (scenario.record_id)
            vals = np.concatenate([v for _, _, v, _, _ in items]).astype(float)
            tbl = pa.table({"scenario": np.concatenate([np.full(len(v), i, dtype=np.int64) for i, _, v, _, _ in items]),
                            idcol: arrow(idcol, np.concatenate([ids for _, ids, _, _, _ in items])),
                            "key": np.concatenate([k for _, _, _, k, _ in items]).astype(str),
                            # NaN or ∞ (an unrated branch's loading) is NULL: DuckDB ranks NaN above every number
                            "value": pa.array(vals, mask=~np.isfinite(vals))})
            _write(tbl, self.parts / f"{table}-{n}.parquet")
        _write(pa.Table.from_pylist(self.rows, schema=self.schema), self.parts / f"scenarios-{n}.parquet")
        self.rows, self.recs = [], {sel: [] for sel in self.recs}
        self.next_no += 1
        self.last = time.time()
        testhooks.at("sweep.flushed")


def _error_text(err: dict) -> str:
    """A scenario's error as its row holds it: `code: message`, then what to do about it."""
    return f"{err['code']}: {err['message']}" + (f" (fix: {err['fix']})" if err.get("fix") else "")


def _part_no(p: Path) -> int:
    try:
        return int(p.stem.rsplit("-", 1)[1])
    except (IndexError, ValueError):
        return 0


def _write(tbl, path: Path) -> None:
    import pyarrow.parquet as pq

    tmp = path.with_name(path.name + ".tmp")
    pq.write_table(tbl, tmp)
    os.replace(tmp, path)


def sources(d: Path) -> dict[str, list[Path]]:
    """Every view of a run and its Parquet files: the consolidated tables plus any parts not yet merged."""
    out: dict[str, list[Path]] = {}
    for p in sorted(d.glob("*.parquet")):
        out.setdefault(p.stem, []).append(p)
    parts = d / "parts"
    if parts.is_dir():
        valid = {_part_no(p) for p in parts.glob("scenarios-*.parquet")}
        for p in sorted(parts.glob("*.parquet"), key=_part_no):
            if _part_no(p) in valid:
                out.setdefault(p.stem.rsplit("-", 1)[0], []).append(p)
    return out


def _sql_list(paths: list[Path]) -> str:
    return "[" + ", ".join("'" + str(p).replace("'", "''") + "'" for p in paths) + "]"


PART = "__part__"  # a file's place among a view's files, in the de-duplicating view (never a parameter name)


def _part_name(view: str, k: int) -> str:
    """The name file `k` of a view is registered under while the view's files are merged."""
    return f"__{view}_{k}"


def _view_sql(con, view: str, paths: list[Path]) -> str:
    """The view's query over its files, each registered on `con` as an Arrow dataset (so the query itself needs no
    file access): one row per scenario (per scenario and element for a record table), however many files hold it.
    A crash between flushes or during consolidation leaves copies; the latest file wins, and a retried scenario's
    row replaces its failure."""
    import pyarrow.dataset as ds

    parts = []
    for k, p in enumerate(paths):
        name = _part_name(view, k)
        con.register(name, ds.dataset(str(p), format="parquet"))
        parts.append(f'select *, {k} as "{PART}" from "{name}"')
    if view == "scenarios":
        rank = f"partition by scenario order by (status in ('failed', 'cancelled')), \"{PART}\" desc"
    else:
        cols = ds.dataset(str(paths[0]), format="parquet").schema.names
        ident = ", ".join(f'"{c}"' for c in cols if c != "value")
        rank = f'partition by {ident} order by "{PART}" desc'
    union = " union all by name ".join(parts)
    return f'select * exclude ("{PART}") from ({union}) qualify row_number() over ({rank}) = 1'


def _kv_notice(d: Path) -> str:
    """The COPY option that writes the sweep's case notice (sweep.json's) into each merged file's key-value metadata
    (`notice`, as `frame.with_notice` does), or nothing when the case has none."""
    try:
        text = json.loads((d / "sweep.json").read_text()).get("notice")
    except (OSError, ValueError):
        text = None
    return f", kv_metadata {{notice: '{text.replace(chr(39), chr(39) * 2)}'}}" if text else ""


def consolidate(d: Path) -> None:
    """Merge the parts into scenarios.parquet and one file per record table (sorted), then drop the parts. Each merged
    file carries the case's notice in its own metadata."""
    import duckdb

    parts = d / "parts"
    if not parts.is_dir() or not any(parts.glob("*.parquet")):  # nothing to merge: a resume that had nothing left
        shutil.rmtree(parts, ignore_errors=True)
        return
    con = duckdb.connect(":memory:")
    kv = _kv_notice(d)
    for view, paths in sources(d).items():
        order = "1" if view == "scenarios" else "1, 2"  # by scenario, then element
        q = _view_sql(con, view, paths)
        tmp = d / f"{view}.parquet.tmp"
        con.execute(f"copy ({q} order by {order}) to '{str(tmp).replace(chr(39), chr(39) * 2)}' (format parquet{kv})")
        testhooks.at("sweep.consolidating")
        os.replace(tmp, d / f"{view}.parquet")
    con.close()
    testhooks.at("sweep.consolidated")
    shutil.rmtree(parts, ignore_errors=True)


def _report(d: Path, pl: Plan, limit: int) -> dict:
    import pyarrow.parquet as pq

    p = d / "scenarios.parquet"
    rows = pq.read_table(p).to_pylist() if p.is_file() else []
    status = Counter(r["status"] for r in rows)
    errors = Counter(r["error"] for r in rows if r["error"])
    out = {"run": d.name, "name": pl.spec["name"], "solve": pl.op.name, "design": design_view(pl),
           "scenarios": pl.n, "done": len(rows) - status.get("cancelled", 0), "ok": status.get("ok", 0),
           "relaxed": status.get("relaxed", 0), "diverged": status.get("diverged", 0), "failed": status.get("failed", 0),
           "cancelled": status.get("cancelled", 0),
           "files": sorted(str(x) for x in d.glob("*.parquet")) + [str(d / "sweep.json")],
           "columns": pl.columns, "records": dict(pl.records),
           "preview": [_jsonable(r) for r in rows[:limit]],
           "next": [f"{brand.COMMAND} sweep summarize {d.name}",
                    f"{brand.COMMAND} sweep results {d.name} --sql \"select * from scenarios order by scenario\""]}
    if errors:
        out["errors"] = [{"error": e, "count": c} for e, c in errors.most_common(3)]
    if out["relaxed"]:
        out["notes"] = [RELAXED_NOTE]
    return out


def _jsonable(row: dict) -> dict:
    return {k: _value(v) for k, v in row.items()}


def _value(v):
    import datetime as dt
    import decimal

    if isinstance(v, np.generic):
        v = v.item()
    if isinstance(v, float):
        return None if not math.isfinite(v) else v
    if isinstance(v, decimal.Decimal):
        return float(v)
    if isinstance(v, (dt.date, dt.datetime, dt.time)):
        return v.isoformat()
    if isinstance(v, bytes):
        return v.decode(errors="replace")
    if isinstance(v, (list, tuple)):
        return [_value(x) for x in v]
    if isinstance(v, dict):
        return {k: _value(x) for k, x in v.items()}
    return v


# ---- reading -------------------------------------------------------------------------------------------
def sweep_dir(run_id: str) -> Path:
    from . import jobs

    d = store.find_run(run_id)
    if jobs.read(d)["command"] != "sweep.run":
        raise AgentError("invalid_input", f"{run_id} is not a sweep", f"`{brand.COMMAND} sweep list`")
    return d


def _not_ready(d: Path, pending: AgentError) -> AgentError:
    """Why a sweep has nothing to read yet, by its job's state: only a queued or running one is `pending` (poll
    again); a failed one gives its own error, a cancelled one or one whose process died `cancelled`."""
    from . import jobs

    doc = jobs.status(d)
    if doc["state"] in jobs.ACTIVE:
        return pending
    if doc["state"] == "failed":
        return jobs.job_error(doc)
    if doc["state"] in ("cancelled", "lost"):
        how = "was cancelled" if doc["state"] == "cancelled" else "stopped: its process died"
        return AgentError("cancelled", f"sweep {d.name} {how} before any scenario finished",
                          f"`{brand.COMMAND} jobs resume {d.name}` runs it again", {"job": d.name})
    return AgentError("not_found", f"sweep {d.name} is {doc['state']} but has no scenario rows",
                      f"`{brand.COMMAND} jobs status {d.name}`", {"job": d.name})


def meta(d: Path) -> dict:
    p = d / "sweep.json"
    if not p.is_file():
        raise _not_ready(d, AgentError("pending", f"sweep {d.name} has not started yet",
                                       f"`{brand.COMMAND} sweep status {d.name}`"))
    return json.loads(p.read_text())


def connect(d: Path):
    """An in-memory DuckDB with a table per Parquet table of the run, read through Arrow datasets this process opened,
    and no file access at all for the query (no file, not even the run's own Parquet or `job.json`, no network, no
    extensions)."""
    import duckdb
    import pyarrow.dataset as ds

    src = sources(d)
    if "scenarios" not in src:
        raise _not_ready(d, AgentError("pending", f"sweep {d.name} has no finished scenarios yet",
                                       f"`{brand.COMMAND} sweep status {d.name}`, then try again"))
    con = duckdb.connect(":memory:")
    # the query sees only the run's own tables: one file is the table itself (a file never holds a row twice); several
    # (a running sweep's parts, a crash's leftovers) are merged into one table, and the per-file datasets the merge
    # read are dropped, so no un-de-duplicated copy is left to query
    for view, paths in src.items():
        if len(paths) == 1:
            con.register(view, ds.dataset(str(paths[0]), format="parquet"))
        else:
            con.execute(f'create table "{view}" as {_view_sql(con, view, paths)}')
            for k in range(len(paths)):
                con.unregister(_part_name(view, k))
    for stmt in ("set enable_external_access=false", "set autoinstall_known_extensions=false",
                 "set autoload_known_extensions=false", "set lock_configuration=true"):
        con.execute(stmt)
    return con, list(src)


def _one_query(con, sql: str) -> None:
    """A results query is exactly one SELECT (which includes DESCRIBE, SHOW and SUMMARIZE): never COPY, EXPORT,
    ATTACH, EXPLAIN (EXPLAIN ANALYZE runs the statement it wraps) or several statements."""
    import duckdb

    try:
        stmts = con.extract_statements(sql)
    except duckdb.Error as e:
        raise AgentError("invalid_input", f"SQL: {e}", "one SELECT over the run's views") from None
    if len(stmts) != 1 or stmts[0].type != duckdb.StatementType.SELECT:
        # named as written: DuckDB files INSTALL under LOAD, and that is not what the user typed
        got = ", ".join(_keyword(s) for s in stmts) or "nothing"
        raise AgentError("invalid_input", f"SQL: a results query is one read-only SELECT (got {got})",
                         "one SELECT over the run's views, e.g. \"select * from scenarios order by scenario\"")


def _keyword(stmt) -> str:
    """A statement's kind as its text starts (`INSTALL`, `COPY`), else DuckDB's type name."""
    text = re.sub(r"--[^\n]*|/\*.*?\*/", " ", getattr(stmt, "query", "") or "", flags=re.S)
    words = re.findall(r"[A-Za-z]+", text)
    return words[0].upper() if words else stmt.type.name


_WRAPPER = re.compile(r"\n*LINE \d+: select (?:count\(\*\)|\*) from \(.*", re.S)


def _sql_error(e: Exception) -> str:
    """A DuckDB error without the wrapper query `results` ran the user's query inside (its `LINE 1: select count(*)
    from (…) _q` quote)."""
    return _WRAPPER.sub("", str(e)).rstrip()


def _views(con, views: list[str]) -> dict:
    return {v: [r[0] for r in con.execute(f'describe "{v}"').fetchall()] for v in views}


def results(run_id: str, sql: str | None, limit: int) -> dict:
    import duckdb

    d = sweep_dir(run_id)
    con, views = connect(d)
    sql = (sql or "select * from scenarios order by scenario").strip().rstrip(";").strip()
    _one_query(con, sql)
    try:
        con.sql(sql)  # bound as written first, so a mistake is quoted from the user's own query
        try:
            count = con.execute(f"select count(*) from ({sql}) _q").fetchone()[0]
            cur = con.execute(f"select * from ({sql}) _q limit {int(limit)}")
            rows = cur.fetchall()
        except duckdb.ParserException:  # not a query (describe, show, pragma): run it as is
            cur = con.execute(sql)
            rows = cur.fetchall()
            count = len(rows)
            rows = rows[:limit]
    except duckdb.Error as e:
        raise AgentError("invalid_input", f"SQL: {_sql_error(e)}",
                         f"views and columns: {json.dumps(_views(con, views))}",
                         {"tables": _views(con, views)}) from None
    cols = [c[0] for c in cur.description or []]
    return {"run": d.name, "sql": sql, "columns": cols, "rows": [_jsonable(dict(zip(cols, r))) for r in rows],
            "row_count": int(count), "tables": _views(con, views)}


def _num(x, digits: int = 6):
    if x is None:
        return None
    x = float(x)
    if not math.isfinite(x):
        return None
    return float(f"{x:.{digits}g}")


def summarize(run_id: str, limit: int) -> dict:
    d = sweep_dir(run_id)
    m = meta(d)
    con, views = connect(d)
    params = [p["name"] for p in m["design"]["parameters"] if p["type"] in ("int", "float")]
    # a parameter that never varies has no slope
    params = [p for p in params if con.execute(f'select count(distinct "{p}") from scenarios').fetchone()[0] > 1]
    counts = dict(con.execute("select status, count(*) from scenarios group by status").fetchall())
    out = {"run": d.name, "name": m.get("name"), "solve": m["command"],
           "scenarios": m["design"]["scenarios"], "done": sum(counts.values()) - counts.get("cancelled", 0),
           "ok": counts.get("ok", 0), "relaxed": counts.get("relaxed", 0), "diverged": counts.get("diverged", 0),
           "failed": counts.get("failed", 0), "cancelled": counts.get("cancelled", 0), "parameters": params,
           "note": "statistics over ok scenarios; slope and r2 are an OLS fit of each value on each parameter"}
    if out["relaxed"]:  # penalty prices never enter the plain statistics
        out["note"] += (f"; the {out['relaxed']} relaxed scenario{'' if out['relaxed'] == 1 else 's'} (branch limits "
                        f"relaxed at their penalty, so their prices carry it) are left out of them: `{brand.COMMAND} "
                        f"sweep results {d.name} --sql \"select * from scenarios where status = 'relaxed'\"` lists "
                        "them")

    def fits(y: str) -> str:
        return "".join(f', regr_slope({y}, s."{p}"), regr_r2({y}, s."{p}")' for p in params)

    def vs(vals) -> dict:
        return {p: {"slope": _num(vals[2 * k]), "r2": _num(vals[2 * k + 1], 4)} for k, p in enumerate(params)}

    metrics = []
    for sel, col in m["columns"].items():
        r = con.execute(f'select count("{col}"), min("{col}"), max("{col}"), avg("{col}"), stddev_pop("{col}")'
                        f'{fits("s." + chr(34) + col + chr(34))} from scenarios s where status = \'ok\'').fetchone()
        metrics.append({"metric": sel, "column": col, "n": r[0], "min": _num(r[1]), "max": _num(r[2]),
                        "mean": _num(r[3]), "std": _num(r[4]), "vs": vs(r[5:])})
    out["metrics"] = metrics
    records = []
    case = _case(m) if m.get("records") else None
    for sel, fname in (m.get("records") or {}).items():
        view = fname.removesuffix(".parquet")
        if view not in views:
            continue
        cols = [c[0] for c in con.execute(f'select * from "{view}" limit 0').description]
        idc = next(c for c in cols if c not in ("scenario", "key", "value"))  # bus, branch or gen
        # an element is its name where the run recorded one (an element an edit added has no case row)
        keyed = "key" in cols
        ident, group = ((f'any_value(r."{idc}") as id, r.key as key', "r.key") if keyed else
                        (f'r."{idc}" as id, null as key', f'r."{idc}"'))
        q = (f'with e as (select {ident}, count(*) n, min(r.value) lo, max(r.value) hi, avg(r.value) mean, '
             f'stddev_pop(r.value) std{fits("r.value")} from "{view}" r join scenarios s using (scenario) '
             f"where s.status = 'ok' group by {group}) "
             f"select *, count(*) over () total, count(*) filter (where hi - lo > 1e-9) over () moving from e "
             f"order by hi - lo desc nulls last, id nulls last, key limit {int(limit)}")
        rows = con.execute(q).fetchall()
        top = []
        for r in rows:
            item = {idc: _value(r[0]), **({"key": r[1]} if keyed else {})}
            item.update(_name(case, idc, r[0]))
            item.update({"range": _num(r[4] - r[3]) if r[3] is not None else None, "min": _num(r[3]), "max": _num(r[4]),
                         "mean": _num(r[5]), "std": _num(r[6]), "vs": vs(r[7:7 + 2 * len(params)])})
            top.append(item)
        records.append({"record": sel, "table": view, "id": idc, "elements": int(rows[0][-2]) if rows else 0,
                        "moving": int(rows[0][-1]) if rows else 0, "top": top})
    out["records"] = records
    out["next"] = [f"{brand.COMMAND} sweep results {d.name} --sql \"select * from scenarios order by scenario\""]
    r0 = next((r for r in records if r["top"] and r["top"][0].get(r["id"]) is not None), None)
    if r0:  # the element that moves most, as the example
        out["next"].append(f"{brand.COMMAND} sweep results {d.name} --sql \"select s.*, r.value from {r0['table']} r "
                           f"join scenarios s using (scenario) where r.{r0['id']} = {r0['top'][0][r0['id']]}\"")
    return out


def _case(m: dict):
    from .target import load_case_checked

    try:
        cid = case_id(m["spec"])
        return load_case_checked(cid) if cid else None
    except AgentError:  # names are a courtesy: a case no longer available still summarises
        return None


def _name(case, table: str, ident) -> dict:
    if case is None or ident is None:  # an element an edit added: its key names it
        return {}
    try:
        if table == "bus":
            from ..model.case import BUS_AREA

            i = case.bus_index(int(ident))
            return {"name": case.bus_names[i], "area": int(case.bus[i, BUS_AREA])}
        if table == "branch":
            return {"label": case.branch_label(int(ident))}
        if table == "gen":
            k = int(ident)
            return {"label": f"gen {k} ({case.gen_fuel[k]}) at bus {int(case.bus[case.gen_bus[k], 0])}"}
    except (KeyError, IndexError, ValueError):
        pass
    return {}


def list_sweeps(limit: int) -> list[dict]:
    from . import jobs

    out = []
    for j in jobs.list_jobs(100000):
        if j["command"] != "sweep.run":
            continue
        p = Path(j["dir"]) / "sweep.json"
        try:
            m = json.loads(p.read_text()) if p.is_file() else {}
        except (OSError, json.JSONDecodeError):
            m = {}
        case = m.get("case")
        if not case and m.get("snapshot"):  # the case as resolved: a snapshot-targeted spec names none itself
            try:
                case = store.load_snapshot(m["snapshot"])["case"]
            except Exception:  # noqa: BLE001 - a snapshot since removed: the row's folder still places it
                case = None
        # `dir` too: the MCP seal hides a run stored under an upload by its folder (`mcp.redact`)
        out.append({"run": j["job"], "dir": j["dir"], "name": m.get("name"), "solve": m.get("command"), "case": case,
                    "design": (m.get("design") or {}).get("kind"), "scenarios": (m.get("design") or {}).get("scenarios"),
                    "state": j["state"], "progress": j.get("progress"), "updated": j.get("updated")})
        if len(out) >= limit:
            break
    return out
