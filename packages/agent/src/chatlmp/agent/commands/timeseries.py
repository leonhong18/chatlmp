"""timeseries: a security-constrained dispatch per hour over one or more Operating Days, each hour on its own
topology (the solver's chatlmp/timeseries, docs/timeseries.md), as a job.

The target (case, snapshot, edits) is the scenario overlay every hour shares. The frame holds one row per hour
(`hour`), every binding pair of every hour (`pair`) and each zone's load-weighted price per hour (`zone`); the full
per-hour arrays (every bus, branch and unit) are Parquet files in the run directory.
"""
from __future__ import annotations

import collections

import numpy as np
from pydantic import Field

from ...engine.opf import OPFError
from ...timeseries.provider import SAMPLE, InputsError
from ...timeseries.runner import TimeseriesOptions
from ..errors import AgentError
from ..frame import Frame
from ..ops import NetworkInput, Op, Output, case_provenance, register


class TimeseriesIn(NetworkInput, TimeseriesOptions):
    limit: int = Field(24, ge=1, le=100000, description="hour rows and top pairs shown")
    wait_s: float | None = Field(None, ge=0, description="MCP and --wait: return the job handle after this long")


class TimeseriesOut(Output):
    status: str = Field(description="done, or partial when cancelled or when some hours failed")
    summary: dict = Field(description="hours solved and failed, λ mean/min/max, production cost, binding pair-hours, "
                                      "timings and the warm-start counts")
    notes: dict = Field(description="how the inputs map onto the case (inputs, profile, load basis, installed MW), the "
                                    "data vintages used, and the no-coupling caveat")
    hours: list[dict] = Field(description="per hour: its status (the solver's; an optimum that relaxed limits at "
                                          "their penalty says how many, and `solver_status` is the solver's own "
                                          "word), λ, load-weighted LMP, cost, load, wind and solar, binding pairs, "
                                          "sources; `wind_mw` and `solar_mw` are the MW available to the dispatch "
                                          "(the units' Pmax for the hour), `wind_dispatch_mw` and `solar_dispatch_mw` "
                                          "what it took (lower when it curtails)")
    top_pairs: list[dict] = Field(description="(element, contingency) pairs by total shadow price over the run")
    zones: list[str]
    dir: str = Field(description="the run directory: hours.parquet and hours/<YYYY-MM-DDTHH>/*.parquet")
    tables: dict | None = None


def _inputs_key(inp) -> dict:
    """What the hours read beyond the run's options, from their provider (`provider.HourlyInputs.hash_key`): an inputs
    file's content; an archive's vintage of every input it read. A new forecast vintage or an edited file is a new
    run. No provider for `inputs`, or no first day, is refused here: before a job is made or the case loads."""
    from ...timeseries.provider import InputsError

    opts = TimeseriesOptions(**{k: getattr(inp, k) for k in TimeseriesOptions.model_fields})
    try:
        src = opts.provider()
        opts = opts.resolved(src)
    except InputsError as e:
        raise AgentError(e.code, e.message, e.fix) from None
    try:
        return src.hash_key(opts, inp) or {}
    except InputsError:  # the run itself reports it
        return {}


def run_timeseries(inp: TimeseriesIn, ctx) -> Frame:
    from ...agent import store
    from ...timeseries import runner as R

    s = ctx.session
    if s.market is not None:
        raise AgentError("invalid_input", "a market case has no network to dispatch", "use a grid case")
    opts = TimeseriesOptions(**{k: getattr(inp, k) for k in TimeseriesOptions.model_fields})
    try:
        plan = R.plan_run(s, opts)
    except InputsError as e:
        raise AgentError(e.code, e.message, e.fix) from None
    except (ValueError, IndexError, KeyError) as e:
        raise AgentError("invalid_input", str(e)) from None
    out_dir = ctx.run_dir or (store.runs_dir(ctx.target.case_id) / f"ts-{ctx.run_hash[:12]}")
    out_dir.mkdir(parents=True, exist_ok=True)
    try:
        res = R.run(plan, out_dir, progress=ctx.progress, cancel=ctx.cancelled, parallel=ctx.parallel)
    except OPFError as e:
        raise AgentError("solve_failed", str(e), "check load against available capacity") from None
    rows = res["hours"]
    ok = [r for r in rows if r.get("lambda") is not None and r["status"] not in ("Failed", "Not run")]
    failed = [r for r in rows if r["status"] == "Failed"]
    lam = np.array([r["lambda"] for r in ok], float)
    # binding pairs over the run
    agg: dict = collections.OrderedDict()
    pair = collections.defaultdict(list)
    zone = collections.defaultdict(list)
    for hp in plan.hours:
        r = res["results"].get(hp.i)
        if not r or not r["ok"]:
            continue
        for q in r["pairs"]:
            k = (q["element"], q["contingency"])
            a = agg.setdefault(k, {"element": q["element"], "contingency": q["contingency"], "kv": q["kv"],
                                   "hours": 0, "shadow_price_sum": 0.0, "shadow_price_max": 0.0, "first": hp.ts,
                                   "unenforced_hours": 0})
            sp_ = q["shadow_price"] or 0.0
            a["hours"] += 1
            a["shadow_price_sum"] += sp_
            a["shadow_price_max"] = max(a["shadow_price_max"], sp_)
            a["unenforced_hours"] += 0 if q["enforced"] else 1
            for c, v in (("i", hp.i), ("ts", hp.ts), ("element", q["element"]), ("contingency", q["contingency"]),
                         ("shadow_price", sp_), ("flow", q["flow"]), ("limit", q["limit"]),
                         ("direction", q["direction"]), ("enforced", q["enforced"]),
                         ("branch", -1 if q["branch"] is None else q["branch"])):
                pair[c].append(v)
        for z, (p_, l_) in enumerate(zip(r["zone_price"], r["zone_load"])):
            for c, v in (("i", hp.i), ("ts", hp.ts), ("zone", plan.zones[z]), ("price", p_), ("load_mw", l_)):
                zone[c].append(v)
    top = sorted(agg.values(), key=lambda a: (-a["shadow_price_sum"], a["element"], a["contingency"]))
    srcs = collections.Counter()
    for hp in plan.hours:
        for k, v in hp.info["src"].items():
            srcs[f"{k}: {v.split('@')[0]}"] += 1
    wall = res["wall_ms"]
    summary = {
        "hours": len(rows), "solved": len(ok), "failed": len(failed), "certified": sum(1 for r in ok if r["certified"]),
        "first": rows[0]["ts"], "last": rows[-1]["ts"],
        "lambda_mean": float(lam.mean()) if len(lam) else None, "lambda_min": float(lam.min()) if len(lam) else None,
        "lambda_max": float(lam.max()) if len(lam) else None,
        "lmp_median_mean": float(np.mean([r["lmp_median"] for r in ok])) if ok else None,
        "penalty_hours": sum(1 for r in ok if r.get("unenforced_pairs")),
        "penalty_load_share_max": max((r.get("penalty_load_share", 0.0) for r in ok), default=0.0),
        "production_cost": float(sum(r.get("cost_per_h", 0.0) for r in ok)),
        "binding_pair_hours": int(sum(r.get("binding_pairs", 0) for r in ok)), "distinct_pairs": len(agg),
        "topologies": len({r["topology"] for r in rows}), "wall_s": round(wall / 1e3, 2),
        "solve_s": round(sum(r.get("ms", 0.0) for r in ok) / 1e3, 2),
        "seeded_hours": sum(1 for r in ok if r.get("seeded")), "iterations": int(sum(r.get("iterations", 0) for r in ok)),
    }
    if failed:
        summary["first_failure"] = {"ts": failed[0]["ts"], "error": failed[0].get("error")}
    notes = {**plan.notes, "sources": dict(srcs), "zones": plan.zones}
    partial = not res["complete"]
    hour_cols: dict = collections.OrderedDict()
    keys = list(dict.fromkeys(k for r in rows for k in r))
    for k in keys:
        vals = [r.get(k) for r in rows]
        if all(isinstance(v, (bool, np.bool_)) or v is None for v in vals):
            hour_cols[k] = np.array([bool(v) for v in vals])
        elif all(isinstance(v, (int, np.integer)) and not isinstance(v, bool) for v in vals):
            hour_cols[k] = np.array(vals, dtype=np.int64)
        elif all(isinstance(v, (int, float, np.integer, np.floating)) or v is None for v in vals):
            hour_cols[k] = np.array([np.nan if v is None else float(v) for v in vals])
        else:
            hour_cols[k] = np.array(["" if v is None else str(v) for v in vals], dtype=str)
    tables = {"hour": hour_cols,
              "pair": {k: np.asarray(v) for k, v in pair.items()} if pair else {"i": np.zeros(0, int)},
              "zone": {k: np.asarray(v) for k, v in zone.items()} if zone else {"i": np.zeros(0, int)}}
    sc = {"status": "partial" if (partial or failed) else "done", "partial": partial, "summary": summary,
          "notes": notes, "top_pairs": top[:500], "zones": plan.zones, "dir": str(out_dir),
          "_prov": {**case_provenance(s), "inputs": dict(srcs)},
          "_digits": {"lambda": 4, "price": 4, "shadow_price": 4, "flow": 2, "limit": 2, "lmp_load_weighted": 4,
                      "lmp_min": 4, "lmp_max": 4, "lmp_median": 4, "penalty_load_share": 5, "cost_per_h": 2, "congestion_rent": 2, "load_mw": 1,
                      "system_load_mw": 1, "wind_mw": 1, "solar_mw": 1, "wind_dispatch_mw": 1, "solar_dispatch_mw": 1,
                      "wind_cf": 4, "solar_cf": 4, "ms": 1}}
    return Frame(sc, tables)


HOUR_SHOWN = ["ts", "status", "solver_status", "certified", "lambda", "lmp_median", "penalty_load_share", "lmp_load_weighted", "cost_per_h", "load_mw", "wind_mw", "wind_dispatch_mw",
              "solar_mw", "solar_dispatch_mw", "binding_pairs", "unenforced_pairs", "iterations", "seeded", "ms", "load_src", "wind_src", "error"]


def present_timeseries(frame: Frame, inp) -> dict:
    sc = frame.scalars
    n = frame.size("hour")
    hours = frame.rows("hour", range(min(inp.limit, n)), [c for c in HOUR_SHOWN if c in frame.tables["hour"]])
    for h in hours:
        if h.get("error") == "":
            h.pop("error")
    top = [{**a, "shadow_price_sum": round(a["shadow_price_sum"], 3), "shadow_price_max": round(a["shadow_price_max"], 3)}
           for a in sc["top_pairs"][:inp.limit]]
    out = {"status": sc["status"], "summary": sc["summary"], "notes": sc["notes"], "hours": hours, "top_pairs": top,
           "zones": sc["zones"], "dir": sc["dir"]}
    if inp.full:
        out["tables"] = frame.columnar()
    return out


register(Op("timeseries", "Hourly security-constrained dispatch over Operating Days on changing topology: each hour's "
                          "load, wind and solar from an inputs file (or an installed plug-in's provider), its own "
                          "topology and shift factors; λ, zone prices and binding "
                          "pairs per hour, Parquet per hour; run as a job",
            # the job is the cache (its id is the run hash, and its directory holds the Parquet per hour), so the frame
            # cache is off: a cached frame would answer without writing the hours into a new job's directory
            TimeseriesIn, run_timeseries, present_timeseries, TimeseriesOut, targeted=True, cacheable=False, long=True,
            job_prefix="ts", hash_extra=_inputs_key,
            examples=[f"chatlmp timeseries --case texas2k --inputs {SAMPLE}",
                      f"chatlmp timeseries --case texas2k --inputs {SAMPLE} --hours 17 --hours 18 --contingencies none",
                      f"chatlmp timeseries --case texas2k --inputs {SAMPLE} --start 2026-10-10 --monitor-min-kv 345",
                      f"chatlmp timeseries --case texas2k --inputs {SAMPLE} --detach",
                      f'chatlmp timeseries --case texas2k --inputs {SAMPLE} --edit "load_scale area=7 factor=1.1"'],
            next=["chatlmp jobs results <job> --limit 48",
                  "duckdb over <dir>/hours.parquet and <dir>/hours/*/bus.parquet",
                  "chatlmp sweep run <spec.yaml>  with command: timeseries (metrics: summary.lambda_mean, "
                  "summary.binding_pair_hours)"]))
