"""Price assembly, post-hoc aggregates and price post-processing.

**Assembly.** From a solved interval's duals:

    LMP_i = λ_a(i)·(1 − ℓ_i) − Σ_k SF_ki·μ_k − Σ_g c_gi·η_g

split into components: `energy` = λ_a, `loss` = −λ_a·ℓ_i, `congestion` = −Σ SF·μ over the network rows, and each
aggregate-injection row's −c·η into the component it names (`Row.component`: "congestion" by default, "ghg" for
CAISO's GHG allocation, "nisl" for an intertie's NISL row). `lmp` is the sum.

**References.** The split depends on the reference the loss factors and shift factors are written against; the
total does not. `assemble(..., references={area: weights})` re-expresses an area's components against another
reference, a bus `{bus: 1}` or weights (PJM's load-weighted reference, CAISO's distributed load, SPP's per-BAA
weights): with ℓ̄ = Σ w ℓ and c̄_r = Σ w c_r, the new energy price is λ' = Σ_j w_j·LMP_j, the loss component
λ'·((1 − ℓ_i)/(1 − ℓ̄) − 1), and each row's term −ν_r·(c_ri − c̄_r·(1 − ℓ_i)/(1 − ℓ̄)). Every LMP is unchanged.

**Aggregates** (post-hoc). A hub, zone or interface price is the weighted mean of its members' prices,
component by component (`aggregate`). `weights` resolves a `WeightSet` at a day: `fixed` (a {node: weight} table),
`equal` (a member list), `load_lagged` (members weighted by load on the lagged day, e.g. MISO's OD−7; the caller
supplies the loads), `sensitivity` and `gen_prior_year` (the caller supplies the weights, e.g. PJM's interface
sensitivities, CAISO's prior-year generation by season). `in_opt` aggregates are priced inside the optimization,
which this module does not do: `weights` refuses them.

**Post-processing** of published-style prices:
- `clip_resplit`: IESO's clipping (App. 7.5 §23.3.1.3–6): the reference price and the LMP are clipped to
  [floor, cap]; when the reference price is clipped the loss component is rescaled by the same ratio; congestion is
  what remains, and if that changes the sign of congestion, congestion is set to 0 and the remainder goes to loss.
- `cap`: a price cap or floor (VOLL caps) on the total, the change booked to one component (default energy), with the
  uncapped total kept.
- `fill`: prices for de-energized nodes from an ordered list of fallbacks (ERCOT NP §6.6.1(1): a predetermined LMP,
  else the station average at the same voltage, else the station average, else λ); `nearest_energized` finds PJM's
  fallback, the nearest energized bus by least impedance (M11 §2.7.2).
"""
from __future__ import annotations

import math
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import date, datetime, timedelta

from ..model._frozen import ModelError
from ..model.components import CONGESTION, ENERGY, LOSS
from ..model.records import PriceOutput, WeightSet
from ..model.refs import parse_lag

LMP = "lmp"
NodePrices = dict[str, dict[str, float]]


class PriceError(ModelError):
    """Prices that cannot be assembled or post-processed: an unknown node, a reference with no weight."""


def assemble(sol, nodes: Iterable[str] | None = None, *,
             references: Mapping[str, Mapping[str, float]] | None = None) -> NodePrices:
    """Component prices per node (module docstring). `nodes` defaults to every node of the problem."""
    p = sol.problem
    if p is None or not sol.ok:
        raise PriceError(f"no prices: the solve ended {sol.status!r}")
    nodes = list(p.nodes) if nodes is None else list(nodes)
    terms: dict[str, list[tuple[str, str, float]]] = {}  # node -> [(component, row, ν)]
    for rid, r in p.rows.items():
        nu = sol.mu.get(rid) if r.kind == "constraint" else sol.eta.get(rid)
        if not nu:
            continue
        for n, c in r.nodes.items():
            terms.setdefault(n, []).append((r.component, rid, c * nu))
    ref = {}
    for a, w in (references or {}).items():
        if a not in p.areas:
            raise PriceError(f"reference for unknown area {a!r}")
        tot = float(sum(w.values()))
        if not tot > 0:
            raise PriceError(f"area {a!r}: reference weights must be positive")
        w = {n: v / tot for n, v in w.items()}
        for n in w:
            if n not in p.nodes or p.nodes[n].area != a:
                raise PriceError(f"area {a!r}: reference node {n!r} is not in the area")
        lbar = sum(v * p.nodes[n].loss for n, v in w.items())
        cbar = {rid: sum(v * r.nodes.get(n, 0.0) for n, v in w.items()) for rid, r in p.rows.items()}
        lam2 = sol.lam[a] * (1 - lbar) - sum(cbar[rid] * _nu(sol, r) for rid, r in p.rows.items())
        ref[a] = (lbar, cbar, lam2)
    out: NodePrices = {}
    for n in nodes:
        nd = p.nodes.get(n)
        if nd is None:
            raise PriceError(f"unknown node {n!r}")
        lam = sol.lam[nd.area]
        comp = {ENERGY: lam, LOSS: -lam * nd.loss, CONGESTION: 0.0}
        if nd.area in ref:
            lbar, cbar, lam2 = ref[nd.area]
            fac = (1.0 - nd.loss) / (1.0 - lbar)
            comp = {ENERGY: lam2, LOSS: lam2 * (fac - 1.0), CONGESTION: 0.0}
            for rid, r in p.rows.items():
                nu = _nu(sol, r)
                if nu and cbar[rid]:
                    comp[r.component] = comp.get(r.component, 0.0) + nu * cbar[rid] * fac
        for c, _, v in terms.get(n, ()):
            comp[c] = comp.get(c, 0.0) - v
        comp[LMP] = sum(comp.values())
        out[n] = comp
    return out


def _nu(sol, r) -> float:
    return (sol.mu if r.kind == "constraint" else sol.eta).get(r.id, 0.0)


def identity_residual(prices: Mapping[str, Mapping[str, float]]) -> float:
    """The largest |lmp − Σ components| over the nodes (0 for assembled prices, up to float rounding)."""
    worst = 0.0
    for comp in prices.values():
        s = sum(v for k, v in comp.items() if k != LMP and k != "uncapped")
        worst = max(worst, abs(comp[LMP] - s))
    return worst


def intertie_split(sol, link: str) -> dict[str, float]:
    """The price of a radial intertie's external zone split IESO's way (App. 7.5 §23.3.2): ExtLMP = IntLMP + ICP,
    ICP = ext_cong + nisl, from the link's shadow price and its NISL rows' duals, plus `hurdle`, the link's own $/MWh
    cost in the direction it flows (`LinkSpec.cost_ab`, `cost_ba`): + the export hurdle when the zone receives, − the
    import hurdle when it sends, 0 at zero flow. The link must join the zone (an area) to an internal node (`at_a` or
    `at_b`) and be lossless; zone = internal + ext_cong + nisl + hurdle holds while the flow is off zero (at zero
    flow the zone's price can sit anywhere in the gap)."""
    p = sol.problem
    l = p.links[link]
    if l.loss is not None or l.loss_rate != 0.0:
        raise PriceError(f"link {link!r}: the ICP split is defined only for a lossless intertie")
    if l.at_a is not None and l.at_b is None:
        internal, zone, s = l.at_a, l.b, 1.0
    elif l.at_b is not None and l.at_a is None:
        internal, zone, s = l.at_b, l.a, -1.0
    else:
        raise PriceError(f"link {link!r}: an intertie joins one internal node to an external zone area")
    nisl = sum(r.links.get(link, 0.0) * sol.eta.get(rid, 0.0) for rid, r in p.rows.items()
               if r.kind == "aggregate" and link in r.links)
    f = s * sol.flows.get(link, 0.0)  # > 0: the zone receives (an export)
    tol = 1e-6
    hurdle = (l.cost_ab if s > 0 else l.cost_ba) if f > tol else -(l.cost_ba if s > 0 else l.cost_ab) if f < -tol else 0.0
    return {"internal": sol.lmp(internal), "ext_cong": s * sol.link_mu[link], "nisl": s * nisl, "hurdle": hurdle,
            "zone": sol.lam[zone]}


# ---- aggregates ----------------------------------------------------------------------------------------------------
def aggregate(prices: Mapping[str, Mapping[str, float]], weights: Mapping[str, float]) -> dict[str, float]:
    """The weighted mean of member prices, component by component (weights are normalized)."""
    tot = float(sum(weights.values()))
    if not tot > 0:
        raise PriceError("aggregate weights must be positive")
    out: dict[str, float] = {}
    for n, w in weights.items():
        comp = prices.get(n)
        if comp is None:
            raise PriceError(f"aggregate member {n!r} has no price")
        for k, v in comp.items():
            out[k] = out.get(k, 0.0) + w / tot * v
    return out


_LAG = re.compile(r"^OD\s*-\s*(\d+)$")


def lag_day(day: date, lag: str) -> date:
    """The day a lag rule names: "OD-7" is seven operating days before `day`; v2's "same_interval" and "latest" read
    `day` itself (`model.refs.parse_lag`)."""
    m = _LAG.match(lag.strip())
    if m:
        return day - timedelta(days=int(m.group(1)))
    parsed = parse_lag(lag)
    if parsed is None:
        raise PriceError(f"lag rule {lag!r}: expected OD-<days>, same_interval or latest")
    return parsed.day(day)


def weights(ws: WeightSet, table, day: date, *, loads: Callable[[date], Mapping[str, float]] |
            Mapping[date, Mapping[str, float]] | None = None, values: Mapping[str, float] | None = None
            ) -> dict[str, float]:
    """A weight set's normalized weights on `day` (module docstring). `table` is the market's `ParamTable`."""
    members = table.value(ws.members, day)
    names = list(members) if isinstance(members, Mapping) else list(members) if isinstance(members, (list, tuple)) \
        else None
    if names is None or not names:
        raise PriceError(f"weight set {ws.id!r}: members {ws.members!r} must be a list of nodes or a {{node: weight}}")
    if ws.rule == "fixed":
        if not isinstance(members, Mapping):
            raise PriceError(f"weight set {ws.id!r}: rule 'fixed' needs a {{node: weight}} table")
        w = {n: float(v) for n, v in members.items()}
    elif ws.rule == "equal":
        w = {n: 1.0 for n in names}
    elif ws.rule == "load_lagged":
        d = lag_day(day, ws.lag or "")
        if loads is None:
            raise PriceError(f"weight set {ws.id!r}: rule 'load_lagged' needs the loads of {d}")
        ld = loads(d) if callable(loads) else loads.get(d)
        if ld is None:
            raise PriceError(f"weight set {ws.id!r}: no loads for {d}")
        w = {n: float(ld.get(n, 0.0)) for n in names}
    elif ws.rule == "load_same_interval":
        if loads is None:
            raise PriceError(f"weight set {ws.id!r}: rule 'load_same_interval' needs the loads of the interval")
        ld = loads(day) if callable(loads) else loads.get(day)
        if ld is None:
            raise PriceError(f"weight set {ws.id!r}: no loads for {day}")
        w = {n: float(ld.get(n, 0.0)) for n in names}
    elif ws.rule in ("sensitivity", "gen_prior_year", "input"):
        if values is None:
            raise PriceError(f"weight set {ws.id!r}: rule {ws.rule!r} needs its weights (values=)")
        w = {n: float(values.get(n, 0.0)) for n in names}
    else:
        raise PriceError(f"weight set {ws.id!r}: rule {ws.rule!r} is priced inside the optimization, not post hoc")
    tot = sum(w.values())
    if not tot > 0:
        raise PriceError(f"weight set {ws.id!r}: its weights sum to {tot} on {day}")
    return {n: v / tot for n, v in w.items()}


# ---- post-processing -----------------------------------------------------------------------------------------------
def clip_resplit(comp: Mapping[str, float], floor: float, cap: float) -> dict[str, float]:
    """IESO's clipping and re-split (module docstring) of one node's {energy, loss, congestion, lmp}."""
    e, l, c, t = (float(comp.get(k, 0.0)) for k in (ENERGY, LOSS, CONGESTION, LMP))
    t2 = min(max(t, floor), cap)
    e2 = min(max(e, floor), cap)
    l2 = l * (e2 / e) if e2 != e and e != 0 else l
    c2 = t2 - e2 - l2
    # one reading, shared with `backcast.e0.ieso_clip_resplit`: a remainder whose sign differs from the unclipped
    # congestion (including a remainder that appears where the unclipped congestion was zero) goes to the loss component
    if c2 != 0 and math.copysign(1.0, c2) != (0.0 if c == 0 else math.copysign(1.0, c)):
        c2 = 0.0
        l2 = t2 - e2
    out = dict(comp)
    out.update({ENERGY: e2, LOSS: l2, CONGESTION: c2, LMP: t2})
    return out


def cap(comp: Mapping[str, float], floor: float | None = None, ceiling: float | None = None,
        into: str = ENERGY) -> dict[str, float]:
    """The total clipped to [floor, ceiling], the change booked to component `into`; `uncapped` keeps the total."""
    t = float(comp[LMP])
    t2 = t if ceiling is None else min(t, ceiling)
    t2 = t2 if floor is None else max(t2, floor)
    out = dict(comp)
    if t2 != t:
        out[into] = out.get(into, 0.0) + (t2 - t)
        out[LMP] = t2
        out["uncapped"] = t
    return out


def fill(prices: Mapping[str, Mapping[str, float]], fallbacks: Mapping[str, Sequence]) -> NodePrices:
    """Prices for nodes that have none: each node's fallbacks in order, the first available wins. A fallback is a
    node id, a tuple of node ids (their component-wise mean over those that have prices), or a {component: value}
    mapping (a predetermined price). Nodes with no available fallback stay absent."""
    out: NodePrices = {n: dict(v) for n, v in prices.items()}
    for n, chain in fallbacks.items():
        if n in prices:
            continue
        for fb in chain:
            if isinstance(fb, Mapping):
                v = dict(fb)
                v.setdefault(LMP, sum(x for k, x in v.items() if k != LMP))
                out[n] = v
                break
            if isinstance(fb, str):
                if fb in prices:
                    out[n] = dict(prices[fb])
                    break
                continue
            have = [m for m in fb if m in prices]
            if have:
                out[n] = aggregate(prices, {m: 1.0 for m in have})
                break
    return out


def nearest_energized(edges: Iterable[tuple[str, str, float]], energized: Iterable[str],
                      nodes: Iterable[str]) -> dict[str, str]:
    """For each of `nodes`, the energized node nearest by total impedance over `edges` (a, b, |z|); unreachable nodes
    are left out (PJM's de-energized bus rule)."""
    import numpy as np
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import dijkstra

    edges = list(edges)
    names = sorted({x for a, b, _ in edges for x in (a, b)} | set(energized) | set(nodes))
    ix = {n: i for i, n in enumerate(names)}
    rows = [ix[a] for a, b, _ in edges] + [ix[b] for a, b, _ in edges]
    cols = [ix[b] for a, b, _ in edges] + [ix[a] for a, b, _ in edges]
    w = [max(float(z), 1e-12) for *_, z in edges] * 2
    G = coo_matrix((w, (rows, cols)), shape=(len(names), len(names))).tocsr()
    en = [ix[n] for n in energized]
    src = [ix[n] for n in nodes]
    if not en or not src:
        return {}
    D = dijkstra(G, indices=src)
    out = {}
    for k, n in enumerate(nodes):
        d = D[k, en]
        j = int(np.argmin(d))
        if np.isfinite(d[j]):
            out[n] = names[en[j]]
    return out


# ---- the frozen price output ---------------------------------------------------------------------------------------
def price_output(sol, *, market: str, run: str, interval_end: datetime, stamp: str, params_as_of: date,
                 nodes: Iterable[str] | None = None, references: Mapping[str, Mapping[str, float]] | None = None,
                 aggregates: Mapping[str, Mapping[str, float]] | None = None) -> PriceOutput:
    """A `model.PriceOutput` of one solved interval: node prices (and `aggregates`, {location: weights}), and every
    dual with its penalty-priced flag (invariant 5)."""
    prices = assemble(sol, nodes, references=references)
    for loc, w in (aggregates or {}).items():
        prices[loc] = aggregate(prices, w)
    return PriceOutput(market, run, interval_end, stamp, params_as_of, prices, sol.duals())


__all__ = ["LMP", "NodePrices", "PriceError", "aggregate", "assemble", "cap", "clip_resplit", "fill",
           "identity_residual", "intertie_split", "lag_day", "nearest_energized", "price_output", "weights"]
