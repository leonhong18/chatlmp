"""Lab: transfer capability and the hosting heatmap against brute force.

- `fcitc_brute` (Texas2k, full N-1): FCITC from the post-contingency scan (`engine/transfer.py`) against a brute
  force that re-factorizes every post-contingency network and ramps the transfer with real DC solves (bisection on
  "is any monitored element over its limit on the side the transfer pushes it"), with the same min_tdf rule.
- `hosting_large` (a large case, every bus at 138 kV and above; a plug-in's row names the case and the row id): the
  hosting screen (`engine/hosting.py`) on the worker pool against FCITC run bus by bus (bus → system and back) at a
  sample of buses; the exact time is the measured per-bus FCITC times the number of candidates and sides.
"""
from __future__ import annotations

import time
from statistics import median

import numpy as np

from ..engine.dcpf import DCSolver
from ..engine.network import topology
from ..engine.sensitivity import make_group
from ..engine.sensitivity_service import cached_solver
from ..engine.transfer import AtcOptions, build_screen, fcitc, injection
from .experiments import result


def brute_fcitc(case, topo, pg, pd, x, screen, tdf, hi=20000.0, tol=1e-2):
    """Largest transfer along x with no violation, by bisection over re-factorized post-contingency solves to `tol`
    MW, then the exact crossing between the last two solved points.
    Returns (MW or None if nothing limits it up to `hi`, the number of DC solves)."""
    mon = screen.mon
    W = mon.W
    nets = [(DCSolver(case, topo), mon.limit)]
    for c in np.flatnonzero(screen.active):
        br, gens = screen.ctg_elements(int(c))
        on = topo.branch_on.copy()
        on[br] = False
        go = topo.gen_on.copy()
        go[gens] = False
        nets.append((DCSolver(case, topology(case, on, go)), mon.limit_ctg))
    watch = []
    for s, lim in nets:
        f0 = np.asarray(W @ s.solve(pg, pd).pf)
        d = np.asarray(W @ s.solve(pg, pd - x).pf) - f0
        towards = np.where(d > 0, f0 > lim, f0 < -lim)  # already over on the side the transfer pushes: skipped
        watch.append((s, lim, (np.abs(d) >= tdf) & ~towards, np.sign(d)))
    solves = [2 * len(nets)]

    def violated(t):
        for s, lim, keep, sgn in watch:
            solves[0] += 1
            f = np.asarray(W @ s.solve(pg, pd - t * x).pf)
            if np.any(keep & (sgn * f > lim + 1e-9)):
                return True
        return False

    lo = 0.0
    if not violated(hi):
        return None, solves[0]
    while hi - lo > tol:
        mid = 0.5 * (lo + hi)
        lo, hi = (lo, mid) if violated(mid) else (mid, hi)
    # the last step exactly: DC flows are linear in the transfer, so the crossing between the two solved points
    # that bracket the first violation is where the pair reaches its limit
    best = hi
    for s, lim, keep, sgn in watch:
        f_lo, f_hi = (np.asarray(W @ s.solve(pg, pd - t * x).pf) for t in (lo, hi))
        solves[0] += 2
        over = keep & (sgn * f_hi > lim + 1e-9)
        if over.any():
            a, b = sgn[over] * f_lo[over], sgn[over] * f_hi[over]
            best = min(best, float(np.min(lo + (lim[over] - a) / (b - a) * (hi - lo))))
    return best, solves[0]


def fcitc_brute(case_id: str = "texas2k", rep: int = 3) -> dict:
    from ..cases import load_case
    from ..model.case import PD, PG

    case = load_case(case_id)
    topo = topology(case)
    solver = cached_solver(case, topo)
    pg, pd = case.gen[:, PG].copy(), case.bus[:, PD].copy()
    o = AtcOptions()
    g = lambda a: make_group(case, topo.gen_on, "area", a)  # noqa: E731
    dirs = [(g(5), g(7)), (g(7), g(5))]  # West → Coast (Houston) and back
    t_fast = []
    for _ in range(rep):
        a = time.perf_counter()
        sc = build_screen(case, topo, solver, pg, pd, o)
        res = fcitc(sc, dirs, o)
        t_fast.append((time.perf_counter() - a) * 1e3)
    a = time.perf_counter()
    ref = [brute_fcitc(case, topo, pg, pd, injection(case, *d), sc, o.min_tdf) for d in dirs]
    t_brute = (time.perf_counter() - a) * 1e3
    err = max(abs(r.fcitc - b[0]) for r, b in zip(res, ref))
    det = {"directions": [r.label for r in res], "fcitc_mw": [r.fcitc for r in res], "brute_mw": [b[0] for b in ref],
           "brute_solves": sum(b[1] for b in ref), "monitored": sc.mon.n, "contingencies": int(sc.active.sum()),
           "pairs": res[0].pairs, "skipped": sc.skipped, "min_tdf": o.min_tdf}
    return result(
        "fcitc_brute", "FCITC from the post-contingency scan vs brute-force incremental transfer", "exact", case_id,
        err, "max |ΔFCITC| MW", t_brute, median(t_fast),
        f"{' and '.join(f'{r.label} {r.fcitc:,.1f} MW' for r in res)} over {int(sc.active.sum()):,} N-1 contingencies × "
        f"{sc.mon.n:,} monitored elements, both directions in one scan: {median(t_fast):.0f} ms, against re-factorizing "
        f"every post-contingency network and bisecting the transfer with {det['brute_solves']:,} DC solves "
        f"({t_brute / 1e3:.0f} s). The limiter it names sits at its limit to 1e-6 MW (tests/test_transfer.py).", det)


def hosting_large(case_id: str = "texas2k", sample: int = 12, row: str = "hosting_large") -> dict:
    from ..cases import get_provider
    from ..engine.hosting import HostingOptions, hosting
    from ..session import Session

    ok, why = get_provider(case_id).available()
    if not ok:
        return result(row, "Hosting heatmap vs FCITC bus by bus", "exact", case_id, None, "max |ΔMW|",
                      None, None, f"{case_id} not built", adopted=False, why=why)
    s = Session(case_id)
    case, topo, solver, pg, pd, vg, qd = s.transfer_inputs()
    o = HostingOptions(ac_top=0)
    hosting(case, topo, solver, pg, pd, HostingOptions(ac_top=0, buses=[int(case.bus[0, 0])]))  # warm the pool
    a = time.perf_counter()
    r = hosting(case, topo, solver, pg, pd, o)
    t_host = (time.perf_counter() - a) * 1e3
    a = time.perf_counter()
    r_ac = hosting(case, topo, solver, pg, pd, HostingOptions(), vg=vg, qd=qd)
    t_ac = (time.perf_counter() - a) * 1e3
    ao = AtcOptions(min_tdf=o.min_tdf, limiters=1)
    sc = build_screen(case, topo, solver, pg, pd, ao)
    sysg = make_group(case, topo.gen_on, "system", 0)
    idx = np.random.default_rng(7).choice(len(r.buses), size=min(sample, len(r.buses)), replace=False)
    err, t_bus = 0.0, []
    for i in idx:
        b = make_group(case, topo.gen_on, "bus", int(case.bus[r.buses[i], 0]))
        a = time.perf_counter()
        gen, load = fcitc(sc, [(b, sysg), (sysg, b)], ao)
        t_bus.append((time.perf_counter() - a) * 1e3 / 2)
        for side, x in (("gen", gen), ("load", load)):
            ref = min(x.fcitc if x.fcitc is not None else np.inf, o.max_mw)
            err = max(err, abs(getattr(r, side).mw[i] - ref))
    n = len(r.buses)
    exact_ms = median(t_bus) * n * 2
    ac_ok = sum(1 for side in (r_ac.gen, r_ac.load) for x in side.ac if x["status"] == "converged")
    det = {"candidates": n, "monitored": r.counts["monitored"], "contingencies": r.counts["contingencies"],
           "skipped": r.counts["skipped"], "near_pairs": r.counts["near_pairs"], "refined": r.counts["refined"],
           "sampled": len(idx), "fcitc_ms_per_bus_side": median(t_bus), "timings_ms": r.timings,
           "with_ac_ms": t_ac, "ac_confirmed": ac_ok, "ac_total": len(r_ac.gen.ac) + len(r_ac.load.ac),
           "gen_median_mw": float(np.median(r.gen.mw)), "load_median_mw": float(np.median(r.load.mw))}
    return result(
        row, "Hosting heatmap (pruned screen on the pool) vs FCITC bus by bus", "exact", case_id, err,
        "max |ΔMW|", exact_ms, t_host,
        f"Injection capability and load hosting at all {n:,} buses at 138 kV and above, over {r.counts['contingencies']:,} "
        f"N-1 contingencies × {r.counts['monitored']:,} monitored elements: {t_host / 1e3:.1f} s on the worker pool "
        f"({t_ac / 1e3:.1f} s with the AC check of the 10 best sites per side). FCITC run bus by bus takes "
        f"{median(t_bus) / 1e3:.2f} s per bus and side, so {exact_ms / 3.6e6:.1f} h for the map; at the {len(idx)} sampled "
        f"buses the two agree to {err:.1e} MW. Median site: {np.median(r.gen.mw):,.0f} MW of generation, "
        f"{np.median(r.load.mw):,.0f} MW of load.", det)
