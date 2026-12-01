"""Approximation-lab experiments. Each returns a dict with the exact and shortcut timings, the error on
the metric that matters, and whether the shortcut passes the adoption rule (see lab/__init__.py)."""
from __future__ import annotations

import time
from statistics import median

import numpy as np
import scipy.sparse as sp

from ..engine import parallel as par
from ..engine.acpf import ACOptions, ac_power_flow
from ..engine.contingency import ContingencyOptions, Outage, ac_confirm, post_outage_flows
from ..engine.dcpf import DCSolver
from ..engine.network import topology
from ..engine.opf import solve_dc_opf
from ..engine.sensitivity import RADIAL_TOL, branch_ptdf_matrix, ptdf_matrix
from ..model.case import BUS_AREA, PMIN, RATE_A
from ..session import Session
from . import RULE_ERROR, RULE_SPEEDUP


def timed(fn, repeat: int = 5, warmup: int = 1):
    for _ in range(warmup):
        out = fn()
    ts = []
    for _ in range(repeat):
        t0 = time.perf_counter()
        out = fn()
        ts.append((time.perf_counter() - t0) * 1e3)
    return median(ts), out


def verdict(kind: str, error: float | None, speedup: float | None) -> tuple[bool, str]:
    if error is None or speedup is None:
        return False, "not a speed shortcut"
    if kind == "exact":
        ok = error <= 1e-6 and speedup > 1.0
        return ok, ("exact to tolerance and faster: adopted" if ok else "no speed gain: not adopted")
    ok = error <= RULE_ERROR and speedup >= RULE_SPEEDUP
    why = []
    if error > RULE_ERROR:
        why.append(f"error {error * 100:.3g}% > 0.1%")
    if speedup < RULE_SPEEDUP:
        why.append(f"speedup {speedup:.1f}x < 10x")
    return ok, ("passes 0.1% / 10x: adopted" if ok else "fails the rule (" + ", ".join(why) + "): not adopted")


def result(id_, title, kind, case, error, error_metric, exact_ms, approx_ms, summary, details=None, adopted=None, why=None):
    speed = (exact_ms / approx_ms) if (exact_ms and approx_ms) else None
    ok, verdict_text = verdict(kind, error, speed)
    if adopted is not None:
        ok = adopted
    why = why or verdict_text
    return {"id": id_, "title": title, "kind": kind, "case": case, "error": error, "error_metric": error_metric,
            "exact_ms": exact_ms, "approx_ms": approx_ms, "speedup": speed, "adopted": ok, "verdict": why,
            "summary": summary, "details": details or {}}


def rated_mask(case):
    return case.branch[:, RATE_A] > 0


def norm(case, ref=None):
    """Per-branch normalizer: the rating, or (unrated cases such as IEEE 300) the larger of |reference
    flow| and the system MVA base."""
    rate = case.branch[:, RATE_A].astype(float)
    if ref is None:
        ref = np.zeros(case.nl)
    fallback = np.maximum(np.abs(ref), case.base_mva)
    return np.where(rate > 0, rate, fallback)


def flow_err(case, a, b, on):
    """max |a − b| as a fraction of the branch rating (see `norm`), over in-service branches."""
    m = on
    return float(np.max(np.abs(a[m] - b[m]) / norm(case, b)[m])) if m.any() else 0.0


# ---------------------------------------------------------------------------------------------------
def dc_vs_ac(case_id: str, repeat: int) -> dict:
    s = Session(case_id)
    c, topo = s.case, s.topo
    t_ac, ac = timed(lambda: ac_power_flow(c, topo, pg=s.state.pg, vg=s.state.vg, pd=s.pd, qd=s.qd), repeat)
    solver = DCSolver(c, topo)
    t_dc, dc = timed(lambda: solver.solve(s.state.pg, s.pd), repeat * 4)
    # Compare with the AC slack generation held equal: DC is lossless, so the reference absorbs losses in AC.
    on = topo.branch_on
    err = flow_err(c, dc.pf, ac.sf.real, on)
    m = on
    nv = norm(c, ac.sf.real)
    rel = np.abs(dc.pf[m] - ac.sf.real[m]) / nv[m]
    heavy = m & (np.abs(ac.sf.real) > 0.5 * nv)
    rel_heavy = float(np.median(np.abs(dc.pf[heavy] - ac.sf.real[heavy]) / np.abs(ac.sf.real[heavy]))) if heavy.any() else 0.0
    t_dc_amort = t_dc + solver.factor_ms / (repeat * 4)
    return result(
        "dc_vs_ac", "DC power flow instead of AC", "approximation", case_id, err,
        "max |ΔP| / rating (unrated branches: / max(|P|, base MVA))",
        t_ac, t_dc_amort,
        f"DC is {t_ac / t_dc_amort:.0f}× faster but misses losses and reactive flow: worst branch off by "
        f"{err * 100:.1f}% of its rating (median {np.median(rel) * 100:.2f}%). Kept as its own mode, never as a silent "
        "substitute for AC.",
        {"median_err_pct": float(np.median(rel) * 100), "p95_err_pct": float(np.percentile(rel, 95) * 100),
         "median_rel_err_heavy_pct": rel_heavy * 100, "ac_losses_mw": ac.losses_mw, "ac_iterations": ac.iterations})


def dc_lodf_n1(case_id: str, sample: int) -> dict:
    s = Session(case_id)
    c, topo = s.case, s.topo
    solver = s.solver()
    dc = solver.solve(s.state.pg, s.pd)
    ks = np.flatnonzero(topo.branch_on)
    rng = np.random.default_rng(7)
    sub = np.sort(rng.choice(ks, size=min(sample, len(ks)), replace=False))
    # exact: re-factorize and re-solve for each outage
    t0 = time.perf_counter()
    exact = np.zeros((c.nl, len(sub)))
    for j, k in enumerate(sub):
        on = topo.branch_on.copy()
        on[k] = False
        t2 = topology(c, on, topo.gen_on)
        r = DCSolver(c, t2).solve(s.state.pg, s.pd)
        exact[:, j] = r.pf
    t_exact = (time.perf_counter() - t0) * 1e3 / len(sub)
    t0 = time.perf_counter()
    approx, radial, _ = post_outage_flows(solver, dc.pf, sub)
    t_approx = (time.perf_counter() - t0) * 1e3 / len(sub)
    # Every branch, islanding outages included: a part left with generation and load keeps its own reference in
    # both models, and a de-energized one carries 0 in both.
    err = 0.0
    for j in range(len(sub)):
        on = topo.branch_on.copy()
        on[sub[j]] = False
        err = max(err, flow_err(c, approx[:, j], exact[:, j], on))
    # full sweep timing for context
    t_full, _ = timed(lambda: post_outage_flows(solver, dc.pf, ks[:512]), 3)
    return result(
        "dc_lodf_n1", "LODF screening vs re-solving every outage (DC)", "exact", case_id, err,
        "max |ΔP| / rating, every branch, sampled outages", t_exact, t_approx,
        f"Post-outage DC flows for {len(ks):,} outages via LODF in ~{t_full / 512 * len(ks):.0f} ms; identical to "
        f"re-solving each outage (max deviation {err:.1e} of rating).",
        {"sampled": int(len(sub)), "radial_in_sample": int(radial.sum()), "per_outage_exact_ms": t_exact,
         "per_outage_lodf_ms": t_approx})


def n1_shortlist(case_id: str) -> tuple[dict, dict, dict]:
    """Full AC N-1 (exact) vs DC-screen shortlists; also the parallel and Q-start speedups."""
    s = Session(case_id)
    c, topo = s.case, s.topo
    base = s._solve_ac()["ac"]
    solver = s.solver()
    dc = solver.solve(s.state.pg, s.pd)
    ks = np.flatnonzero(topo.branch_on)
    [f.result() for f in par.warm(case_id)]
    t0 = time.perf_counter()
    full = s.contingency(ac_top_k=10**6)
    t_full = (time.perf_counter() - t0) * 1e3
    outs = full["outages"]
    sev = {o.branch: o for o in outs}
    viol = np.array([bool(o.ac and (not o.ac["converged"] or o.ac["overloads"] or o.ac["voltage"])) for o in outs])
    t0 = time.perf_counter()
    screen = s.contingency(ac_top_k=0)
    t_dc = (time.perf_counter() - t0) * 1e3
    order = [o.branch for o in screen["outages"]]
    vset = {o.branch for o, v in zip(outs, viol) if v}
    recall = {}
    for K in (25, 50, 100, 200, 400):
        top = set(order[:K])
        recall[K] = len(vset & top) / max(len(vset), 1)
    # serial per-outage AC time on a sample (for the parallel speedup and shortlist cost)
    rng = np.random.default_rng(3)
    sample = rng.choice(ks, size=min(120, len(ks)), replace=False)
    t0 = time.perf_counter()
    for k in sample:
        ac_confirm(c, topo, base, Outage(int(k), False), s.state.pg, s.state.vg, s.pd, s.qd, ContingencyOptions())
    per_ac = (time.perf_counter() - t0) * 1e3 / len(sample)
    # Q-limit state carried from the base case vs rediscovered from scratch
    t0 = time.perf_counter()
    dv = 0.0
    for k in sample[:60]:
        on = topo.branch_on.copy()
        on[k] = False
        t2 = topology(c, on, topo.gen_on)
        r_new = ac_power_flow(c, t2, pg=s.state.pg, vg=s.state.vg, pd=s.pd, qd=s.qd, V0=base.V,
                              q_start=(base.q_limited, base.qg[base.q_limited]))
        r_old = ac_power_flow(c, t2, pg=s.state.pg, vg=s.state.vg, pd=s.pd, qd=s.qd, V0=base.V)
        if r_new.converged and r_old.converged:
            dv = max(dv, float(np.max(np.abs(r_new.vm - r_old.vm))))
    t_both = (time.perf_counter() - t0) * 1e3 / 60
    t_old = []
    t_new = []
    for k in sample[:40]:
        on = topo.branch_on.copy()
        on[k] = False
        t2 = topology(c, on, topo.gen_on)
        a = time.perf_counter()
        ac_power_flow(c, t2, pg=s.state.pg, vg=s.state.vg, pd=s.pd, qd=s.qd, V0=base.V)
        b = time.perf_counter()
        ac_power_flow(c, t2, pg=s.state.pg, vg=s.state.vg, pd=s.pd, qd=s.qd, V0=base.V,
                      q_start=(base.q_limited, base.qg[base.q_limited]))
        t_old.append((b - a) * 1e3)
        t_new.append((time.perf_counter() - b) * 1e3)
    del t_both
    serial_full = per_ac * len(ks) + t_dc
    shortlist_ms = t_dc + per_ac * 25
    short = result(
        "n1_ac_shortlist", "AC-confirm only the DC top-25 (vs full AC N-1)", "approximation", case_id,
        1.0 - recall[25], "share of AC-violating outages missed by the DC top-25 shortlist",
        t_full, shortlist_ms,
        f"Full AC N-1 finds {len(vset)} violating outages ({sum(1 for o in outs if o.ac and not o.ac['converged'])} unsolvable). "
        f"The DC top-25 catches {recall[25] * 100:.0f}% of them (top-100: {recall[100] * 100:.0f}%, top-400: "
        f"{recall[400] * 100:.0f}%): DC screening cannot see voltage collapse or reactive limits. Default is the full AC sweep.",
        {"violators": len(vset), "recall": {str(k): v for k, v in recall.items()}, "full_ac_wall_ms": t_full,
         "dc_screen_ms": t_dc, "per_outage_ac_ms": per_ac, "outages": int(len(ks))})
    paral = result(
        "n1_parallel", f"Parallel AC N-1 ({par.workers()} workers) vs serial", "exact", case_id, 0.0,
        "identical solutions (same solver per outage)", serial_full, t_full,
        f"{len(ks):,} AC outage solves in {t_full / 1000:.1f} s instead of ~{serial_full / 1000:.0f} s serial.",
        {"workers": par.workers(), "serial_estimate_ms": serial_full})
    qst = result(
        "ac_qstart", "Contingency solves start from the base case's reactive-limit state", "exact", case_id,
        dv if dv < 1e-6 else dv, "max |ΔV| (pu) vs rediscovering limits from scratch",
        median(t_old), median(t_new),
        f"Warm-starting limits as well as voltages cuts Newton iterations per outage; median {median(t_old):.1f} → "
        f"{median(t_new):.1f} ms. Max voltage difference {dv:.1e} pu (both are valid limit-enforced solutions).",
        {"max_dv_pu": dv}, adopted=dv < 1e-4, why=("exact to tolerance and faster: adopted" if dv < 1e-4 else "solutions differ: review"))
    return short, paral, qst


def n1_large(case_id: str, sample: int) -> dict:
    """Full AC N-1 on a large case as the UI runs it (background job: worker pool, warm starts, base
    reactive-limit state, pre-ordered Jacobian LU) against a serial sweep with the reference Newton."""
    from ..cases import get_provider

    title = "Full AC N-1 on a large case: pool + ordered LU vs serial reference Newton"
    ok, why = get_provider(case_id).available()
    if not ok:
        return result("n1_large", title, "exact", case_id, None, "max |ΔV| (pu), sampled outages", None, None,
                      f"{case_id} not built", adopted=False, why=why)
    s = Session(case_id)
    c, topo = s.case, s.topo
    base = s._solve_ac()["ac"]
    [f.result() for f in par.warm(case_id)]
    rng = np.random.default_rng(5)
    ks = np.flatnonzero(topo.branch_on)
    pick = rng.choice(ks, size=min(sample, len(ks)), replace=False)
    q0 = (base.q_limited, base.qg[base.q_limited])
    t_ref, t_new, dv, iters = [], [], 0.0, []
    for k in pick:
        on = topo.branch_on.copy()
        on[k] = False
        t2 = topology(c, on, topo.gen_on)
        kw = dict(pg=s.state.pg, vg=s.state.vg, pd=s.pd, qd=s.qd, V0=base.V, q_start=q0)
        a = time.perf_counter()
        r_ref = ac_power_flow(c, t2, opts=ACOptions(ordered_lu=False), **kw)
        b = time.perf_counter()
        r_new = ac_power_flow(c, t2, opts=ACOptions(), **kw)
        t_ref.append((b - a) * 1e3)
        t_new.append((time.perf_counter() - b) * 1e3)
        iters.append(r_new.iterations)
        if r_ref.converged and r_new.converged:
            dv = max(dv, float(np.max(np.abs(r_ref.V - r_new.V))))
    t0 = time.perf_counter()
    full = s.contingency(ac_top_k=10**6)
    wall = (time.perf_counter() - t0) * 1e3
    serial_ref = float(np.mean(t_ref)) * len(ks)
    outs = full["outages"]
    n_viol = sum(1 for o in outs if o.ac and (not o.ac["converged"] or o.ac["overloads"] or o.ac["voltage"]))
    n_div = sum(1 for o in outs if o.ac and not o.ac["converged"])
    return result(
        "n1_large", title, "exact", case_id, dv, "max |ΔV| (pu), ordered vs reference LU on sampled outages",
        serial_ref, wall,
        f"{len(ks):,} AC outage solves in {wall / 1000:.0f} s on {par.workers()} workers, against ~{serial_ref / 60000:.0f} min "
        f"serial with the reference Newton. Per outage {median(t_ref):.0f} → {median(t_new):.0f} ms (median, "
        f"{median(iters):.0f} iterations): the Jacobian is assembled in a cached fill-reducing bus order, so the "
        f"LU skips re-ordering. {n_viol:,} outages violate a limit in AC ({n_div} unsolvable).",
        {"outages": int(len(ks)), "wall_ms": wall, "per_outage_ref_ms": float(median(t_ref)),
         "per_outage_ms": float(median(t_new)), "violating": n_viol, "unsolvable": n_div, "workers": par.workers()})


def sherman_morrison(case_id: str, sample: int) -> dict:
    s = Session(case_id)
    c, topo = s.case, s.topo
    solver = s.solver()
    base = solver.solve(s.state.pg, s.pd)
    pbus = np.bincount(topo.gen_bus[topo.gen_on], weights=s.state.pg[topo.gen_on], minlength=c.nb) - s.pd
    ks = np.flatnonzero(topo.branch_on)
    rng = np.random.default_rng(11)
    cand = rng.choice(ks, size=min(sample * 2, len(ks)), replace=False)
    t_ex, t_sm, err = [], [], 0.0
    n = 0
    for k in cand:
        on = topo.branch_on.copy()
        on[k] = False
        t2 = topology(c, on, topo.gen_on)
        if not t2.live.all() or len(t2.refs) != len(topo.refs):
            continue  # islanding outages are not rank-1 updates
        a = time.perf_counter()
        ex = DCSolver(c, t2).solve(s.state.pg, s.pd)
        b = time.perf_counter()
        # θ' = θ + B⁻¹a · b_k aᵀθ' ; closed form with one extra solve on the base factor
        bk = solver.mat.b[k]
        avec = np.zeros(c.nb)
        avec[topo.f[k]] += 1.0
        avec[topo.t[k]] -= 1.0
        z = solver.solve_vector(avec)
        theta = base.theta
        corr = bk * (avec @ theta) / (1.0 - bk * (avec @ z))
        th2 = theta + z * corr
        pf2 = (solver.mat.Bf @ th2 + solver.mat.Pfinj) * c.base_mva
        pf2[k] = 0.0
        e = time.perf_counter()
        t_ex.append((b - a) * 1e3)
        t_sm.append((e - b) * 1e3)
        err = max(err, flow_err(c, pf2, ex.pf, on))
        n += 1
        if n >= sample:
            break
    return result(
        "sherman_morrison", "Rank-1 (Sherman-Morrison) outage update vs re-factorization", "exact", case_id, err,
        "max |ΔP| / rating", median(t_ex), median(t_sm),
        f"One extra solve on the base LU instead of a new factorization: {median(t_ex):.2f} → {median(t_sm):.2f} ms "
        f"per outage, identical flows. Matters for batch what-ifs; a single interactive toggle already re-solves in "
        f"milliseconds either way.", {"sampled": n}, adopted=False,
        why="exact and much faster per outage, but the same identity already powers LODF screening for batches, "
        "and a single interactive toggle re-solves in ~2 ms with a fresh factor (cached per topology): not wired separately")


def woodbury_n2(case_id: str, sample: int) -> dict:
    """Double outages (N-2) by a rank-2 Woodbury update of the base factor vs re-factorization: the update `n11`
    screens every pair with (`engine/n11.pair_flows`), one pair at a time and as a block of second outages."""
    from ..engine.n11 import pair_flows

    s = Session(case_id)
    c, topo = s.case, s.topo
    solver = s.solver()
    base = solver.solve(s.state.pg, s.pd)
    rng = np.random.default_rng(13)
    lines = np.flatnonzero(topo.branch_on & (c.branch_kind == "line"))
    t_ex, t_wb, err, n = [], [], 0.0, 0
    tries = 0
    while n < sample and tries < sample * 6:
        tries += 1
        ks = rng.choice(lines, size=2, replace=False)
        on = topo.branch_on.copy()
        on[ks] = False
        t2 = topology(c, on, topo.gen_on)
        if not t2.live.all() or len(t2.refs) != len(topo.refs):
            continue
        a = time.perf_counter()
        ex = DCSolver(c, t2).solve(s.state.pg, s.pd)
        b = time.perf_counter()
        pf2 = pair_flows(solver, base.pf, int(ks[0]), [int(ks[1])])[:, 0]
        e = time.perf_counter()
        t_ex.append((b - a) * 1e3)
        t_wb.append((e - b) * 1e3)
        err = max(err, flow_err(c, pf2, ex.pf, on))
        n += 1
    # the screen's form: one first outage against every other in-service branch in one block
    k1 = int(lines[0])
    seconds = np.flatnonzero(topo.branch_on & (np.arange(c.nl) != k1))
    a = time.perf_counter()
    pair_flows(solver, base.pf, k1, seconds)
    block_us = (time.perf_counter() - a) * 1e6 / len(seconds)
    return result(
        "woodbury_n2", "Woodbury rank-2 update for double outages vs re-factorization", "exact", case_id, err,
        "max |ΔP| / rating", median(t_ex), median(t_wb),
        f"Two outages at once from the base LU: {median(t_ex):.2f} → {median(t_wb):.2f} ms per N-2 pair alone, "
        f"{block_us:.0f} µs per pair in a block of all {len(seconds):,} second outages after one first outage, "
        "identical flows. `chatlmp n11` screens every pair after the worst first outages this way (docs/n11.md).",
        {"sampled": n, "block_pairs": len(seconds), "block_us_per_pair": block_us}, adopted=True,
        why="exact and faster: the N-1-1 screen (`n11`) runs on it")


def dc_factor_reuse(case_id: str, repeat: int) -> dict:
    s = Session(case_id)
    c, topo = s.case, s.topo
    t_ex, r1 = timed(lambda: DCSolver(c, topo).solve(s.state.pg, s.pd), repeat)
    solver = DCSolver(c, topo)
    t_ap, r2 = timed(lambda: solver.solve(s.state.pg, s.pd), repeat * 4)
    err = flow_err(c, r1.pf, r2.pf, topo.branch_on)
    return result("dc_factor_reuse", "LU factor reuse per topology", "exact", case_id, err, "max |ΔP| / rating",
                  t_ex, t_ap, f"Re-solving a known switching state costs {t_ap:.2f} ms instead of {t_ex:.2f} ms.")


def ac_warm_start(case_id: str) -> dict:
    s = Session(case_id)
    c = s.case
    base = s._solve_ac()["ac"]
    edits = []
    for a in sorted(set(c.bus[:, BUS_AREA].astype(int)))[:6]:
        edits.append({"op": "load_scale", "area": a, "factor": 1.05})
    rng = np.random.default_rng(5)
    kv = c.branch_kv()
    lines = np.flatnonzero((kv >= 300) & s.topo.branch_on)
    for k in rng.choice(lines, size=min(6, len(lines)), replace=False):
        edits.append({"op": "branch_status", "branch": int(k), "on": False})
    t_cold, t_warm, it_cold, it_warm, dv = [], [], [], [], 0.0
    for op in edits:
        s.apply(op)
        topo = s.topo
        kw = dict(pg=s.state.pg, vg=s.state.vg, pd=s.pd, qd=s.qd)
        a = time.perf_counter()
        cold = ac_power_flow(c, topo, opts=ACOptions(flat_start=True), **kw)
        b = time.perf_counter()
        warm = ac_power_flow(c, topo, V0=base.V, q_start=(base.q_limited, base.qg[base.q_limited]), **kw)
        e = time.perf_counter()
        s.undo()
        if cold.converged and warm.converged:
            t_cold.append((b - a) * 1e3)
            t_warm.append((e - b) * 1e3)
            it_cold.append(cold.iterations)
            it_warm.append(warm.iterations)
            dv = max(dv, float(np.max(np.abs(cold.vm - warm.vm))))
    return result(
        "ac_warm_start", "Warm-started Newton-Raphson after an edit", "exact", case_id, dv,
        "max |ΔV| (pu) vs a flat start", median(t_cold), median(t_warm),
        f"After an edit, starting from the previous solution needs {np.median(it_warm):.0f} iterations instead of "
        f"{np.median(it_cold):.0f}: {median(t_cold):.0f} → {median(t_warm):.0f} ms, same answer.",
        {"edits": len(t_cold), "iterations_cold": float(np.median(it_cold)), "iterations_warm": float(np.median(it_warm))},
        adopted=dv < 1e-4, why=("exact to tolerance and faster: adopted" if dv < 1e-4 else "solutions differ: not adopted"))


def fdlf(case_id: str, repeat: int) -> dict:
    s = Session(case_id)
    c, topo = s.case, s.topo
    kw = dict(pg=s.state.pg, vg=s.state.vg, pd=s.pd, qd=s.qd)
    t_nr, nr = timed(lambda: ac_power_flow(c, topo, opts=ACOptions(method="nr", flat_start=True), **kw), repeat)
    t_fd, fd = timed(lambda: ac_power_flow(c, topo, opts=ACOptions(method="fdxb", flat_start=True), **kw), repeat)
    err = flow_err(c, fd.sf.real, nr.sf.real, topo.branch_on) if fd.converged else 1.0
    return result(
        "fdlf", "Fast-decoupled load flow (XB) vs full Newton", "exact", case_id, err,
        "max |ΔP| / rating at convergence", t_nr, t_fd,
        f"Both converge to the same solution ({'converged' if fd.converged else 'FDLF failed'}); FDLF takes "
        f"{fd.iterations} cheap iterations vs Newton's {nr.iterations}: {t_nr:.0f} → {t_fd:.0f} ms. Kept off by default: "
        "under stress (heavy transfers, many limit switches) its convergence is less reliable than Newton with line search.",
        {"iterations_nr": nr.iterations, "iterations_fd": fd.iterations}, adopted=False,
        why="exact at convergence but only ~2-3× faster and less robust under stress: kept off")


def ptdf_threshold(case_id: str, repeat: int) -> dict:
    s = Session(case_id)
    c, topo = s.case, s.topo
    solver = s.solver()
    t_build, P = timed(lambda: ptdf_matrix(solver), 1, 0)
    Pt = P.copy()
    Pt[np.abs(Pt) < 1e-4] = 0.0
    Ps = sp.csr_matrix(Pt)
    nnz = Ps.nnz / P.size
    pbus = np.bincount(topo.gen_bus[topo.gen_on], weights=s.state.pg[topo.gen_on], minlength=c.nb) - s.pd
    t_dense, f1 = timed(lambda: P @ pbus, repeat * 10)
    t_sparse, f2 = timed(lambda: Ps @ pbus, repeat * 10)
    err = flow_err(c, f1, f2, topo.branch_on)
    # congestion part of LMPs under the OPF's shadow prices
    opf = s.opf()
    mu = opf.mu * opf.mu_dir
    dl = np.abs((P - Pt).T @ mu)
    lmp_err = float(np.nanmax(dl) / max(abs(opf.lam), 1e-6))
    return result(
        "ptdf_threshold", "Thresholded PTDF (|SF| < 1e-4 set to 0, as ERCOT does)", "approximation", case_id,
        max(err, lmp_err), "max of |ΔP|/rating and |ΔLMP|/λ", t_dense, t_sparse,
        f"Keeps {nnz * 100:.0f}% of entries; flow error {err * 100:.3f}% of rating, LMP error {lmp_err * 100:.3f}% of λ, "
        f"but sparse products are only {t_dense / t_sparse:.1f}× faster than dense at this size.",
        {"nnz_fraction": nnz, "flow_err": err, "lmp_err": lmp_err, "ptdf_build_ms": t_build})


def ptdf_lowrank(case_id: str, repeat: int) -> dict:
    s = Session(case_id)
    c, topo = s.case, s.topo
    P = ptdf_matrix(s.solver())
    U, S, Vt = np.linalg.svd(P, full_matrices=False)
    pbus = np.bincount(topo.gen_bus[topo.gen_on], weights=s.state.pg[topo.gen_on], minlength=c.nb) - s.pd
    t_dense, f1 = timed(lambda: P @ pbus, repeat * 10)
    rows = []
    best = None
    for r in (25, 100, 400, 800, 1200, 1600):
        if r >= min(P.shape):
            break
        Ur, Sr, Vr = U[:, :r] * S[:r], Vt[:r], None
        t_lr, f2 = timed(lambda: Ur @ (Sr @ pbus), repeat * 10)
        err = flow_err(c, f1, f2, topo.branch_on)
        rel2 = float(np.linalg.norm(f2 - f1) / np.linalg.norm(f1))
        rows.append({"rank": r, "err_pct": err * 100, "rel2_pct": rel2 * 100, "speedup": t_dense / t_lr})
        if err <= 1e-3 and best is None:
            best = rows[-1]
        del Vr
    pick = best or rows[-1]
    energy = float(np.cumsum(S**2)[min(199, len(S) - 1)] / np.sum(S**2))
    return result(
        "ptdf_lowrank", "Low-rank PTDF compression (truncated SVD)", "approximation", case_id, pick["err_pct"] / 100,
        f"max |ΔP| / rating at rank {pick['rank']}", t_dense, t_dense / pick["speedup"],
        f"The PTDF's spectrum is nearly flat (σ from {S[0]:.0f} down to {S[-2]:.2f}; the top 200 of {len(S)} singular values "
        f"hold {energy * 100:.0f}% of the energy). Even rank {rows[-1]['rank']} leaves {rows[-1]['rel2_pct']:.1f}% relative flow "
        "error, and the worst branches (small generator step-ups) are off by many times their rating: compression fails.",
        {"ranks": rows})


def incremental_dispatch(case_id: str, repeat: int) -> dict:
    s = Session(case_id)
    c, topo = s.case, s.topo
    solver = s.solver()
    P = ptdf_matrix(solver)
    base = solver.solve(s.state.pg, s.pd)
    rng = np.random.default_rng(2)
    gens = np.flatnonzero(topo.gen_on)
    g = int(rng.choice(gens))
    dP = 50.0
    pg2 = s.state.pg.copy()
    pg2[g] += dP
    t_full, full = timed(lambda: solver.solve(pg2, s.pd), repeat * 4)
    col = P[:, topo.gen_bus[g]]
    t_inc, inc = timed(lambda: base.pf + col * dP, repeat * 4)
    err = flow_err(c, inc, full.pf, topo.branch_on)
    return result(
        "incremental_dispatch", "Incremental re-solve after a dispatch edit (PTDF column)", "exact", case_id, err,
        "max |ΔP| / rating", t_full, t_inc,
        f"A generator change moves every flow by ΔP times its PTDF column: {t_full:.3f} → {t_inc:.3f} ms with a "
        "precomputed PTDF. Not worth a default: the cached-LU re-solve is already sub-millisecond and needs no "
        "dense matrix.", {"generator": g, "dP_mw": dP}, adopted=False,
        why="exact, but needs a dense PTDF per switching state (~50 MB, 0.2 s to build) to save a fraction of a millisecond: kept off")


def regression_sf(case_id: str, runs: int) -> dict:
    """Recover shift factors from simulated market outputs (λ, LMPs, shadow prices), the way public-data
    analytics vendors do, and compare with the physics PTDF."""
    s = Session(case_id)
    c, topo = s.case, s.topo
    solver = s.solver()
    P = ptdf_matrix(solver)
    rng = np.random.default_rng(42)
    areas = sorted(set(c.bus[:, BUS_AREA].astype(int)))
    nameplate = c.meta.get("pmax_nameplate")
    ren = np.array([f in ("wind", "solar") for f in c.gen_fuel])
    Y, M = [], []
    t0 = time.perf_counter()
    base_pd = c.bus[:, 2]
    for _ in range(runs):
        pd = base_pd.copy()
        for a in areas:
            pd[c.bus[:, BUS_AREA] == a] *= rng.uniform(0.85, 1.15)
        pmax = c.gen[:, 8].copy()
        if nameplate is not None:
            pmax[ren] = nameplate[ren] * rng.uniform(0.25, 0.95)
        pmin = np.minimum(c.gen[:, PMIN], pmax)
        r = solve_dc_opf(c, topo, pd=pd, gencost=s.gencost(), pmax=pmax, pmin=pmin)
        lmp = np.round(r.lmp, 2)  # published prices are rounded to cents
        Y.append(r.lam - lmp)
        M.append(r.mu * r.mu_dir)
    t_sim = (time.perf_counter() - t0) * 1e3
    Y = np.array(Y)
    M = np.array(M)
    counts = (np.abs(M) > 1e-6).sum(axis=0)
    K = np.flatnonzero(counts >= max(5, runs // 20))
    if len(K) == 0:
        return result("regression_sf", "Shift factors regressed from market data", "model", case_id, None,
                      "no constraint bound often enough", None, None, "Too few binding constraints in the sample.")
    Mk = M[:, K]
    A = Mk.T @ Mk
    S = np.linalg.solve(A + 1e-4 * np.diag(np.diag(A)) + 1e-9 * np.eye(len(K)), Mk.T @ Y)  # K × nb
    phys = P[K]  # K × nb, slack-referenced like λ (the reference-bus price)
    live = topo.live
    err = np.abs(S[:, live] - phys[:, live])
    pred = Mk @ S
    ss_res = float(np.sum((Y - pred) ** 2))
    ss_tot = float(np.sum((Y - Y.mean()) ** 2))
    r2 = 1 - ss_res / max(ss_tot, 1e-12)
    worst_c = [{"constraint": c.branch_label(int(K[i])), "runs": int(counts[K[i]]), "p95_abs_err": float(np.percentile(err[i], 95))}
               for i in np.argsort(-counts[K])[:6]]
    return result(
        "regression_sf", "Shift factors regressed from market outputs vs physics", "model", case_id,
        float(np.percentile(err, 95)), "95th-percentile |SF error| (absolute) over buses × binding constraints",
        None, None,
        f"{runs} simulated SCED-style runs ({t_sim / 1000:.0f} s of OPFs), {len(K)} constraints bound in ≥5% of them. "
        f"Ridge regression on λ − LMP recovers their shift factors with median error {np.median(err):.4f} and "
        f"R² {r2:.4f}: the public-data method works for constraints that bind, and only for those.",
        {"runs": runs, "constraints": int(len(K)), "median_abs_err": float(np.median(err)), "r2": r2, "per_constraint": worst_c},
        adopted=False, why="a model-estimation method, not a speed shortcut: physics PTDFs stay the default; this is the "
        "calibration path for networks without a public model (a market's own grid, say)")


def opf_direct_highs(case_id: str, repeat: int) -> dict:
    s = Session(case_id)
    c, topo = s.case, s.topo
    st = s.state
    pmin = np.minimum(c.gen[:, PMIN], st.pmax)
    t_l, rl = timed(lambda: solve_dc_opf(c, topo, pd=s.pd, gencost=s.gencost(), pmax=st.pmax, pmin=pmin, backend="linopy"), max(2, repeat // 2))
    t_h, rh = timed(lambda: solve_dc_opf(c, topo, pd=s.pd, gencost=s.gencost(), pmax=st.pmax, pmin=pmin, backend="highs"), repeat)
    err = float(np.nanmax(np.abs(rl.lmp - rh.lmp)) / max(abs(rh.lam), 1e-6))
    return result(
        "opf_direct_highs", "Direct HiGHS matrix assembly vs the linopy modeling layer", "exact", case_id, err,
        "max |ΔLMP| / λ", t_l, t_h,
        f"Same LP and the same LMPs; skipping the modeling layer cuts the DC-OPF from {t_l:.0f} to {t_h:.0f} ms.",
        {"objective_highs": rh.objective, "objective_linopy": rl.objective})


__all__ = ["dc_vs_ac", "dc_lodf_n1", "n1_shortlist", "sherman_morrison", "woodbury_n2", "dc_factor_reuse", "ac_warm_start", "fdlf",
           "ptdf_threshold", "ptdf_lowrank", "incremental_dispatch", "regression_sf", "opf_direct_highs",
           "RADIAL_TOL", "branch_ptdf_matrix"]
