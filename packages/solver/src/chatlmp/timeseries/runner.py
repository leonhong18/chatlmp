"""The hourly time-series runner: one security-constrained dispatch per hour, each on that hour's topology.

    plan = plan_run(session, opts)                 # the hours, their inputs and switching (provider.py)
    out = run(plan, progress=…, cancel=…)          # SCOPF + shift factors per hour, on the worker pool

**Inputs** come from a provider (`provider.HourlyInputs`): an inputs file (`files.py`, docs/timeseries.md "The inputs
file") or a plug-in's named provider, such as an archive of a market's data; `opts.inputs` picks one.

**No coupling between periods** (v1, as PowerWorld's Time Step Simulation): no ramp limits, no storage state of
charge, no unit commitment. Every hour is an independent SCOPF (`engine/scopf.py`) with its own load, wind and
solar availability and topology; its shift factors are solved from that topology (`engine/sensitivity_service.py`
through the SCOPF's rows), never learned and never carried from another hour.

**Warm starts and LU reuse (exact).** Hours run in fixed chains of consecutive hours (`chain`, independent of the
worker count, so results do not depend on it). Inside a chain:
- hours with the same topology share one LU factor and one prepared contingency model (monitored set, islanding
  classification, LODF blocks): `scopf.prepare`, nothing in it depends on the dispatch;
- each hour's LP starts with the previous hour's binding rows (`seed`), by element and contingency name. The LP is
  still a relaxation of the full formulation and constraint generation still certifies it, so the optimum is the
  same; it just needs fewer iterations. The lab measures both against cold solves (`timeseries_*`).

Every hour's result is written to Parquet under the run directory as it lands:

    hours.parquet                   one row per hour: λ, cost, load, wind, solar, binding pairs, sources, timings
    hours/<YYYY-MM-DDTHH>/bus.parquet      lmp, energy, congestion per bus
                          branch.parquet   flow, loading, shadow price per branch
                          gen.parquet      dispatch and available MW per unit
                          pair.parquet     binding (element, contingency) pairs
                          sf.parquet       each binding pair's shift factor to each zone (load reference)
"""
from __future__ import annotations

import datetime as dt
import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

import numpy as np
import pandas as pd
from pydantic import Field, field_validator

from ..engine.scopf import ScopfOptions, prepare, result_payload, solve_scopf
from ..model.case import BUS_AREA, PMIN, RATE_A, Case
from . import provider as P
from .network import Outage, network_for

BULK_KV = 345.0
OFFER_CAP = 5000.0  # $/MWh: ERCOT's offer cap; a price beyond it is set by a penalty
COUPLING_NOTE = ("No coupling between hours: each hour is an independent security-constrained dispatch (no ramps, "
                 "storage state of charge or unit commitment), as in PowerWorld's Time Step Simulation.")


class TimeseriesOptions(ScopfOptions):
    """A time-series run: which hours, from which inputs at which data vintage, with which outages, and the SCOPF
    options per hour."""

    inputs: str | None = Field(None, description="the hours' inputs: a CSV or Parquet file of hourly zone load and "
                                                 "wind and solar availability (docs/timeseries.md \"The inputs file\"; "
                                                 f"a synthetic Texas2k day: {P.SAMPLE}), or a plug-in provider's name "
                                                 "(default: a plug-in's default provider, when one is installed)")
    start: dt.date | None = Field(None, description="the first Operating Day, YYYY-MM-DD (default: an inputs "
                                                    "file's first day)")
    days: int = Field(1, ge=1, le=14, description="Operating Days to run")
    hours: list[int] | None = Field(None, description="hours ending to run in each day (default all 24)")
    source: Literal["auto", "actual", "forecast"] = Field(
        "auto", description="for a provider with data vintages: actual, published actuals only; forecast, the newest "
                            "forecast vintage at as_of; auto, the actual where published, else the forecast (an "
                            "inputs file has one set of values: auto)")
    as_of: dt.datetime | None = Field(None, description="forecast vintages published at or before this time "
                                                        "(default: the newest the provider holds)")
    load_basis: Literal["auto", "absolute", "shape"] = Field(
        "auto", description="absolute: the inputs' zone loads in MW as given (a case at the inputs' scale); shape: "
                            "the case's own size, following each zone's hourly shape; auto picks by case")
    outages: list[Outage] = Field(default_factory=list, description="branches or units out over windows of hours")
    deenergized: bool = Field(True, description="apply the de-energized points the inputs publish (an inputs file "
                                                "has none)")
    warm: bool = Field(True, description="warm starts and LU reuse across the hours of a chain (exact)")
    chain: int = Field(6, ge=1, le=48, description="hours per warm-start chain (one pool task)")
    reference: Literal["slack", "load"] = Field(
        "load", description="λ's reference: the case slack, or distributed over load (ERCOT's convention)")
    monitor_min_kv: float | None = Field(
        None, ge=0, description="monitor only branches at or above this kV; default 345 where the case has 345 kV "
                                "(the bulk system: public models are not N-1 secure below it), else every branch")

    @field_validator("inputs")
    @classmethod
    def _inputs(cls, v):
        return P.normalise(v)

    @field_validator("hours")
    @classmethod
    def _hours(cls, v):
        if v and any(not 1 <= h <= 24 for h in v):
            raise ValueError(f"hours ending run from 1 to 24 (got {sorted(h for h in set(v) if not 1 <= h <= 24)})")
        return v

    def provider(self) -> P.HourlyInputs:
        return P.resolve(self.inputs)

    def resolved(self, provider: P.HourlyInputs | None = None) -> "TimeseriesOptions":
        """These options with `start` filled from the provider (an inputs file's first day)."""
        if self.start is not None:
            return self
        start = (provider or self.provider()).default_start()
        if start is None:
            raise P.InputsError("give the first Operating Day (--start YYYY-MM-DD)", code="usage")
        return self.model_copy(update={"start": start})

    def scopf(self, case: Case | None = None) -> ScopfOptions:
        d = {k: getattr(self, k) for k in ScopfOptions.model_fields}
        if d["monitor_min_kv"] is None:
            d["monitor_min_kv"] = BULK_KV if case is not None and (case.branch_kv() >= BULK_KV).any() else 0.0
        return ScopfOptions(**d)

    def hour_list(self) -> list[tuple[dt.date, int]]:
        if self.start is None:
            raise ValueError("no first Operating Day (start)")
        hs = sorted(set(self.hours)) if self.hours else list(range(1, 25))
        if any(not 1 <= h <= 24 for h in hs):
            raise ValueError("hours ending run from 1 to 24")
        return [(self.start + dt.timedelta(days=d), h) for d in range(self.days) for h in hs]


# ---- the plan: every hour's inputs, before anything is solved ------------------------------------------------
@dataclass
class HourPlan:
    i: int
    date: dt.date
    he: int
    pd: np.ndarray
    pmax: np.ndarray
    pmin: np.ndarray
    branch_on: np.ndarray
    gen_on: np.ndarray
    info: dict = field(default_factory=dict)

    @property
    def ts(self) -> str:
        return f"{self.date.isoformat()}T{self.he:02d}"


@dataclass
class Plan:
    case: Case
    gencost: np.ndarray
    opts: TimeseriesOptions
    hours: list[HourPlan]
    notes: dict
    zones: list[str]  # the case's areas, by name
    zone_of_bus: np.ndarray  # index into zones per bus
    patch: dict = field(default_factory=dict)
    names: dict = field(default_factory=dict)  # per kind: each position's case row and name (docs/flexibility.md)
    provider: object = None  # the HourlyInputs the hours came from


def _spring_forward(missing: list[str], total: int) -> bool:
    """Whether the hours with no load are only hours ending 2 (a spring-forward day has none in local-time data), so
    the run skips them rather than refuses."""
    return bool(missing) and len(missing) < total and all(t.endswith("T02") for t in missing)


def check(opts: TimeseriesOptions) -> tuple[P.HourlyInputs, TimeseriesOptions]:
    """What a run can refuse before it loads the case (`provider.InputsError`): no provider for its `inputs`, no first
    day, and for an inputs file, hours the file does not have (a lookup in its table; a plug-in's provider is asked
    when the run plans). Returns the provider and the options with `start` filled; `plan_run` checks all of it again."""
    from .files import FileInputs

    src = opts.provider()
    opts = opts.resolved(src)
    if isinstance(src, FileInputs):
        hl = opts.hour_list()
        as_of = src.as_of_key(opts.as_of)
        missing = [f"{d.isoformat()}T{he:02d}" for d, he in hl
                   if src.hour_inputs(d, he, opts.source, as_of).src.get("load") == "missing"]
        if missing and not _spring_forward(missing, len(hl)):
            raise src.missing(opts.source, missing, len(hl))
    return src, opts


def plan_run(session, opts: TimeseriesOptions) -> Plan:
    """Every hour's load, availability and switching for the session's network (its edits are the scenario overlay:
    ratings, impedances and switching apply to every hour, load scales multiply the hour's load, unit outages hold;
    the hour's availability replaces a `renewables` edit). Raises `provider.InputsError` when the inputs do not fit."""
    case = session.case
    st = session.state
    src = opts.provider()
    opts = opts.resolved(src)
    prof = src.profile(case, opts.load_basis)
    hl = opts.hour_list()
    raw = [src.hour_inputs(d, h, opts.source, src.as_of_key(opts.as_of)) for d, h in hl]
    missing = [h.ts for h in raw if not src.zone_mw(h, prof.kind)]
    if _spring_forward(missing, len(raw)):  # skip it, and say so
        keep = [i for i, h in enumerate(raw) if src.zone_mw(h, prof.kind)]
        hl, raw, missing = [hl[i] for i in keep], [raw[i] for i in keep], []
    skipped = [f"{d.isoformat()}T{he:02d}" for d, he in opts.hour_list() if (d, he) not in set(hl)]
    if missing:
        raise src.missing(opts.source, missing, len(raw))
    mean = None
    if prof.basis == "shape":
        zs = [src.zone_mw(h, prof.kind) for h in raw]
        mean = {z: float(np.mean([x[z] for x in zs])) for z in zs[0]}
    inst = src.installed()
    factor = session._load_factor(st)
    inj = np.zeros(case.nb)
    for b, mw in st.inj.items():
        inj[int(b)] += mw
    outages = positional_outages(session, opts.outages)
    hours = []
    for i, ((d, he), h) in enumerate(zip(hl, raw)):
        base_pd, lnotes = src.bus_load(case, prof, h, mean)
        avail, cf = src.availability(case, prof, h, inst)
        pmax = st.pmax.copy()
        ren = np.isfinite(avail)
        pmax[ren] = avail[ren]
        pmin = np.where(st.gen_on, np.minimum(case.gen[:, PMIN], pmax), 0.0)
        sw = network_for(case, d, he, st.branch_on, st.gen_on, outages, src.deenergized if opts.deenergized else None)
        pd_ = base_pd * factor - inj
        fuel = np.asarray(case.gen_fuel)
        info = {"src": h.src, "cf": cf, "load_mw": float(pd_[pd_ > 0].sum()), "system_load_mw": h.system_load,
                "wind_mw": float(np.where(fuel == "wind", pmax, 0)[sw.gen_on].sum()),
                "solar_mw": float(np.where(fuel == "solar", pmax, 0)[sw.gen_on].sum()),
                "switching": sw.record, **lnotes}
        hours.append(HourPlan(i, d, he, pd_, pmax, pmin, sw.branch_on, sw.gen_on, info))
    area = case.bus[:, BUS_AREA].astype(int)
    ids = sorted(np.unique(area).tolist())
    zones = [str(case.area_names.get(a, a)) for a in ids]
    zone_of_bus = np.searchsorted(ids, area)
    notes = {"monitor_min_kv": opts.scopf(case).monitor_min_kv, "profile": prof.kind, "load_basis": prof.basis,
             "installed_mw": inst or None, "coupling": COUPLING_NOTE, "source": opts.source, "skipped_hours": skipped,
             "as_of": opts.as_of.isoformat() if opts.as_of else None, "inputs": src.id, **src.notes(inst)}
    return Plan(case, session.gencost(), opts, hours, notes, zones, zone_of_bus, dict(case.meta.get("patch") or {}),
                _names(session), src)


def positional_outages(session, outages: list[Outage]) -> list[Outage]:
    """The outage list with each branch or unit as its position in the session's network. An outage names it as edits
    do (a case row, a name, from-to[-ckt]: docs/flexibility.md, "Identity"), so after a removal `branch: 6` is case
    row 6, not the element at position 6; a missing element is `not_found`."""
    if session.view is None:  # a market case has no network to switch
        return list(outages)
    return [o.model_copy(update={"branch": session.branch_index(o.branch)} if o.branch is not None else
                         {"gen": session.gen_index(o.gen)}) for o in outages]


def _names(session) -> dict:
    from ..pypsa_model import refs

    v = session.view
    if v is None:
        return {}
    return {k: {"row": refs.case_rows(v, k), "key": refs.keys(v, k)} for k in ("branch", "gen")}


def _named(df: pd.DataFrame, plan: Plan, kind: str) -> pd.DataFrame:
    """A per-hour table with `row` (the case row; null for an element an edit added) and `key` (the name) beside its
    position column."""
    m = plan.names.get(kind)
    if not m or not len(df):
        return df
    pos = df[kind].fillna(-1).to_numpy(dtype=np.int64)  # a pair on an interface names no branch
    ok = pos >= 0
    row = np.where(ok, m["row"][np.where(ok, pos, 0)], -1)
    at = df.columns.get_loc(kind) + 1
    df.insert(at, "row", pd.Series(row).where(row >= 0).astype("Int64"))
    df.insert(at + 1, "key", np.where(ok, m["key"][np.where(ok, pos, 0)], ""))
    return df


# ---- solving ----------------------------------------------------------------------------------------------------
def _hour_result(case: Case, topo, r, hp: HourPlan, zones: list[str], zone_of_bus: np.ndarray) -> dict:
    d = result_payload(case, r, limit=10 ** 6)
    pd_ = hp.pd
    live = np.isfinite(r.lmp)
    w = np.where(live, np.clip(pd_, 0, None), 0.0)
    w = w / w.sum() if w.sum() > 0 else np.where(live, 1.0, 0.0) / max(live.sum(), 1)
    nz = len(zones)
    U = np.zeros((nz, case.nb))  # load-weighted zone injection (uniform over live buses where a zone has no load)
    for z in range(nz):
        m = (zone_of_bus == z) & live
        u = np.where(m, np.clip(pd_, 0, None), 0.0)
        if u.sum() <= 0:
            u = m.astype(float)
        U[z] = u / u.sum() if u.sum() > 0 else 0.0
    zone_price = [float(np.nansum(r.lmp * U[z])) if U[z].sum() > 0 else float("nan") for z in range(nz)]
    zone_load = np.bincount(zone_of_bus, weights=np.clip(pd_, 0, None), minlength=nz)
    # each binding pair's shift factor to each zone against the distributed load reference
    pmap = {}
    for p in r.pairs:
        if p.mu != 0.0:
            key = (r.mon.names[p.element], r.ctgs.name(p.ctg))
            pmap.setdefault(key, p.S)
    pairs = [q for q in d["pairs"] if (q["shadow_price"] or 0) > 0 or not q["enforced"]]
    sf = np.full((len(pairs), nz), np.nan)
    for j, q in enumerate(pairs):
        S = pmap.get((q["element"], q["contingency"]))
        if S is not None:
            Sr = S - float(S @ w)
            sf[j] = U @ Sr * (q["direction"] or 1)
    rate = case.branch[:, RATE_A]
    with np.errstate(divide="ignore", invalid="ignore"):
        loading = np.where(rate > 0, np.abs(r.flow) / rate * 100, np.nan)
    mu = np.zeros(case.nl)
    for p in r.pairs:
        k = int(r.mon.branch[p.element])
        if p.mu and k >= 0:
            mu[k] += p.mu
    seed = [(r.mon.names[p.element], r.ctgs.name(p.ctg), p.direction) for p in r.pairs
            if p.mu != 0.0 or p.violation > 1e-6]
    return {"i": hp.i, "ok": True, "status": d["status"], "solver_status": r.status,  # relaxed limits counted
            "certified": bool(r.certified), "lambda": float(r.lam),
            "objective": float(r.objective), "cost": float(r.cost), "lmp": r.lmp, "energy": r.energy,
            "congestion": r.congestion, "flow": r.flow, "loading": loading, "mu": mu, "pg": r.pg, "pairs": pairs,
            "sf": sf, "zone_price": zone_price, "zone_load": zone_load.tolist(),
            "lmp_load_weighted": d["lmp_load_weighted"], "mcpc": (d["reserves"] or {}).get("mcpc"),
            "binding_pairs": d["binding_pairs"], "unenforced_pairs": d["unenforced_pairs"],
            "iterations": len(r.iterations), "rows": len(r.pairs), "seeded": r.counts.get("seeded", 0),
            "prepared_reused": bool(r.counts.get("prepared_reused")), "ms": r.timings["total_ms"], "seed": seed,
            "counts": {k: v for k, v in r.counts.items() if k != "skipped"}}


def solve_chain(case: Case, gencost: np.ndarray, sopts: ScopfOptions, items: list[HourPlan], zones: list[str],
                zone_of_bus: np.ndarray, warm: bool = True, cancel=None) -> list[dict]:
    """Solve consecutive hours in order: warm (shared LU and prepared model per topology, previous hour's binding
    rows as seeds) or cold (every hour from scratch)."""
    from ..engine.dcpf import DCSolver
    from ..engine.network import topology
    from ..engine.opf import OPFError

    out = []
    solvers: dict = {}
    preps: dict = {}
    seed_names: list = []
    for hp in items:
        if cancel is not None and cancel():
            break
        t0 = time.perf_counter()
        topo = topology(case, hp.branch_on, hp.gen_on)
        try:
            if warm:
                if topo.key not in solvers:
                    while len(solvers) >= 2:  # each prepared model may hold gigabytes of LODF blocks
                        old = next(iter(solvers))
                        solvers.pop(old)
                        preps.pop(old)
                    solvers[topo.key] = DCSolver(case, topo)
                    preps[topo.key] = prepare(case, topo, sopts, solvers[topo.key])
                solver, prep = solvers[topo.key], preps[topo.key]
                ename = {n: e for e, n in enumerate(prep.mon.names)}
                cname = {prep.ctgs.name(c): c for c in range(prep.ctgs.n)} | {"BASE CASE": -1}
                seed = [(ename[e], cname[c], d) for e, c, d in seed_names if e in ename and c in cname]
                r = solve_scopf(case, topo, hp.pd, gencost, hp.pmax, hp.pmin, sopts, solver=solver, prepared=prep,
                                seed=seed)
            else:
                r = solve_scopf(case, topo, hp.pd, gencost, hp.pmax, hp.pmin, sopts, solver=DCSolver(case, topo))
            res = _hour_result(case, topo, r, hp, zones, zone_of_bus)
            seed_names = res.pop("seed")
        except (OPFError, ValueError) as e:
            res = {"i": hp.i, "ok": False, "status": "Failed", "error": str(e)}
            seed_names = []
        res["wall_ms"] = (time.perf_counter() - t0) * 1e3
        res["topology_key"] = topo.key
        out.append(res)
    return out


def _pool_chain(task: dict) -> list[dict]:
    """A chain on a pool worker (spawned): the case comes from the registry, with the run's edit patch."""
    from ..cases import load_case
    from ..engine.parallel import _patched

    case = _patched(load_case(task["case_id"]), task["patch"])
    return solve_chain(case, task["gencost"], ScopfOptions(**task["sopts"]), task["items"], task["zones"],
                       task["zone_of_bus"], task["warm"])


def chains(plan: Plan) -> list[list[HourPlan]]:
    n = plan.opts.chain
    return [plan.hours[s:s + n] for s in range(0, len(plan.hours), n)]


def run(plan: Plan, out_dir: Path | None = None, progress=None, cancel=None, parallel: bool = True) -> dict:
    """Solve every hour (on the worker pool when `parallel` and there is more than one chain), write each hour's
    Parquet as it lands, and return {"hours": [...], "results": {i: result}}."""
    from ..engine import parallel as par

    sopts = plan.opts.scopf(plan.case)
    groups = chains(plan)
    total = len(plan.hours)
    results: dict[int, dict] = {}
    t0 = time.perf_counter()

    def land(rs: list[dict]):
        for res in rs:
            results[res["i"]] = res
            if out_dir is not None:
                write_hour(out_dir, plan, plan.hours[res["i"]], res)
        if progress:
            progress(len(results), total)

    if parallel and len(groups) > 1 and par.workers() > 1:
        from concurrent.futures import FIRST_COMPLETED, wait

        pool = par.pool()
        base = {"case_id": plan.case.id, "patch": plan.patch, "gencost": plan.gencost, "sopts": sopts.model_dump(),
                "zones": plan.zones, "zone_of_bus": plan.zone_of_bus, "warm": plan.opts.warm}
        futs = {pool.submit(_pool_chain, {**base, "items": g}) for g in groups}
        try:
            while futs:
                done, futs = wait(futs, timeout=0.5, return_when=FIRST_COMPLETED)
                for f in done:
                    land(f.result())
                if cancel is not None and cancel():
                    for f in futs:
                        f.cancel()
                    for f in futs:
                        if not f.cancelled():
                            try:
                                land(f.result())
                            except Exception:  # noqa: BLE001 - a cancelled chain
                                pass
                    futs = set()
        finally:
            for f in futs:  # an error in one chain: the others stop holding the shared pool
                f.cancel()
    else:
        for g in groups:
            if cancel is not None and cancel():
                break
            land(solve_chain(plan.case, plan.gencost, sopts, g, plan.zones, plan.zone_of_bus, plan.opts.warm, cancel))
    wall = (time.perf_counter() - t0) * 1e3
    rows = [hour_row(plan, hp, results.get(hp.i)) for hp in plan.hours]
    if out_dir is not None:
        pd.DataFrame(rows).to_parquet(out_dir / "hours.parquet", index=False)
        (out_dir / "plan.json").write_text(json.dumps({"notes": plan.notes, "zones": plan.zones,
                                                       "hours": [hp.ts for hp in plan.hours]}, default=str))
    return {"hours": rows, "results": results, "wall_ms": wall, "complete": len(results) == total}


def penalty_pockets(lmp: np.ndarray, pd_: np.ndarray) -> dict:
    """λ's robust companions where penalty-priced pockets set it: the median LMP over buses with load, and the load
    share priced beyond ERCOT's offer cap (set by rows no dispatch can enforce)."""
    loads = np.isfinite(lmp) & (pd_ > 0)
    over = loads & (np.abs(lmp) > OFFER_CAP)
    return {"lmp_median": float(np.median(lmp[loads])) if loads.any() else float("nan"),
            "penalty_load_share": float(pd_[over].sum() / max(pd_[loads].sum(), 1e-9))}


def hour_row(plan: Plan, hp: HourPlan, res: dict | None) -> dict:
    info = hp.info
    row = {"i": hp.i, "ts": hp.ts, "date": hp.date.isoformat(), "he": hp.he,
           "load_mw": info["load_mw"], "system_load_mw": info["system_load_mw"], "wind_mw": info["wind_mw"],
           "solar_mw": info["solar_mw"], "wind_cf": info["cf"].get("SYSTEM", np.nanmean(
               [v for k, v in info["cf"].items() if not k.startswith("SOLAR")] or [np.nan])),
           "solar_cf": info["cf"].get("SOLAR", np.nan),
           "load_src": info["src"].get("load") or (info["src"].get("weather_zone") if plan.notes["profile"] != "load-zone"
                                                   else info["src"].get("load_zone")),
           "wind_src": info["src"].get("wind"), "solar_src": info["src"].get("solar"),
           "topology": info["switching"]["topology"], "opened": info["switching"]["opened"],
           "deenergized_sps": info["switching"]["deenergized_sps"]}
    if res is None:
        return row | {"status": "Not run", "solver_status": "Not run", "certified": False}
    if not res["ok"]:
        return row | {"status": res["status"], "solver_status": res["status"], "certified": False,
                      "error": res["error"], "ms": res["wall_ms"]}
    row |= {"status": res["status"], "solver_status": res.get("solver_status", res["status"]),
            "certified": res["certified"], "lambda": res["lambda"],
            **penalty_pockets(res["lmp"], hp.pd),
            "lmp_load_weighted": res["lmp_load_weighted"], "lmp_min": float(np.nanmin(res["lmp"])),
            "lmp_max": float(np.nanmax(res["lmp"])), "cost_per_h": res["cost"], "binding_pairs": res["binding_pairs"],
            "unenforced_pairs": res["unenforced_pairs"], "iterations": res["iterations"], "rows": res["rows"],
            "seeded": res["seeded"], "ms": res["wall_ms"],
            "congestion_rent": float(sum(abs(q["shadow_price"] or 0) * abs(q["flow"] or 0) for q in res["pairs"]))}
    fuel = np.asarray(plan.case.gen_fuel)  # wind_mw/solar_mw are what was available; these, what the dispatch took
    row |= {"wind_dispatch_mw": float(np.asarray(res["pg"])[fuel == "wind"].sum()),
            "solar_dispatch_mw": float(np.asarray(res["pg"])[fuel == "solar"].sum())}
    for z, v in zip(plan.zones, res["zone_price"]):
        row[f"price_{z}"] = v
    if res.get("mcpc"):
        for q, v in res["mcpc"].items():
            row[f"mcpc_{q}"] = v
    return row


# ---- Parquet per hour --------------------------------------------------------------------------------------------
def hour_dir(out_dir: Path, ts: str) -> Path:
    return out_dir / "hours" / ts


def write_hour(out_dir: Path, plan: Plan, hp: HourPlan, res: dict) -> None:
    d = hour_dir(out_dir, hp.ts)
    d.mkdir(parents=True, exist_ok=True)
    c = plan.case
    if not res["ok"]:
        (d / "error.json").write_text(json.dumps({"status": res["status"], "error": res["error"]}))
        return
    pd.DataFrame({"bus": c.bus[:, 0].astype(int), "lmp": res["lmp"], "energy": res["energy"],
                  "congestion": res["congestion"], "load_mw": hp.pd}).to_parquet(d / "bus.parquet", index=False)
    _named(pd.DataFrame({"branch": np.arange(c.nl), "p": res["flow"], "loading": res["loading"], "mu": res["mu"],
                         "on": hp.branch_on}), plan, "branch").to_parquet(d / "branch.parquet", index=False)
    _named(pd.DataFrame({"gen": np.arange(c.ng), "p": res["pg"], "pmax": hp.pmax, "on": hp.gen_on,
                         "fuel": np.asarray(c.gen_fuel, dtype=str)}), plan, "gen").to_parquet(d / "gen.parquet", index=False)
    P = res["pairs"]
    pair = pd.DataFrame({k: [q[k] for q in P] for k in ("element", "branch", "contingency", "contingency_id",
                                                        "shadow_price", "direction", "flow", "limit", "violation", "kv",
                                                        "enforced")} if P else {"element": []})
    (_named(pair, plan, "branch") if P else pair).to_parquet(d / "pair.parquet", index=False)
    sf = res["sf"]
    rows = [{"element": q["element"], "contingency": q["contingency"], "zone": z, "sf": float(sf[j, k])}
            for j, q in enumerate(P) for k, z in enumerate(plan.zones)]
    pd.DataFrame(rows or {"element": []}).to_parquet(d / "sf.parquet", index=False)


__all__ = ["TimeseriesOptions", "check", "plan_run", "run", "solve_chain", "Plan", "HourPlan", "COUPLING_NOTE",
           "hour_dir", "penalty_pockets"]
