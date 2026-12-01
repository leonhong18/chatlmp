"""compare: two states of one case, solved the same way, side by side (docs/compare.md).

`compare --base <snapshot|run|case> --other <snapshot|run|case> [--command dc|ac|opf|scopf]` solves both states
with one command (each from the cache when it was solved before), matches their elements and reports what moved: the
summary deltas, the top movers per table, the elements switched in or out of service, and the patch that turns base
into other (`agent/patch.py`). The delta frame holds every element's base, other and delta values, for `--full` and
`--format parquet`; `delta_frame` is the one implementation of the deltas.
"""
from __future__ import annotations

import datetime as dt
import json
import re
from dataclasses import dataclass
from typing import Literal

import numpy as np
from pydantic import Field

from ... import brand
from .. import jobs as J
from .. import patch as P
from .. import store
from ..errors import AgentError
from ..frame import Frame
from ..hashing import digest, engine_fingerprint, tool_version
from ..ops import PRESENTATION, Ctx, Input, Op, Output, evaluate, get, register, validate
from ..target import Resolved, load_case_checked, make_snapshot, resolve, session_for
from .discovery import UI_URL
from .network import DIGITS

COMMANDS = ("dc", "ac", "opf", "scopf")
TARGET = ("case", "snapshot", "edits", "edits_file")
_SNAPSHOT = re.compile(r"^[0-9a-f]{12}$")
_RUN_HASH = re.compile(r"^[0-9a-f]{16}$")  # provenance.run of a solve (`ops.run_hash`), not a job id
_CASE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")  # a case id is a name, never a path

# How rows are matched (an element's identity in its result table: a bus number, a branch's or unit's component name
# in `key`, which no edit changes; a table without `key` by its id column), what describes an element rather than
# measures it, and its in-service flags. Elements in one state only are kept, marked `in`. Only result tables are
# compared, never engine internals, so the deltas follow whatever engine produced the frames.
KEY = {"bus": "bus", "branch": "branch", "gen": "gen", "pair": "pair"}
DESCRIBE = {"bus": ("key", "name", "area", "zone", "kv"), "branch": ("label", "from", "to", "ckt", "kv"),
            "gen": ("bus", "fuel"), "pair": ("element", "branch", "key", "contingency", "contingency_id", "kv")}
STATUS = {"bus": ("live",), "branch": ("on",), "gen": ("on",)}
MOVERS = ("branch.p", "branch.loading", "branch.mu", "bus.lmp", "bus.vm", "gen.p", "pair.shadow_price")
# Result scalars that are solver bookkeeping, not answers; `*_ms` timings are dropped too.
SKIP = frozenset({"timings", "counts", "diagnostics", "iterations", "partial"})
IDS = ("_branch", "_bus", "_gen", "_key")  # scalars naming an element: base and other, no delta
SCALAR_DIGITS = {"lambda": 3, "objective": 2}


# ---- the two states -------------------------------------------------------------------------------------------
@dataclass
class Side:
    ref: str
    kind: str  # snapshot | run | scenario | case
    target: Resolved
    label: str | None = None
    command: str | None = None  # a run's own command
    options: dict | None = None  # a run's own inputs, without its target and presentation


def side(ref: str) -> Side:
    """A snapshot id, a run id (`sw-…/<n>` for a sweep scenario) or a case id, as a state."""
    ref = ref.strip()
    if _SNAPSHOT.match(ref.lower()):
        try:
            doc = store.load_snapshot(ref)
        except AgentError as e:
            if e.code != "not_found":  # a link out of the store
                raise
            doc = None
        if doc is not None:
            return Side(ref, "snapshot", resolve({"snapshot": doc["id"]}), doc.get("label"))
    run, _, scenario = ref.partition("/")
    d = None
    if store.RUN_ID.match(run):
        try:
            d = store.find_run(run)
        except AgentError as e:
            if e.code != "not_found":
                raise
    if d is not None:
        return _run_side(ref, d, scenario)
    if not _CASE.match(ref) and not (scenario and store.RUN_ID.match(run)):
        raise AgentError("invalid_input", f"{ref[:60]!r} is not a snapshot id, a run id (`sw-…/<n>` for a sweep "
                         "scenario) or a case id", f"`{brand.COMMAND} snapshot list`, `{brand.COMMAND} jobs list` or "
                         f"`{brand.COMMAND} cases list`")
    from ...cases import get_provider

    try:
        get_provider(ref)
    except KeyError:
        raise _not_found(ref) from None
    return Side(ref, "case", resolve({"case": ref}))


def _not_found(ref: str) -> AgentError:
    """No snapshot, run or case `ref`. A solve's provenance names its state (the snapshot id its case and edits would
    have) and its run hash; the store keeps neither one's case and edits until `snapshot create` saves them."""
    c = brand.COMMAND
    save = (f"save that solve's state with `{c} snapshot create --case <case> --edit …` (its provenance.case and "
            "provenance.edits), then compare the snapshot id it prints")
    if _SNAPSHOT.match(ref.lower()):
        return AgentError("not_found", f"no snapshot {ref!r}: a solve's provenance.state names the snapshot its case "
                          "and edits would have, which exists only once it is saved", save)
    if _RUN_HASH.match(ref.lower()):
        return AgentError("not_found", f"{ref!r} is a solve's run hash (provenance.run): the store keeps that result by "
                          "its hash, not its case and edits, so it cannot be compared", save)
    return AgentError("not_found", f"no snapshot, run or case {ref!r}",
                      f"`{c} snapshot list`, `{c} jobs list` or `{c} cases list`")


def _run_side(ref: str, d, scenario: str) -> Side:
    doc = J.status(d)
    rid, cmd = doc["id"], doc["command"]
    if cmd == "sweep.run":
        return _scenario_side(ref, d, rid, scenario)
    if scenario:
        raise AgentError("invalid_input", f"{ref!r}: only a sweep's scenarios are named with /<n>", f"use {rid}")
    if cmd == "tune.run":
        return _tune_side(ref, d, doc)
    if not doc.get("target"):
        raise AgentError("invalid_input", f"run {rid} ({cmd}) has no network state to compare",
                         "compare snapshots, targeted jobs (n1-, sc-, atc-, ho-, ts-), a tune's best point (tu-) or a "
                         "sweep scenario (sw-…/<n>)")
    r = Resolved(**doc["target"])
    now = resolve({"case": r.case_id}).case_fp
    if now != r.case_fp:
        raise AgentError("unavailable", f"run {rid} was made on another build of {r.case_id!r} (fingerprint "
                         f"{r.case_fp}, now {now})", f"run it again on the current case (`{brand.COMMAND} jobs resume {rid}`)")
    opts = {k: v for k, v in doc["inputs"].items() if k not in TARGET and k not in PRESENTATION}
    return Side(ref, "run", r, f"{rid} ({cmd} run)", cmd, opts)


def _tune_side(ref: str, d, doc: dict) -> Side:
    from ..scenario import substitute

    p = d / "tune.json"
    if not p.is_file():
        if doc["state"] in J.ACTIVE:
            raise AgentError("pending", f"tune {doc['id']} has no best point yet", f"`{brand.COMMAND} jobs wait {doc['id']}`")
        raise AgentError("not_found", f"tune {doc['id']} has no best point ({doc['state']})",
                         f"`{brand.COMMAND} jobs resume {doc['id']}`")
    t = json.loads(p.read_text())
    best = t["result"]["best"]
    if not (best or {}).get("snapshot"):  # a tune over a command that takes no case (a plug-in's)
        raise AgentError("invalid_input", f"tune {doc['id']} tuned {t['spec']['command']}, which has no network to "
                         "compare", "compare runs of a command that takes a case")
    snap = store.load_snapshot(best["snapshot"])
    return Side(ref, "run", resolve({"snapshot": snap["id"]}), snap.get("label"), t["spec"]["command"],
                _as_solved(t["spec"]["command"], substitute(t["spec"].get("inputs") or {}, best["params"])))


def _scenario_side(ref: str, d, rid: str, scenario: str) -> Side:
    from .. import sweep

    p = d / "sweep.json"
    if not p.is_file():
        raise AgentError("not_found", f"sweep {rid} has no plan yet", f"`{brand.COMMAND} jobs status {rid}`")
    meta = json.loads(p.read_text())
    pl = sweep.plan(meta["spec"])
    if not scenario.strip().isdigit():
        raise AgentError("invalid_input", f"sweep {rid} has {pl.n} scenarios: name one as {rid}/<n>",
                         f"e.g. --other {rid}/0; `{brand.COMMAND} sweep results {rid} --sql \"select * from scenarios\"` "
                         "lists them")
    i = int(scenario)
    if i >= pl.n:
        raise AgentError("not_found", f"sweep {rid} has scenarios 0 to {pl.n - 1}, not {i}")
    task = pl.task(i, True)
    if not get(task["command"]).targeted:
        raise AgentError("invalid_input", f"sweep {rid} runs {task['command']}, which has no network state to compare")
    r = resolve({k: task[k] for k in ("case", "snapshot", "edits") if task[k] is not None})
    return Side(ref, "scenario", r, f"{rid}/{i} (sweep {meta.get('name') or rid}, scenario {i})", task["command"],
                _as_solved(task["command"], dict(task["inputs"])))


def _as_solved(command: str, inputs: dict) -> dict:
    """A sweep scenario's or tune evaluation's inputs as they were solved: those solve on the kernels unless they ask
    for an engine (`scenario.run_scenario`), so compare solves the same thing (and finds it in the cache)."""
    if "engine" in get(command).input.model_fields and inputs.get("engine") is None:
        return {**inputs, "engine": "kernel"}
    return inputs


def _choose(inp, base: Side, other: Side) -> tuple[str, dict, dict]:
    """The solve and each side's options: explicit ones for both; else a run's own (shared with a side that is not
    a run of that command); else the command's defaults."""
    if inp.command:
        cmd = inp.command
    else:
        cmds = {s.command for s in (base, other) if s.command in COMMANDS}
        if len(cmds) > 1:
            raise AgentError("invalid_input", f"base's run solves {base.command} and other's {other.command}",
                             "pick the solve with --command dc|ac|opf|scopf")
        cmd = cmds.pop() if cmds else "dc"
    if inp.options is not None:
        clash = sorted(set(inp.options) & set(TARGET))
        if clash:
            raise AgentError("invalid_input", f"options: {clash} name a state", "give the states as --base and --other")
        opts = {k: v for k, v in inp.options.items() if k not in PRESENTATION}
        return cmd, opts, opts
    own = [s.options if s.command == cmd else None for s in (base, other)]
    b = own[0] if own[0] is not None else (own[1] or {})
    o = own[1] if own[1] is not None else b
    return cmd, b, o


def _solve(s: Side, op: Op, options: dict, no_cache: bool, which: str):
    inputs = {**options, "case": s.target.case_id, "edits": s.target.edits}
    try:
        inp = validate(op, inputs)
        return evaluate(op, inp, Ctx(), use_cache=not no_cache)
    except AgentError as e:
        e.message = f"{which} ({s.ref}): {e.message}"
        raise


# Edits that add or remove elements (docs/flexibility.md): a contingency id is then a position in that state's own
# contingency list, and an added branch has no case row to label it by.
STRUCTURAL = frozenset({"add_bus", "add_branch", "add_gen", "add_load", "remove"})


def _restructured(r: Resolved) -> bool:
    return any(e.get("op") in STRUCTURAL for e in r.edits)


def _by_name(f: Frame, r: Resolved) -> Frame:
    """`f` with each branch labelled from the state's own network and its scopf pairs keyed by element and
    contingency name (a contingency id is a position in that state's list)."""
    from ...pypsa_model import refs

    s = session_for(r)
    with s.lock:
        view, case = s.view, s.case
    tables = dict(f.tables)
    if (t := tables.get("branch")) is not None and "key" in t:
        pos = {k: i for i, k in enumerate(refs.keys(view, "branch").tolist())}
        tables["branch"] = {**t, "label": np.array([case.branch_label(pos[k]) for k in np.asarray(t["key"]).tolist()],
                                                   dtype=str)}
    if (t := tables.get("pair")) is not None:
        tables["pair"] = {**t, "pair": _pair_keys(t, "contingency")}
    return Frame(f.scalars, tables)


def _pair_keys(t: dict, ctg: str) -> np.ndarray:
    """A (monitored element, contingency) pair by component names: the monitored branch's `key` (an interface's own
    name) and the names of what the contingency takes out. Labels repeat on twin circuits, so a run without the
    names falls back to the element's label and the contingency's `ctg` column."""
    el = np.asarray(t["element"]).tolist()
    mon = [k or e for k, e in zip(np.asarray(t["key"]).tolist(), el)] if "key" in t else el
    if "outaged" in t:
        out = [f"{m}|{o}|{g}" for m, o, g in zip(mon, np.asarray(t["outaged"]).tolist(),
                                                  np.asarray(t["tripped"]).tolist())]
    else:
        out = [f"{m}|{c}" for m, c in zip(mon, np.asarray(t[ctg]).tolist())]
    return np.array(out, dtype=str)


def _match(name: str, tb: dict, to: dict) -> str:
    """The column a table's rows are matched on: `key` (a branch's or unit's name) when both results carry it."""
    return "key" if name in ("branch", "gen") and "key" in tb and "key" in to else KEY[name]


def _shown(name: str, t: dict) -> list[str]:
    """An element's columns in a listed row: its id, its name, then what describes it."""
    cols = [KEY[name], *(["key"] if "key" in t and name in ("branch", "gen") else []), *DESCRIBE[name]]
    return [c for c in dict.fromkeys(cols) if c in t and c != "pair"]


# ---- the deltas --------------------------------------------------------------------------------------------
def _take(col, rows: np.ndarray, fill):
    """col[rows], with `fill` where rows is -1 (the element is not in that state); a missing column is all fill."""
    if col is None:
        return np.full(len(rows), fill)
    col = np.asarray(col)
    hit = rows >= 0
    if hit.all():
        return col[rows]
    out = np.full(len(rows), fill, dtype=col.dtype if col.dtype.kind in "USb" else np.result_type(col.dtype, type(fill)))
    out[hit] = col[rows[hit]]
    return out


def _align(tb: dict, to: dict, key: str) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Both tables' element ids (other's order, then those only in base) and each one's row in base and in other
    (-1 where it is missing)."""
    kb, ko = np.asarray(tb[key]), np.asarray(to[key])
    if np.array_equal(kb, ko):
        rows = np.arange(len(ko))
        return ko, rows, rows
    pb = {k: i for i, k in enumerate(kb.tolist())}
    po = {k: i for i, k in enumerate(ko.tolist())}
    keys = ko.tolist() + [k for k in kb.tolist() if k not in po]
    return (np.array(keys), np.array([pb.get(k, -1) for k in keys], dtype=np.int64),
            np.array([po.get(k, -1) for k in keys], dtype=np.int64))


def _values(t: dict, name: str) -> list[str]:
    skip = {KEY[name], "key", *DESCRIBE.get(name, ()), *STATUS.get(name, ()), "in"}
    return [c for c, v in t.items() if c not in skip and np.asarray(v).dtype.kind in "fiu"]


def _differs(b: np.ndarray, o: np.ndarray, nd: int) -> np.ndarray:
    b, o = np.round(b, nd), np.round(o, nd)
    nb, no = np.isnan(b), np.isnan(o)
    return (nb != no) | (~nb & ~no & (b != o))


def _table(name: str, tb: dict, to: dict, digits: dict, fill: dict | None = None) -> tuple[dict, dict]:
    """One aligned delta table (`<col>_base`, `<col>_other`, `<col>_delta`) and how many elements differ by column."""
    match = _match(name, tb, to)
    keys, ib, io = _align(tb, to, match)
    out: dict = {match: keys}
    for c in (KEY[name], *DESCRIBE.get(name, ())) if match != KEY[name] else DESCRIBE.get(name, ()):
        if c in to or c in tb:  # described as in other, else as in base
            fill_v = "" if np.asarray(to.get(c, tb.get(c))).dtype.kind in "US" else -1
            b = _take(tb.get(c), ib, fill_v)
            out[c] = np.where(io >= 0, _take(to[c], io, fill_v), b) if c in to else b
    both = (ib >= 0) & (io >= 0)
    changed = {}
    if name == "pair" or not both.all():
        out["in"] = np.where(ib < 0, "other", np.where(io < 0, "base", "both"))
        changed = {k: int(n) for k, n in (("added", (ib < 0).sum()), ("removed", (io < 0).sum())) if n}
    # changes count elements in both states only (an added or removed element is counted as such)
    for c in STATUS.get(name, ()):
        if c in tb and c in to:
            b, o = _take(tb[c], ib, False).astype(bool), _take(to[c], io, False).astype(bool)
            out[f"{c}_base"], out[f"{c}_other"] = b, o
            changed[c] = int((both & (b != o)).sum())
    # a column in one result only (a diverged AC solve has no flows) is kept but never counted as a change
    for c in dict.fromkeys(_values(to, name) + _values(tb, name)):
        f = (fill or {}).get(c, np.nan)
        b = _take(np.asarray(tb[c], dtype=float) if c in tb else None, ib, f).astype(float)
        o = _take(np.asarray(to[c], dtype=float) if c in to else None, io, f).astype(float)
        out[f"{c}_base"], out[f"{c}_other"], out[f"{c}_delta"] = b, o, o - b
        if c in tb and c in to:
            changed[c] = int((both & _differs(b, o, digits.get(c, 4))).sum())
    return out, changed


def _pairs(t: dict | None) -> dict | None:
    if t is None or "pair" in t:  # keyed already (`_by_name`)
        return t
    t = dict(t)
    t["pair"] = _pair_keys(t, "contingency_id")
    return t


def _flat(sc: dict, path: str = "") -> dict:
    out = {}
    for k, v in sc.items():
        if k.startswith("_") or k in SKIP or k.endswith("_ms"):
            continue
        p = f"{path}.{k}" if path else k
        if isinstance(v, dict):
            out.update(_flat(v, p))
        elif v is None or (isinstance(v, (int, float)) and not isinstance(v, bool)):
            out[p] = None if isinstance(v, float) and not np.isfinite(v) else v  # NaN and ∞ are null
        elif isinstance(v, str) and p.endswith(IDS):  # an element id as a component name (`_by_name`)
            out[p] = v
    return out


def _summary(sb: dict, so: dict) -> dict:
    """Every numeric scalar of either result as {base, other, delta}; element ids (max_loading_branch) without delta."""
    fb, fo = _flat(sb), _flat(so)
    out = {}
    for p in dict.fromkeys([*fb, *fo]):
        b, o = fb.get(p), fo.get(p)
        if b is None and o is None:
            continue
        nd = SCALAR_DIGITS.get(p.rsplit(".", 1)[-1], 4)
        b, o = (round(x, nd) if isinstance(x, float) else x for x in (b, o))
        row = {"base": b, "other": o}
        if not p.endswith(IDS):
            row["delta"] = None if b is None or o is None else round(o - b, nd)
        out[p] = row
    return out


def delta_frame(fb: Frame, fo: Frame, case=None) -> Frame:
    """Two result frames of one command as one frame of deltas: tables bus, branch, gen (and pair for scopf), each
    element's `<col>_base`, `<col>_other` and `<col>_delta`; scalars `summary` and `changed`."""
    digits = {**DIGITS, **(fb.scalars.get("_digits") or {}), **(fo.scalars.get("_digits") or {})}
    tables, changed = {}, {}
    for name in ("bus", "branch", "gen"):
        tb, to = fb.tables.get(name), fo.tables.get(name)
        if tb is None or to is None:
            continue
        if name == "branch" and case is not None:
            tb, to = _labelled(tb, case), _labelled(to, case)
        tables[name], changed[name] = _table(name, tb, to, digits)
    pb, po = _pairs(fb.tables.get("pair")), _pairs(fo.tables.get("pair"))
    if pb is not None and po is not None:  # a pair that does not bind in one state has shadow price 0 there
        tables["pair"], changed["pair"] = _table("pair", pb, po, digits, fill={"shadow_price": 0.0})
    dig = {f"{c}_{s}": n for c, n in digits.items() for s in ("base", "other", "delta")}
    sc = {"summary": _summary(fb.scalars, fo.scalars), "changed": changed, "_digits": {**digits, **dig}}
    return Frame(sc, tables)


def _labelled(t: dict, case) -> dict:
    """A branch table with labels: its own, or the case's by case row (`_by_name` labels a restructured state's)."""
    rows = np.asarray(t["branch"])
    if "label" in t or rows.dtype.kind not in "iu" or not hasattr(case, "branch_label"):
        return t
    keys = np.asarray(t["key"]).tolist() if "key" in t else [None] * len(rows)
    lab = [case.branch_label(int(k)) if 0 <= k < case.nl else f"branch {key or int(k)}" for k, key in zip(rows, keys)]
    return {**t, "label": np.array(lab, dtype=str)}


def movers(frame: Frame, limit: int) -> dict:
    """Per column, the elements that moved most (by |delta| at the shown precision; unmoved ones are left out)."""
    out = {}
    nd_all = frame.scalars.get("_digits") or {}
    for sel in MOVERS:
        name, col = sel.split(".")
        t = frame.tables.get(name)
        if t is None or f"{col}_delta" not in t:
            continue
        nd = nd_all.get(col, 4)
        # the delta of the shown values, so that base + delta = other as printed
        b, o = (np.round(np.asarray(t[f"{col}_{s}"], dtype=float), nd) for s in ("base", "other"))
        if not (np.isfinite(b).any() and np.isfinite(o).any()):  # not measured on one side (unrated, diverged)
            continue
        d = np.round(o - b, nd)
        mag = np.where(np.isfinite(d), np.abs(d), 0.0)
        rows = [int(i) for i in np.argsort(-mag, kind="stable")[:limit] if mag[i] > 0]
        if not rows:
            continue
        listed = frame.rows(name, rows, _shown(name, t) + (["in"] if "in" in t else []))
        for r, i in zip(listed, rows):
            r.update(base=_num(b[i], nd), other=_num(o[i], nd), delta=_num(d[i], nd))
        out[sel] = listed
    return out


def switched(frame: Frame, limit: int) -> dict:
    """Elements whose in-service flag differs: branches and units switched, buses energised or de-energised."""
    out = {}
    for name, flags in STATUS.items():
        t = frame.tables.get(name)
        for c in flags:
            if t is None or f"{c}_base" not in t:
                continue
            b, o = np.asarray(t[f"{c}_base"]), np.asarray(t[f"{c}_other"])
            both = np.asarray(t["in"]) == "both" if "in" in t else True  # an added element was not switched
            rows = np.flatnonzero(both & (b != o))[:limit]
            listed = frame.rows(name, rows, _shown(name, t))
            for r, i in zip(listed, rows):
                r.update(base=bool(b[i]), other=bool(o[i]))
            if listed:
                out[f"{name}.{c}"] = listed
    return out


def _num(x, nd):
    x = float(x)
    return round(x, nd) if np.isfinite(x) else None


# ---- the command -----------------------------------------------------------------------------------------------
class CompareIn(Input):
    base: str | None = Field(None, description="the state to compare from: a snapshot id, a run id (a targeted job "
                                               "such as sc-…, a tune's best point tu-…, a sweep scenario sw-…/<n>) or "
                                               "a case id; default: other's case with no edits")
    other: str = Field(description="the state to compare with base: a snapshot id, a run id or a case id")
    command: Literal["dc", "ac", "opf", "scopf"] | None = Field(
        None, description="the solve both states get: dc, ac, opf or scopf; default: the runs' own command when it is "
                          "one of these, else dc")
    options: dict | None = Field(None, description="the solve's own inputs for both states, as in `schema <command>` "
                                                   "without case/snapshot/edits (e.g. {\"monitor_min_kv\": 345} for "
                                                   "scopf); default: a run's own inputs")
    patch_out: str | None = Field(None, description="write the patch (the edits that turn base into other) to this "
                                                    "file; apply it with --edits-file")
    limit: int = Field(10, ge=1, le=100000, description="rows of each list of movers and switched elements")
    full: bool = Field(False, description="add every element's base, other and delta values (columnar)")
    no_cache: bool = Field(False, description="solve both states even when they are cached")


class CompareOut(Output):
    solve: str = Field(description="the command both states were solved with")
    base: dict = Field(description="the base state: ref, kind, snapshot (its id, saved), label, edits, options, ui, "
                                   "and the solve's status")
    other: dict = Field(description="the other state, as base")
    converged: bool | None = Field(None, description="dc and ac: both solves converged (a diverged side has no flows)")
    summary: dict = Field(description="each scalar of the results (lambda, summary.max_loading, …): base, other, "
                                      "delta; element ids such as summary.max_loading_branch have no delta")
    changed: dict = Field(description="per table and column, how many elements (in both states) differ at the shown "
                                      "precision; `added` and `removed` count elements in one state only")
    movers: dict = Field(description="per column (branch.p, branch.loading, branch.mu, bus.lmp, bus.vm, gen.p, "
                                     "pair.shadow_price), the elements that moved most: base, other, delta")
    switched: dict = Field(description="branches and units switched, buses energised or de-energised: base, other")
    patch: dict = Field(description="the edits that turn base into other: exact (other extends base) or other's whole "
                                    "list on the case; apply_to, edits, file, and the command that applies it")
    notes: list[str] | None = None
    hint: str | None = None
    tables: dict | None = Field(None, description="with full: every element's base, other and delta, columnar")
    next: list[str]


def _shown_options(op: Op, opts: dict) -> dict:
    """The options that differ from the command's defaults (a run stores all of them)."""
    fields = op.input.model_fields
    return {k: v for k, v in opts.items() if k not in fields or fields[k].is_required() or v != fields[k].default}


def _status(f: Frame) -> dict:
    out = {k: f.scalars[k] for k in ("converged", "status", "solver_status", "certified") if k in f.scalars}
    if f.scalars.get("notes"):  # a scopf side's own warnings (penalty-set prices, nothing monitored)
        out["notes"] = list(f.scalars["notes"])
    return out


def run_compare(inp: CompareIn, ctx) -> Frame:
    other = side(inp.other)
    base = side(inp.base) if inp.base else Side(other.target.case_id, "case", P.bare(other.target))
    if base.target.case_id != other.target.case_id:
        raise AgentError("invalid_input", f"compare takes two states of one case, not {base.target.case_id!r} and "
                         f"{other.target.case_id!r}", "compare snapshots or runs of the same case")
    if inp.patch_out:
        if store.is_upload(other.target.case_id):
            raise AgentError("refused", "a patch of an uploaded model is not written outside its upload",
                             "the edits are in the result's `patch.edits`")
        P.writable(inp.patch_out)  # before solving, not after
    solve, ob, oo = _choose(inp, base, other)
    op = get(solve)
    fb, mb = _solve(base, op, ob, inp.no_cache, "base")
    fo, mo = _solve(other, op, oo, inp.no_cache, "other")
    if _restructured(base.target) or _restructured(other.target):  # positions differ between the states
        fb, fo = _by_name(fb, base.target), _by_name(fo, other.target)
    frame = delta_frame(fb, fo, load_case_checked(base.target.case_id))
    sides, prov = {}, {}
    for which, s, f, m, opts in (("base", base, fb, mb, ob), ("other", other, fo, mo, oo)):
        doc = make_snapshot(s.target, s.label)
        sides[which] = {"ref": s.ref, "kind": s.kind, "snapshot": doc["id"], "label": doc.get("label"),
                        "edits": len(s.target.edits), "options": _shown_options(op, opts),
                        "ui": f"{UI_URL}/?snapshot={doc['id']}",
                        **_status(f)}
        fp = f.scalars.get("_prov") or {}
        prov[which] = {"snapshot": doc["id"], "edits": s.target.edits, "run": m["run"], "topology": fp.get("topology"),
                       **({"engine": fp["engine"]} if fp.get("engine") else {})}  # who solved (dc, ac, opf)
    doc = P.diff(base.target, other.target)
    patch = {"exact": doc["exact"], "apply_to": doc["apply_to"], "edits": doc["edits"],
             "file": P.write(doc, inp.patch_out) if inp.patch_out else None}
    patch["apply"] = f"{brand.COMMAND} snapshot create {P.apply_args(doc)} --edits-file {patch['file'] or 'patch.json'}"
    notes = []
    if ob != oo:
        notes.append("the two states were solved with different options (see base.options and other.options); the "
                     "patch carries the edits only")
    if not doc["exact"]:
        notes.append("other does not extend base's edits, so the patch is other's whole edit list on the bare case")
    sc = frame.scalars
    sc.update(solve=solve, base=sides["base"], other=sides["other"], patch=patch, notes=notes or None)
    if "converged" in fb.scalars and "converged" in fo.scalars:
        sc["converged"] = bool(fb.scalars["converged"] and fo.scalars["converged"])
    sc["_prov"] = {"run": digest({"command": "compare", "solve": solve, "base": mb["run"], "other": mo["run"]}, 16),
                   "cached": bool(mb["cached"] and mo["cached"]),
                   "case": {"id": base.target.case_id, "fingerprint": base.target.case_fp},
                   "data": (fb.scalars.get("_prov") or {}).get("data"), **prov}
    return frame


def present_compare(frame: Frame, inp) -> dict:
    sc = frame.scalars
    out = {k: sc[k] for k in ("solve", "base", "other") if k in sc}
    if "converged" in sc:
        out["converged"] = sc["converged"]
    out |= {"summary": sc["summary"], "changed": sc["changed"], "movers": movers(frame, inp.limit),
            "switched": switched(frame, inp.limit), "patch": sc["patch"]}
    if sc.get("notes"):
        out["notes"] = sc["notes"]
    if sc.get("converged") is False:
        which = " and ".join(w for w in ("base", "other") if sc[w].get("converged") is False)
        out["hint"] = f"{which}'s AC solve did not converge, so it has no flows to compare (try --command dc)"
    if inp.full:
        out["tables"] = frame.columnar()
    o = sc["other"]["snapshot"]
    out["next"] = [f"{brand.COMMAND} ui {o}  (open other in the UI)",
                   patch_next(sc["patch"]),
                   f"{brand.COMMAND} compare --base {sc['base']['snapshot']} --other {o} --command {sc['solve']} "
                   "--format parquet --out <dir>  (every element's deltas)"]
    p = sc.get("_prov") or {}
    out["provenance"] = {"tool": {"name": brand.COMMAND, "version": tool_version(), "engine": engine_fingerprint()},
                         "run": p.get("run"), "cached": p.get("cached", False),
                         "created": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                         **{k: v for k, v in p.items() if k not in ("run", "cached")}}
    return out


def patch_next(patch: dict) -> str:
    if patch["file"]:
        return f"{patch['apply']}  (re-create other from base and the patch)"
    return f"{brand.COMMAND} compare … --patch-out patch.json  (write the patch, then: {patch['apply']})"


register(Op("compare", "Compare two states of one case (snapshots, runs or the case) under one solve: summary deltas, "
                       "the top movers per table, switched elements, and the patch that turns base into other",
            CompareIn, run_compare, present_compare, CompareOut, group="compare",
            side_effects=True,  # it saves both states' snapshots, and the patch with --patch-out
            examples=[f"{brand.COMMAND} compare --base 7c1e9a2f04b1 --other 0f9e8d7c6b5a --command opf",
                      f"{brand.COMMAND} compare --other 0f9e8d7c6b5a --command ac --limit 5   # against the bare case",
                      f"{brand.COMMAND} compare --base sw-3f2a9c01d4e5/0 --other sw-3f2a9c01d4e5/4   # two sweep scenarios",
                      f"{brand.COMMAND} compare --base sc-4c2ef70ba081 --other 0f9e8d7c6b5a   # a scopf run's state "
                      "and options",
                      f"{brand.COMMAND} compare --base 7c1e9a2f04b1 --other 0f9e8d7c6b5a --patch-out patch.json"],
            next=[f"{brand.COMMAND} snapshot create --snapshot <base> --edits-file patch.json  (other, from base and "
                  "the patch)",
                  f"{brand.COMMAND} ui <snapshot>  (open a state in the UI)"]))
