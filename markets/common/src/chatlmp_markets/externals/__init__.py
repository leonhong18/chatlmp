"""External areas: what lies outside a market's footprint, as the clearing problem sees it.

A market clears its own footprint. The system around it reaches the problem in five forms, all built on the clearing
core's `Problem`:

- **External equivalents** (`ExternalEquivalent`): fixed injections at interface nodes, spread by distribution factors
  and scaled to a net interchange where the market does that (MISO: schedules at interface distribution factors, Att.
  B §6.2.6.1–2; real-time external injections scaled to NSI, Att. D §4.7).
- **Loop flows** (`LoopFlow`): injections and withdrawals at buses that pass through the footprint and balance (MISO's
  `LoopFlowInjectionMW` and `LoopFlowWithdrawalMW`, Att. B §6.2.6). They move the rows' flows and, losses aside, leave
  the energy balance alone.
- **Parallel-flow forecasts** (`ParallelFlow`): MW on monitored rows that no modelled injection explains (SPP, IMP
  §4.3.1.1). They shift each row's `f0`.
- **External Asynchronous Resources** (`ExternalAsynchronousResource`): a resource behind a controllable tie, with its
  own constraint set (MISO's Manitoba, Att. B §§4.2.3, 6.2.3): an area of its own with an offer or bid, joined to the
  interface node by a `dc` link, so limits, ramp and loss are the link's and extra rows can name the link.
- **Proxy buses.** `proxy_rows` turns a `proxy` link whose far area has no balance row (`Area.balance=False`, NYISO's
  external areas) into a limit on the proxy node's injection: transactions there are ordinary offers and bids, so the
  interface limit is a row, and its dual enters the proxy's congestion. `proxy_prices` applies proxy-bus pricing rules
  (NYISO MST 17.1.6, rules 4–7: a non-competitive proxy floors import prices and caps export prices at $0).

The first four are transforms: `x(problem)` changes the problem it is given and returns it, and `x(problem, ctx)` is the
form a `runs.Chain` transform or a `PassGraph` `prepare` takes. A market's numbers (which buses, which proxies, which
floors) stay in its package.
"""
from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace

from ..clearing.constraints import Row
from ..clearing.curves import Curve
from ..clearing.prices import PriceError, cap
from ..clearing.problem import AreaSpec, Bid, LinkRamp, LinkSpec, Node, Offer, Problem
from ..model._frozen import FrozenMap, ModelError, finish
from ..model.components import CONGESTION

TOL_MW = 1e-6


class ExternalError(ModelError):
    """External-area data that cannot enter the clearing problem: a loop that does not balance, an unknown row, a proxy
    link with no node to sit on."""


def _finite(owner: str, values: Mapping[str, float]) -> None:
    for k, v in values.items():
        if not (isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)):
            raise ExternalError(f"{owner}: the value for {k!r} must be a finite number")


# ---- fixed injections -------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class ExternalEquivalent:
    """Fixed net injections at interface nodes: {node: MW}, positive into the market."""

    id: str
    injections: Mapping[str, float]

    def __post_init__(self):
        finish(self)
        _finite(f"external equivalent {self.id!r}", self.injections)

    @classmethod
    def from_factors(cls, id: str, mw: float, factors: Mapping[str, float]) -> ExternalEquivalent:
        """One schedule of `mw` spread over nodes by distribution factors (normalized)."""
        total = float(sum(factors.values()))
        if not total > 0:
            raise ExternalError(f"external equivalent {id!r}: distribution factors must sum to more than 0")
        return cls(id, {n: float(mw) * float(f) / total for n, f in factors.items()})

    def scaled(self, net: float) -> ExternalEquivalent:
        """The same shape scaled so the injections sum to `net` (a net scheduled interchange)."""
        total = float(sum(self.injections.values()))
        if abs(total) <= TOL_MW:
            raise ExternalError(f"external equivalent {self.id!r}: its injections sum to 0 and cannot be scaled")
        return replace(self, injections={n: v * float(net) / total for n, v in self.injections.items()})

    def __call__(self, problem: Problem, ctx=None) -> Problem:
        for node, mw in self.injections.items():
            problem.add_fixed(f"{self.id}:{node}", node, float(mw))
        return problem


@dataclass(frozen=True)
class LoopFlow:
    """Flow through the footprint: `injections` and `withdrawals` {node: MW, both positive}. They must balance (a loop
    that does not is external net interchange: an `ExternalEquivalent`)."""

    id: str
    injections: Mapping[str, float]
    withdrawals: Mapping[str, float]

    def __post_init__(self):
        finish(self)
        for what in (self.injections, self.withdrawals):
            _finite(f"loop flow {self.id!r}", what)
        gap = float(sum(self.injections.values())) - float(sum(self.withdrawals.values()))
        if abs(gap) > TOL_MW:
            raise ExternalError(f"loop flow {self.id!r}: injections and withdrawals differ by {gap:g} MW; use an "
                                "ExternalEquivalent for net interchange")

    def __call__(self, problem: Problem, ctx=None) -> Problem:
        for node, mw in self.injections.items():
            problem.add_fixed(f"{self.id}:in:{node}", node, float(mw))
        for node, mw in self.withdrawals.items():
            problem.add_fixed(f"{self.id}:out:{node}", node, -float(mw))
        return problem


def _flow_sign(key: str, rid: str) -> float:
    """How row `rid` takes a parallel flow given for `key`: +1 for the row itself, its scenario copies and an element's
    forward direction, −1 for the reverse direction, 0 for any other row."""
    base = rid.partition("@")[0]
    if key in (rid, base) or base == f"{key}:+":
        return 1.0
    return -1.0 if base == f"{key}:-" else 0.0


@dataclass(frozen=True)
class ParallelFlow:
    """A forecast of flow on monitored rows: {row id: MW}, added to each row's `f0`. A key may name one row, or an
    element whose two directions are `<key>:+` and `<key>:-` (`constraints.branch_rows`; the reverse row takes −MW).
    Deliverability scenario copies (`<row>@<scenario>`) shift with their row. An unknown key is refused."""

    id: str
    flows: Mapping[str, float]

    def __post_init__(self):
        finish(self)
        _finite(f"parallel flow {self.id!r}", self.flows)

    def __call__(self, problem: Problem, ctx=None) -> Problem:
        for key, mw in self.flows.items():
            exact = key in problem.rows
            paired = f"{key}:+" in problem.rows or f"{key}:-" in problem.rows
            if not exact and not paired:
                raise ExternalError(f"parallel flow {self.id!r}: no row or element {key!r} in the problem")
            for rid, r in list(problem.rows.items()):
                sign = _flow_sign(key, rid)
                if sign:
                    problem.rows[rid] = replace(r, f0=r.f0 + sign * float(mw))
        return problem


# ---- External Asynchronous Resources ------------------------------------------------------------------------------
@dataclass(frozen=True)
class ExternalAsynchronousResource:
    """A resource behind a controllable tie (module docstring). `node` is the interface node; `limit_import` and
    `limit_export` the tie's limits; `offer` (an offer curve, for imports) and `bid` (a bid curve, for exports). It
    adds an area and a node `ear:<id>` (the resource's own price is that area's λ), a `dc` link `ear:<id>` (positive
    into the market), and the offer `<id>:import` and bid `<id>:export`. Added rows may name the link."""

    id: str
    node: str
    limit_import: float
    limit_export: float
    offer: Curve | None = None
    bid: Curve | None = None
    loss: tuple[tuple[float, float], ...] | None = None
    ramp: LinkRamp | None = None

    def __post_init__(self):
        finish(self)
        if self.offer is None and self.bid is None:
            raise ExternalError(f"external asynchronous resource {self.id!r}: give an offer or a bid")

    @property
    def area(self) -> str:
        return f"ear:{self.id}"

    def __call__(self, problem: Problem, ctx=None) -> Problem:
        host = problem.nodes.get(self.node)
        if host is None:
            raise ExternalError(f"external asynchronous resource {self.id!r}: unknown node {self.node!r}")
        problem.add_area(AreaSpec(self.area))
        problem.add_node(Node(self.area, self.area))
        if self.offer is not None:
            problem.add_offer(Offer(f"{self.id}:import", self.area, self.offer))
        if self.bid is not None:
            problem.add_bid(Bid(f"{self.id}:export", self.area, self.bid))
        problem.add_link(LinkSpec(self.area, "dc", self.area, host.area, self.limit_import, self.limit_export,
                                  loss=self.loss, at_a=self.area, at_b=self.node, ramp=self.ramp))
        return problem


# ---- proxy buses ----------------------------------------------------------------------------------------------------
def proxy_rows(market, links: Iterable[LinkSpec]) -> tuple[list[LinkSpec], list[Row]]:
    """Split `links` (`clearing.links_from_market`'s) into the links that join two balanced areas and one limit row for
    each link whose far area has no balance row. Such a link must be attached at its internal end's node (`attach`).
    The row is `proxy:<link>` on that node's injection (`kind="aggregate"`, class `"proxy"`), upper the transfer limit
    into the market and lower the limit out of it, so transactions at the proxy bus are bound by it and its dual enters
    that node's congestion."""
    areas = {a.id: a for a in market.areas}
    kept: list[LinkSpec] = []
    rows: list[Row] = []
    for l in links:
        a, b = areas.get(l.a), areas.get(l.b)
        far_is_b = b is not None and not b.balance
        far_is_a = a is not None and not a.balance
        if not (far_is_a or far_is_b):
            kept.append(l)
            continue
        if far_is_a and far_is_b:
            raise ExternalError(f"link {l.id!r}: neither of its areas has a balance row")
        node = l.at_a if far_is_b else l.at_b
        if node is None:
            raise ExternalError(f"proxy link {l.id!r}: attach it at its proxy bus (links_from_market's attach=)")
        into, out = (l.limit_ba, l.limit_ab) if far_is_b else (l.limit_ab, l.limit_ba)
        rows.append(Row(f"proxy:{l.id}", {node: 1.0}, float(into), lower=-float(out), kind="aggregate", cls="proxy",
                        component=CONGESTION))
    return kept, rows


@dataclass(frozen=True)
class ProxyRule:
    """A proxy bus's pricing rule: `import_floor` on what an import is paid, `export_cap` on what an export pays (None:
    no bound). NYISO's non-competitive proxies: `ProxyRule("HQ", 0.0, 0.0)`."""

    node: str
    import_floor: float | None = None
    export_cap: float | None = None

    def __post_init__(self):
        finish(self)


def proxy_prices(prices: Mapping[str, Mapping[str, float]], rules: Iterable[ProxyRule], *,
                 into: str = CONGESTION) -> dict[str, dict[str, dict[str, float]]]:
    """{proxy: {"import": components, "export": components}}: the bus's price under each direction's rule, the change
    booked to component `into` and the unbounded total kept as `uncapped` (`clearing.cap`). Which proxies carry which
    rule is the market's."""
    out: dict[str, dict[str, dict[str, float]]] = {}
    for r in rules:
        comp = prices.get(r.node)
        if comp is None:
            raise PriceError(f"proxy {r.node!r} has no price")
        out[r.node] = {"import": cap(comp, floor=r.import_floor, into=into),
                       "export": cap(comp, ceiling=r.export_cap, into=into)}
    return out


__all__ = ["ExternalAsynchronousResource", "ExternalEquivalent", "ExternalError", "LoopFlow", "ParallelFlow",
           "ProxyRule", "proxy_prices", "proxy_rows"]
