"""Calibrate a sliced OpenStreetMap case's reactances against a market's published shift factors.

A market package supplies a `MarketAdapter`: it maps that market's registry to model branches (`Pair`s: monitored
branch, contingency, observed buses, published shift factors) and declares how its reference works. This module is
steps 2 to 7 of the method, and writes nothing to disk.

2. **Model shift factors.** For pair (l, k): the post-contingency PTDF row of l with k's branches out, at the observed
   buses. **The reference is per pair** (`Reference`): an unknown per-pair offset (ERCOT's distributed load reference)
   removes the mean residual over the pair's buses; a published reference (a bus, or weights over buses) is applied to
   the model's row, so nothing is removed from the residual.
3. **MAP.** Unknowns θ = log(x / x_prior) per corridor (parallel circuits share one), with a prior N(0, σ²) by evidence
   tier (`Method`: typical lines 0.3, transformers 0.5, conductor-derived 0.1, filed 0.05), bounded to a factor of 4;
   SF noise 0.02 with a pair's buses counted as ~200 independent observations (the residuals are spatially smooth).
   L-BFGS on the exact gradient: per pair two sparse solves give dL/db_k = σ[δ_lk g·u − b_l Δu_k Δv_k] (u = X a_l,
   v = X g; the matrix-inversion lemma).
4. **The tier rule.** diag(JᵀΣ⁻¹J), exactly (adjoint solves), at the fit with every corridor free; a prior corridor is
   `calibrated` when the data cut its prior variance by at least 20% (data precision ≥ ¼ of the prior's) and the fit
   did not hold it at the 4× bound (`clipped`: the network there, not its impedance, is the likelier error). Sourced
   corridors (`filed`, `conductor-derived`) keep their tier. Shift factors fix only relative impedance (a uniform
   scale leaves PTDFs unchanged).
5. **Shipped fit.** Repeated with only the calibrated corridors free: every other branch keeps its sourced or typical
   reactance, so a reactance moves exactly where its tier says `calibrated`. A fit the optimiser stopped short of
   convergence ships nothing: no branch is tiered `calibrated`, every reactance keeps its prior, and `summary["withheld"]`
   says why.
6. **Held-out error.** Steps 3 to 5 on 75% of monitored elements, scored on the other 25%; the shipped calibration
   then uses every element. Pairs that share a monitored element or branch are held out together. In `pair_rows`,
   `rms_heldout` is a held-out pair's error under the fit that did not see it (`rms_calibrated` is the shipped fit's,
   in sample), each measured as `pair_metrics` does.
7. **Sign test.** Each topology-step event (a day on which some buses' shift factors for one pair moved) is a natural
   experiment. Candidate outages are the model lines near the moved buses; the outage and its direction are chosen on
   half of the moved buses and the sign of the predicted step is scored on the other half.

Bus and branch indices are model rows (`Case` order). The model uses the case's series reactance times its tap ratio
(`engine.network.make_bdc`'s `b`), and branches out of service have no susceptance.
"""
from __future__ import annotations

import hashlib
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import cached_property
from pathlib import Path
from typing import Literal, Protocol, runtime_checkable

import numpy as np
import scipy.sparse as sp
import scipy.sparse.linalg as spla
from chatlmp.model.case import BR_STATUS, BR_X, TAP, Case
from scipy.optimize import minimize
from scipy.sparse.csgraph import connected_components

THETA_MAX = float(np.log(4.0))  # no corridor moves more than 4× from its physical prior
TIERS = ("filed", "conductor-derived", "calibrated", "prior")


class NetworkError(ValueError):
    """A calibration or residual that cannot be computed honestly: the input is refused, with what is wrong."""


@dataclass(frozen=True)
class Method:
    """The calibration's numbers. The defaults are round prior widths and weights set by judgment; no operator's data is
    stored in them, and a user calibrating against their own observations sets their own."""

    sigma_line: float = 0.3
    sigma_transformer: float = 0.5
    sigma_sf: float = 0.02
    sigma_sourced: Mapping[str, float] = field(default_factory=lambda: {"filed": 0.05, "conductor-derived": 0.1})
    n_eff: float = 200.0  # SF errors are spatially smooth: a pair's buses count as ~200 independent observations
    id_ratio: float = 0.25  # data precision / prior precision for a corridor to count as calibrated
    theta_max: float = THETA_MAX
    holdout: float = 0.25
    seed: int = 7
    min_buses: int = 8  # observed model buses for a pair to count
    maxiter: int = 150
    maxcor: int = 20


@dataclass(frozen=True, eq=False)
class Reference:
    """How a market's shift factors are referenced. `offset`: an unknown constant per pair (removed from each
    comparison). `published`: stated against the buses in `weights` (a model bus → its weight; `None` is the case's
    own slack bus), so the model's row is put on that reference and nothing is removed."""

    kind: Literal["offset", "published"] = "offset"
    weights: Mapping[int, float] | None = None

    def __post_init__(self):
        if self.kind not in ("offset", "published"):
            raise NetworkError(f"reference kind {self.kind!r}: must be offset or published")
        if self.weights is not None:
            if self.kind != "published":
                raise NetworkError("reference weights apply only to a published reference")
            tot = sum(float(v) for v in self.weights.values())
            if not (tot > 0 and all(float(v) >= 0 for v in self.weights.values())):
                raise NetworkError("a published reference needs non-negative weights with a positive sum")

    @cached_property
    def arrays(self) -> tuple[np.ndarray, np.ndarray] | None:
        """(buses, weights summing to 1), or None when the case's slack (or an offset) needs no adjustment."""
        if self.weights is None:
            return None
        buses = np.array([int(b) for b in self.weights], dtype=int)
        w = np.array([float(v) for v in self.weights.values()])
        return buses, w / w.sum()


OFFSET = Reference("offset")


def published_reference(weights: Mapping[int, float] | None = None) -> Reference:
    """A published reference: a bus ({bus: 1}), weights over buses, or `None` for the case's own slack bus."""
    return Reference("published", weights)


@dataclass(frozen=True, eq=False)
class Pair:
    """One published shift-factor row mapped to the model: `branch` monitored (`sign` +1 when the published direction
    is the branch's from → to) under `outage`, with `y` observed at model buses `buses` (one value per bus: a market
    package averages a station's several published buses). `endpoints` (from bus, to bus) enables the impedance target
    p = SF_from − SF_to. `reference=None` means the adapter's. `inferred`: the contingency was chosen from the data."""

    key: str
    element: str
    branch: int
    sign: float
    outage: tuple[int, ...]
    buses: np.ndarray
    y: np.ndarray
    endpoints: tuple[int, int] | None = None
    inferred: bool = False
    reference: Reference | None = None

    def __post_init__(self):
        if len(self.buses) != len(self.y):
            raise NetworkError(f"pair {self.key!r}: {len(self.buses)} buses against {len(self.y)} shift factors")
        if self.branch in self.outage:
            raise NetworkError(f"pair {self.key!r}: the monitored branch is in its own contingency")


@dataclass(frozen=True, eq=False)
class TopologyEvent:
    """A step in one pair's published shift factors on `day` (the published change per model bus), or `why` it cannot
    be tested. `key` is the pair's key."""

    key: str
    day: str
    buses: np.ndarray = field(default_factory=lambda: np.empty(0, dtype=int))
    steps: np.ndarray = field(default_factory=lambda: np.empty(0))
    why: str = ""


@runtime_checkable
class MarketAdapter(Protocol):
    """What a market package provides. `reference` is its default for every pair (a pair's own overrides it)."""

    name: str
    reference: Reference

    def pairs(self, case: Case) -> tuple[list[Pair], dict]:
        """The registry mapped to the model, and mapping counts (any JSON-safe dict)."""

    def events(self, case: Case, pairs: Sequence[Pair]) -> Sequence[TopologyEvent]:
        """The topology-step events on the mapped pairs (may be empty)."""


# ---- the model's linear algebra ----------------------------------------------------------------------------
@dataclass
class _LU:
    lu: object  # SuperLU of the reduced B
    islanded: np.ndarray  # bool per bus: cut off by the outage (grounded)

    def solve(self, x: np.ndarray) -> np.ndarray:
        return self.lu.solve(x)


class Grid:
    """Incidence form of the case for fast PTDF rows under outages and reactance changes."""

    def __init__(self, case: Case):
        self.case = case
        self.nb, self.nl = case.nb, case.nl
        self.f, self.t = case.f, case.t
        self.A = sp.csr_matrix((np.r_[np.ones(self.nl), -np.ones(self.nl)],
                                (np.r_[np.arange(self.nl), np.arange(self.nl)], np.r_[self.f, self.t])),
                               shape=(self.nl, self.nb))
        self.ref = case.ref_bus
        self.keep = np.setdiff1d(np.arange(self.nb), [self.ref])

    def factor(self, b: np.ndarray, out: np.ndarray | None = None):
        """The reduced B factorisation with branches `out` open. Buses cut off from the reference are grounded (their
        angles read 0), so the rest of the network's PTDF stays defined; `islanded` lists them. The islands are found
        every time, not only when a branch is open: a case can carry its own (a bus with no branch, a floating group),
        and whether a singular B factors must never come down to round-off."""
        bb = b.copy()
        if out is not None and len(out):
            bb[out] = 0.0
        B = (self.A.T @ sp.diags(bb) @ self.A).tocsc()
        _, comp = connected_components(sp.csr_matrix(B != 0), directed=False)
        islanded = comp != comp[self.ref]
        if islanded.any():
            B = (B + sp.diags(islanded.astype(float))).tocsc()
        try:
            return _LU(spla.splu(B[self.keep][:, self.keep], permc_spec="MMD_AT_PLUS_A"), islanded)
        except RuntimeError:
            return None

    def cut(self, lu: _LU, p: Pair) -> bool:
        """Whether the network under `lu` islands the pair's monitored element, an observed bus or a reference bus."""
        isl = lu.islanded
        ref = p.reference.arrays
        return bool(isl[self.f[p.branch]] or isl[self.t[p.branch]] or isl[p.buses].any()
                    or (ref is not None and isl[ref[0]].any()))

    def solve(self, lu, x: np.ndarray) -> np.ndarray:
        y = np.zeros(self.nb)
        y[self.keep] = lu.solve(x[self.keep])
        return y

    def unit(self, k: int) -> np.ndarray:
        a = np.zeros(self.nb)
        a[self.f[k]] += 1.0
        a[self.t[k]] -= 1.0
        return a


def effective_reactance(case: Case) -> np.ndarray:
    """Series reactance times tap ratio (0 read as 1), per branch: the x the DC model's b is 1/x of."""
    x = case.branch[:, BR_X].astype(float)
    if (x == 0).any():
        raise NetworkError(f"{int((x == 0).sum())} branch(es) with zero reactance: a corridor's log-ratio is undefined")
    tap = case.branch[:, TAP].astype(float)
    return x * np.where(tap == 0, 1.0, tap)


# ---- objective --------------------------------------------------------------------------------------------
class Objective:
    """The MAP negative log-posterior in θ, one θ per corridor (`group` maps each branch to its corridor)."""

    def __init__(self, grid: Grid, pairs: Sequence[Pair], x_prior: np.ndarray, group: np.ndarray, sig_p: np.ndarray,
                 method: Method | None = None):
        self.g, self.pairs, self.x0, self.group, self.sig_p = grid, list(pairs), x_prior, group, sig_p
        self.method = method or Method()
        self.on = grid.case.branch[:, BR_STATUS] > 0
        self.ng = int(group.max()) + 1
        for p in self.pairs:
            if not 0 <= p.branch < grid.nl or any(not 0 <= k < grid.nl for k in p.outage):
                raise NetworkError(f"pair {p.key!r}: a branch index is outside the case ({grid.nl} branches)")
            if p.reference is None:
                raise NetworkError(f"pair {p.key!r}: no reference (a calibration run fills the adapter's in)")
        by_out = defaultdict(list)
        for i, p in enumerate(self.pairs):
            by_out[p.outage].append(i)
        self.by_out = by_out

    def b(self, th: np.ndarray) -> np.ndarray:
        return self.on / (self.x0 * np.exp(th[self.group]))

    def _row(self, p: Pair, row: np.ndarray) -> np.ndarray:
        """The model's row on the pair's reference (an offset reference leaves it as it is; the comparison removes the
        offset)."""
        ref = p.reference.arrays
        return row if ref is None else row - float(ref[1] @ row[ref[0]])

    def rows(self, th: np.ndarray) -> list[np.ndarray | None]:
        """Model SF rows (full length, on each pair's reference) for every pair."""
        b = self.b(th)
        out: list = [None] * len(self.pairs)
        for o, idx in self.by_out.items():
            lu = self.g.factor(b, np.array(o, int))
            if lu is None:
                continue
            for i in idx:
                p = self.pairs[i]
                if not self.g.cut(lu, p):
                    out[i] = self._row(p, p.sign * b[p.branch] * self.g.solve(lu, self.g.unit(p.branch)))
        return out

    def __call__(self, th: np.ndarray, pair_idx: np.ndarray | None = None, grad: bool = True):
        b = self.b(th)
        sel = set(range(len(self.pairs))) if pair_idx is None else set(int(i) for i in pair_idx)
        L = 0.5 * float(np.sum((th / self.sig_p) ** 2))
        gb = np.zeros(self.g.nl)
        for o, idx in self.by_out.items():
            idx = [i for i in idx if i in sel]
            if not idx:
                continue
            o_arr = np.array(o, int)
            lu = self.g.factor(b, o_arr)
            if lu is None:
                continue
            for i in idx:
                p = self.pairs[i]
                if self.g.cut(lu, p):
                    continue
                u = self.g.solve(lu, self.g.unit(p.branch))
                ref = p.reference.arrays
                s = self._row(p, p.sign * b[p.branch] * u)[p.buses]
                r = s - p.y
                if p.reference.kind == "offset":
                    r = r - r.mean()
                var = self.method.sigma_sf ** 2 * max(1.0, len(r) / self.method.n_eff)
                L += 0.5 * float(np.sum(r ** 2)) / var
                gvec = r / var
                if not grad:
                    continue
                gfull = np.zeros(self.g.nb)
                gfull[p.buses] = gvec
                g_dot_u = float(gvec @ u[p.buses])
                if ref is not None:  # s = row − Σ w row_ref: the adjoint carries the reference term too
                    gfull[ref[0]] -= ref[1] * gvec.sum()
                    g_dot_u -= float(gvec.sum()) * float(ref[1] @ u[ref[0]])
                v = self.g.solve(lu, gfull)
                du = u[self.g.f] - u[self.g.t]
                dv = v[self.g.f] - v[self.g.t]
                dk = -p.sign * b[p.branch] * du * dv
                dk[p.branch] += p.sign * g_dot_u
                if len(o_arr):
                    dk[o_arr] = 0.0
                gb += dk
        if not grad:
            return L
        gth_branch = -b * gb  # db/dθ = −b
        gth = np.bincount(self.group, weights=gth_branch, minlength=self.ng)
        gth += th / self.sig_p ** 2
        return L, gth


def pair_metrics(obj: Objective, th: np.ndarray, idx) -> dict:
    """Error of the model's rows against the published ones, over the pairs `idx`."""
    rows = obj.rows(th)
    errs, signs, corr, p_err = [], [], [], []
    for i in idx:
        r = rows[i]
        if r is None:
            continue
        p = obj.pairs[i]
        s = r[p.buses]
        d = (s - s.mean()) - (p.y - p.y.mean()) if p.reference.kind == "offset" else s - p.y
        errs.append(np.sqrt(np.mean(d ** 2)))
        big = np.abs(p.y - np.median(p.y)) > 0.05
        if big.sum() >= 3:
            signs.append(np.mean(np.sign(s[big] - np.median(s)) == np.sign(p.y[big] - np.median(p.y))))
        if np.std(s) > 0 and np.std(p.y) > 0:
            corr.append(np.corrcoef(s, p.y)[0, 1])
        if p.endpoints is not None:
            a, b2 = p.endpoints
            ya = p.y[p.buses == a]
            yb = p.y[p.buses == b2]
            if len(ya) and len(yb):
                p_err.append(abs((r[a] - r[b2]) - (ya[0] - yb[0])))

    def q(v, k):
        return round(float(np.percentile(v, k)), 4) if len(v) else None

    return {"pairs": len(errs), "rms_median": q(errs, 50), "rms_p90": q(errs, 90),
            "rms_mean": round(float(np.mean(errs)), 4) if errs else None, "corr_median": q(corr, 50),
            "sign_agreement_median": q(signs, 50), "endpoint_target_abs_err_median": q(p_err, 50),
            "endpoint_pairs": len(p_err)}


def fit(obj: Objective, idx, free: np.ndarray | None = None, status: dict | None = None) -> np.ndarray:
    """MAP θ on the pairs `idx`; with `free` (bool per corridor) every other corridor is held at its prior (θ = 0).
    `status` receives the optimiser's verdict."""
    th0 = np.zeros(obj.ng)
    m = obj.method.theta_max
    bounds = [(-m, m) if free is None or free[g] else (0.0, 0.0) for g in range(obj.ng)]
    res = minimize(lambda th: obj(th, idx), th0, jac=True, method="L-BFGS-B",
                   options={"maxiter": obj.method.maxiter, "maxcor": obj.method.maxcor}, bounds=bounds)
    if status is not None:
        status.update(success=bool(res.success), iterations=int(res.nit), message=str(res.message))
    return res.x


def identified(obj: Objective, th: np.ndarray, idx=None) -> np.ndarray:
    """Data precision on each θ, exactly: diag(Jᵀ Σ⁻¹ J) over the pairs `idx` (all by default), J the Jacobian of each
    pair's residuals (offset-removed, or on its published reference). Per pair, one block of adjoint solves (a column
    per observed bus) gives its rows of J."""
    b = obj.b(th)
    g = obj.g
    sel = set(range(len(obj.pairs))) if idx is None else {int(i) for i in idx}
    G = sp.csr_matrix((np.ones(g.nl), (obj.group, np.arange(g.nl))), shape=(obj.ng, g.nl))
    info = np.zeros(obj.ng)
    for o, members in obj.by_out.items():
        members = [i for i in members if i in sel]
        if not members:
            continue
        o_arr = np.array(o, int)
        lu = g.factor(b, o_arr)
        if lu is None:
            continue
        for i in members:
            p = obj.pairs[i]
            if g.cut(lu, p):
                continue
            n = len(p.buses)
            u = g.solve(lu, g.unit(p.branch))
            ref = p.reference.arrays
            scale = np.sqrt(obj.method.sigma_sf ** 2 * max(1.0, n / obj.method.n_eff))
            P = (np.eye(n) - 1.0 / n) / scale if p.reference.kind == "offset" else np.eye(n) / scale
            du = u[g.f] - u[g.t]
            for c0 in range(0, n, 256):  # a block of columns at a time bounds the memory on large pairs
                Pc = P[:, c0:c0 + 256]
                R = np.zeros((g.nb, Pc.shape[1]))
                R[p.buses] = Pc
                u_term = u[p.buses] @ Pc
                if ref is not None:  # each residual also carries −Σ w row_ref
                    R[ref[0]] -= ref[1][:, None] * Pc.sum(0)[None]
                    u_term = u_term - float(ref[1] @ u[ref[0]]) * Pc.sum(0)
                V = np.zeros_like(R)
                V[g.keep] = lu.solve(R[g.keep])
                dk = -p.sign * b[p.branch] * du[:, None] * (V[g.f] - V[g.t])
                dk[p.branch] += p.sign * u_term
                if len(o_arr):
                    dk[o_arr] = 0.0
                info += np.square(G @ (-b[:, None] * dk)).sum(1)
    return info


def fill_references(pairs: Sequence[Pair], default: Reference) -> list[Pair]:
    """Pairs with the adapter's reference where they carry none."""
    return [p if p.reference is not None else replace(p, reference=default) for p in pairs]


def setup(case: Case, pairs: Sequence[Pair], *, method: Method | None = None, x_tier: Sequence[str] | None = None
          ) -> tuple[Objective, np.ndarray, np.ndarray, np.ndarray]:
    """The objective the calibration fits: one θ per corridor (parallel branches of one kind share it), the prior σ by
    kind, tightened where the impedance is sourced (`x_tier` per branch; a corridor is sourced as soon as one of its
    branches is). Returns (objective, corridor per branch, σ per corridor, sourced per corridor)."""
    method = method or Method()
    x0 = effective_reactance(case)
    key = [(min(a, b), max(a, b), k) for a, b, k in zip(case.f, case.t, case.branch_kind)]
    gid = {k: i for i, k in enumerate(dict.fromkeys(key))}
    group = np.array([gid[k] for k in key])
    sig_g = np.full(len(gid), float(method.sigma_line))
    sig_g[group[np.asarray(case.branch_kind) == "transformer"]] = method.sigma_transformer
    tier = np.asarray(x_tier if x_tier is not None else ["prior"] * case.nl, dtype=object)
    if len(tier) != case.nl:
        raise NetworkError(f"x_tier has {len(tier)} rows for {case.nl} branches")
    unknown = sorted(set(tier) - set(TIERS))
    if unknown:
        raise NetworkError(f"unknown impedance tier(s) {unknown}: expected one of {TIERS}")
    sourced = np.zeros(len(gid), bool)
    for t, sg in method.sigma_sourced.items():
        np.minimum.at(sig_g, group[tier == t], sg)
        sourced[group[tier == t]] = True
    return Objective(Grid(case), pairs, x0, group, sig_g, method), group, sig_g, sourced


def fit_identified(obj: Objective, sig_g: np.ndarray, sourced: np.ndarray, idx, status: dict | None = None
                   ) -> tuple[np.ndarray, np.ndarray, dict]:
    """The calibration on the pairs `idx`: fit every corridor, keep the prior corridors the data identify and the fit
    does not hold at the bound, then refit with only those free. Returns (θ, calibrated per corridor, counts)."""
    st = {} if status is None else status
    th_free = fit(obj, idx, status=st.setdefault("identify", {}))
    info = identified(obj, th_free, idx=idx)
    ident = (info * sig_g ** 2 >= obj.method.id_ratio) & ~sourced  # the data cut a prior variance by ≥ 20%
    clipped = ident & (np.abs(th_free) >= obj.method.theta_max * (1 - 1e-6))
    cal_g = ident & ~clipped
    th = fit(obj, idx, free=cal_g, status=st.setdefault("shipped", {})) if cal_g.any() else np.zeros(obj.ng)
    return th, cal_g, {"identified_corridors": int(ident.sum()), "clipped_corridors": int(clipped.sum()), "info": info}


def holdout_split(pairs: Sequence[Pair], method: Method) -> tuple[np.ndarray, np.ndarray, set]:
    """(train indices, held-out indices, held-out elements): `method.holdout` of the monitored elements, seeded. Pairs
    that share a monitored element or a monitored branch are held out together: a constraint published without an
    element name is keyed by its own id (`targets.pairs_from_fit`), so the branch is what keeps one branch under
    several contingencies, or under two names, on one side of the split. A held-out pair whose contingency was inferred
    (`Pair.inferred`) is scored nowhere: its outage is the one whose prior shift-factor row best fits that pair's own
    observed row, so scoring it there would grade the fit on the data that chose the outage. It stays out of training too, with the rest of its group;
    `calibrate` counts it as `heldout_inferred_unscored`."""
    rng = np.random.default_rng(method.seed)
    parent = list(range(len(pairs)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    first: dict[tuple, int] = {}
    for i, p in enumerate(pairs):
        for tag in (("element", p.element), ("branch", int(p.branch))):
            parent[find(i)] = find(first.setdefault(tag, i))
    groups: dict[int, list[int]] = {}
    for i in range(len(pairs)):
        groups.setdefault(find(i), []).append(i)
    by_label = {min(pairs[i].element for i in g): g for g in groups.values()}  # a group is named by its first element
    labels = sorted(by_label)
    size = max(1, int(round(method.holdout * len(labels))))
    held = set(rng.choice(labels, size=size, replace=False)) if labels else set()
    test = {i for lab in held for i in by_label[lab]}
    tr = np.array([i for i in range(len(pairs)) if i not in test], dtype=int)
    te = np.array(sorted(i for i in test if not pairs[i].inferred), dtype=int)
    return tr, te, {pairs[i].element for i in test}


# ---- the sign test on natural experiments ----------------------------------------------------------------------
@dataclass(frozen=True)
class SignTest:
    """The sign test's numbers. `radius_km` is the candidate lines' distance from the moved buses (None: every branch,
    for a case with no geography)."""

    radius_km: float | None = 40.0
    max_candidates: int = 400
    moved: float = 0.02  # a bus moved when its step exceeds this
    min_moved: int = 4
    threshold: float = 0.8
    min_events: int = 20


def _candidates(case: Case, obj: Objective, moved_buses: np.ndarray, p: Pair, cfg: SignTest) -> list[int]:
    if cfg.radius_km is None:
        near = np.arange(case.nl)
    else:
        if case.bus_lon is None or case.bus_lat is None:
            raise NetworkError("the sign test's radius needs bus coordinates: set SignTest(radius_km=None) on a case "
                               "without geography")
        lon, lat = case.bus_lon, case.bus_lat
        mx, my = lon[moved_buses], lat[moved_buses]
        mid_lon = (lon[case.f] + lon[case.t]) / 2
        mid_lat = (lat[case.f] + lat[case.t]) / 2
        dmin = np.min(np.hypot((mid_lon[:, None] - mx[None]) * 0.86, mid_lat[:, None] - my[None]), axis=1) * 111
        near = np.flatnonzero(dmin < cfg.radius_km)
    return [int(k) for k in near if k != p.branch and k not in p.outage and obj.on[k]][:cfg.max_candidates]


def sign_test(case: Case, obj: Objective, th: np.ndarray, events: Sequence[TopologyEvent],
              cfg: SignTest | None = None) -> dict:
    """Score each event's predicted step against what the market published (module docstring, step 7)."""
    cfg = cfg or SignTest()
    pair_by_key = {p.key: i for i, p in enumerate(obj.pairs)}
    b = obj.b(th)
    out = []
    for ev in events:
        rec = {"key": ev.key, "day": ev.day}
        if ev.why:
            out.append({**rec, "testable": False, "why": ev.why})
            continue
        i = pair_by_key.get(ev.key)
        if i is None:
            out.append({**rec, "testable": False, "why": "pair not mapped to the model"})
            continue
        p = obj.pairs[i]
        mb = np.asarray(ev.buses, int)
        st = np.asarray(ev.steps, float)
        st = st - np.median(st)
        moved = np.abs(st) > cfg.moved
        if moved.sum() < cfg.min_moved:
            out.append({**rec, "testable": False, "why": f"{int(moved.sum())} moved buses on the model"})
            continue
        lu = obj.g.factor(b, np.array(p.outage, int))
        if lu is None or obj.g.cut(lu, p):
            out.append({**rec, "testable": False, "why": "the pair's contingency islands its element or buses"})
            continue
        u = obj.g.solve(lu, obj.g.unit(p.branch))
        preds = []
        for k in _candidates(case, obj, mb[moved], p, cfg):
            w = obj.g.solve(lu, obj.g.unit(k))
            ptdf_kk = b[k] * (w[case.f[k]] - w[case.t[k]])
            if abs(1 - ptdf_kk) < 1e-6:
                continue
            lodf = p.sign * b[p.branch] * (w[case.f[p.branch]] - w[case.t[p.branch]]) / (1 - ptdf_kk)
            delta = lodf * b[k] * w  # change of the pair's row when k opens
            dv = delta[mb] - np.median(delta[mb])
            preds.append((k, dv))
        if not preds:
            out.append({**rec, "testable": False, "why": "no candidate outages"})
            continue
        order = np.argsort(-np.abs(st[moved]))
        idx = np.flatnonzero(moved)[order]
        A, Bh = idx[0::2], idx[1::2]

        def score(dv, sel):
            return float(dv[sel] @ st[sel]) / (np.linalg.norm(dv[sel]) * np.linalg.norm(st[sel]) + 1e-12)

        best = max(preds, key=lambda kv: abs(score(kv[1], A)))
        direction = np.sign(score(best[1], A)) or 1.0
        pred_b = direction * best[1][Bh]
        agree = float(np.mean(np.sign(pred_b) == np.sign(st[Bh])))
        out.append({**rec, "testable": True, "moved_model_buses": int(moved.sum()), "candidates": len(preds),
                    "chosen_outage": case.branch_label(int(best[0])),
                    "direction": "outage" if direction > 0 else "restoration",
                    "train_corr": round(abs(score(best[1], A)), 3), "heldout_buses": int(len(Bh)),
                    "heldout_sign_agreement": round(agree, 3)})
    tested = [e for e in out if e.get("testable")]
    nb = sum(e["heldout_buses"] for e in tested)
    agree = sum(e["heldout_sign_agreement"] * e["heldout_buses"] for e in tested) / nb if nb else None
    return {"events": len(out), "testable": len(tested), "heldout_buses": nb,
            "sign_agreement": round(agree, 3) if agree is not None else None, "threshold": cfg.threshold,
            "passes": bool(agree is not None and agree >= cfg.threshold and len(tested) >= cfg.min_events),
            "verdict": _verdict(len(tested), agree, cfg), "detail": out}


def _verdict(n: int, agree, cfg: SignTest) -> str:
    if n == 0:
        return "not testable yet: no natural-experiment event maps onto the model"
    s = f"{agree:.0%} held-out sign agreement on {n} events"
    if n < cfg.min_events:
        return s + f"; the bar needs ≥ {cfg.min_events} clean events (have {n})"
    return s + ("; passes the bar" if agree >= cfg.threshold else "; below the bar")


# ---- driver ---------------------------------------------------------------------------------------------------
@dataclass(frozen=True, eq=False)
class Calibration:
    """The shipped calibration: `x` per branch (the case's own reactance times exp(θ)), its `tier` (one of `TIERS`),
    `theta`/`info` per branch, `calibrated` per branch and per corridor (`cal_g`), and the report (`summary`,
    `pair_rows`, `sign_test`). `objective` lets a caller measure other reactances."""

    x: np.ndarray
    tier: np.ndarray
    calibrated: np.ndarray
    theta: np.ndarray
    info: np.ndarray
    group: np.ndarray
    cal_g: np.ndarray
    sig_g: np.ndarray
    objective: Objective
    th: np.ndarray
    summary: dict
    pair_rows: list[dict]
    sign_test: dict


def calibrate(case: Case, adapter: MarketAdapter, *, method: Method | None = None,
              x_tier: Sequence[str] | None = None, sign: SignTest | None = None,
              conductor_catalog: Path | str | None = None, log=lambda *_: None) -> Calibration:
    """Steps 2 to 7 for `case` against `adapter`'s market. `x_tier` is the impedance tier per branch (default all
    `prior`). `conductor_catalog` is the catalogue a `conductor-derived` tier was computed from: it is required when any
    branch has that tier and recorded (its SHA-256) in the summary, so a tier never claims a catalogue nobody can name."""
    method = method or Method()
    if not isinstance(adapter, MarketAdapter):
        raise NetworkError("adapter must provide name, reference, pairs(case) and events(case, pairs)")
    tiers = np.asarray(x_tier if x_tier is not None else ["prior"] * case.nl, dtype=object)
    catalogue = _catalogue_stamp(conductor_catalog, needed=bool((tiers == "conductor-derived").any()))
    mapped, stats = adapter.pairs(case)
    too_few = sum(len(p.buses) < method.min_buses for p in mapped)
    pairs = fill_references([p for p in mapped if len(p.buses) >= method.min_buses], adapter.reference)
    log(f"  registry → model: {len(pairs)} pairs ({too_few} with too few buses)")
    obj, group, sig_g, sourced = setup(case, pairs, method=method, x_tier=tiers)
    th0 = np.zeros(obj.ng)
    tr, te, test_el = holdout_split(pairs, method)
    cv_status: dict = {}
    th_cv = fit_identified(obj, sig_g, sourced, tr, cv_status)[0] if len(tr) else th0
    cv = {"train_prior": pair_metrics(obj, th0, tr), "train_calibrated": pair_metrics(obj, th_cv, tr),
          "heldout_prior": pair_metrics(obj, th0, te), "heldout_calibrated": pair_metrics(obj, th_cv, te)}
    log(f"  held-out RMS SF error {cv['heldout_prior']['rms_median']} → {cv['heldout_calibrated']['rms_median']}")
    status: dict = {}
    withheld = None
    if pairs:
        th, cal_g, ident = fit_identified(obj, sig_g, sourced, np.arange(len(pairs)), status)
        stuck = [f"{k}: {v['message']}" for k, v in status.items() if not v.get("success", True)]
        if stuck:  # a fit that stopped short is no calibration: nothing is tiered calibrated and every X stays its own
            withheld = (f"the fit did not converge ({'; '.join(stuck)}): no branch is tiered calibrated and every reactance "
                        "keeps its prior; raise Method.maxiter or look at the pairs")
            log(f"  {withheld}")
            th, cal_g = th0, np.zeros(obj.ng, bool)
    else:
        th, cal_g = th0, np.zeros(obj.ng, bool)
        ident = {"identified_corridors": 0, "clipped_corridors": 0, "info": np.zeros(obj.ng)}
    info = ident.pop("info")
    allm = {"prior": pair_metrics(obj, th0, range(len(pairs))), "calibrated": pair_metrics(obj, th, range(len(pairs)))}
    calibrated = cal_g[group]
    x = case.branch[:, BR_X] * np.exp(th[group])  # θ is 0 off the calibrated corridors: their own X stands
    tier = tiers.copy()
    tier[calibrated] = "calibrated"
    signs = sign_test(case, obj, th, adapter.events(case, pairs), sign)
    log(f"  sign test: {signs['verdict']}")
    moved = th[cal_g]
    rows0, rows1, rows_cv = obj.rows(th0), obj.rows(th), obj.rows(th_cv)
    held = {int(i) for i in te}
    pair_rows = []
    for i, p in enumerate(pairs):
        if rows0[i] is None or rows1[i] is None:
            continue
        cv_err = _pair_rms(p, rows_cv[i]) if i in held and rows_cv[i] is not None else None
        pair_rows.append({"key": p.key, "branch": int(p.branch), "label": case.branch_label(p.branch),
                          "heldout": i in held, "buses": int(len(p.buses)), "inferred_contingency": p.inferred,
                          "rms_prior": _pair_rms(p, rows0[i]), "rms_calibrated": _pair_rms(p, rows1[i]),
                          "rms_heldout": cv_err})
    summary = {
        "market": adapter.name, "mapping": stats, "pairs": len(pairs), "pairs_dropped_too_few_buses": too_few,
        "pairs_used": sum(r is not None for r in rows0), "elements": len({p.element for p in pairs}),
        "heldout_elements": len(test_el), "heldout_pairs": len(te),
        # held-out pairs whose contingency was inferred from their own row: scored nowhere (holdout_split)
        "heldout_inferred_unscored": sum(1 for p in pairs if p.element in test_el and p.inferred),
        "heldout": {"prior": cv["heldout_prior"], "calibrated": cv["heldout_calibrated"]},
        "train": {"prior": cv["train_prior"], "calibrated": cv["train_calibrated"]},
        "all": allm, "calibrated_branches": int(calibrated.sum()), "calibrated_corridors": int(cal_g.sum()),
        **ident, "fit": {**status, **({"heldout": cv_status["shipped"]} if "shipped" in cv_status else {})},
        "withheld": withheld,
        "x_change_calibrated": {"median_abs_log": round(float(np.median(np.abs(moved))), 3) if len(moved) else None,
                                "p90_abs_log": round(float(np.percentile(np.abs(moved), 90)), 3) if len(moved) else None},
        "sign_test": {k: v for k, v in signs.items() if k != "detail"},
        "sigma": {"line": method.sigma_line, "transformer": method.sigma_transformer, "sf": method.sigma_sf,
                  "n_eff": method.n_eff, **method.sigma_sourced},
        "sourced_corridors": int(sourced.sum()), "conductor_catalog": catalogue,
    }
    return Calibration(x=x, tier=tier, calibrated=calibrated, theta=th[group], info=info[group], group=group, cal_g=cal_g,
                       sig_g=sig_g, objective=obj, th=th, summary=summary, pair_rows=pair_rows, sign_test=signs)


def _pair_rms(p: Pair, row: np.ndarray) -> float:
    """One pair's error as `pair_metrics` measures it: the RMS of the model's row against the published one, the mean
    removed from both only for an `offset` reference."""
    s = row[p.buses]
    d = (s - s.mean()) - (p.y - p.y.mean()) if p.reference is not None and p.reference.kind == "offset" else s - p.y
    return round(float(np.sqrt(np.mean(d ** 2))), 4)


def _catalogue_stamp(path: Path | str | None, *, needed: bool) -> dict | None:
    """Stamp of the conductor catalogue file (its name and SHA-256); refuses when a `conductor-derived` branch has no
    catalogue to point at. The catalogue itself stays with its owner: only the path comes in."""
    if path is None:
        if needed:
            raise NetworkError("a branch is conductor-derived but no conductor_catalog was given: nothing to source it")
        return None
    p = Path(path)
    if not p.is_file():
        raise NetworkError(f"conductor catalogue not found: {p}")
    return {"file": p.name, "sha256": hashlib.sha256(p.read_bytes()).hexdigest()}


__all__ = ["Calibration", "Grid", "MarketAdapter", "Method", "NetworkError", "OFFSET", "Objective", "Pair", "Reference",
           "SignTest", "THETA_MAX", "TIERS", "TopologyEvent", "calibrate", "effective_reactance", "fill_references",
           "fit", "fit_identified", "holdout_split", "identified", "pair_metrics", "published_reference", "setup",
           "sign_test"]
