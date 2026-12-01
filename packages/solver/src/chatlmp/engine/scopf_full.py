"""The full SCOPF formulation by brute force: the yardstick for `scopf.py`'s constraint generation.

Every contingency gets its own copy of the network, built from scratch (its own Bbus and Bf, no LODF, no PTDF):

    base block   Σ_{g at b} p_g − base·(Bbus θ₀)_b = Pd_b + Gs_b + base·Pbusinj_b        every live bus b
                 ±W_e (base·Bf θ₀ + base·Pfinj) − σ_e ≤ F_e                              every element, both ways
    block c      the same with the post-contingency matrices, for every bus that stays live (a part with both
                 generation and load) except each live part's reference (which picks up lost load and generation),
                 and every element there

with the same units, costs, reserves and violation slacks as the constraint-generation LP. Nothing is generated
lazily: every (element, contingency, direction) row is in the LP. LMP_b is the sum of bus b's balance duals over
all blocks (load enters every block's balance at b). It is O(contingencies × (buses + elements)) rows, so it is
for validation on chosen contingency sets, not for production.
"""
from __future__ import annotations

import time

import numpy as np
import scipy.sparse as sp

from ..model.case import GS, Case
from .network import Topology, make_bdc, topology
from .scopf import LP, ScopfOptions, _lost_after, build_inputs, contingency_set, monitored_set, penalty_for


def solve_full(case: Case, topo: Topology, pd: np.ndarray, gencost: np.ndarray, pmax=None, pmin=None,
               opts: ScopfOptions | None = None, ctg_ids: np.ndarray | None = None, method: str = "ipm") -> dict:
    """Solve the full formulation over contingencies `ctg_ids` (indices into `contingency_set`; default all).
    `method`: HiGHS "ipm" (with crossover to a vertex, so the duals are basic like the simplex's) or "simplex"."""
    from .opf import OPFError

    opts = opts or ScopfOptions()
    t0 = time.perf_counter()
    inp = build_inputs(case, topo, pd, gencost, pmax, pmin, opts.segments, opts.reserves, opts.as_requirement)
    mon = monitored_set(case, topo, opts)
    ctgs = contingency_set(case, topo, opts)
    ns = len(ctgs.single)
    ids = np.arange(ctgs.n) if ctg_ids is None else np.asarray(ctg_ids, int)
    lp = LP(case, topo, inp, balance=False)
    nb, base = case.nb, case.base_mva
    gens = inp.gens
    n = len(gens)
    blocks = []

    def block(on: np.ndarray, lost: np.ndarray, tripped: np.ndarray, refs: np.ndarray, c: int):
        t = topology(case, on, topo.gen_on)
        m = make_bdc(case, t)
        th = lp.add_cols(np.zeros(nb), np.full(nb, -np.inf), np.full(nb, np.inf))
        keep = topo.live & ~lost
        fixed = ~keep
        fixed[refs] = True
        lp.h.changeColsBounds(int(fixed.sum()), th[fixed].astype(np.int32), np.zeros(int(fixed.sum())),
                              np.zeros(int(fixed.sum())))
        bal = np.flatnonzero(keep & ~np.isin(np.arange(nb), refs) if c >= 0 else topo.live)
        # Σ p − base·Bbus θ = Pd + Gs + base·Pbusinj at the balanced buses
        g_ok = np.ones(n, bool)
        g_ok[np.isin(gens, tripped)] = False
        g_ok &= keep[topo.gen_bus[gens]]
        row_of = np.full(nb, -1)
        row_of[bal] = np.arange(len(bal))
        gi = np.flatnonzero(g_ok & (row_of[topo.gen_bus[gens]] >= 0))
        Cg = sp.csr_matrix((np.ones(len(gi)), (row_of[topo.gen_bus[gens[gi]]], gi)), shape=(len(bal), lp.ncol))
        Bb = (-base * m.Bbus[bal]).tocoo()
        Bpart = sp.csr_matrix((Bb.data, (Bb.row, th[Bb.col])), shape=(len(bal), lp.ncol))
        rhs = pd[bal] + case.bus[bal, GS] + base * m.Pbusinj[bal]
        brow = lp.add_rows_csr(rhs, rhs, Cg + Bpart)
        # element rows, both directions
        live_br = (on & ~(lost[topo.f] | lost[topo.t])).astype(float)
        Wl = mon.W @ sp.diags(live_br)
        use = np.flatnonzero(np.asarray(abs(Wl).sum(axis=1)).ravel() > 0)
        const = base * np.asarray(Wl[use] @ m.Pfinj).ravel()
        lim = (mon.limit if c < 0 else mon.limit_ctg)[use]
        sig = []
        for e in use:
            key = (int(e), c < 0) if opts.slack == "element" else (int(e), c)
            sig.append(lp.slack(key, penalty_for(c < 0, float(mon.kv[e]), opts.penalty)))
        WB = (base * (Wl[use] @ m.Bf)).tocoo()
        Fexpr = sp.csr_matrix((WB.data, (WB.row, th[WB.col])), shape=(len(use), lp.ncol))
        S = sp.csr_matrix((np.ones(len(use)), (np.arange(len(use)), sig)), shape=(len(use), lp.ncol))
        up = lp.add_rows_csr(np.full(len(use), -np.inf), lim - const, Fexpr - S)
        dn = lp.add_rows_csr(np.full(len(use), -np.inf), lim + const, -Fexpr - S)
        blocks.append({"ctg": c, "bal": bal, "brow": brow, "use": use, "up": up, "dn": dn})

    block(topo.branch_on.copy(), np.zeros(nb, bool), np.array([], int), topo.refs, -1)
    for c in ids:
        if c < ns:
            C, tripped = np.array([ctgs.single[c]]), np.array([], int)
        else:
            mc = ctgs.multi[c - ns]
            C, tripped = np.array(mc.branches, int), np.array(mc.gens, int)
        on = topo.branch_on.copy()
        on[C] = False
        t2 = topology(case, on, topo.gen_on)
        # what stays live, and each live part's reference (it picks up lost load and generation), as topology() has it
        block(on, _lost_after(topo, t2), tripped, t2.refs, int(c))
    t1 = time.perf_counter()
    lp.h.setOptionValue("presolve", "on")
    lp.h.setOptionValue("solver", method)
    if method == "ipm":
        lp.h.setOptionValue("run_crossover", "on")
    status, x, y, obj = lp.solve()
    t2_ = time.perf_counter()
    if status.lower() != "optimal":
        raise OPFError(f"full SCOPF {status}")
    lmp = np.zeros(nb)
    for b in blocks:
        lmp[b["bal"]] += y[b["brow"]]
    lmp[~topo.live] = np.nan
    pg = np.zeros(case.ng)
    pg[gens] = x[:n]
    if opts.reference == "load":
        w = np.clip(pd, 0, None) * topo.live
        lam = float(np.dot(w, np.nan_to_num(lmp)) / w.sum())
    else:
        lam = float(lmp[topo.ref])
    mu = {}
    for b in blocks:
        for j, e in enumerate(b["use"]):
            v = -float(y[b["up"][j]]) + float(y[b["dn"][j]])
            if abs(v) > 1e-7:
                mu[(int(e), b["ctg"])] = v
    return {"status": status, "objective": obj + inp.const, "pg": pg, "lmp": lmp, "lam": lam, "mu": mu,
            "rows": lp.nrow, "cols": lp.ncol, "build_ms": (t1 - t0) * 1e3, "solve_ms": (t2_ - t1) * 1e3}


__all__ = ["solve_full"]
