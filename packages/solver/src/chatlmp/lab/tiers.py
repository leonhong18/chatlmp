"""Confidence tiers for shift factors learned from market outputs, measured on a case's own DC physics as ground truth.

No case in this repository is learned from market outputs: the experiment measures, on a public case (Texas2k), the
error each tier label would stand for in a network estimated that way. Tiers:
- observed: regressed from λ − LMP for a (monitored element, contingency) pair that bound;
- calibrated: a physics model whose log-reactances were MAP-fitted to the observed rows;
- prior: uncalibrated physics, every reactance off by exp(N(0, 0.35²)).

Background: MAP calibration of log-reactances, and LODF(l,k) = SF_post(c,l|k) − SF_post(d,l|k).
"""
from __future__ import annotations

import time

import numpy as np
import scipy.sparse as sp

from ..engine.dcpf import DCSolver
from ..engine.network import make_bdc
from ..engine.opf import VIOLATION_PENALTY, _model_arrays, _solve_highs, solve_dc_opf
from ..engine.sensitivity import ptdf_matrix
from ..model.case import BR_X, BUS_AREA, PMIN
from ..session import Session
from .experiments import norm, result

TAU = 0.35  # prior σ of log-reactance (OSM length × typical Ω/km)
SE_MAX = 0.01  # observed rows need a regression standard error below this
NEAR_RADIAL = 1e-3  # outages with 1 − Φ[k,k] below this (near-islanding) are not contingencies here


def _ptdf(case, topo, x):
    case.branch[:, BR_X] = x
    return ptdf_matrix(DCSolver(case, topo))


def _lodf_col(P, f, t, k):
    """LODF[:, k] from a PTDF (−1 on k itself)."""
    col = (P[:, f[k]] - P[:, t[k]]) / (1.0 - (P[k, f[k]] - P[k, t[k]]))
    col[k] = -1.0
    return col


def _lodf(P, f, t, ls, ks):
    return np.column_stack([_lodf_col(P, f, t, k)[ls] for k in ks])


def _row(P, f, t, l, k):
    """Post-contingency SF row SF_post(·, l | k) = PTDF_l + LODF(l,k)·PTDF_k (k < 0: base case) and the
    post-contingency PTDF of every branch (callable on an index set)."""
    if k < 0:
        return P[l], lambda idx: P[idx]
    col = _lodf_col(P, f, t, k)
    return P[l] + col[l] * P[k], lambda idx: P[idx] + col[idx, None] * P[k]


def _market(c, topo, gencost, pd, pmax, pmin, G, off, F):
    """engine/opf.py's DC-OPF plus soft post-contingency rows G·θ ∈ ±F − off. Returns (λ − LMP, signed
    shadow prices of the base-case branch rows, of the contingency rows); λ − LMP = Σ SF·μ."""
    d = _model_arrays(c, topo, pd, gencost, pmax, pmin)
    A, R = d["A"], len(F)
    nr, nc = A.shape
    d["A"] = sp.vstack([sp.hstack([A, sp.coo_matrix((nr, 2 * R))]),
                        sp.hstack([G, sp.coo_matrix((R, nc - c.nb)), -sp.eye(R), sp.eye(R)])]).tocsc()
    d["cost"] = np.r_[d["cost"], np.full(2 * R, VIOLATION_PENALTY)]
    d["lb"], d["ub"] = np.r_[d["lb"], np.zeros(2 * R)], np.r_[d["ub"], np.full(2 * R, np.inf)]
    d["rl"], d["ru"] = np.r_[d["rl"], -F - off], np.r_[d["ru"], F - off]
    _, y, status, _ = _solve_highs(d)
    if str(status).lower() != "optimal":
        raise RuntimeError(f"market OPF {status}")
    nlive = len(d["live"])
    lmp = np.zeros(c.nb)
    lmp[d["live"]] = np.round(y[:nlive], 2)  # published prices are rounded to cents
    lam = lmp[topo.ref]
    mu_base = np.zeros(c.nl)
    mu_base[d["mon"]] = -y[nlive : nlive + d["nm"]]  # signed as mu·mu_dir in engine/opf.py
    return np.where(topo.live, lam - lmp, 0.0), mu_base, -y[nlive + d["nm"] :]


def _calibrate(cm, topo, f, t, xp, pairs, S_obs, sig, bm, n_free, iters):
    """MAP fit of log-reactance multipliers θ (prior N(0, TAU²)) so the model's rows match the observed
    rows up to a free constant per row (profiled out by centring over buses). Levenberg-Marquardt on the
    analytic Jacobian dSF_post(·,l|k)/dθ_j = Φ_post[l,j]·PTDF_post[j] − δ_lj·SF_post(·,l|k)."""
    nl = len(xp)

    def jac(P, idx):
        for (l, k), Sh, s in zip(pairs, S_obs, sig):
            S, Q = _row(P, f, t, l, k)
            J = Q(idx)[:, bm].T * (S[f[idx]] - S[t[idx]])
            J[:, idx == l] -= S[bm][:, None]
            yield J - J.mean(axis=0), (S[bm] - S[bm].mean()) - (Sh[bm] - Sh[bm].mean()), s

    def cost(P, th):
        rows = [_row(P, f, t, l, k)[0][bm] for l, k in pairs]
        return sum(np.sum((r - r.mean() - (Sh[bm] - Sh[bm].mean())) ** 2) / s**2
                   for r, Sh, s in zip(rows, S_obs, sig)) + np.sum(th**2) / TAU**2

    # Unknowns: the branches whose reactances move the observed rows most at the prior (their electrical
    # neighbourhood); the rest stay at the prior.
    P = _ptdf(cm, topo, xp)
    info = sum(np.sum(J**2, axis=0) / s**2 for J, _, s in jac(P, np.arange(nl)))
    idx = np.sort(np.argsort(-info)[: min(n_free, nl)])
    idx = idx[info[idx] > 0]
    th = np.zeros(len(idx))
    obj, damp, it = cost(P, th), 1e-3, 0
    obj0 = obj
    for it in range(1, iters + 1):
        H = np.eye(len(idx)) / TAU**2
        g = th / TAU**2
        for J, r, s in jac(P, idx):
            H += J.T @ J / s**2
            g += J.T @ r / s**2
        while damp < 1e8:
            step = np.linalg.solve(H + damp * np.diag(np.diag(H)), -g)
            x = xp.copy()
            x[idx] *= np.exp(th + step)
            P2 = _ptdf(cm, topo, x)
            o2 = cost(P2, th + step)
            if o2 < obj:
                break
            damp *= 4
        else:
            break
        done = obj - o2 < 1e-4 * obj
        th, P, obj, damp = th + step, P2, o2, damp / 3
        if done:
            break
    return P, {"free_branches": int(len(idx)), "iterations": it, "objective_prior": float(obj0),
               "objective_final": float(obj)}


def _stats(tier, group, err):
    err = np.abs(np.asarray(err, dtype=float).ravel())
    if not len(err):
        return {"tier": tier, "group": group, "count": 0, "median": None, "p90": None, "p95": None}
    return {"tier": tier, "group": group, "count": int(len(err)), "median": float(np.median(err)),
            "p90": float(np.percentile(err, 90)), "p95": float(np.percentile(err, 95))}


def sf_tiers(case_id: str = "texas2k", runs: int = 240, seed: int = 7, monitored: int = 15, per_monitored: int = 2,
             n_free: int = 600, iters: int = 12, other_outages: int = 300) -> dict:
    """Simulate SCED-style runs with post-contingency constraints, regress their shift factors (observed),
    calibrate a perturbed physics model to them (calibrated), and score both and the perturbed model
    (prior) against the case's true OTDF rows and LODFs."""
    t_all = time.perf_counter()
    s = Session(case_id)
    c, topo = s.case, s.topo
    f, t = topo.f, topo.t
    on = topo.branch_on
    P = ptdf_matrix(s.solver())
    rng = np.random.default_rng(seed)
    gencost = s.gencost()
    # --- contingency constraints: heavily used l under the outages k that move the most flow onto it
    pf0 = solve_dc_opf(c, topo, pd=s.pd, gencost=gencost).pf
    nl = c.nl
    phi_kk = P[np.arange(nl), f] - P[np.arange(nl), t]
    ok_k = on & (1.0 - phi_kk > NEAR_RADIAL)
    cand_l = np.flatnonzero(ok_k & (c.branch_kind == "line"))
    cand_l = cand_l[np.argsort(-np.abs(pf0[cand_l]) / norm(c, pf0)[cand_l])]
    pairs, units = [], []
    for l in cand_l:
        L = (P[l, f] - P[l, t]) / np.where(ok_k, 1.0 - phi_kk, 1.0)
        moved = np.where(ok_k, np.abs(L * pf0), 0.0)
        moved[l] = 0.0
        n = 0
        for k in np.argsort(-moved)[:20]:
            # Skip near-duplicate constraints (parallel circuits give identical rows): their shadow prices
            # are not separately identifiable, and a market would model them as one.
            u = P[l] + L[k] * P[k]
            u /= np.linalg.norm(u)
            if moved[k] <= 0 or (units and np.max(np.abs(np.array(units) @ u)) > 0.98):
                continue
            pairs.append((int(l), int(k)))
            units.append(u)
            n += 1
            if n == per_monitored:
                break
        if len(pairs) >= monitored * per_monitored:
            break
    R = len(pairs)
    m = make_bdc(c, topo)
    Lv = np.array([_lodf_col(P, f, t, k)[l] for l, k in pairs])
    ls, ks = np.array([p[0] for p in pairs]), np.array([p[1] for p in pairs])
    G = (c.base_mva * (m.Bf[ls] + sp.diags(Lv) @ m.Bf[ks])).tocoo()
    off = c.base_mva * (m.Pfinj[ls] + Lv * m.Pfinj[ks])
    post0 = pf0[ls] + Lv * pf0[ks]
    F = 0.95 * np.abs(post0)  # binds at the nominal dispatch, so a good share bind across scenarios
    # --- simulated market runs (load ±15% by area, wind 25-95% of nameplate), as in regression_sf
    areas = sorted(set(c.bus[:, BUS_AREA].astype(int)))
    nameplate = c.meta.get("pmax_nameplate")
    ren = np.array([fu in ("wind", "solar") for fu in c.gen_fuel])
    Y, Mb, Mc = [], [], []
    t0 = time.perf_counter()
    for _ in range(runs):
        pd = s.pd.copy()
        for a in areas:
            pd[c.bus[:, BUS_AREA] == a] *= rng.uniform(0.85, 1.15)
        pmax = c.gen[:, 8].copy()
        if nameplate is not None:
            pmax[ren] = nameplate[ren] * rng.uniform(0.25, 0.95)
        y, mb, mc = _market(c, topo, gencost, pd, pmax, np.minimum(c.gen[:, PMIN], pmax), G, off, F)
        Y.append(y)
        Mb.append(mb)
        Mc.append(mc)
    t_sim = (time.perf_counter() - t0) * 1e3
    Y = np.array(Y)
    M = np.hstack([np.array(Mb), np.array(Mc)])
    cons = [(l, -1) for l in range(nl)] + pairs
    # --- observed tier: regression of λ − LMP on signed shadow prices
    # Every published shadow price enters the regression (omitting a binding constraint biases the rest);
    # only rows that bound often enough are kept as observed.
    counts = (np.abs(M) > 1e-6).sum(axis=0)
    B = np.flatnonzero(counts > 0)
    # Plain least squares, no intercept: co-binding shadow prices are strongly collinear, and regression_sf's
    # 1e-4 ridge biases rows here by up to ~0.1.
    Mk = M[:, B]
    S_all = np.linalg.lstsq(Mk, Y, rcond=None)[0]
    # per-row standard error, the calibration's noise model (floored)
    res = Y - Mk @ S_all
    s2 = float(np.sum(res**2) / max(Y.size - len(B) * c.nb, 1))
    se = np.sqrt(s2 * np.diag(np.linalg.pinv(Mk.T @ Mk)))
    # observed = bound often enough and identified (co-binding constraints can be confounded)
    keep_rows = (counts[B] >= max(5, runs // 20)) & (se < SE_MAX)
    S_obs = S_all[keep_rows]
    sig = np.maximum(se[keep_rows], 1e-3)
    obs = [cons[i] for i in B[keep_rows]]
    obs_ctg = [p for p in obs if p[1] >= 0]
    if not obs_ctg:
        return result("sf_tiers", "Shift-factor confidence tiers: observed vs calibrated vs prior", "model", case_id, None,
                      "no contingency constraint bound often enough", None, None, "Too few binding contingency constraints.")
    truth = np.array([_row(P, f, t, l, k)[0] for l, k in obs])
    bm = topo.live.copy()
    bm[topo.refs] = False
    # --- prior tier: every reactance off by exp(N(0, TAU²))
    x_true = c.branch[:, BR_X].copy()
    xp = x_true * np.exp(rng.normal(0.0, TAU, nl))
    cm = c.copy()
    P_pr = _ptdf(cm, topo, xp)
    # --- calibrated tier
    t0 = time.perf_counter()
    P_cal, cal = _calibrate(cm, topo, f, t, xp, obs, S_obs, sig, bm, n_free, iters)
    t_cal = (time.perf_counter() - t0) * 1e3
    tiers = []
    rows = {"observed": S_obs, "calibrated": np.array([_row(P_cal, f, t, l, k)[0] for l, k in obs]),
            "prior": np.array([_row(P_pr, f, t, l, k)[0] for l, k in obs])}
    for name, Sx in rows.items():
        tiers.append({"metric": "SF", **_stats(name, "observed rows", (Sx - truth)[:, bm])})
    # --- LODF errors by pair group, |LODF_true| > 0.05
    lt = np.array([_lodf_col(P, f, t, k)[l] for l, k in obs_ctg])
    keep = np.abs(lt) > 0.05
    oi = [obs.index(p) for p in obs_ctg]
    ident = np.array([S_obs[i, f[k]] - S_obs[i, t[k]] for i, (_, k) in zip(oi, obs_ctg)])
    groups = [("observed pairs", "observed", ident[keep] - lt[keep])]
    for name, Px in (("calibrated", P_cal), ("prior", P_pr)):
        groups.append(("observed pairs", name, np.array([_lodf_col(Px, f, t, k)[l] for l, k in obs_ctg])[keep] - lt[keep]))
    E = sorted({l for l, _ in obs} | {k for _, k in obs_ctg})
    Ek = [k for k in E if ok_k[k]]
    Ein = np.zeros(nl, dtype=bool)
    Ein[E] = True
    obs_set = set(obs_ctg)
    both = np.array([[l != k and on[l] and (l, k) not in obs_set for k in Ek] for l in E])
    others = rng.choice(np.flatnonzero(ok_k & ~Ein), size=min(other_outages, int((ok_k & ~Ein).sum())), replace=False)
    lall = np.flatnonzero(on)
    other_mask = lall[:, None] != others[None, :]
    LT_b, LT_o = _lodf(P, f, t, E, Ek), _lodf(P, f, t, lall, others)
    mb_, mo_ = both & (np.abs(LT_b) > 0.05), other_mask & (np.abs(LT_o) > 0.05)
    for name, Px in (("calibrated", P_cal), ("prior", P_pr)):
        groups.append(("both elements observed", name, (_lodf(Px, f, t, E, Ek) - LT_b)[mb_]))
    for name, Px in (("calibrated", P_cal), ("prior", P_pr)):
        groups.append(("all other pairs", name, (_lodf(Px, f, t, lall, others) - LT_o)[mo_]))
    for group, name, e in groups:
        tiers.append({"metric": "LODF", **_stats(name, group, e)})

    def get(metric, group, tier, q="p90"):
        v = next(x[q] for x in tiers if x["metric"] == metric and x["group"] == group and x["tier"] == tier)
        return "—" if v is None else f"{v:.2g}"

    err = next(x["p90"] for x in tiers if x["group"] == "both elements observed" and x["tier"] == "calibrated")
    t_total = (time.perf_counter() - t_all) * 1e3
    summary = (
        f"{runs} simulated SCED-style runs with {R} post-contingency constraints; {len(obs_ctg)} of them and "
        f"{len(obs) - len(obs_ctg)} base-case limits bound in ≥5% of runs with a regression standard error below "
        f"{SE_MAX}. LODF error, 90th percentile over pairs "
        f"with |LODF| > 0.05: observed pairs {get('LODF', 'observed pairs', 'observed')} read from regressed rows "
        f"through SF(c) − SF(d) (prior model {get('LODF', 'observed pairs', 'prior')}); pairs whose elements both "
        f"appear in an observed constraint {get('LODF', 'both elements observed', 'prior')} prior → {err:.2g} "
        f"calibrated; all other pairs {get('LODF', 'all other pairs', 'prior')} → "
        f"{get('LODF', 'all other pairs', 'calibrated')}. Regressed shift-factor rows are off by "
        f"{get('SF', 'observed rows', 'observed', 'p95')} (95th percentile over buses), the prior model's by "
        f"{get('SF', 'observed rows', 'prior', 'p95')}. Calibration fits the log-reactances of the "
        f"{cal['free_branches']} branches that move the observed rows most ({cal['iterations']} Levenberg-Marquardt "
        f"steps, analytic Jacobian, {t_cal / 1000:.1f} s) and leaves the rest at the prior, so it helps most near "
        "binding constraints. The only market noise simulated is cent rounding, so the observed tier is a best case; "
        "the regression must include every published shadow price (dropping rarely binding ones biases the rest).")
    return result(
        "sf_tiers", "Shift-factor confidence tiers: observed vs calibrated vs prior", "model", case_id, err,
        "90th-percentile |LODF error|, calibrated model, pairs whose elements both appear in observed constraints "
        "(|LODF| > 0.05)", None, None, summary,
        {"runs": runs, "pairs": R, "observed_constraints": len(obs), "observed_pairs": len(obs_ctg),
         "elements_observed": len(E), "other_outages_sampled": int(len(others)), "calibration": cal,
         "sim_ms": t_sim, "calibration_ms": t_cal, "total_ms": t_total, "tiers": tiers},
        adopted=False, why="a confidence measurement for market-learned sensitivities, not a speed shortcut: it sets "
        "the error each tier label stands for")
