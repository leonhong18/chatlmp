"""Runs: one index of what agents and people ran, read by the UI's Runs page, the API and the `runs` commands.

A run is a job (N-1, SCOPF, time series, transfer, hosting, or a plug-in's long command), a sweep, a tune, or a
snapshot. Jobs come from every run directory (`store.all_run_dirs()`, uploads included), snapshots from the snapshot
store. Nothing here solves: a run's detail is read back from its directory, and "open" only stores the run's network
(case + edits) as a snapshot, so the UI opens it through its `?snapshot=` path (docs/runs.md, "Open in Network
view").
"""
from __future__ import annotations

import json
import math
import shlex
import time
from pathlib import Path

from .. import brand
from . import jobs as J
from . import store
from .errors import AgentError

# The kind each of the core's commands lists its runs under, and the core's kinds' titles. Any other command lists
# under the kind its op names (`Op.run_kind`, `run_title`: a plug-in's long command), else under its first word.
KINDS = {"n1": "n1", "scopf": "scopf", "timeseries": "timeseries", "atc": "atc", "hosting": "hosting",
         "sweep.run": "sweep", "tune.run": "tune", "snapshot": "snapshot"}
KIND_TITLES = {"n1": "N-1", "scopf": "SCOPF", "timeseries": "Time series", "atc": "Transfer capability",
               "hosting": "Hosting", "sweep": "Sweep", "tune": "Tune", "snapshot": "Snapshot"}
STATES = (*J.STATES, "saved")  # a snapshot is "saved"
EXAMPLES = [f"{brand.COMMAND} sweep run examples/sweeps/corridor.yaml",
            f"{brand.COMMAND} n1 --case texas2k --detach"]


def _ops() -> dict:
    """The registered commands; none when they cannot load (a broken plug-in): the index still lists every run."""
    from .ops import registry

    try:
        return registry()
    except Exception:
        return {}


def kind_of(command: str) -> str:
    if command in KINDS:
        return KINDS[command]
    op = _ops().get(command)
    return (op.run_kind if op is not None else "") or command.split(".")[0]


def kind_titles() -> dict[str, str]:
    """Every kind's title, in the order the Runs page's filter lists them: the core's job kinds, the kinds the
    registered commands name (`Op.run_title`), then sweeps, tunes and snapshots."""
    core = list(KIND_TITLES.items())
    cut = list(KIND_TITLES).index("sweep")
    named = {kind_of(op.name): op.run_title for op in _ops().values() if op.run_title}
    return {**dict(core[:cut]), **{k: v for k, v in named.items() if k not in KIND_TITLES}, **dict(core[cut:])}


def _csv(v: str | list[str] | None) -> set[str] | None:
    if v is None:
        return None
    items = v if isinstance(v, list) else str(v).split(",")
    out = {x.strip() for x in items if x and x.strip()}
    return out or None


def _num(x, digits: int = 6):
    if x is None:
        return None
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    return float(f"{x:.{digits}g}") if math.isfinite(x) else None


def _read_json(p: Path) -> dict | None:
    try:
        return json.loads(p.read_text()) if p.is_file() else None
    except (OSError, json.JSONDecodeError):
        return None


# ---- reproducing a run ------------------------------------------------------------------------------------
def _edit_text(e: dict) -> str:
    """An edit as the CLI's `"<op> key=value …"` shorthand when every value round-trips through it, else JSON."""
    from .target import _value

    parts = [e["op"]]
    for k, v in e.items():
        if k == "op":
            continue
        if isinstance(v, dict) and set(v) == {"kind", "id"}:
            ident = ",".join(map(str, v["id"])) if isinstance(v["id"], list) else str(v["id"])
            text = f"{v['kind']}:{ident}"
        elif isinstance(v, bool):
            text = "true" if v else "false"
        elif isinstance(v, (int, float)):
            text = json.dumps(v)
        elif isinstance(v, str) and v and not any(c.isspace() for c in v) and "=" not in v:
            text = v
        else:
            return json.dumps(e, separators=(",", ":"))
        if _value(text) != v:  # e.g. a name that reads back as a number: JSON keeps its type
            return json.dumps(e, separators=(",", ":"))
        parts.append(f"{k}={text}")
    return " ".join(parts)


def command_line(command: str, inputs: dict) -> str:
    """The CLI command that runs this command with these inputs again (the same run id while the engine and the case
    are unchanged: `same_run`): flags where the input model has one, `--input` JSON for structured inputs (a sweep or
    tune spec, offer adjustments). Presentation inputs (limit, full, wait …) are left out."""
    from .cli import POSITIONAL, _unwrap
    from .ops import PRESENTATION, get

    op = get(command)
    fields = op.input.model_fields
    args = [brand.COMMAND, *op.name.split(".")]
    flags: list[str] = []
    structured: dict = {}
    pos = [n for n in POSITIONAL if n in fields and fields[n].is_required()]
    for name, f in fields.items():
        if name not in inputs or name in PRESENTATION:
            continue
        v = inputs[name]
        if not f.is_required():
            d = f.get_default(call_default_factory=True)
            d = d.model_dump(mode="json") if hasattr(d, "model_dump") else d
            if v == d or (v in (None, []) and d in (None, [])):
                continue
        base, is_list = _unwrap(f.annotation)
        if name == "edits":
            for e in v:
                flags += ["--edit", e if isinstance(e, str) else _edit_text(e)]
        elif isinstance(v, bool):
            flags.append(("--no-" if f.default is True and not v else "--") + name.replace("_", "-"))
        elif isinstance(v, dict) and set(v) == {"kind", "id"}:
            ident = ",".join(map(str, v["id"])) if isinstance(v["id"], list) else v["id"]
            flags += [f"--{name.replace('_', '-')}", f"{v['kind']}:{ident}"]
        elif isinstance(v, (dict, list)) and any(isinstance(x, (dict, list)) for x in ([v] if isinstance(v, dict) else v)):
            structured[name] = v
        elif isinstance(v, list):
            for x in v:
                flags += [f"--{name.replace('_', '-')}", x if isinstance(x, str) else json.dumps(x)]
        elif name in pos:
            args.append(str(v))
        else:
            flags += [f"--{name.replace('_', '-')}", v if isinstance(v, str) else json.dumps(v)]
    if structured:
        flags += ["--input", json.dumps(_compact(structured), separators=(",", ":"), default=str)]
    return shlex.join(args + flags)


def _compact(v):
    """Nulls dropped (the input models default them back), so a stored spec reads as written."""
    if isinstance(v, dict):
        return {k: _compact(x) for k, x in v.items() if x is not None}
    if isinstance(v, list):
        return [_compact(x) for x in v]
    return v


def mcp_call(command: str, inputs: dict) -> dict:
    """The same run as an MCP tool call: the tool name and its non-default arguments."""
    from .ops import PRESENTATION, get

    op = get(command)
    args = {}
    for name, f in op.input.model_fields.items():
        if name not in inputs or name in PRESENTATION - {"no_cache"}:
            continue
        v = inputs[name]
        if not f.is_required():
            d = f.get_default(call_default_factory=True)
            d = d.model_dump(mode="json") if hasattr(d, "model_dump") else d
            if v == d:
                continue
        args[name] = v
    return {"tool": op.tool_name, "arguments": args}


# ---- the index ----------------------------------------------------------------------------------------------
def _label(command: str, inputs: dict, d: Path) -> str | None:
    if command == "sweep.run":
        m = _read_json(d / "sweep.json") or {}
        return m.get("name") or (inputs.get("spec") or {}).get("name")
    if command == "tune.run":
        return (inputs.get("spec") or {}).get("name")
    if command == "timeseries":
        days = inputs.get("days") or 1
        f = inputs.get("inputs")
        where = Path(f).name if f else None  # an inputs file's name, or a provider's
        start = inputs.get("start") or "the first day"
        return f"{start}" + (f" + {days - 1} days" if days > 1 else "") + (f" · {where}" if where else "")
    if command == "atc":
        src, snk = inputs.get("source"), inputs.get("sink")
        if isinstance(src, dict) and isinstance(snk, dict):
            return f"{src.get('kind')}:{src.get('id')} → {snk.get('kind')}:{snk.get('id')}"
    op = _ops().get(command)
    if op is not None and op.run_label is not None:  # a command's own label (`Op.run_label`)
        try:
            return op.run_label(inputs)
        except Exception:  # inputs stored by an earlier version of the command
            return None
    return None


def _case(doc: dict) -> str | None:
    t = doc.get("target") or {}
    if t.get("case_id"):
        return t["case_id"]
    inputs = doc.get("inputs") or {}
    spec = inputs.get("spec") if isinstance(inputs.get("spec"), dict) else None
    if spec is not None:
        if spec.get("snapshot"):
            try:
                return store.load_snapshot(spec["snapshot"])["case"]
            except AgentError:
                return None
        from .target import DEFAULT_CASE

        return spec.get("case") or (DEFAULT_CASE if _targeted(spec.get("command")) else None)
    return inputs.get("case")


def _elapsed(doc: dict) -> float | None:
    start = doc.get("started")
    if not start:
        return None
    end = doc.get("finished") or (time.time() if doc.get("state") in J.ACTIVE else doc.get("updated"))
    return round(max(0.0, (end or start) - start), 2)


def _cli(command: str, inputs: dict) -> str | None:
    try:
        return command_line(command, inputs)
    except Exception:  # a command no longer registered still lists, without its command line
        return None


def job_row(d: Path, doc: dict | None = None, cli: bool = True) -> dict:
    """One job's index row (`cli=False` leaves its command line for the caller: `list_runs` renders only the rows it
    returns)."""
    doc = doc or J.status(d)
    cmd = doc["command"]
    inputs = doc.get("inputs") or {}
    p = doc.get("progress") or None
    row = {"id": doc["id"], "kind": kind_of(cmd), "command": cmd, "state": doc["state"], "case": _case(doc),
           "label": _label(cmd, inputs, d), "cli": _cli(cmd, inputs) if cli else None, "created": doc.get("created"),
           "updated": doc.get("updated"),
           "elapsed_s": _elapsed(doc),
           "progress": None if not p else {k: p.get(k) for k in ("done", "total", "eta_s") if p.get(k) is not None},
           "error": (doc.get("error") or {}).get("message") if doc.get("error") else None,
           "dir": str(d)}
    if not cli:
        row["_inputs"] = inputs
    if cmd == "tune.run" and doc["state"] in ("done", "cancelled"):
        best = ((_read_json(d / "tune.json") or {}).get("result") or {}).get("best") or {}
        row["snapshot"] = best.get("snapshot")
    return row


TARGET_INPUTS = ("case", "snapshot", "edits", "edits_file")  # what a snapshot holds itself


def snapshot_cli(doc: dict) -> str:
    """The command that solves a snapshot: the one a run solved on it (`source`: a tune's best point, a sweep scenario,
    a job's network, with that command's other inputs), else an OPF."""
    sid, src = doc["id"], doc.get("source") or {}
    if src.get("command"):
        inputs = {k: v for k, v in (src.get("inputs") or {}).items() if k not in TARGET_INPUTS}
        line = _cli(src["command"], {**inputs, "snapshot": sid})
        if line:
            return line
    return f"{brand.COMMAND} opf --snapshot {sid}"


def _source(sid: str, case_id: str, command: str, inputs: dict) -> dict:
    """Note the command a run solved on snapshot `sid` (the first one noted stays); the stored snapshot."""
    return store.record_source(case_id, sid, command,
                               {k: v for k, v in (inputs or {}).items() if k not in TARGET_INPUTS})


def snapshot_row(doc: dict) -> dict:
    sid = doc["id"]
    edits = doc.get("edits") or []
    return {"id": sid, "kind": "snapshot", "command": "snapshot", "state": "saved", "case": doc.get("case"),
            "label": doc.get("label"), "cli": snapshot_cli(doc), "created": doc.get("created"),
            "updated": doc.get("created"), "elapsed_s": None, "progress": None, "error": None, "edit_count": len(edits),
            "snapshot": sid}


def _all_rows(uploads: bool = True) -> list[dict]:
    """Every run's row, newest first. `uploads=False` leaves out uploaded models' runs and snapshots (the MCP seal)."""
    rows = []
    for root in store.all_run_dirs() if uploads else [store.agent_root() / "runs"]:
        if not root.is_dir():
            continue
        for d in root.iterdir():
            if (d / "job.json").is_file():
                try:
                    rows.append(job_row(d, cli=False))
                except (OSError, json.JSONDecodeError, KeyError):
                    continue
    rows += [snapshot_row(s) for s in store.list_snapshots() if s.get("id")]
    if not uploads:
        rows = [r for r in rows if not store.is_upload(r.get("case") or "")]
    rows.sort(key=lambda r: -(r.get("created") or 0))
    return rows


def list_runs(kind: str | list[str] | None = None, state: str | list[str] | None = None, case: str | None = None,
              limit: int = 100, uploads: bool = True) -> dict:
    """Every run, newest first, filtered by kind, state and case (each a value or a comma list). `counts` tallies the
    unfiltered index by kind and state (for filter chips), `cases` lists every case that has runs. `uploads=False` is
    the index without uploaded models (what an MCP agent sees unless the server allows uploads)."""
    rows = _all_rows(uploads)
    titles = kind_titles()
    kinds, states, cases = _csv(kind), _csv(state), _csv(case)
    bad = (kinds or set()) - set(titles) - {r["kind"] for r in rows}
    if bad:
        raise AgentError("invalid_input", f"unknown kind {', '.join(sorted(bad))}", f"kinds: {', '.join(titles)}")
    if states and states - set(STATES):
        raise AgentError("invalid_input", f"unknown state {', '.join(sorted(states - set(STATES)))}",
                         f"states: {', '.join(STATES)}")
    counts = {"kind": {}, "state": {}}
    for r in rows:
        counts["kind"][r["kind"]] = counts["kind"].get(r["kind"], 0) + 1
        counts["state"][r["state"]] = counts["state"].get(r["state"], 0) + 1
    out = [r for r in rows if (not kinds or r["kind"] in kinds) and (not states or r["state"] in states)
           and (not cases or r["case"] in cases)]
    shown = out[:limit]
    for r in shown:
        if "_inputs" in r:
            r["cli"] = _cli(r["command"], r.pop("_inputs"))
    return {"runs": shown, "total": len(rows), "matched": len(out), "counts": counts,
            "cases": sorted({r["case"] for r in rows if r["case"]}), "kinds": titles,
            "active": sum(r["state"] in J.ACTIVE for r in rows), "root": str(store.agent_root() / "runs"),
            "examples": EXAMPLES,
            "next": [f"{brand.COMMAND} runs show <id>", f"{brand.COMMAND} runs open <id>"]}


def _find(run_id: str) -> tuple[str, Path | dict]:
    """('job', its directory) or ('snapshot', the snapshot document)."""
    run_id = run_id.strip()
    if not store.RUN_ID.match(run_id) and not store.SNAPSHOT_ID.match(run_id.lower()):
        raise AgentError("invalid_input", f"{run_id[:60]!r} is neither a run id (`<prefix>-<hash>`) nor a snapshot id "
                         "(12 hex digits)", f"list them with `{brand.COMMAND} runs list`")
    try:
        return ("job", store.find_run(run_id)) if store.RUN_ID.match(run_id) else (
            "snapshot", store.load_snapshot(run_id))
    except AgentError as e:
        if e.code != "not_found":
            raise
        raise AgentError("not_found", f"no run or snapshot {run_id!r}",
                         f"list them with `{brand.COMMAND} runs list`") from None


# ---- one run's detail -----------------------------------------------------------------------------------------
def show_run(run_id: str, limit: int = 20) -> dict:
    """A run with its inputs, the command that reproduces it, its provenance, how to open it in the UI, and a
    kind-specific detail: a sweep's summary, chart data and scenarios; a tune's trace and best point; N-1's worst
    outages; any other job's scalar summary and first table."""
    what, found = _find(run_id)
    if what == "snapshot":
        doc = found
        row = snapshot_row(doc)
        create = [brand.COMMAND, "snapshot", "create", "--case", doc["case"]]
        for e in doc.get("edits") or []:
            create += ["--edit", _edit_text(e)]
        if doc.get("label"):
            create += ["--label", doc["label"]]
        from .target import snapshot_staleness

        now = _current_fp(doc["case"])
        stale = snapshot_staleness(doc, {doc["case"]: now})
        return {**row, "edits": doc.get("edits") or [], "edit_lines": [_edit_text(e) for e in doc.get("edits") or []],
                "parent": doc.get("parent"), "inputs": None, "reproduce": shlex.join(create),
                "same_run": None if now is None else now == doc.get("case_fp"),  # its id is the case build + edits
                "mcp": {"tool": "snapshot_create", "arguments": {
                    "case": doc["case"], "edits": doc.get("edits") or [], "label": doc.get("label")}},
                "provenance": {"case": {"id": doc["case"], "fingerprint": doc.get("case_fp")}, "snapshot": doc["id"]},
                "open": _not_openable(stale, doc["case"]) if stale else {"available": True, "snapshot": doc["id"]},
                "next": [f"{brand.COMMAND} ui {doc['id']}", row["cli"]]}
    d: Path = found
    doc = J.status(d)
    row = job_row(d, doc)
    cmd, inputs = doc["command"], doc.get("inputs") or {}
    try:
        mcp = mcp_call(cmd, inputs)
    except AgentError:
        mcp = None
    result = _read_json(d / "result.json") if doc["state"] in ("done", "cancelled") else None
    op = _ops().get(cmd)
    out = {**row, "inputs": inputs, "target": doc.get("target"),
           "edit_lines": [_edit_text(e) for e in (doc.get("target") or {}).get("edits") or []], "reproduce": row["cli"],
           "same_run": _same_run(cmd, inputs, doc["id"]), "per_request": bool(op is not None and op.per_request),
           "mcp": mcp,
           "provenance": (result or {}).get("provenance"), "error_detail": doc.get("error"),
           "open": _openable(doc, d), "next": J.handle(doc, d)["next"]}
    try:
        if cmd == "sweep.run":
            out["sweep"] = _sweep_detail(d, limit)
        elif cmd == "tune.run":
            out["tune"] = _tune_detail(d)
        elif cmd == "n1" and doc["state"] in ("done", "cancelled"):
            out["n1"] = _n1_detail(d, result or {}, limit)
        elif result is not None:
            out["summary"], out["table"] = _generic(result, limit)
    except AgentError as e:  # a run still starting has no tables yet: the row is still worth showing
        out["detail_note"] = e.message
    return out


def _fingerprint(case_id: str) -> str:
    """The case's fingerprint as it is built now."""
    from .hashing import case_fingerprint
    from .target import load_case_checked

    return case_fingerprint(load_case_checked(case_id))


def _current_fp(case_id: str | None) -> str | None:
    try:
        return _fingerprint(case_id) if case_id else None
    except AgentError:  # the case is not available here
        return None


def _same_run(command: str, inputs: dict, run_id: str) -> bool | None:
    """Whether the reproduce command gives this run id again (so it answers from the stored result): not after an
    engine change or a case rebuild, never for a command whose every request is its own run (`Op.per_request`). None
    when that cannot be told (the case is gone)."""
    from .ops import get, validate

    try:
        op = get(command)
        return J.job_id(op, validate(op, inputs)) == run_id
    except Exception:
        return None


def _openable(doc: dict, d: Path) -> dict:
    """Whether the run's network opens, and what opens: a job's target or a tune's best point stored on another build
    of its case (or before this release's case fingerprints) does not (`target.snapshot_staleness`, the reasons
    `snapshot list` gives)."""
    from .target import snapshot_staleness

    cmd = doc["command"]
    if doc.get("target"):
        t = doc["target"]
        now = _current_fp(t["case_id"])
        stale = "case unavailable" if now is None else None if t.get("case_fp") in (None, now) else "case rebuilt"
        return _not_openable(stale, t["case_id"]) if stale else \
            {"available": True, "how": "the job's network: its case and edits as resolved when it started"}
    if cmd == "sweep.run":
        targeted = _targeted((doc.get("inputs") or {}).get("spec", {}).get("command"))
        return {"available": targeted, "how": "one scenario: the sweep's case with that scenario's edits"}
    if cmd == "tune.run":
        best = ((_read_json(d / "tune.json") or {}).get("result") or {}).get("best") or {}
        try:
            snap = store.load_snapshot(best["snapshot"]) if best.get("snapshot") else None
        except AgentError:
            snap = None
        if snap is None and best and not _targeted((doc.get("inputs") or {}).get("spec", {}).get("command")):
            return {"available": False, "how": "a tune over a command that takes no case has no network to open"}
        stale = snapshot_staleness(snap) if snap else None
        return _not_openable(stale, snap["case"]) if stale else \
            {"available": doc["state"] in ("done", "cancelled"), "how": "the best point, saved as a snapshot"}
    return {"available": False, "how": f"{kind_titles().get(kind_of(cmd), cmd)} runs have no network to open"}


# Why a stored network no longer opens, by `target.snapshot_staleness`'s reason (a job's target, which does not record
# the fingerprint scheme, reads "case rebuilt" for either)
STALE = {"fingerprint scheme changed": "it was stored before this release fingerprinted a case as its PyPSA Network, "
                                       "so it matches no case now",
         "case rebuilt": "it was made on another build of {case}",
         "case unavailable": "its case {case} is not available here"}


def _not_openable(stale: str, case: str) -> dict:
    how = STALE[stale].format(case=case)
    if stale != "case unavailable":
        how += "; Copy command runs it again on the current case"
    return {"available": False, "stale": stale, "how": how[0].upper() + how[1:] + "."}


def _targeted(command: str | None) -> bool:
    from .ops import get

    try:
        return bool(command) and get(command).targeted
    except AgentError:
        return False


def _sweep_detail(d: Path, limit: int) -> dict:
    import numpy as np

    from . import sweep as S

    m = S.meta(d)
    out: dict = {"name": m.get("name"), "solve": m.get("command"), "design": m.get("design"), "columns": m.get("columns")}
    src = S.sources(d)
    if "scenarios" not in src:
        out["note"] = "no scenario has finished yet"
        return out
    try:
        out["summary"] = S.summarize(d.name, 5)
    except AgentError as e:
        out["note"] = e.message
    # through the de-duplicating view, as `sweep results` reads it: a running sweep's parts, or a killed one's parts left
    # beside the merged table, give each scenario once
    con, _ = S.connect(d)
    try:
        cur = con.execute("select * from scenarios")
        names, rows = [c[0] for c in cur.description], cur.fetchall()
    finally:
        con.close()
    cols = {k: [r[i] for r in rows] for i, k in enumerate(names)}
    # the chart, like `sweep summarize`'s statistics, is over ok scenarios: a relaxed one's prices carry a penalty
    ok = np.array([s == "ok" for s in cols.get("status", [])])
    relaxed = sum(1 for s in cols.get("status", []) if s == "relaxed")
    out["relaxed"] = relaxed
    if relaxed and "note" not in out:
        out["note"] = (f"{relaxed} scenario{'' if relaxed == 1 else 's'} relaxed branch limits at their penalty, so "
                       f"{'its' if relaxed == 1 else 'their'} prices carry it: the chart and the metric summary leave "
                       f"{'it' if relaxed == 1 else 'them'} out (status \"relaxed\" below)")
    labels = cols.get("status_label") or [None] * len(cols.get("scenario", []))
    params = [p["name"] for p in (m.get("design") or {}).get("parameters", [])]
    numeric = [p["name"] for p in (m.get("design") or {}).get("parameters", []) if p["type"] in ("int", "float")]
    # the top metric: the first that varies across the finished scenarios (else the first)
    top = None
    for sel, col in (m.get("columns") or {}).items():
        v = np.array([np.nan if x is None else x for x in cols.get(col, [])], dtype=float)[ok] if ok.any() else np.array([])
        v = v[np.isfinite(v)]
        if top is None:
            top = (sel, col)
        if v.size and np.ptp(v) > 1e-12:
            top = (sel, col)
            break
    out["scenarios_done"] = len(cols.get("scenario", []))
    if top is None:
        out["chart"] = None
        out["scenarios"] = [{**{k: S._value(cols[k][i]) for k in ("scenario", *params, "status")},
                             **({"status_label": labels[i]} if labels[i] else {})}
                            for i in range(min(limit, len(cols["scenario"])))]
        return out
    sel, col = top
    y = np.array([np.nan if x is None else x for x in cols[col]], dtype=float)
    by = []
    for p in numeric:
        x = np.array([np.nan if v is None else v for v in cols[p]], dtype=float)
        keep = ok & np.isfinite(x) & np.isfinite(y)
        if not keep.any():
            continue
        xs, ys = x[keep], y[keep]
        vals = np.unique(xs)
        if vals.size > 40:  # a random design: bin the parameter into 20 equal-width bins
            edges = np.linspace(vals[0], vals[-1], 21)
            k = np.clip(np.searchsorted(edges, xs, side="right") - 1, 0, 19)
            groups = [(0.5 * (edges[i] + edges[i + 1]), ys[k == i]) for i in range(20) if (k == i).any()]
        else:
            groups = [(v, ys[xs == v]) for v in vals]
        by.append({"param": p, "x": [_num(g[0]) for g in groups], "mean": [_num(g[1].mean()) for g in groups],
                   "lo": [_num(g[1].min()) for g in groups], "hi": [_num(g[1].max()) for g in groups],
                   "n": [int(g[1].size) for g in groups], "binned": bool(vals.size > 40)})
    out["chart"] = {"metric": sel, "column": col, "by": by}
    order = sorted(range(len(y)), key=lambda i: (not np.isfinite(y[i]), -(y[i] if np.isfinite(y[i]) else 0), cols["scenario"][i]))
    out["scenarios"] = [{"scenario": int(cols["scenario"][i]), **{p: S._value(cols[p][i]) for p in params},
                         col: _num(y[i]) if np.isfinite(y[i]) else None, "status": cols["status"][i],
                         **({"status_label": labels[i]} if labels[i] else {})}
                        for i in order[:limit]]
    out["scenario_order"] = f"by {sel}, largest first"
    return out


def _tune_detail(d: Path) -> dict:
    import pyarrow.parquet as pq

    doc = _read_json(d / "tune.json") or {}
    res, spec = doc.get("result") or {}, doc.get("spec") or {}
    out = {"name": res.get("name") or spec.get("name"), "method": res.get("method"), "status": res.get("status"),
           "message": res.get("message"), "best": res.get("best"), "evaluations": res.get("evaluations"),
           "cache_hits": res.get("cache_hits"), "relaxed": res.get("relaxed"), "objective": spec.get("objective"),
           "parameters": list((spec.get("parameters") or {}).keys())}
    p = d / "evaluations.parquet"
    if p.is_file():
        t = pq.read_table(p).to_pydict()
        n = len(t.get("eval", []))
        keep = ["eval", *out["parameters"], "objective", "status", "status_label", "cached"]
        out["trace"] = [{k: (_num(t[k][i]) if isinstance(t[k][i], float) else t[k][i]) for k in keep if k in t}
                        for i in range(max(0, n - 500), n)]
    return out


def _n1_detail(d: Path, result: dict, limit: int) -> dict:
    import numpy as np

    from .frame import Frame

    summary = {k: v for k, v in result.items() if isinstance(v, (int, float, str, bool)) and k not in (
        "command", "schema_version")}
    rows = []
    if (d / "frame.npz").is_file():
        with np.load(d / "frame.npz", allow_pickle=False) as z:
            f = Frame.from_npz(z)
        t = f.tables.get("outage") or {}
        keys = ["rank", "branch", "label", "kv", "dc_max_loading", "ac_converged", "ac_max_loading", "ac_vmin",
                "overloads", "voltage_violations", "new"]
        n = len(t.get("rank", []))
        for i in range(min(limit, n)):
            rows.append({k: _plain(t[k][i]) for k in keys if k in t})
    return {"summary": summary, "worst": rows}


def _plain(v):
    import numpy as np

    if isinstance(v, np.generic):
        v = v.item()
    if isinstance(v, float):
        return _num(v)
    return v


def _generic(result: dict, limit: int) -> tuple[dict, dict | None]:
    """A job's scalar results and its first table (a list of flat rows), for kinds without their own detail."""
    skip = {"command", "schema_version", "provenance", "job", "next", "files"}
    summary = {k: (_num(v) if isinstance(v, float) else v) for k, v in result.items()
               if k not in skip and isinstance(v, (int, float, str, bool)) and not isinstance(v, dict)}
    table = None
    for k, v in result.items():
        if k in skip or not isinstance(v, list) or not v or not all(isinstance(x, dict) for x in v):
            continue
        rows = [{c: (_num(x) if isinstance(x, float) else x) for c, x in r.items()
                 if isinstance(x, (int, float, str, bool)) or x is None} for r in v[:limit]]
        table = {"name": k, "rows": rows, "total": len(v)}
        break
    return summary, table


# ---- opening a run in the UI ------------------------------------------------------------------------------
def open_run(run_id: str, scenario: int | None = None) -> dict:
    """Store the run's network as a snapshot (a job's resolved target, a sweep scenario's case + edits, a tune's best
    point; a snapshot is itself) and return its id, the UI link and a command that solves it. The snapshot is checked
    against the case as it is now, so a run made on an earlier build of the case says so instead of opening."""
    from .commands.discovery import UI_URL
    from .target import Resolved, make_snapshot, resolve

    what, found = _find(run_id)
    doc = J.status(found) if what == "job" else None
    cmd = doc["command"] if doc else "snapshot"
    if scenario is not None and cmd != "sweep.run":  # only a sweep has scenarios: never echo one that was not opened
        raise AgentError("invalid_input", f"{run_id} is a {KIND_TITLES.get(kind_of(cmd), cmd)} run, which has no "
                         f"scenarios: scenario {scenario} names nothing",
                         "leave out the scenario (only a sweep has them)")
    if doc is None:
        sid, label, snap = found["id"], found.get("label"), found
    else:
        d: Path = found
        label = None
        if doc.get("target"):
            t = doc["target"]
            r = Resolved(t["case_id"], t["edits"], t.get("snapshot"), t["case_fp"])
            _same_build(doc["id"], r.case_id, r.case_fp)  # before anything is written
            sid = make_snapshot(r, label=f"the network of {doc['id']}")["id"]
            snap = _source(sid, r.case_id, cmd, doc.get("inputs") or {})
        elif cmd == "tune.run":
            best = ((_read_json(d / "tune.json") or {}).get("result") or {}).get("best") or {}
            if not best.get("snapshot"):
                raise AgentError("pending", f"tune {doc['id']} has no best point yet ({doc['state']})",
                                 f"`{brand.COMMAND} jobs wait {doc['id']}`, then open it again")
            sid = best["snapshot"]
            spec = (doc.get("inputs") or {}).get("spec") or {}
            snap = store.load_snapshot(sid)
            if spec.get("command"):  # a tune stored before snapshots noted their source
                snap = _source(sid, snap["case"], spec["command"], best.get("inputs") or {})
        elif cmd == "sweep.run":
            sid, scenario, snap = _sweep_snapshot(d, doc, scenario)
        else:
            raise AgentError("invalid_input", f"{run_id} is a {kind_titles().get(kind_of(cmd), cmd)} run: it has no "
                             "network to open", f"open a network run instead (`{brand.COMMAND} runs list --kind n1,sweep,tune,snapshot`)")
    r = resolve({"snapshot": sid})  # raises `unavailable` when the case has been rebuilt since
    return {"run": run_id, "snapshot": sid, "case": r.case_id, "edits": r.edits, "scenario": scenario,
            "label": label, "ui": f"{UI_URL}/?snapshot={sid}", "cli": snapshot_cli(snap),
            "next": [f"{brand.COMMAND} ui {sid}", f"{brand.COMMAND} ac --snapshot {sid}"]}


def _same_build(run_id: str, case_id: str, case_fp: str | None) -> None:
    """Refuse to open a run made on another build of its case: its network no longer exists to open."""
    now = _fingerprint(case_id)
    if case_fp and case_fp != now:
        raise AgentError("unavailable", f"{run_id} was made on another build of {case_id!r} (fingerprint {case_fp}, "
                         f"now {now})", f"run it again on the current case: `{brand.COMMAND} runs show {run_id}` "
                         "gives its command")


def _scenario_state(d: Path, i: int) -> str | None:
    """The snapshot-style id (case build + edits) scenario `i` of a sweep was solved on (None until it is written)."""
    import pyarrow.parquet as pq

    from . import sweep as S

    for p in S.sources(d).get("scenarios", []):
        t = pq.read_table(p, columns=["scenario", "state"]).to_pydict()
        for n, st in zip(t["scenario"], t["state"]):
            if n == i:
                return st
    return None


def _sweep_snapshot(d: Path, doc: dict, scenario: int | None) -> tuple[str, int, dict]:
    """Scenario `scenario` (0 when None) of a sweep, stored as a snapshot: its id, the scenario and the snapshot."""
    from . import sweep as S
    from .scenario import substitute
    from .target import make_snapshot, parse_edit, resolve

    spec = (doc.get("inputs") or {}).get("spec") or {}
    if not _targeted(spec.get("command")):
        raise AgentError("invalid_input", f"sweep {doc['id']} runs {spec.get('command')}, which has no network to open",
                         "open a sweep of a network command (dc, ac, opf, n1, …)")
    pl = S.plan(spec)
    i = 0 if scenario is None else int(scenario)
    if not 0 <= i < pl.n:
        raise AgentError("not_found", f"sweep {doc['id']} has scenarios 0-{pl.n - 1}, not {i}",
                         f"`{brand.COMMAND} runs show {doc['id']}` lists them")
    edits = [parse_edit(e) for e in substitute(spec.get("edits") or [], pl.points[i])]
    r = resolve({"case": spec.get("case"), "snapshot": spec.get("snapshot"), "edits": edits})
    solved = _scenario_state(d, i)
    if solved and solved != r.snapshot_id:  # solved on another build of the case: nothing is written
        raise AgentError("unavailable", f"sweep {doc['id']} was solved on another build of {r.case_id!r}",
                         f"run it again on the current case: `{brand.COMMAND} runs show {doc['id']}` gives its command")
    name = spec.get("name") or doc["id"]
    sid = make_snapshot(r, label=f"{name} scenario {i}")["id"]
    return sid, i, _source(sid, r.case_id, spec["command"], substitute(spec.get("inputs") or {}, pl.points[i]))


