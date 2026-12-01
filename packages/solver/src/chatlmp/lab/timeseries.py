"""Lab: the time-series runner's warm starts (timeseries/runner.py) against cold hourly solves.

`timeseries_day` runs one Operating Day, 24 hours, on one case, twice and serially: the first day of an inputs file
(the core's row: the bundled synthetic Texas2k day, `provider.SAMPLE`), or a named provider's newest day with published
actuals (`latest_actual_day`, a plug-in's row): cold (every hour its own LU factor, contingency model and constraint
generation from an empty LP) and warm (hours of a chain share the topology's LU and prepared model; each LP starts
from the previous hour's binding rows). Both are certified optima of the same full formulation, so the error is the largest LMP gap at a bus with load
or generation, relative to max(|LMP|, $1), over every hour (a bare bus between series elements has no unique price).
The pool's wall time for the warm run is reported alongside.
"""
from __future__ import annotations

import dataclasses
import datetime as dt
import time

import numpy as np

from ..model.case import PD
from .experiments import result


def first_day(inputs: str) -> dt.date:
    """The day the row runs: an inputs file's first day, else the provider's newest day with published actuals."""
    from ..timeseries.provider import resolve

    p = resolve(inputs)
    day = p.default_start()
    return day if day is not None else p.latest_actual_day()


def timeseries_day(case_id: str, inputs: str) -> dict:
    from ..session import Session
    from ..timeseries.runner import TimeseriesOptions, plan_run, run

    opts = TimeseriesOptions(inputs=inputs)
    day = first_day(opts.inputs)
    s = Session(case_id)
    opts = opts.model_copy(update={"start": day})
    plan = plan_run(s, opts)
    cold_plan = dataclasses.replace(plan, opts=opts.model_copy(update={"warm": False}))
    t0 = time.perf_counter()
    cold = run(cold_plan, None, parallel=False)
    t_cold = (time.perf_counter() - t0) * 1e3
    t0 = time.perf_counter()
    warm = run(plan, None, parallel=False)
    t_warm = (time.perf_counter() - t0) * 1e3
    t0 = time.perf_counter()
    run(plan, None, parallel=True)
    t_pool = (time.perf_counter() - t0) * 1e3
    case = plan.case
    has_gen = np.zeros(case.nb, bool)
    has_gen[case.gen_bus] = True
    m = (case.bus[:, PD] != 0) | has_gen
    err, obj = 0.0, 0.0
    for i, c in cold["results"].items():
        w = warm["results"][i]
        if not (c["ok"] and w["ok"]):
            continue
        a, b = c["lmp"][m], w["lmp"][m]
        err = max(err, float(np.nanmax(np.abs(a - b) / np.maximum(np.abs(a), 1.0))))
        obj = max(obj, abs(c["objective"] - w["objective"]) / max(abs(c["objective"]), 1.0))
    it_c = sum(r.get("iterations", 0) for r in cold["hours"])
    it_w = sum(r.get("iterations", 0) for r in warm["hours"])
    rows_c = sum(r.get("rows", 0) for r in cold["hours"])
    rows_w = sum(r.get("rows", 0) for r in warm["hours"])
    seeded = sum(1 for r in warm["hours"] if r.get("seeded"))
    lam = [r["lambda"] for r in warm["hours"] if r.get("lambda") is not None]
    det = {"day": day.isoformat(), "inputs": plan.notes.get("inputs_file") or plan.notes["inputs"],
           "hours": len(plan.hours), "monitor_min_kv": plan.notes["monitor_min_kv"],
           "chain": opts.chain, "topologies": len({r["topology"] for r in warm["hours"]}),
           "iterations_cold": it_c, "iterations_warm": it_w, "rows_cold": rows_c, "rows_warm": rows_w,
           "seeded_hours": seeded, "objective_gap_rel": obj, "pool_ms": round(t_pool), "certified": sum(
               1 for r in warm["hours"] if r.get("certified")), "lambda_range": [min(lam), max(lam)] if lam else None,
           "profile": plan.notes["profile"], "load_basis": plan.notes["load_basis"]}
    return result(
        "timeseries_warm", "Time series: warm starts and LU reuse across hours", "exact", case_id, err,
        "max |ΔLMP| / max(|LMP|, $1) over 24 h", t_cold, t_warm,
        f"{day} ({det['inputs']}) on {case_id}, 24 hourly SCOPFs (N-1, ≥ {plan.notes['monitor_min_kv']:.0f} kV monitored), serial: cold "
        f"{t_cold / 1e3:.1f} s ({it_c} iterations, {rows_c:,} rows) against warm {t_warm / 1e3:.1f} s ({it_w} iterations, "
        f"{rows_w:,} rows; {seeded} hours seeded from the previous hour, one LU and contingency model per topology). "
        f"The objective differs by {obj:.1e} (relative). On the {plan.opts.chain}-hour chains of the worker pool the warm "
        f"day takes {t_pool / 1e3:.1f} s.", det)


__all__ = ["timeseries_day"]
