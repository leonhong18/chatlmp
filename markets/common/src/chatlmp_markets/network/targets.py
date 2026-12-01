"""What a market publishes to calibrate against, and the residual of a model against each published observable.

A market package declares its observables (`MarketTargets`, as data) and supplies the evidence in the forms
below; this module computes one residual per observable and collects them (`report`). A market's numbers never live
here. It writes nothing to disk.

- **Shift factors** (`pairs_from_fit`, `shift_factor_residuals`): an `infer.Fit` over a market's published prices
  becomes calibration `Pair`s (`calibrate.py`); the residual is the same error measure the calibration reports.
- **Loss factors** (`ac_loss_factors`, `loss_factor_residuals`): marginal-loss factors computed with the core's AC solver
  (`chatlmp.engine.acpf`) on the slice, against a market's published `losses.LossFactors` (loss factors as an
  observable). This needs an AC-capable case: resistances, voltages and Q data. A DC-only case is refused.
- **Limits and flows** (`limit_flow_residuals`), **tie flows** (`tie_flow_residuals`): a market's published rows against
  the model's flows, which the caller solves; one sign convention, the published one (`sign` per branch).
- **Yardsticks** (`yardstick_report`): the published circuit-km bands, as inputs. Without an official figure (several
  markets have none) the measure is reported and not judged.

`ok` is True or False only when a market states a bar for it (`Published.bars`), else None: this module never decides
what is good enough for a market.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal

import numpy as np
import scipy.sparse as sp
import scipy.sparse.linalg as spla
from chatlmp.engine.acpf import ACOptions, ACResult, ac_power_flow
from chatlmp.engine.network import Topology, bus_types, make_ybus, topology
from chatlmp.model.case import BR_R, BR_X, RATE_A, Case

from ..infer import Fit
from ..losses import LossFactors, rereference
from ..model._frozen import FrozenMap
from .calibrate import Grid, Method, NetworkError, Objective, Pair, Reference, effective_reactance, fill_references, pair_metrics

Kind = Literal["shift_factors", "loss_factors", "limits_flows", "topology", "tie_flows"]
KINDS: tuple[str, ...] = ("shift_factors", "loss_factors", "limits_flows", "topology", "tie_flows")
Status = Literal["published", "gated", "none"]


@dataclass(frozen=True)
class Published:
    """One observable of a market: `how` it is published (free text), `status` (`published`; `gated`, a
    source a key or a terms decision still stands in front of; `none`), and `bars` (metric → the highest acceptable
    value, or the lowest for a metric where higher is better: `HIGHER_IS_BETTER`), the market's own."""

    kind: Kind
    how: str = ""
    status: Status = "published"
    bars: Mapping[str, float] = field(default_factory=dict)

    def __post_init__(self):
        if self.kind not in KINDS:
            raise NetworkError(f"unknown observable {self.kind!r}: expected one of {KINDS}")
        if self.status not in ("published", "gated", "none"):
            raise NetworkError(f"{self.kind}: status {self.status!r} must be published, gated or none")


@dataclass(frozen=True)
class MarketTargets:
    """A market's declared observables. An observable not listed counts as not published."""

    market: str
    published: tuple[Published, ...]

    def __post_init__(self):
        kinds = [p.kind for p in self.published]
        dup = {k for k in kinds if kinds.count(k) > 1}
        if dup:
            raise NetworkError(f"{self.market}: observable(s) declared twice: {sorted(dup)}")

    def of(self, kind: str) -> Published | None:
        return next((p for p in self.published if p.kind == kind), None)


# ---- shift factors -----------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class ConstraintMap:
    """One published constraint on the model: monitored `branch`, `sign`, `outage`, and the `element` it monitors
    (several contingencies of one element are held out together)."""

    branch: int
    sign: float = 1.0
    outage: tuple[int, ...] = ()
    element: str | None = None
    endpoints: tuple[int, int] | None = None


def pairs_from_fit(fit: Fit, constraints: Mapping[str, ConstraintMap], node_bus: Mapping[str, int], *,
                   reference: Reference | None = None, min_buses: int = 8) -> tuple[list[Pair], dict]:
    """Calibration pairs from an `infer.Fit` (`sf`, locations × constraints): one per constraint with a map and with
    identified shift factors. Locations on one model bus are averaged. Returns (pairs, counts): `unmapped`,
    `unidentified` (the fit's own) and `too_few_buses`, by constraint."""
    unident = set(fit.identifiability.unidentified) | set(fit.identifiability.never_binding)
    pos = {loc: i for i, loc in enumerate(fit.locations)}
    obs = [(pos[loc], int(b)) for loc, b in node_bus.items() if loc in pos]
    stats: dict[str, list] = {"unmapped": [], "unidentified": [], "too_few_buses": []}
    pairs = []
    for j, key in enumerate(fit.keys):
        c = constraints.get(key)
        if c is None:
            stats["unmapped"].append(key)
            continue
        if key in unident:
            stats["unidentified"].append(key)
            continue
        by_bus: dict[int, list[float]] = {}
        for i, b in obs:
            v = fit.sf[i, j]
            if np.isfinite(v):
                by_bus.setdefault(b, []).append(float(v))
        if len(by_bus) < min_buses:
            stats["too_few_buses"].append(key)
            continue
        buses = np.array(sorted(by_bus), dtype=int)
        y = np.array([float(np.mean(by_bus[b])) for b in buses])
        pairs.append(Pair(key, c.element or key, int(c.branch), float(c.sign), tuple(int(k) for k in c.outage), buses, y,
                          c.endpoints, reference=reference))
    return pairs, stats


def shift_factor_residuals(case: Case, pairs: Sequence[Pair], *, x: np.ndarray | None = None,
                           reference: Reference | None = None, method: Method | None = None) -> dict:
    """The model's error against the published shift factors, at reactances `x` (default the case's). A pair with no
    reference takes `reference`. `pairs` counts the rows measured; a row the contingency islands is left out."""
    filled = fill_references(pairs, reference) if reference is not None else list(pairs)
    x0 = effective_reactance(case)
    if x is not None:
        x_given = np.asarray(x, float)
        if len(x_given) != case.nl:
            raise NetworkError(f"x has {len(x_given)} rows for {case.nl} branches")
        x0 = x_given * (x0 / case.branch[:, BR_X])  # the tap ratio stays the case's
    obj = Objective(Grid(case), filled, x0, np.arange(case.nl), np.ones(case.nl), method)
    return pair_metrics(obj, np.zeros(case.nl), range(len(filled)))


# ---- loss factors -------------------------------------------------------------------------------------------------
def _ds_dv(Ybus, V: np.ndarray):
    """(dS/dVa, dS/dVm) in polar form (MATPOWER dSbus_dV)."""
    Ibus = Ybus @ V
    diag_v = sp.diags(V)
    diag_i = sp.diags(Ibus)
    diag_vn = sp.diags(V / np.abs(V))
    ds_dvm = diag_v @ (Ybus @ diag_vn).conj() + diag_i.conj() @ diag_vn
    ds_dva = 1j * diag_v @ (diag_i - Ybus @ diag_v).conj()
    return ds_dva.tocsr(), ds_dvm.tocsr()


def _final_pv(case: Case, topo: Topology, res: ACResult) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(ref, pv, pq) of the final AC solution: PV buses whose generators all ended at a reactive limit are PQ."""
    ref, pv, pq = bus_types(case, topo)
    if not res.q_limited or not len(pv):
        return ref, pv, pq
    on = topo.gen_on & topo.live[topo.gen_bus]
    q_fixed = np.zeros(case.ng, bool)
    q_fixed[np.asarray(res.q_limited, int)] = True
    n_on = np.bincount(topo.gen_bus[on], minlength=case.nb)
    n_fixed = np.bincount(topo.gen_bus[on & q_fixed], minlength=case.nb)
    is_pv = np.zeros(case.nb, bool)
    is_pv[pv] = True
    is_pv[pv[n_fixed[pv] == n_on[pv]]] = False
    return ref, np.flatnonzero(is_pv), np.sort(np.setdiff1d(np.r_[pq, pv], np.flatnonzero(is_pv)))


def ac_loss_factors(case: Case, *, topo: Topology | None = None, opts: ACOptions | None = None) -> tuple[np.ndarray, ACResult]:
    """Marginal-loss factors ℓ per bus against the case's slack, from the core's AC solution, and that solution.
    One more MW injected at bus i adds ℓ_i MW of losses, the slack absorbing the change (`losses` module convention);
    ℓ of the slack is 0, and a bus outside the live island is NaN. By the adjoint of the power-flow Jacobian at the
    solution: ℓ = 1 + J⁻ᵀ∇P_slack. A case with no resistance, more than one live island, or a solve that does not
    converge is refused."""
    if np.allclose(case.branch[:, BR_R], 0.0):
        raise NetworkError("loss factors need an AC-capable case: every branch resistance is zero")
    topo = topo if topo is not None else topology(case)
    if len(topo.refs) != 1:
        raise NetworkError(f"loss factors need one live island, found {len(topo.refs)}")
    res = ac_power_flow(case, topo, opts=opts)
    if not res.converged:
        raise NetworkError(f"loss factors need a converged AC solution: {res.message or 'the solve did not converge'}")
    Ybus, _, _ = make_ybus(case, topo)
    V = res.V if res.V is not None else res.vm * np.exp(1j * np.deg2rad(res.va))
    ref, pv, pq = _final_pv(case, topo, res)
    pvpq = np.r_[pv, pq]
    ds_dva, ds_dvm = _ds_dv(Ybus, V)
    j11 = ds_dva[pvpq][:, pvpq].real
    j12 = ds_dvm[pvpq][:, pq].real
    j21 = ds_dva[pq][:, pvpq].imag
    j22 = ds_dvm[pq][:, pq].imag
    J = sp.bmat([[j11, j12], [j21, j22]], format="csc")
    grad = np.r_[np.asarray(ds_dva[ref[0], pvpq].real.todense()).ravel(),
                 np.asarray(ds_dvm[ref[0], pq].real.todense()).ravel()]
    lam = spla.splu(J.T.tocsc()).solve(grad)
    ell = np.full(case.nb, np.nan)
    ell[ref[0]] = 0.0
    ell[pvpq] = 1.0 + lam[:len(pvpq)]
    return ell, res


def _rms(v: Sequence[float]) -> float | None:
    return round(float(np.sqrt(np.mean(np.square(v)))), 6) if len(v) else None


def loss_factor_residuals(case: Case, published: LossFactors, node_bus: Mapping[str, int], *,
                          weights: Mapping[str, float] | None = None, topo: Topology | None = None,
                          opts: ACOptions | None = None) -> dict:
    """Computed ℓ against a market's published factors, node by node. `weights` (node → weight) is the published
    reference: the computed factors are moved onto it with `losses.rereference`; without it they stay on the case's
    slack, so the market's reference must be that bus. A node with no bus is left out and counted."""
    ell, res = ac_loss_factors(case, topo=topo, opts=opts)
    if weights is not None:
        unmapped = sorted(n for n in weights if n not in node_bus)
        if unmapped:
            raise NetworkError(f"reference node(s) with no model bus: {unmapped[:5]}")
    nodes = [n for n in published.factors if n in node_bus]
    missing = sorted(set(published.factors) - set(node_bus))
    computed = {n: float(ell[node_bus[n]]) for n in nodes if np.isfinite(ell[node_bus[n]])}
    if weights is not None:
        for n in weights:
            if np.isfinite(ell[node_bus[n]]):
                computed.setdefault(n, float(ell[node_bus[n]]))
    lf = LossFactors(FrozenMap(computed), "computed")
    if weights is not None:
        lf = rereference(lf, weights, published.reference)
    errs = [lf.at(n) - float(published.factors[n]) for n in nodes if n in computed]
    return {"nodes": len(errs), "unmapped_nodes": len(missing), "not_on_the_live_island": len(nodes) - len(errs),
            "rms": _rms(errs), "abs_max": round(float(np.max(np.abs(errs))), 6) if errs else None,
            "mean_error": round(float(np.mean(errs)), 6) if errs else None,
            "ac_losses_mw": round(res.losses_mw, 3)}


# ---- limits, flows and ties ----------------------------------------------------------------------------------------
@dataclass(frozen=True)
class LimitFlow:
    """A market's published limit and flow on a monitored branch (`sign` +1 when its direction is the branch's)."""

    key: str
    branch: int
    sign: float = 1.0
    limit_mw: float | None = None
    flow_mw: float | None = None


def limit_flow_residuals(case: Case, rows: Sequence[LimitFlow], flows_mw: np.ndarray) -> dict:
    """Model rating (RATE_A; 0 means unrated, left out) over published limit, and model flow against published flow
    (`flows_mw`: per branch, from → to)."""
    flows = np.asarray(flows_mw, float)
    if len(flows) != case.nl:
        raise NetworkError(f"flows_mw has {len(flows)} rows for {case.nl} branches")
    ratio, ferr, out = [], [], []
    for r in rows:
        rate = float(case.branch[r.branch, RATE_A])
        row = {"key": r.key, "branch": int(r.branch), "rate_a": rate, "limit_mw": r.limit_mw, "flow_mw": r.flow_mw,
               "model_flow_mw": float(r.sign * flows[r.branch])}
        if r.limit_mw is not None and r.limit_mw > 0 and rate > 0:
            row["rating_over_limit"] = rate / float(r.limit_mw)
            ratio.append(row["rating_over_limit"])
        if r.flow_mw is not None:
            row["flow_error_mw"] = row["model_flow_mw"] - float(r.flow_mw)
            ferr.append(row["flow_error_mw"])
        out.append(row)
    return {"constraints": len(out), "limits_compared": len(ratio), "flows_compared": len(ferr),
            "rating_over_limit_median": round(float(np.median(ratio)), 4) if ratio else None,
            "flow_error_rms_mw": _rms(ferr), "rows": out}


@dataclass(frozen=True)
class TieFlow:
    """A published tie or interchange: its `branches` as (branch, sign), `sign` +1 when the published direction is the
    branch's from → to, and the published `mw`."""

    name: str
    branches: tuple[tuple[int, float], ...]
    mw: float


def tie_flow_residuals(rows: Sequence[TieFlow], flows_mw: np.ndarray) -> dict:
    """Model tie flow (Σ sign × flow over a tie's branches) against the published one (`flows_mw`: per branch, from →
    to)."""
    flows = np.asarray(flows_mw, float)
    out, errs = [], []
    for r in rows:
        model = float(sum(sign * flows[k] for k, sign in r.branches))
        out.append({"name": r.name, "mw": r.mw, "model_mw": model, "error_mw": model - r.mw})
        errs.append(model - r.mw)
    return {"ties": len(out), "error_rms_mw": _rms(errs), "rows": out}


# ---- published yardsticks ------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Yardstick:
    """A published yardstick: `official` (None when no official figure exists; the measure is then reported and
    not judged) and the accepted band of measured / official (`low`, `high`). `source` names where the band comes from."""

    key: str
    label: str
    official: float | None
    low: float
    high: float
    source: str = ""

    def __post_init__(self):
        if self.low > self.high:
            raise NetworkError(f"yardstick {self.key!r}: low {self.low} above high {self.high}")


def yardstick_report(yardsticks: Sequence[Yardstick], measured: Mapping[str, float]) -> list[dict]:
    """One row per yardstick: the measure, its ratio to the official figure, and `ok` inside the band (None when
    either figure is missing, so nothing is judged)."""
    out = []
    for y in yardsticks:
        v = measured.get(y.key)
        ratio = None if v is None or not y.official else float(v) / float(y.official)
        ok = None if ratio is None else bool(y.low <= ratio <= y.high)
        out.append({"key": y.key, "label": y.label, "official": y.official, "measured": None if v is None else float(v),
                    "ratio": None if ratio is None else round(ratio, 4), "band": [y.low, y.high], "ok": ok, "source": y.source})
    return out


# ---- the report ----------------------------------------------------------------------------------------------------
HIGHER_IS_BETTER = ("corr_", "sign_agreement", "within_")  # metric prefixes whose bar is the lowest acceptable value


def _judge(pub: Published, measured: Mapping) -> bool | None:
    """Whether `measured` meets the market's bars: None without bars or when a barred metric was not measured. A bar
    is a ceiling, or a floor for a metric where higher is better (a correlation, a sign agreement, a share within)."""
    if not pub.bars:
        return None
    values = [measured.get(m) for m in pub.bars]
    if any(v is None for v in values):
        return None
    return all(float(v) >= float(pub.bars[m]) if m.startswith(HIGHER_IS_BETTER) else float(v) <= float(pub.bars[m])
               for m, v in zip(pub.bars, values))


def report(targets: MarketTargets, residuals: Mapping[str, Mapping], *,
           yardsticks: Sequence[Yardstick] = (), measured: Mapping[str, float] | None = None) -> dict:
    """One row per declared observable: `status` (`measured`; `gated`; `not_published`; `missing`: published, no
    evidence supplied), the metrics, and `ok` by the market's bars. Evidence for an observable the market does not
    publish is refused: a residual against nothing published is not a calibration target."""
    for kind in residuals:
        if kind not in KINDS:
            raise NetworkError(f"unknown observable {kind!r}: expected one of {KINDS}")
        pub = targets.of(kind)
        if pub is None or pub.status == "none":
            raise NetworkError(f"{targets.market} does not publish {kind}: no residual for it")
    rows = {}
    for kind in KINDS:
        pub = targets.of(kind)
        if pub is None or pub.status == "none":
            rows[kind] = {"status": "not_published", "how": pub.how if pub else "", "ok": None}
        elif kind in residuals:
            rows[kind] = {"status": "measured", "how": pub.how, "ok": _judge(pub, residuals[kind]), **dict(residuals[kind])}
        elif pub.status == "gated":
            rows[kind] = {"status": "gated", "how": pub.how, "ok": None}
        else:
            rows[kind] = {"status": "missing", "how": pub.how, "ok": None}
    return {"market": targets.market, "observables": rows,
            "yardsticks": yardstick_report(yardsticks, measured or {})}


__all__ = ["ConstraintMap", "KINDS", "LimitFlow", "MarketTargets", "Published", "TieFlow", "Yardstick", "ac_loss_factors",
           "limit_flow_residuals", "loss_factor_residuals", "pairs_from_fit", "report", "shift_factor_residuals",
           "tie_flow_residuals", "yardstick_report"]
