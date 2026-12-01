"""DC optimal power flow: LMPs, binding constraints and shadow prices.

Formulation (B-θ, lossless, as in ERCOT SCED's network model without losses):

    min  Σ_g Σ_k slope_gk · seg_gk   (each unit's cost as a piecewise-linear offer curve, $/h)
    s.t. Σ_{g at b} Pg − base·(Bbus θ)_b = Pd_b + Gs_b + base·Pbusinj_b   ∀ live bus b   (dual: LMP_b)
         −Fmax_l − s_l ≤ base·(Bf θ)_l + base·Pfinj_l ≤ Fmax_l + s_l       ∀ rated branch l (dual: −μ_l)
         Pmin ≤ Pg ≤ Pmax,  θ_ref = 0,  s ≥ 0 penalized (soft limits, like SCED's shadow-price caps)

so LMP_b = λ − Σ_l μ_l · PTDF[l, b] with λ the reference-bus price. The offer curves are
`model.costs.offer_curves` (identical offers tie-broken by case row, so the dispatch does not follow the
solver's path). Two backends solve the same model: "highs" assembles the sparse matrices and calls HiGHS
directly (default), "linopy" builds it through linopy (and HiGHS) for cross-checking; the approximation lab
times both.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field

import highspy
import numpy as np
import scipy.sparse as sp

from ..model.case import GS, PD, PMAX, PMIN, RATE_A, Case
from ..model.costs import no_load_cost, offer_cost, offer_curves, offer_pieces, quadratic_coeffs
from .network import Topology, make_bdc

VIOLATION_PENALTY = 5000.0  # $/MWh, the order of ERCOT's base-case shadow-price cap
RELAXED_MW = 1e-6  # a branch's penalized slack above this (MW) is in use: its limit was relaxed at the penalty


PWL_SEGMENTS = 4  # pieces per unit's offer curve by default (`segments`: 1 to 50, as SCOPF's)


class OPFError(ValueError):
    """The OPF has no feasible solution (e.g. load above available capacity in an island)."""


def relaxed(violation) -> tuple[int, float]:
    """(how many limits the LP relaxed at their penalty, the MW over them in total) from the MW over each limit."""
    v = np.asarray(violation, float)
    over = v > RELAXED_MW
    return int(over.sum()), float(v[over].sum())


def status_label(status: str, relaxed_limits: int) -> str:
    """The solver's status as every output shows it. Branch limits are soft (a penalty per MW over), so HiGHS calls an
    LP optimal even when it had to relax some to balance the load, and the prices then carry those penalties: such an
    optimum says how many limits it relaxed, "Optimal (154 limits relaxed at penalty)". Any other status (a SCOPF
    stopped at its iteration cap or cancelled) claims no optimum and stays as it is. The solver's own word stays
    beside it as `solver_status`, the field to test; `relaxed_limits` counts them whatever the status."""
    if relaxed_limits <= 0 or str(status).lower() != "optimal":
        return str(status)
    return f"{status} ({relaxed_limits:,} limit{'' if relaxed_limits == 1 else 's'} relaxed at penalty)"


@dataclass
class OPFResult:
    status: str
    objective: float  # $/h above each unit's cost at 0 MW: no-load cost is `no_load`
    pg: np.ndarray  # MW per generator (0 when off)
    theta: np.ndarray  # rad
    pf: np.ndarray  # MW per branch
    lmp: np.ndarray  # $/MWh per bus (nan for dead buses)
    mu: np.ndarray  # $/MWh per MW of limit per branch (≥0; sign in `mu_dir`)
    mu_dir: np.ndarray  # +1 from→to limit binding, −1 to→from, 0 none
    violation: np.ndarray  # MW over the limit per branch
    lam: float  # reference-bus price ($/MWh)
    loading: np.ndarray
    timings: dict = field(default_factory=dict)
    backend: str = "highs"
    engine: str = "kernel"  # "kernel" | "pypsa" (pypsa_model/solve.py)
    segments: int = PWL_SEGMENTS  # pieces per unit's offer curve
    no_load: float = 0.0  # $/h: the dispatched units' cost at 0 MW, left out of `objective` (`offer_terms`)
    curved: bool = True  # some dispatched unit's cost is quadratic, so its offer curve approximates it

    def cost_summary(self) -> dict:
        """What every OPF output says about its cost model (`cost_summary`)."""
        return cost_summary(self.segments, self.no_load, self.curved)

    def relaxed(self) -> tuple[int, float]:
        """(limits relaxed at their penalty, MW over them in total): `relaxed`."""
        return relaxed(self.violation)

    @property
    def status_label(self) -> str:
        """`status` as the outputs show it, with the limits it relaxed (`status_label`); `status` stays the solver's."""
        return status_label(self.status, self.relaxed()[0])


def cost_summary(segments: int, no_load: float, curved: bool) -> dict:
    """What every OPF and SCOPF output (the API's payloads, the CLI's and MCP's `opf` and `scopf`) says about its cost
    model, worded once: the pieces per unit's offer curve, the no-load cost its objective leaves out, and a note on
    both (`offer_terms` gives `no_load` and `curved`)."""
    if curved:
        pieces = (f"LMPs, dispatch and cost follow a {segments}-piece offer curve per unit (each piece at its "
                  "midpoint's marginal cost), an approximation of the units' quadratic costs: raise segments (1 to "
                  "50) to approach the quadratic-cost answer; a piecewise-linear cost is offered exactly.")
    else:
        pieces = ("Every unit's cost is linear or piecewise-linear and offered exactly, so segments does not change "
                  "the answer.")
    return {"segments": segments, "no_load_per_h": round(no_load, 2),
            "note": pieces + " objective and cost_per_h leave out no-load cost (a polynomial's c0, a piecewise-linear "
                             "curve's cost at 0 MW): no_load_per_h is the dispatched units' total, $/h."}


def offer_terms(c2: np.ndarray, gencost_rows: np.ndarray) -> dict:
    """For the units an OPF dispatches (their c2 and gencost rows): their no-load cost, $/h (`model.costs.no_load_cost`,
    which the LP's objective leaves out), and whether any cost is quadratic (`curved`: offered as `segments` pieces, an
    approximation; a linear or piecewise-linear cost is offered exactly). Both engines' results carry these."""
    return {"no_load": float(np.sum(no_load_cost(gencost_rows))), "curved": bool(np.any(c2 != 0))}


def _model_arrays(case: Case, topo: Topology, pd: np.ndarray, gencost: np.ndarray, pmax=None, pmin=None,
                  segments: int = PWL_SEGMENTS):
    """Sparse LP data. Each unit's quadratic cost becomes a `segments`-piece offer curve between Pmin and
    Pmax (slope = marginal cost at the segment midpoint), and a piecewise-linear cost its own pieces
    (`model.costs.offer_curves`), so the problem is an LP with exact simplex duals; HiGHS's QP path proved
    unreliable on Texas2k (it reports a bounded QP as unbounded)."""
    d = _structure(case, topo, segments, gencost)
    d.update(_numbers(d, case, pd, gencost, pmax, pmin))
    return d


def _in_lp(topo: Topology) -> np.ndarray:
    """The units the LP dispatches: in service, in a live island."""
    return np.flatnonzero(topo.gen_on & topo.live[topo.gen_bus])


def _structure(case: Case, topo: Topology, segments: int = PWL_SEGMENTS, gencost: np.ndarray | None = None) -> dict:
    """The part of the LP a switching state fixes: the matrix, the angle and slack columns' bounds and costs, and the
    flow rows' bounds. `_numbers` adds what a solve's inputs set. The pieces per unit are `segments`, or more when
    `gencost` holds a longer piecewise-linear curve (`model.costs.offer_pieces`)."""
    base = case.base_mva
    m = make_bdc(case, topo)
    nb, nl = case.nb, case.nl
    gens = _in_lp(topo)
    ng = len(gens)
    K = offer_pieces(None if gencost is None else np.asarray(gencost)[gens], segments)
    rate = case.branch[:, RATE_A]
    mon = np.flatnonzero(topo.branch_on & (rate > 0) & topo.live[topo.f])
    nm = len(mon)
    live = np.flatnonzero(topo.live)
    nseg = ng * K
    # variables: [θ (nb) | segments (ng*K, gen-major) | s_up (nm) | s_dn (nm)]
    ncol = nb + nseg + 2 * nm
    cost = np.r_[np.zeros(nb), np.zeros(nseg), np.full(2 * nm, VIOLATION_PENALTY)]
    lb = np.r_[np.full(nb, -np.inf), np.zeros(nseg), np.zeros(2 * nm)]
    ub = np.r_[np.full(nb, np.inf), np.zeros(nseg), np.full(2 * nm, np.inf)]
    fixed = np.r_[np.flatnonzero(~topo.live), topo.refs]
    lb[fixed] = 0.0
    ub[fixed] = 0.0
    # balance rows (live buses): Σ seg − base·Bbus θ = Pd + Gs + base·Pbusinj − Σ Pmin
    Bl = (-base * m.Bbus[live]).tocoo()
    seg_row = np.repeat(np.searchsorted(live, topo.gen_bus[gens]), K)
    Cg = sp.coo_matrix((np.ones(nseg), (seg_row, np.arange(nseg))), shape=(len(live), nseg))
    # flow rows: base·Bf θ − s_up + s_dn ∈ [−F, F] − base·Pfinj
    Bfm = (base * m.Bf[mon]).tocoo()
    A_bal = sp.hstack([Bl, Cg, sp.coo_matrix((len(live), 2 * nm))])
    A_flow = sp.hstack([Bfm, sp.coo_matrix((nm, nseg)), -sp.eye(nm), sp.eye(nm)])
    A = sp.vstack([A_bal, A_flow]).tocsc()
    F = rate[mon]
    rl = np.r_[np.zeros(len(live)), -F - base * m.Pfinj[mon]]
    ru = np.r_[np.zeros(len(live)), F - base * m.Pfinj[mon]]
    return dict(A=A, cost=cost, lb=lb, ub=ub, rl=rl, ru=ru, q=np.zeros(0), nb=nb, ng=ng, K=K, nseg=nseg, nm=nm,
                gens=gens, mon=mon, live=live, m=m, base=base, nl=nl, ncol=ncol, gbus=topo.gen_bus[gens],
                gs_live=case.bus[live, GS], pinj_live=base * m.Pbusinj[live], segments=segments)


def _numbers(d: dict, case: Case, pd: np.ndarray, gencost: np.ndarray, pmax=None, pmin=None) -> dict:
    """What a solve's inputs set in the LP of `_structure`: the segment columns' costs and widths and the balance rows'
    right-hand side (new arrays; `d` is not changed), plus Pmin per unit, the cost constant and `offer_terms`."""
    gens, nb, K, nseg, live = d["gens"], d["nb"], d["K"], d["nseg"], d["live"]
    c2, c1 = quadratic_coeffs(gencost, case.ng)
    pmax = case.gen[:, PMAX] if pmax is None else pmax
    pmin = case.gen[:, PMIN] if pmin is None else pmin
    lo = np.minimum(pmin[gens], pmax[gens])
    hi = pmax[gens]
    rows = np.asarray(gencost)[gens]
    width, slope = offer_curves(c1[gens], c2[gens], lo, hi, d["segments"], rows)  # (ng, K) each
    if slope.shape[1] != K:
        raise ValueError(f"the offer curves have {slope.shape[1]} pieces per unit, the LP's layout {K}")
    cost, ub, rl, ru = d["cost"].copy(), d["ub"].copy(), d["rl"].copy(), d["ru"].copy()
    cost[nb:nb + nseg] = slope.ravel()
    ub[nb:nb + nseg] = width.ravel()
    pmin_bus = np.bincount(d["gbus"], weights=lo, minlength=nb)
    rhs_bal = pd[live] + d["gs_live"] + d["pinj_live"] - pmin_bus[live]
    nlive = len(live)
    rl[:nlive] = rhs_bal
    ru[:nlive] = rhs_bal
    const = float(np.sum(offer_cost(c1[gens], c2[gens], lo, rows)))
    return dict(cost=cost, ub=ub, rl=rl, ru=ru, lo=lo, const=const, **offer_terms(c2[gens], rows))


def solve_dc_opf(case: Case, topo: Topology, pd: np.ndarray | None = None, gencost: np.ndarray | None = None,
                 pmax: np.ndarray | None = None, pmin: np.ndarray | None = None, backend: str = "highs",
                 segments: int = PWL_SEGMENTS) -> OPFResult:
    t0 = time.perf_counter()
    pd = case.bus[:, PD] if pd is None else pd
    gencost = case.gencost if gencost is None else gencost
    if gencost is None:
        raise ValueError("case has no generator costs")
    d = _model_arrays(case, topo, pd, gencost, pmax, pmin, segments)
    t_build = time.perf_counter()
    if backend == "linopy":
        x, row_dual, status, obj = _solve_linopy(d)
    else:
        x, row_dual, status, obj = _solve_highs(d)
    t_solve = time.perf_counter()
    return _result(case, topo, d, x, row_dual, status, obj, pd, pmax, backend, (t0, t_build, t_solve))


def _result(case: Case, topo: Topology, d: dict, x, row_dual, status, obj, pd, pmax, backend: str,
            times: tuple) -> OPFResult:
    """An OPFResult from the LP's solution (or OPFError when HiGHS found no optimum)."""
    t0, t_build, t_solve = times
    if str(status).lower() != "optimal":
        load = float(pd[topo.live].sum())
        cap = float(np.sum((pmax if pmax is not None else case.gen[:, PMAX])[d["gens"]]))
        raise OPFError(f"OPF {status}: no feasible dispatch (load {load:,.0f} MW vs available capacity "
                       f"{cap:,.0f} MW in live islands; branch limits are soft, so the energy balance is infeasible)")
    nb, ng, nm = d["nb"], d["ng"], d["nm"]
    base = d["base"]
    nseg = d["nseg"]
    theta = x[:nb]
    pg = np.zeros(case.ng)
    pg[d["gens"]] = d["lo"] + x[nb : nb + nseg].reshape(ng, d["K"]).sum(axis=1)
    s_up = x[nb + nseg : nb + nseg + nm]
    s_dn = x[nb + nseg + nm :]
    obj += d["const"]
    pf = (d["m"].Bf @ theta + d["m"].Pfinj) * base
    pf[~topo.branch_on] = 0.0
    nlive = len(d["live"])
    lmp = np.full(nb, np.nan)
    lmp[d["live"]] = row_dual[:nlive]
    yflow = row_dual[nlive:]
    mu = np.zeros(d["nl"])
    mu_dir = np.zeros(d["nl"], dtype=int)
    mu[d["mon"]] = np.abs(yflow)
    mu_dir[d["mon"]] = np.where(np.abs(yflow) < 1e-7, 0, np.where(yflow < 0, 1, -1))
    mu[mu < 1e-7] = 0.0
    viol = np.zeros(d["nl"])
    viol[d["mon"]] = s_up + s_dn
    rate = case.branch[:, RATE_A]
    with np.errstate(divide="ignore", invalid="ignore"):
        loading = np.where(rate > 0, np.abs(pf) / rate * 100, np.nan)
    lam = float(lmp[topo.ref]) if np.isfinite(lmp[topo.ref]) else float(np.nanmean(lmp))
    t_end = time.perf_counter()
    return OPFResult(status, obj, pg, theta, pf, lmp, mu, mu_dir, viol, lam, loading,
                     {"build_ms": (t_build - t0) * 1e3, "solve_ms": (t_solve - t_build) * 1e3,
                      "post_ms": (t_end - t_solve) * 1e3, "total_ms": (t_end - t0) * 1e3}, backend,
                     segments=d["segments"], no_load=d["no_load"], curved=d["curved"])


class DCOPFModel:
    """The kernel's DC-OPF LP for one case and switching state, kept and re-solved with new numbers.

    `solve_dc_opf` builds the LP afresh on every call. Its matrix, the angle and slack columns and the flow rows depend
    only on the case and the switching state (`_structure`); a solve's inputs (loads, unit limits, costs) set only the
    segment columns' costs and widths and the balance rows' right-hand side (`_numbers`). This keeps the structure and
    a HiGHS instance holding it, writes those numbers into it and solves it from scratch, so the LP is the one
    `solve_dc_opf` builds, entry for entry (`lp()`), and so is the answer (tests/test_pypsa_speed.py; lab row
    `opf_lp_reuse`). No warm start: an equally cheap optimum with tied unit costs can have another dispatch."""

    def __init__(self, case: Case, topo: Topology, segments: int = PWL_SEGMENTS):
        self.case, self.topo, self.segments = case, topo, segments
        self.d = _structure(case, topo, segments)
        self.h = None
        self._lp: dict = {}

    def lp(self) -> dict:
        """The LP of the last solve: A (CSC), cost, lb, ub, rl, ru."""
        return {k: (self.d[k] if k in ("A", "lb") else self._lp[k]) for k in ("A", "cost", "lb", "ub", "rl", "ru")}

    def solve(self, pd: np.ndarray, gencost: np.ndarray, pmax=None, pmin=None) -> OPFResult:
        t0 = time.perf_counter()
        if offer_pieces(np.asarray(gencost)[self.d["gens"]], self.segments) != self.d["K"]:
            # a cost model with longer piecewise-linear curves (or back to shorter ones): another column layout
            self.d = _structure(self.case, self.topo, self.segments, gencost)
            self.h = None
        d = self.d
        num = _numbers(d, self.case, pd, gencost, pmax, pmin)
        self._lp = {k: num[k] for k in ("cost", "ub", "rl", "ru")}
        built = self.h is None
        if built:
            self.h = highs_instance({"A": d["A"], "cost": num["cost"], "lb": d["lb"], "ub": num["ub"],
                                     "rl": num["rl"], "ru": num["ru"]})
        else:
            nb, nseg, nlive = d["nb"], d["nseg"], len(d["live"])
            cols = np.arange(nb, nb + nseg, dtype=np.int32)
            rows = np.arange(nlive, dtype=np.int32)
            self.h.changeColsCost(nseg, cols, num["cost"][cols])
            self.h.changeColsBounds(nseg, cols, d["lb"][cols], num["ub"][cols])
            self.h.changeRowsBounds(nlive, rows, num["rl"][rows], num["ru"][rows])
            self.h.clearSolver()  # from scratch: the answer a fresh build gives
        t_build = time.perf_counter()
        x, row_dual, status, obj = run_highs(self.h)
        t_solve = time.perf_counter()
        r = _result(self.case, self.topo, {**d, **num}, x, row_dual, status, obj, pd, pmax, "highs",
                    (t0, t_build, t_solve))
        r.timings["reused"] = not built
        return r


@dataclass
class PTDFOPFResult:
    status: str
    objective: float  # $/h
    pg: np.ndarray  # MW per unit
    flow: np.ndarray  # MW per constraint row
    lmp: np.ndarray  # $/MWh per bus
    mu: np.ndarray  # $/MWh per constraint row, ERCOT sign: LMP = λ − SFᵀ μ (μ > 0 when the upper limit binds)
    violation: np.ndarray  # MW beyond the limit per row
    lam: float  # system lambda: the price at the SF reference
    timings: dict = field(default_factory=dict)


def solve_ptdf_opf(sf, upper: np.ndarray, pd: np.ndarray, gen_bus: np.ndarray, pmin: np.ndarray, pmax: np.ndarray,
                   c1: np.ndarray, c2: np.ndarray | None = None, lower: np.ndarray | None = None,
                   offset: np.ndarray | None = None, segments: int = PWL_SEGMENTS,
                   penalty: float = VIOLATION_PENALTY) -> PTDFOPFResult:
    """DC-OPF in PTDF form: the network is a constraint × bus shift-factor matrix, not branches.

        min Σ cost(pg)  s.t.  Σ pg = Σ pd                                  (dual: λ)
                              lower ≤ SF·(Cg pg − pd) + offset ≤ upper + s (dual: −μ; s ≥ 0 at `penalty`)

    so LMP = λ − SFᵀμ in the SFs' own reference, the form of ERCOT's SCED (Protocols §6.6.1). Rows can be any
    sensitivities (physics PTDF/OTDF rows, or market-regressed SFs); `offset` holds flow the injections do not
    explain. Costs are offered as `segments`-piece curves between pmin and pmax, as in `solve_dc_opf`."""
    t0 = time.perf_counter()
    S = sp.csr_matrix(sf)
    K, nb = S.shape
    ng = len(gen_bus)
    c2 = np.zeros(ng) if c2 is None else c2
    lower = -upper if lower is None else lower
    offset = np.zeros(K) if offset is None else offset
    lo, hi = np.minimum(pmin, pmax), pmax
    width, slope = offer_curves(c1, c2, lo, hi, segments)
    nseg = ng * segments
    Cg = sp.csr_matrix((np.ones(nseg), (np.repeat(gen_bus, segments), np.arange(nseg))), shape=(nb, nseg))
    SC = (S @ Cg).tocoo()
    base_inj = np.bincount(gen_bus, weights=lo, minlength=nb) - pd
    shift = S @ base_inj + offset
    A = sp.vstack([sp.hstack([sp.csr_matrix(np.ones((1, nseg))), sp.csr_matrix((1, 2 * K))]),
                   sp.hstack([SC, -sp.eye(K), sp.eye(K)])]).tocsc()
    d = {"A": A, "cost": np.r_[slope.ravel(), np.full(2 * K, penalty)], "lb": np.zeros(nseg + 2 * K),
         "ub": np.r_[width.ravel(), np.full(2 * K, np.inf)],
         "rl": np.r_[pd.sum() - lo.sum(), lower - shift], "ru": np.r_[pd.sum() - lo.sum(), upper - shift]}
    t1 = time.perf_counter()
    x, y, status, obj = _solve_highs(d)
    t2 = time.perf_counter()
    if str(status).lower() != "optimal":
        raise OPFError(f"PTDF-form OPF {status}")
    pg = lo + x[:nseg].reshape(ng, segments).sum(axis=1)
    lam = float(y[0])
    mu = -y[1:]
    mu[np.abs(mu) < 1e-7] = 0.0
    lmp = lam - S.T @ mu
    flow = S @ (np.bincount(gen_bus, weights=pg, minlength=nb) - pd) + offset
    viol = x[nseg:nseg + K] + x[nseg + K:]
    obj += float(np.sum(c2 * lo**2 + c1 * lo))
    return PTDFOPFResult(status, obj, pg, flow, lmp, mu, viol, lam,
                         {"build_ms": (t1 - t0) * 1e3, "solve_ms": (t2 - t1) * 1e3, "total_ms": (time.perf_counter() - t0) * 1e3})


def _solve_highs(d):
    return run_highs(highs_instance(d))


def highs_instance(d) -> "highspy.Highs":
    """A silent, single-threaded HiGHS holding the LP `d` (A as CSC, cost, lb, ub, rl, ru); `run_highs` solves it.
    Kept and changed (costs, bounds), it re-solves from its last basis (the PyPSA LOPF's warm start,
    `pypsa_model/solve.py`)."""
    A = d["A"]
    ncol, nrow = A.shape[1], A.shape[0]
    lp = highspy.HighsLp()
    lp.num_col_ = ncol
    lp.num_row_ = nrow
    lp.col_cost_ = d["cost"]
    lp.col_lower_ = np.where(np.isfinite(d["lb"]), d["lb"], -highspy.kHighsInf)
    lp.col_upper_ = np.where(np.isfinite(d["ub"]), d["ub"], highspy.kHighsInf)
    lp.row_lower_ = d["rl"]
    lp.row_upper_ = d["ru"]
    lp.a_matrix_.format_ = highspy.MatrixFormat.kColwise
    lp.a_matrix_.start_ = A.indptr
    lp.a_matrix_.index_ = A.indices
    lp.a_matrix_.value_ = A.data
    lp.a_matrix_.num_col_ = ncol
    lp.a_matrix_.num_row_ = nrow
    h = highspy.Highs()
    h.setOptionValue("output_flag", False)
    h.setOptionValue("threads", 1)
    model = highspy.HighsModel()
    model.lp_ = lp
    h.passModel(model)
    return h


def run_highs(h: "highspy.Highs"):
    """Solve `h` (from its current basis, if it has one): (x, row duals, status, objective). A numerical failure falls
    back to the unpresolved simplex, then to interior point with crossover, each from scratch; the options are restored
    afterwards, so a kept instance stays as `highs_instance` made it."""
    ncol = h.getNumCol()
    h.run()
    status = h.modelStatusToString(h.getModelStatus())
    if status in ("Not Set", "Unknown"):
        # a numerical failure, not a verdict: presolve can trip on badly scaled rows (metre-long taps give
        # 1/x ~ 1e7 on a network reconstructed from map data); the unpresolved simplex solves the same LP
        h.clearSolver()
        h.setOptionValue("presolve", "off")
        h.run()
        status = h.modelStatusToString(h.getModelStatus())
    if status in ("Not Set", "Unknown"):
        # dual simplex can stall on the same scaling (a scenario of such a network found by a load sweep, one area
        # at 0.9833). Interior point with crossover ends on a vertex, so the duals are the simplex ones (primal simplex
        # agrees, 10x slower)
        h.clearSolver()
        h.setOptionValue("presolve", "on")
        h.setOptionValue("solver", "ipm")
        h.setOptionValue("run_crossover", "on")
        h.run()
        status = h.modelStatusToString(h.getModelStatus())
    h.setOptionValue("presolve", "choose")
    h.setOptionValue("solver", "choose")
    sol = h.getSolution()
    x = np.array(sol.col_value)
    row_dual = np.array(sol.row_dual)
    obj = h.getInfo().objective_function_value
    if len(x) != ncol:
        raise RuntimeError(f"HiGHS returned no solution ({status})")
    return x, row_dual, status, float(obj)


def _solve_linopy(d):
    import linopy

    A = d["A"].tocsr()
    ncol = A.shape[1]
    m = linopy.Model()
    lb = np.where(np.isfinite(d["lb"]), d["lb"], -np.inf)
    ub = np.where(np.isfinite(d["ub"]), d["ub"], np.inf)
    x = m.add_variables(lower=lb, upper=ub, name="x")
    import xarray as xr

    xv = x
    nrow = A.shape[0]
    # Build rows as linear expressions from CSR data (vectorized through linopy's sparse support).
    expr = linopy.LinearExpression(
        xr.Dataset({
            "coeffs": (("_row", "_term"), _pad_rows(A, "data")),
            "vars": (("_row", "_term"), _pad_rows(A, "vars", xv)),
        }),
        m,
    )
    eq = np.isclose(d["rl"], d["ru"])
    ridx = np.arange(nrow)
    con_eq = m.add_constraints(expr.isel(_row=ridx[eq]) == d["rl"][eq], name="eq")
    con_lo = m.add_constraints(expr.isel(_row=ridx[~eq]) >= d["rl"][~eq], name="lo")
    con_hi = m.add_constraints(expr.isel(_row=ridx[~eq]) <= d["ru"][~eq], name="hi")
    obj = (x * d["cost"]).sum()
    m.add_objective(obj)
    m.solve(solver_name="highs", output_flag=False)
    if str(m.termination_condition).lower() != "optimal":  # no solution to read: `_result` raises OPFError on it
        return np.zeros(ncol), np.zeros(nrow), m.termination_condition, float("nan")
    xs = np.asarray(x.solution.values)
    duals = np.zeros(nrow)
    duals[ridx[eq]] = np.asarray(con_eq.dual.values)
    duals[ridx[~eq]] = np.asarray(con_lo.dual.values) + np.asarray(con_hi.dual.values)
    return xs, duals, m.termination_condition, float(m.objective.value)


def _pad_rows(A: sp.csr_matrix, what: str, x=None) -> np.ndarray:
    counts = np.diff(A.indptr)
    width = int(counts.max()) if len(counts) else 1
    out = np.full((A.shape[0], width), -1 if what == "vars" else 0.0)
    for r in range(A.shape[0]):
        s, e = A.indptr[r], A.indptr[r + 1]
        if what == "vars":
            out[r, : e - s] = np.asarray(x.labels.values)[A.indices[s:e]]
        else:
            out[r, : e - s] = A.data[s:e]
    return out
