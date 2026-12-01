"""AC power flow: full Newton-Raphson (polar) and fast-decoupled (XB), with generator reactive limits.

Conventions follow MATPOWER (newtonpf / fdpf / pfsoln) so results can be checked against MATPOWER and
pandapower. Every solve returns convergence diagnostics: the mismatch history, the worst buses, the
reactive-limit switching that happened and any reference unit left beyond its reactive limits.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field

import numpy as np
import scipy.sparse as sp
import scipy.sparse.linalg as spla

from ..model.case import (
    BR_B,
    BR_R,
    BR_X,
    GEN_BUS,
    PD,
    PG,
    QD,
    QG,
    QMAX,
    QMIN,
    RATE_A,
    SHIFT,
    TAP,
    VA,
    VG,
    VM,
    Case,
)
from .network import Topology, bus_injections, bus_types, make_ybus


@dataclass
class ACOptions:
    method: str = "nr"  # "nr" | "fdxb"
    tol: float = 1e-8  # p.u. max mismatch
    max_iter: int = 30
    enforce_q_limits: bool = True
    flat_start: bool = False
    ordered_lu: bool = True  # pre-ordered interleaved Jacobian (exact); False re-orders at every step
    max_rounds: int = 20  # reactive-limit rounds (solve, switch); a set still changing after the last is not converged


@dataclass
class ACResult:
    converged: bool
    vm: np.ndarray
    va: np.ndarray  # degrees
    pg: np.ndarray  # MW
    qg: np.ndarray  # MVAr
    sf: np.ndarray  # MVA complex, from end
    st: np.ndarray  # MVA complex, to end
    loading: np.ndarray  # % of RATE_A using max(|Sf|, |St|)
    iterations: int
    history: list = field(default_factory=list)  # per-iteration {"p": MW, "q": MVAr, "bus": idx}
    q_limited: list = field(default_factory=list)  # generator indices pinned at a Q limit
    timings: dict = field(default_factory=dict)
    message: str = ""
    V: np.ndarray | None = None
    engine: str = "kernel"  # "kernel" | "pypsa" (pypsa_model/solve.py)
    # the reference units outside their reactive limits (`ref_q_excess`), on a converged solve with limits on: their
    # limit is never enforced, so this is the only place it shows
    ref_q: list = field(default_factory=list)

    @property
    def losses_mw(self) -> float:
        return float(np.sum(self.sf.real + self.st.real))

    @property
    def max_loading(self) -> float:
        v = self.loading[np.isfinite(self.loading)]
        return float(v.max()) if len(v) else 0.0


def _mismatch(Ybus, V, Sbus):
    return V * np.conj(Ybus @ V) - Sbus


def _jacobian(Ybus, V, pvpq, pq):
    """Reduced polar Jacobian in MATPOWER's block layout [[J11, J12], [J21, J22]] (reference form)."""
    Ibus = Ybus @ V
    diagV = sp.diags(V)
    diagIbus = sp.diags(Ibus)
    diagVnorm = sp.diags(V / np.abs(V))
    dS_dVm = diagV @ np.conj(Ybus @ diagVnorm) + np.conj(diagIbus) @ diagVnorm
    dS_dVa = 1j * diagV @ np.conj(diagIbus - Ybus @ diagV)
    dVa_r = dS_dVa[pvpq].tocsc()
    dVm_r = dS_dVm[pvpq].tocsc()
    dVa_q = dS_dVa[pq].tocsc()
    dVm_q = dS_dVm[pq].tocsc()
    J11 = dVa_r[:, pvpq].real
    J12 = dVm_r[:, pq].real
    J21 = dVa_q[:, pvpq].imag
    J22 = dVm_q[:, pq].imag
    return sp.bmat([[J11, J12], [J21, J22]], format="csc")


class _Pattern:
    """Ybus sparsity with a fill-reducing bus order, reused across every Newton step of a solve.

    The unknowns are interleaved by bus in that order (θ_b then |V|_b), with the P and Q equations of a
    bus on the same rows, so the reduced Jacobian is already in a good elimination order for any
    PV/PQ split: SuperLU factors it without re-ordering (`NATURAL`), about twice as fast on the
    15k-branch case as ordering every step. The linear solves are exact; only the work order changes.
    """

    def __init__(self, Ybus: sp.csr_matrix, order: np.ndarray):
        Y = Ybus.tocoo()
        nb = Ybus.shape[0]
        d = np.arange(nb)
        self.r = np.r_[Y.row, d].astype(np.int64)
        self.c = np.r_[Y.col, d].astype(np.int64)
        self.y = np.r_[Y.data, np.zeros(nb)]
        self.ndiag = nb
        self.nb = nb
        self.rank = np.empty(nb, dtype=np.int64)
        self.rank[order] = np.arange(nb)

    def index(self, pvpq, pq):
        """Positions of each bus's θ and |V| unknowns (−1 where absent), in interleaved order."""
        nb = self.nb
        has_a = np.zeros(nb, dtype=bool)
        has_a[pvpq] = True
        has_m = np.zeros(nb, dtype=bool)
        has_m[pq] = True
        keyed = np.r_[2 * self.rank[has_a.nonzero()[0]], 2 * self.rank[has_m.nonzero()[0]] + 1]
        buses = np.r_[has_a.nonzero()[0], has_m.nonzero()[0]]
        kinds = np.r_[np.zeros(has_a.sum(), dtype=np.int8), np.ones(has_m.sum(), dtype=np.int8)]
        o = np.argsort(keyed, kind="stable")
        ia = np.full(nb, -1, dtype=np.int64)
        im = np.full(nb, -1, dtype=np.int64)
        pos = np.empty(len(o), dtype=np.int64)
        pos[o] = np.arange(len(o))
        a = kinds == 0
        ia[buses[a]] = pos[a]
        im[buses[~a]] = pos[~a]
        return ia, im, len(o)

    def jacobian(self, V, Ibus, ia, im, n):
        r, c, y = self.r, self.c, self.y
        Vr, Vc = V[r], V[c]
        vn = Vc / np.abs(Vc)
        # dS/d|V|_c and dS/dθ_c, entry (r, c); the diagonal terms ride on the explicit (b, b) entries.
        dvm = Vr * np.conj(y * vn)
        dva = -1j * Vr * np.conj(y * Vc)
        nbd = self.ndiag
        tail = slice(len(r) - nbd, None)
        Ir = Ibus[r[tail]]
        dvm[tail] += np.conj(Ir) * vn[tail]
        dva[tail] += 1j * Vr[tail] * np.conj(Ir)
        rows, cols, vals = [], [], []
        for row_idx, part in ((ia, np.real), (im, np.imag)):
            rr = row_idx[r]
            for col_idx, dS in ((ia, dva), (im, dvm)):
                cc = col_idx[c]
                k = (rr >= 0) & (cc >= 0)
                rows.append(rr[k])
                cols.append(cc[k])
                vals.append(part(dS[k]))
        return sp.csc_matrix((np.concatenate(vals), (np.concatenate(rows), np.concatenate(cols))), shape=(n, n))


_ORDERS: dict = {}


def bus_order(key, Ybus) -> np.ndarray:
    """A fill-reducing bus order for Ybus's pattern (SuperLU's MMD on A+Aᵀ), cached by `key`."""
    o = _ORDERS.get(key)
    if o is None or len(o) != Ybus.shape[0]:
        nb = Ybus.shape[0]
        A = (abs(Ybus) + sp.eye(nb)).tocsc()
        A.data[:] = 1.0
        A = A + sp.eye(nb) * nb  # diagonally dominant: the factorization only serves to get the order
        lu = spla.splu(A.tocsc(), permc_spec="MMD_AT_PLUS_A", diag_pivot_thresh=0.0,
                       options={"SymmetricMode": True})
        o = np.argsort(lu.perm_c)
        if len(_ORDERS) > 16:
            _ORDERS.clear()
        _ORDERS[key] = o
    return o


def newton(Ybus, Sbus, V0, ref, pv, pq, tol, max_iter, pattern: _Pattern | None = None):
    V = V0.copy()
    Va, Vm = np.angle(V), np.abs(V)
    pvpq = np.r_[pv, pq]
    npvpq, npq = len(pvpq), len(pq)
    history = []
    if pattern is not None:
        ia, im, n = pattern.index(pvpq, pq)
        sel_a, sel_m = ia[pvpq], im[pq]

    def norm(mis):
        F = np.r_[mis[pvpq].real, mis[pq].imag]
        if len(F) == 0:
            return F, 0.0, -1
        k = int(np.argmax(np.abs(F)))
        bus = int(pvpq[k]) if k < npvpq else int(pq[k - npvpq])
        return F, float(np.abs(F[k])), bus

    mis = _mismatch(Ybus, V, Sbus)
    F, nF, worst = norm(mis)
    history.append({"p": float(np.max(np.abs(mis[pvpq].real), initial=0)), "q": float(np.max(np.abs(mis[pq].imag), initial=0)), "bus": worst})
    it = 0
    converged = nF < tol
    while not converged and it < max_iter:
        it += 1
        try:
            if pattern is not None:
                J = pattern.jacobian(V, Ybus @ V, ia, im, n)
                rhs = np.empty(n)
                rhs[sel_a] = F[:npvpq]
                rhs[sel_m] = F[npvpq:]
                lu = spla.splu(J, permc_spec="NATURAL", diag_pivot_thresh=0.1, options={"SymmetricMode": True})
                y = -lu.solve(rhs)
                dx = np.r_[y[sel_a], y[sel_m]]
            else:
                J = _jacobian(Ybus, V, pvpq, pq)
                dx = -spla.spsolve(J, F)
        except RuntimeError:
            break
        if not np.all(np.isfinite(dx)):
            break
        # Backtracking line search on the mismatch 2-norm: a full Newton step when it helps, shorter
        # steps when it overshoots (heavily loaded cases far from the starting point).
        f0 = float(np.dot(F, F))
        alpha = 1.0
        for _ls in range(8):
            Va_t, Vm_t = Va.copy(), Vm.copy()
            Va_t[pvpq] += alpha * dx[:npvpq]
            Vm_t[pq] += alpha * dx[npvpq:npvpq + npq]
            V_t = Vm_t * np.exp(1j * Va_t)
            mis_t = _mismatch(Ybus, V_t, Sbus)
            F_t, nF_t, worst_t = norm(mis_t)
            if np.isfinite(nF_t) and float(np.dot(F_t, F_t)) < f0:
                break
            alpha *= 0.5
        Va, Vm, V, mis, F, nF, worst = Va_t, Vm_t, V_t, mis_t, F_t, nF_t, worst_t
        history.append({"p": float(np.max(np.abs(mis[pvpq].real), initial=0)), "q": float(np.max(np.abs(mis[pq].imag), initial=0)), "bus": worst})
        if not np.isfinite(nF) or nF > 1e6:
            break
        converged = nF < tol
    return V, converged, it, history


def make_b_xb(case: Case, topo: Topology):
    """B' and B'' for the XB fast-decoupled method (MATPOWER makeB, alg 2)."""
    br = case.branch
    nb, nl = case.nb, case.nl
    on = topo.branch_on.astype(float)
    i = np.arange(nl)
    Cf = sp.csr_matrix((np.ones(nl), (i, topo.f)), shape=(nl, nb))
    Ct = sp.csr_matrix((np.ones(nl), (i, topo.t)), shape=(nl, nb))

    def ybus_from(r, x, b, tap, shift, gs_bs):
        ys = on / (r + 1j * x)
        t = np.where(tap == 0, 1.0, tap) * np.exp(1j * np.pi / 180 * shift)
        ytt = ys + 1j * on * b / 2
        yff = ytt / (t * np.conj(t))
        yft, ytf = -ys / np.conj(t), -ys / t
        Yf = sp.csr_matrix((np.r_[yff, yft], (np.r_[i, i], np.r_[topo.f, topo.t])), shape=(nl, nb))
        Yt = sp.csr_matrix((np.r_[ytf, ytt], (np.r_[i, i], np.r_[topo.f, topo.t])), shape=(nl, nb))
        return Cf.T @ Yf + Ct.T @ Yt + sp.diags(gs_bs)

    zeros = np.zeros(nl)
    x = br[:, BR_X].copy()
    x[np.abs(x) < 1e-9] = 1e-9
    # B': no shunts, no charging, unity taps, no shifts; XB drops r.
    Bp = -ybus_from(zeros, x, zeros, np.ones(nl), zeros, np.zeros(nb)).imag
    # B'': no phase shifters; full r (XB keeps r here).
    ysh = 1j * case.bus[:, 5] / case.base_mva
    Bpp = -ybus_from(br[:, BR_R], br[:, BR_X], br[:, BR_B], br[:, TAP], zeros, ysh).imag
    return Bp.tocsc(), Bpp.tocsc()


def fast_decoupled(case, topo, Ybus, Sbus, V0, ref, pv, pq, tol, max_iter):
    pvpq = np.r_[pv, pq]
    Bp, Bpp = make_b_xb(case, topo)
    lup = spla.splu(Bp[pvpq][:, pvpq].tocsc())
    lupp = spla.splu(Bpp[pq][:, pq].tocsc()) if len(pq) else None
    V = V0.copy()
    Va, Vm = np.angle(V), np.abs(V)
    history = []

    def norms(mis):
        p = np.abs(mis[pvpq].real)
        q = np.abs(mis[pq].imag)
        return float(p.max(initial=0)), float(q.max(initial=0))

    mis = _mismatch(Ybus, V, Sbus)
    nP, nQ = norms(mis)
    history.append({"p": nP, "q": nQ, "bus": -1})
    converged = max(nP, nQ) < tol
    it = 0
    while not converged and it < max_iter:
        it += 1
        dVa = -lup.solve(mis[pvpq].real / Vm[pvpq])
        Va[pvpq] += dVa
        V = Vm * np.exp(1j * Va)
        mis = _mismatch(Ybus, V, Sbus)
        nP, nQ = norms(mis)
        if max(nP, nQ) < tol:
            converged = True
            history.append({"p": nP, "q": nQ, "bus": -1})
            break
        if lupp is not None:
            dVm = -lupp.solve(mis[pq].imag / Vm[pq])
            Vm[pq] += dVm
            V = Vm * np.exp(1j * Va)
            mis = _mismatch(Ybus, V, Sbus)
            nP, nQ = norms(mis)
        history.append({"p": nP, "q": nQ, "bus": -1})
        converged = max(nP, nQ) < tol
        if not np.isfinite(nP) or nP > 1e6:
            break
    return V, converged, it, history


def ac_power_flow(case: Case, topo: Topology, pg: np.ndarray | None = None, vg: np.ndarray | None = None,
                  pd: np.ndarray | None = None, qd: np.ndarray | None = None, opts: ACOptions | None = None,
                  V0: np.ndarray | None = None, ybus=None, q_start: tuple | None = None) -> ACResult:
    """Solve the AC power flow for the working state.

    pg/vg are per-generator MW and setpoints; pd/qd per-bus MW/MVAr. V0 warm-starts the solve.
    Reactive limits are enforced by switching violating generators' buses to PQ (MATPOWER's
    ENFORCE_Q_LIMS=1: all violators at once) and re-solving, except at the reference bus(es): each island's
    reference unit(s) take whatever reactive power balances the island, beyond their limits if need be (as
    pandapower does; MATPOWER instead converts that bus to PQ and moves the slack). Such an excess is reported,
    never enforced: `ACResult.ref_q` (`ref_q_excess`). `q_start` = (pinned generator indices,
    their Q in MVAr) starts from a previous solution's limit state, as a contingency solve warm-started
    from the base case should: limits are then only re-checked, not rediscovered.
    """
    opts = opts or ACOptions()
    t0 = time.perf_counter()
    base = case.base_mva
    pg = case.gen[:, PG].copy() if pg is None else pg.astype(float).copy()
    vg = case.gen[:, VG].copy() if vg is None else vg
    pd = case.bus[:, PD] if pd is None else pd
    qd = case.bus[:, QD] if qd is None else qd
    qg = case.gen[:, QG].copy()
    Ybus, Yf, Yt = ybus if ybus is not None else make_ybus(case, topo)
    t_build = time.perf_counter()
    ref, pv, pq = bus_types(case, topo)
    on = topo.gen_on & topo.live[topo.gen_bus]  # generators in dead islands trip
    gbus = topo.gen_bus

    # initial voltage
    if V0 is None or opts.flat_start:
        vm0 = np.ones(case.nb) if opts.flat_start else case.bus[:, VM].copy()
        va0 = np.zeros(case.nb) if opts.flat_start else np.deg2rad(case.bus[:, VA])
        vm0[vm0 <= 0] = 1.0
        V = vm0 * np.exp(1j * va0)
    else:
        V = V0.copy()
    va_ref = np.deg2rad(case.bus[ref, VA])
    V[ref] = np.abs(V[ref]) * np.exp(1j * va_ref)

    def apply_setpoints(V, pv, ref):
        gen_v = np.zeros(case.nb)
        for g in np.flatnonzero(on)[::-1]:  # first generator at a bus wins
            gen_v[gbus[g]] = vg[g]
        reg = np.r_[pv, ref].astype(int)
        reg = reg[gen_v[reg] > 0]
        V[reg] = gen_v[reg] * V[reg] / np.abs(V[reg])
        return V

    q_fixed = np.zeros(len(pg), dtype=bool)  # generators pinned at a Q limit
    released = np.zeros(case.nb, dtype=int)  # back-off count per bus (guards against cycling)
    if q_start is not None and opts.enforce_q_limits:
        idx, qv = q_start
        idx = np.asarray(idx, dtype=int)
        if len(idx):
            is_pv_bus = np.zeros(case.nb, dtype=bool)
            is_pv_bus[pv] = True
            keep = on[idx] & is_pv_bus[gbus[idx]]  # a bus that became a reference regulates again
            q_fixed[idx[keep]] = True
            qg[idx[keep]] = np.asarray(qv)[keep]
            pv, pq = _to_pq(np.unique(gbus[idx[keep]]), pv, pq, on, q_fixed, gbus, case.nb)
    V = apply_setpoints(V, pv, ref)
    history: list = []
    total_it = 0
    converged = False
    message = ""
    dead = ~topo.live
    pattern = None
    for _round in range(opts.max_rounds):
        # Pinned generators act as PQ injections at their limit.
        Sbus = bus_injections(case, topo, np.where(on, pg, 0), pd, np.where(on, qg, 0), qd)
        if opts.method == "fdxb":
            V, converged, it, hist = fast_decoupled(case, topo, Ybus, Sbus, V, ref, pv, pq, opts.tol, opts.max_iter)
        else:
            if pattern is None and opts.ordered_lu:
                pattern = _Pattern(Ybus, bus_order((case.id, case.nb, case.nl), Ybus))
            V, converged, it, hist = newton(Ybus, Sbus, V, ref, pv, pq, opts.tol, opts.max_iter, pattern)
        total_it += it
        history.extend(hist)
        if not converged:
            message = _failure(it, opts.max_iter, _round, total_it)
            break
        if not opts.enforce_q_limits:
            break
        # Generator Q from the solution, split across units at each regulating bus.
        qg = _gen_q(case, topo, Ybus, V, qd, qg, on, q_fixed)
        qmax, qmin = case.gen[:, QMAX], case.gen[:, QMIN]
        is_pv = np.zeros(case.nb, dtype=bool)
        is_pv[pv] = True
        viol_hi = on & ~q_fixed & is_pv[gbus] & (qg > qmax + 1e-6)
        viol_lo = on & ~q_fixed & is_pv[gbus] & (qg < qmin - 1e-6)
        # Back-off: a bus held at a limit whose voltage has crossed its setpoint wants to regulate again
        # (at Qmax with V above the setpoint, or at Qmin with V below). Releasing those makes the result
        # the complementarity solution, independent of the starting point.
        release = np.zeros(case.nb, dtype=bool)
        vm_now = np.abs(V)
        for b in np.unique(gbus[on & q_fixed]):
            gens_b = np.flatnonzero(on & (gbus == b))
            if not q_fixed[gens_b].all() or b in ref or released[b] >= 2:
                continue
            vset = vg[gens_b[0]]
            at_max = np.all(np.abs(qg[gens_b] - qmax[gens_b]) <= 1e-6)
            at_min = np.all(np.abs(qg[gens_b] - qmin[gens_b]) <= 1e-6)
            if (at_max and not at_min and vm_now[b] > vset + 1e-5) or (at_min and not at_max and vm_now[b] < vset - 1e-5):
                release[b] = True
        if not viol_hi.any() and not viol_lo.any() and not release.any():
            break
        rel = np.flatnonzero(release)
        if len(rel):
            gens_r = on & release[gbus]
            q_fixed[gens_r] = False
            released[rel] += 1
            pq = pq[~release[pq]]
            pv = np.sort(np.r_[pv, rel])
            first = np.full(case.nb, -1)
            first[gbus[np.flatnonzero(gens_r)[::-1]]] = np.flatnonzero(gens_r)[::-1]  # first unit per bus
            V[rel] = vg[first[rel]] * V[rel] / np.abs(V[rel])
        qg[viol_hi] = qmax[viol_hi]
        qg[viol_lo] = qmin[viol_lo]
        newly = viol_hi | viol_lo
        q_fixed |= newly
        # A bus goes PQ only when all its regulating generators are pinned.
        pv, pq = _to_pq(np.unique(gbus[newly]), pv, pq, on, q_fixed, gbus, case.nb)
        if len(pv) == 0:
            message = "all generators at reactive limits"
    else:  # the last round changed the limit set: V is the previous set's solution, not this one's
        converged = False
        message = f"reactive limits still switching after {opts.max_rounds} rounds"
    t_solve = time.perf_counter()

    # ---- results (pfsoln) ----
    Sbus_calc = V * np.conj(Ybus @ V)
    pg_out = np.where(on, pg, 0.0)
    for r in ref:
        gens = np.flatnonzero(on & (gbus == r))
        if len(gens):
            others = pg_out[gens[1:]].sum()
            pg_out[gens[0]] = Sbus_calc[r].real * base + pd[r] - others
    qg_out = _gen_q(case, topo, Ybus, V, qd, qg, on, q_fixed)
    sf = V[topo.f] * np.conj(Yf @ V) * base
    st = V[topo.t] * np.conj(Yt @ V) * base
    # a dead island never enters the equations (V there is only the warm start, kept for the next solve): its
    # branches carry nothing, as in DC
    idle = ~topo.branch_on | dead[topo.f] | dead[topo.t]
    sf[idle] = 0
    st[idle] = 0
    rate = case.branch[:, RATE_A]
    with np.errstate(divide="ignore", invalid="ignore"):
        loading = np.where(rate > 0, np.maximum(np.abs(sf), np.abs(st)) / rate * 100, np.nan)
    vm, va = np.abs(V), np.rad2deg(np.angle(V))
    vm[dead], va[dead] = 0.0, 0.0
    # convert mismatch history to MW / MVAr
    for h in history:
        h["p"] *= base
        h["q"] *= base
    t_end = time.perf_counter()
    return ACResult(
        converged=bool(converged), vm=vm, va=va, pg=pg_out, qg=qg_out, sf=sf, st=st, loading=loading,
        iterations=total_it, history=history, q_limited=[int(g) for g in np.flatnonzero(q_fixed)],
        timings={"build_ms": (t_build - t0) * 1e3, "solve_ms": (t_solve - t_build) * 1e3,
                 "post_ms": (t_end - t_solve) * 1e3, "total_ms": (t_end - t0) * 1e3},
        message=message or ("converged" if converged else "diverged"), V=V,
        ref_q=ref_q_excess(case, topo, qg_out) if converged and opts.enforce_q_limits else [],
    )


def _failure(it: int, max_iter: int, round_: int, total_it: int) -> str:
    """Why a solve stopped unconverged, as `ACResult.message` says it: at the iteration limit, or (sooner) because it
    diverged: the mismatch grew past recovery, or a step could not be solved (a singular Jacobian, a step that is not
    finite). A solve that switched reactive limits says which round failed, beside the iterations of every round
    (`iterations`)."""
    if it >= max_iter:
        why = f"did not converge in {max_iter} iterations"
    else:
        why = (f"diverged after {it} iteration{'' if it == 1 else 's'}: the mismatch grew instead of shrinking (or a "
               f"step could not be solved), so it stopped before the {max_iter}-iteration limit")
    if round_ > 0:
        why += f", in reactive-limit round {round_ + 1} ({total_it} iterations in all)"
    return why


def ref_q_excess(case: Case, topo: Topology, qg: np.ndarray, tol: float = 1e-6) -> list[dict]:
    """The reference units whose reactive output `qg` (MVAr, a solve's result) is outside [Qmin, Qmax].

    Limits are never enforced at a reference bus (`ac_power_flow`), so a solve that converged "with limits on" can
    still leave a reference unit beyond them. One row per such unit, over every island's reference: `gen` (position),
    `bus` (external number), `q`, `qmin`, `qmax`, `limit` ("qmax" or "qmin") and `excess_mvar` (> 0). Every engine's
    result goes through here, so they report alike.
    """
    gbus = topo.gen_bus
    on = topo.gen_on & topo.live[gbus]
    is_ref = np.zeros(case.nb, dtype=bool)
    is_ref[topo.refs] = True
    qmax, qmin = case.gen[:, QMAX], case.gen[:, QMIN]
    rows = []
    for g in np.flatnonzero(on & is_ref[gbus]):
        q = float(qg[g])
        if q > qmax[g] + tol:
            limit, excess = "qmax", q - qmax[g]
        elif q < qmin[g] - tol:
            limit, excess = "qmin", qmin[g] - q
        else:
            continue
        rows.append({"gen": int(g), "bus": int(case.bus[gbus[g], 0]), "q": q, "qmin": float(qmin[g]),
                     "qmax": float(qmax[g]), "limit": limit, "excess_mvar": float(excess)})
    return rows


def _to_pq(buses, pv, pq, on, q_fixed, gbus, nb):
    """Move the PV buses among `buses` whose in-service generators are all pinned at a limit to PQ."""
    if not len(buses):
        return pv, pq
    n_on = np.bincount(gbus[on], minlength=nb)
    n_fixed = np.bincount(gbus[on & q_fixed], minlength=nb)
    is_pv = np.zeros(nb, dtype=bool)
    is_pv[pv] = True
    move = buses[(n_fixed[buses] == n_on[buses]) & is_pv[buses]]
    if not len(move):
        return pv, pq
    is_pv[move] = False
    return np.flatnonzero(is_pv), np.sort(np.r_[pq, move])


def _gen_q(case, topo, Ybus, V, qd, qg_prev, on, q_fixed):
    """Reactive output per generator: the bus total minus pinned units, split across the free units
    at each bus in proportion to their Q range (MATPOWER pfsoln), vectorized with bincount."""
    base = case.base_mva
    nb = case.nb
    gbus = topo.gen_bus
    Q_bus = (V * np.conj(Ybus @ V)).imag * base + qd
    qg = np.where(on, qg_prev, 0.0)  # a unit that is off (tripped, or in a dead island) gives nothing
    qmax, qmin = case.gen[:, QMAX], case.gen[:, QMIN]
    free = on & ~q_fixed
    pinned = on & q_fixed
    rest = Q_bus - np.bincount(gbus[pinned], weights=qg[pinned], minlength=nb)
    rng = np.where(free, np.clip(qmax - qmin, 0, 1e6), 0.0)
    rng_bus = np.bincount(gbus, weights=rng, minlength=nb)
    nfree_bus = np.bincount(gbus[free], minlength=nb)
    qmin_bus = np.bincount(gbus[free], weights=qmin[free], minlength=nb)
    b = gbus[free]
    share = np.where(rng_bus[b] > 1e-9, rng[free] / np.where(rng_bus[b] > 1e-9, rng_bus[b], 1.0), 1.0 / np.maximum(nfree_bus[b], 1))
    qg[free] = np.where(rng_bus[b] > 1e-9, qmin[free] + (rest[b] - qmin_bus[b]) * share, rest[b] * share)
    return qg


__all__ = ["ACOptions", "ACResult", "ac_power_flow", "ref_q_excess", "GEN_BUS", "SHIFT"]
