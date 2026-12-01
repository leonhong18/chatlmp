"""Lab: the security-constrained dispatch (engine/scopf.py) against brute force.

- `scopf_cg` (Texas2k, 345 kV monitored, full N-1, fixed reserves; every row enforceable): constraint generation
  against the full formulation (`scopf_full.py`, one B-θ network per contingency) over every contingency the CG LP
  used plus an even sample of the rest. Because the CG result is certified over the whole N-1 set, any formulation
  between the CG LP and the full one has the same optimum, so this is the full-N-1 comparison at a buildable size.
- `scopf_cg_penalty` (Texas2k, every rated branch, Att. P): the same where ~60 pairs cannot be enforced and prices
  are penalty-set ($10⁶/MWh), so the error is relative to max(|LMP|, $1).
Both rows also hold the SCOPF on PyPSA's LOPF (`engine = pypsa`, pypsa_model/scopf.py) to the same full formulation
(`details["pypsa"]`): its certified optimum is the full N-1 one, which the full formulation over the kernel's
contingencies has too, so one brute-force solve checks both engines. The row's error and verdict are the kernel's.
- `scopf_scan` (for a large case, which a plug-in's row names): the full-N-1 scan each iteration runs (LODF columns
  from one LU) against re-factorizing each post-contingency network, plus the whole run's time.
Prices are compared at every bus with load or generation: a bare bus between series elements that bind together
has no unique price (either formulation's is valid).
"""
from __future__ import annotations

import time
from statistics import median

import numpy as np

from ..engine.dcpf import DCSolver
from ..engine.network import topology
from ..engine.scopf import PostFlows, ScopfOptions, contingency_set, monitored_set, solve_scopf
from ..engine.scopf_full import solve_full
from ..model.case import PD, PG, PMIN, RATE_A
from .experiments import result


def _session_args(case_id: str):
    from ..session import Session

    s = Session(case_id)
    st = s.state
    pmin = np.where(st.gen_on, np.minimum(s.case.gen[:, PMIN], st.pmax), 0)
    return s, (s.case, s.topo, s.pd, s.gencost(), st.pmax, pmin)


def _priced(case) -> np.ndarray:
    has_gen = np.zeros(case.nb, bool)
    has_gen[case.gen_bus] = True
    return (case.bus[:, PD] != 0) | has_gen


def _cg_vs_full(id_, title, opts: ScopfOptions, every: int, rep: int, relative: bool) -> dict:
    s, args = _session_args("texas2k")
    case = s.case
    t_cg, r = [], None
    for _ in range(rep):
        a = time.perf_counter()
        r = solve_scopf(*args, opts)
        t_cg.append((time.perf_counter() - a) * 1e3)
    act = sorted({p.ctg for p in r.pairs if p.ctg >= 0})
    rest = np.setdiff1d(np.flatnonzero(~r.ctgs.radial), act)[::every]
    ids = np.r_[act, rest].astype(int)
    a = time.perf_counter()
    f = solve_full(*args, opts, ctg_ids=ids)
    t_full = (time.perf_counter() - a) * 1e3
    m = _priced(case)
    scale = np.maximum(np.abs(f["lmp"][m]), 1.0) if relative else 1.0
    err = float(np.nanmax(np.abs(r.lmp - f["lmp"])[m] / scale))
    t_py, rp = [], None
    for _ in range(rep):
        a = time.perf_counter()
        rp = s.scopf(opts, engine="pypsa")
        t_py.append((time.perf_counter() - a) * 1e3)
    py = {"error": float(np.nanmax(np.abs(rp.lmp - f["lmp"])[m] / scale)), "lambda_gap": abs(rp.lam - f["lam"]),
          "objective_gap": abs(rp.objective - f["objective"]), "certified": rp.certified, "ms": median(t_py),
          "iterations": len(rp.iterations), "rows": len(rp.pairs), "model_ms": rp.timings["model_ms"]}
    unenf = sum(1 for p in r.pairs if p.violation > 1e-6)
    det = {"contingencies": int(r.counts["active"]), "monitored": r.mon.n, "full_contingencies": len(ids),
           "full_rows": f["rows"], "full_ms": round(t_full), "cg_iterations": len(r.iterations), "cg_rows": len(r.pairs),
           "certified": r.certified, "lambda_gap": abs(r.lam - f["lam"]), "objective_gap": abs(r.objective - f["objective"]),
           "unenforced_pairs": unenf, "max_abs_lmp": float(np.nanmax(np.abs(r.lmp))), "pypsa": py}
    return result(
        id_, title, "exact", "texas2k", err, "max |ΔLMP| / max(|LMP|, $1)" if relative else "max |ΔLMP| $/MWh",
        t_full, median(t_cg),
        f"Constraint generation over {r.counts['active']:,} N-1 contingencies × {r.mon.n:,} monitored elements "
        f"({len(r.iterations)} iterations, {len(r.pairs)} rows, certified) against the brute-force full formulation over "
        f"{len(ids)} of them ({f['rows']:,} rows; every contingency the CG LP used plus every {every}th other): "
        f"{t_full / 1e3:.0f} s → {median(t_cg):.0f} ms. λ differs by {det['lambda_gap']:.1e}, the objective by "
        f"{det['objective_gap']:.1e} $/h. Over all {r.counts['active']:,} contingencies the full formulation would have "
        f"about {f['rows'] * r.counts['active'] / max(len(ids), 1):,.0f} rows. On PyPSA's LOPF the same run "
        f"({py['iterations']} iterations, {py['rows']} rows, {'certified' if py['certified'] else 'NOT certified'}, "
        f"{py['ms']:.0f} ms) gives the full formulation's LMPs to {py['error']:.1e}"
        f"{' (relative)' if relative else ' $/MWh'} and λ to {py['lambda_gap']:.1e}.", det)


def scopf_cg(rep: int = 3) -> dict:
    return _cg_vs_full("scopf_cg", "SCOPF by constraint generation vs the full formulation", ScopfOptions(
        monitor_min_kv=345, reserves="fixed"), 100, rep, relative=False)


def scopf_cg_penalty(rep: int = 3) -> dict:
    return _cg_vs_full("scopf_cg_penalty", "SCOPF with penalty-priced rows vs the full formulation", ScopfOptions(),
                       400, rep, relative=True)


def scopf_scan(case_id: str = "texas2k", sample: int = 40) -> dict:
    from ..cases import get_provider

    ok, why = get_provider(case_id).available()
    if not ok:
        return result("scopf_scan", "SCOPF N-1 scan: LODF from one LU vs re-factorizing", "exact", case_id, None,
                      "max |Δflow| / rating", None, None, f"{case_id} not built", adopted=False, why=why)
    s, args = _session_args(case_id)
    case, topo = s.case, s.topo
    opts = ScopfOptions()
    mon, ctgs = monitored_set(case, topo, opts), contingency_set(case, topo, opts)
    solver = DCSolver(case, topo)
    pf = PostFlows(case, topo, solver, mon, ctgs)
    pf.classify()
    active = np.r_[~ctgs.radial]
    pg = case.gen[:, PG] * topo.gen_on
    pd = s.pd
    f = solver.solve(pg, pd).pf
    a = time.perf_counter()
    blocks = list(pf.scan(f, pg, pd, active))
    t_scan = (time.perf_counter() - a) * 1e3
    a = time.perf_counter()
    for _ in pf.scan(f, pg, pd, active):  # a later iteration: the LODF blocks are kept
        pass
    t_rescan = (time.perf_counter() - a) * 1e3
    post = {int(c): blk[:, j] for ids, blk in blocks for j, c in enumerate(ids)}
    pick = np.flatnonzero(active)[:: max(1, int(active.sum()) // sample)][:sample]
    rate = case.branch[mon.branch, RATE_A]
    t_ref, err = [], 0.0
    for c in pick:
        on = topo.branch_on.copy()
        on[ctgs.single[c]] = False
        a = time.perf_counter()
        truth = DCSolver(case, topology(case, on, topo.gen_on)).solve(pg, pd).pf
        t_ref.append((time.perf_counter() - a) * 1e3)
        err = max(err, float(np.max(np.abs(post[int(c)] - truth[mon.branch]) / rate)))
    n = int(active.sum())
    exact_ms = median(t_ref) * n
    a = time.perf_counter()
    r = solve_scopf(*args, opts)
    t_run = (time.perf_counter() - a) * 1e3
    det = {"contingencies": n, "monitored": mon.n, "sampled": len(pick), "refactor_ms_each": median(t_ref),
           "first_scan_ms": t_scan, "later_scan_ms": t_rescan, "scopf_ms": t_run, "iterations": len(r.iterations),
           "rows": len(r.pairs), "certified": r.certified,
           "unenforced_pairs": sum(1 for p in r.pairs if p.violation > 1e-6), "islanding_skipped": int(ctgs.radial.sum())}
    return result(
        "scopf_scan", "SCOPF N-1 scan: LODF from one LU vs re-factorizing each outage", "exact", case_id, err,
        "max |Δflow| / rating", exact_ms, t_scan,
        f"Every monitored flow after each of {n:,} outages ({mon.n:,} elements): {median(t_ref):.0f} ms per re-factorized "
        f"outage × {n:,} = {exact_ms / 1e3:.0f} s, against one LODF scan of {t_scan / 1e3:.1f} s (later iterations keep "
        f"the LODF blocks: {r.timings['scan_ms'] / max(len(r.iterations), 1) / 1e3:.1f} s each with the violation search). The full SCOPF on this case takes {t_run / 1e3:.1f} s "
        f"({len(r.iterations)} iterations, {len(r.pairs):,} rows, {'certified' if r.certified else 'not certified'}).", det)


__all__ = ["scopf_cg", "scopf_cg_penalty", "scopf_scan"]
