"""One scenario of a sweep or one evaluation of a tune: a templated target and command, solved for real.

`substitute` fills `$name` parameters into edits and inputs; `run_scenario` resolves the target, runs the command
through the cache (`ops.evaluate`) and picks metrics and recorded arrays out of the frame. It is a top-level
function taking plain data, so the worker pool can run it in another process.
"""
from __future__ import annotations

import re
import time
from pathlib import Path

import numpy as np

from . import testhooks
from .errors import AgentError, from_exception
from .frame import Frame, select

_WHOLE = re.compile(r"^\$\{?([A-Za-z_]\w*)\}?$")
_INNER = re.compile(r"\$\{([A-Za-z_]\w*)\}")


def substitute(obj, values: dict):
    """A copy of `obj` with parameters filled in: a string that is exactly `$name` (or `${name}`) becomes the value
    itself (number, list, …); `${name}` inside a longer string is formatted into it."""
    if isinstance(obj, dict):
        return {k: substitute(v, values) for k, v in obj.items()}
    if isinstance(obj, list):
        return [substitute(v, values) for v in obj]
    if isinstance(obj, str):
        m = _WHOLE.match(obj)
        if m:
            if m.group(1) not in values:
                raise AgentError("invalid_input", f"unknown parameter ${m.group(1)}", f"parameters: {sorted(values)}")
            return _plain(values[m.group(1)])
        return _INNER.sub(lambda mm: str(_plain(values[mm.group(1)])), obj)
    return obj


def _plain(v):
    return v.item() if isinstance(v, np.generic) else v


def spec_op(name: str):
    """The command a sweep or tune spec names. A group of commands (`sweep`, `jobs`) is not one: when none of its
    commands can be swept or tuned, its first (`<group>.run` where there is one) stands for it, so the caller's
    `batchable` check says why; when some can, they are named. Anything else is an unknown command."""
    from .ops import batchable, get, registry

    try:
        return get(name)
    except AgentError:
        group = sorted(n for n in registry() if isinstance(name, str) and n.startswith(f"{name}."))
        if not group:
            raise
        solves = [n for n in group if batchable(registry()[n]) is None]
        if solves:
            raise AgentError("invalid_input", f"{name!r} is a group of commands: name one of {', '.join(solves)}",
                             f"e.g. command: {solves[0]}") from None
        return registry()[f"{name}.run" if f"{name}.run" in group else group[0]]


def parameters_used(obj) -> set[str]:
    out: set[str] = set()
    if isinstance(obj, dict):
        for v in obj.values():
            out |= parameters_used(v)
    elif isinstance(obj, list):
        for v in obj:
            out |= parameters_used(v)
    elif isinstance(obj, str):
        m = _WHOLE.match(obj)
        if m:
            out.add(m.group(1))
        out |= set(_INNER.findall(obj))
    return out


ELEMENTS = ("bus", "branch", "gen")


def record_id(table: str, columns) -> str | None:
    """The column that names each row's element in a recorded table: the table's own (`bus`, `branch`, `gen`), else
    the element a listing names (a `binding` row's `branch`); None when the table names none."""
    return table if table in ELEMENTS else next((c for c in ELEMENTS if c in columns), None)


def record_array(frame: Frame, selector: str) -> tuple[np.ndarray, np.ndarray, np.ndarray, str]:
    """A whole column for `record:` ("bus.lmp" → (bus numbers, values, bus names, "bus")): each element by its id (a
    bus number, a branch's or unit's case row, -1 for an element an edit added), its component name (`key`) and the
    id column's name. A listing (`binding`, …) is recorded only when each of its rows is a different element, so
    two scenarios' rows are never merged by their position in the list."""
    table, _, col = selector.partition(".")
    t = frame.tables.get(table)
    if t is None or col not in t:
        raise AgentError("invalid_input", f"cannot record {selector!r}: no such column",
                         f"tables: { {k: sorted(v) for k, v in frame.tables.items()} }")
    idcol = record_id(table, t)
    if idcol is None:
        raise AgentError("invalid_input", f"cannot record {selector!r}: the {table} table names no bus, branch or unit",
                         "record a column of bus, branch or gen, or put a scalar under metrics")
    ids = np.asarray(t[idcol])
    keys = np.asarray(t["key"]).astype(str) if "key" in t else np.full(len(ids), "")
    if table not in ELEMENTS and len(set(zip(ids.tolist(), keys.tolist()))) < len(ids):
        raise AgentError("invalid_input", f"cannot record {selector!r}: one {idcol} appears on several {table} rows",
                         "record a column of bus, branch or gen, or put a scalar under metrics")
    ids = ids.astype(np.int64) if ids.dtype.kind in "iuf" else ids
    return ids, np.asarray(t[col], dtype=float), keys, idcol


def scenario_inputs(op, task: dict) -> dict:
    """The command inputs of one scenario: its filled-in inputs, plus its target for a command that takes one."""
    inputs = dict(task.get("inputs") or {})
    if "engine" in op.input.model_fields and inputs.get("engine") is None:
        # sweeps and tune solve on the kernels unless a scenario asks for PyPSA, whatever the session defaults:
        # their workers run side by side, and a PyPSA solve of an 8,800-bus case holds most of a GB per process
        # (docs/pypsa.md "Speed and memory")
        inputs["engine"] = "kernel"
    if op.targeted:
        inputs.update({"case": task.get("case"), "snapshot": task.get("snapshot"), "edits": task.get("edits") or []})
        inputs = {k: v for k, v in inputs.items() if v is not None}
    return inputs


SOLVED = ("ok", "relaxed")  # a scenario that gave a solution: "relaxed" only at the penalty of some branch limits


def relaxed_limits(scalars: dict) -> int | None:
    """The branch limits a dispatch relaxed at their penalty (an OPF's or SCOPF's `summary.relaxed_limits`, or a
    result's own `relaxed_limits`); None for a command that reports none (a power flow)."""
    summary = scalars.get("summary")
    n = summary.get("relaxed_limits") if isinstance(summary, dict) else None
    if n is None:
        n = scalars.get("relaxed_limits")
    try:
        return None if n is None else int(n)
    except (TypeError, ValueError):
        return None


def status_label(scalars: dict) -> str | None:
    """A dispatch's status as its own output words it ("Optimal (3 limits relaxed at penalty)"): the `status` of a
    result that also carries the solver's own `solver_status`; None for any other command."""
    s = scalars.get("status")
    return s if isinstance(s, str) and "solver_status" in scalars else None


def run_scenario(task: dict) -> dict:
    """task = {command, case, snapshot, edits (filled in), inputs (filled in), metrics: [selector], record: [selector],
    use_cache: bool (read the result cache), write_cache: bool (write it)}. Never raises for a scenario's own failure: it comes back as status "failed" with the error.

    status: "ok"; "relaxed", a dispatch that balanced only by relaxing branch limits at their penalty (its prices
    carry that penalty: `relaxed_limits` counts them, `status_label` is the command's own wording); "diverged", an AC
    solve that did not converge; "failed"; or "cancelled"."""
    from .ops import Ctx, evaluate, get, validate

    t0 = time.perf_counter()
    out = {"status": "ok", "error": None, "hash": None, "cached": False, "metrics": {}, "records": {}, "state": None,
           "relaxed_limits": None, "status_label": None}
    try:
        op = get(task["command"])
        inp = validate(op, scenario_inputs(op, task))
        # a sweep's scenario: its own directory (a time series writes its hours there, never into the directory a
        # standalone job with the same inputs uses) and the sweep's cancel
        job = Path(task["job"]) if task.get("job") else None
        ctx = Ctx(parallel=False, run_dir=Path(task["dir"]) if task.get("dir") else None,
                  cancelled=(lambda: (job / "cancel").exists()) if job else (lambda: False))
        testhooks.at("sweep.scenario")
        frame, meta = evaluate(op, inp, ctx, use_cache=task.get("use_cache", True), write_cache=task.get("write_cache", True))
        out["hash"], out["cached"] = meta["run"], meta["cached"]
        if meta.get("target") is not None:
            out["state"] = meta["target"].snapshot_id
        if not isinstance(frame, Frame):
            frame = Frame(frame, {})
        if frame.scalars.get("partial") and ctx.cancelled():  # cut short: solved again when the sweep resumes
            out["status"] = "cancelled"
            out["ms"] = (time.perf_counter() - t0) * 1e3
            return out
        diverged = frame.scalars.get("converged") is False  # a diverged AC frame has no element columns
        out["relaxed_limits"], out["status_label"] = relaxed_limits(frame.scalars), status_label(frame.scalars)
        for sel in task.get("metrics") or []:
            try:
                out["metrics"][sel] = select(frame, sel)
            except AgentError as e:
                # a missing value: an element a scenario's edits removed, or anything a diverged solve did not give
                if e.code == "not_found" or diverged:
                    out["metrics"][sel] = None
                else:
                    e.details = {**(e.details or {}), "selector": sel}  # the spec's fault, not this scenario's
                    raise
        if diverged:
            out["status"] = "diverged"  # no flows to record; metrics the solve did not give are None
        else:
            if out["relaxed_limits"]:  # solved, but its prices carry the penalty: never read as a plain "ok"
                out["status"] = "relaxed"
            for sel in task.get("record") or []:
                try:
                    out["records"][sel] = record_array(frame, sel)
                except AgentError as e:
                    e.details = {**(e.details or {}), "selector": sel}
                    raise
    except Exception as e:
        err = from_exception(e)
        out["status"] = "failed"
        out["error"] = err.payload(task.get("command"))["error"]
    out["ms"] = (time.perf_counter() - t0) * 1e3
    return out
