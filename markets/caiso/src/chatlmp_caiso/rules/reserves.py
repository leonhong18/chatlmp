"""Ancillary services by region with cascading, percent-of-cap scarcity curves, and the flexible ramp product
(percent-of-cap curves and the soft/hard regime).

**Sources.** BPM-MO V107 4.1.1 (AS regions: Expanded System, System at 50% of it, eight Sub-Regions; mileage at the
Expanded System Region only), 4.2.6 to 4.2.8 (requirements, cascading Reg Up → Spin → Non-Spin, the maximum upward
capacity constraint), 7.1.3 and App. N (flexible ramp); Tariff 27.1.2.3 (ASMPs sum region shadow prices) and
27.1.2.3.1 to 27.1.2.3.5 (Scarcity Reserve Demand Curve Values as percentages of the soft or hard energy bid cap).
Keys: `reserves.*`, `scarcity.*`, `frp.*`, `product.*`.

**Curve ids** the Market's requirements name: `scarcity.<product>` and `scarcity.upward_sum` (built here),
`ir.procurement_curve` (rules.imbalance), `frp.surplus_curve` (stub below).

**What the shared engine must provide:** cumulative requirement rows over location sets, with an MCP that
sums the duals of every requirement containing the product, step demand curves from `scarcity_curve`,
and the FRP surplus demand curve from the uncertainty histogram.

**Implemented here:** the cascade, the scarcity curves under either regime, the curve keys, and the ASMP sum.
"""
from __future__ import annotations

from collections.abc import Mapping
from datetime import date

from chatlmp_markets import Market

from . import NeedsEngine, reader
from .penalties import Regime, cap

Step = tuple[float | None, float]  # (upper end of the shortage in MW, or None for "any larger"; price $/MW)


def cascade(day: date) -> tuple[str, ...]:
    """Upward AS from highest to lowest quality; empty when cascading is off. IR is outside it."""
    r = reader(day)
    return r.items("reserves.as.cascade.order", sep=">") if r.value("reserves.as.cascade.enabled") else ()


def served_by(product: str, day: date) -> tuple[str, ...]:
    """The products that may meet a product's requirement: itself and every higher-quality product."""
    order = cascade(day)
    return order[: order.index(product) + 1] if product in order else (product,)


def curve_keys(curve_id: str) -> list[str]:
    """The parameter keys a curve is built from (for checks; any date)."""
    r = reader()
    if curve_id.startswith("scarcity."):
        return r.under(curve_id + ".")
    if curve_id == "ir.procurement_curve":
        return [r.key("ir.procurement_curve.upper_bound")]
    if curve_id == "frp.surplus_curve":
        return [r.key("frp.demand_curve.price_ceiling_up"), r.key("frp.demand_curve.price_floor_down")]
    raise KeyError(f"unknown CAISO curve id {curve_id!r}")


def scarcity_curve(curve_id: str, day: date, which: Regime) -> tuple[Step, ...]:
    """The Scarcity Reserve Demand Curve of `scarcity.<product>` as steps of (shortage upper MW, $/MW) under a
    regime: each tier's percentage times the soft or hard energy bid cap (`scarcity.cap_basis`)."""
    if not curve_id.startswith("scarcity."):
        raise KeyError(f"{curve_id!r} is not a scarcity curve")
    r = reader(day)
    r.key("scarcity.cap_basis")
    base = cap(day, which)
    single = f"{curve_id}.pct_of_cap"
    if single in r.t:
        return ((None, r.number(single) / 100 * base),)
    steps: list[Step] = []
    tier = 1
    while f"{curve_id}.tier{tier}.pct_of_cap" in r.t:
        upper_key = f"{curve_id}.tier{tier}.max_mw"
        upper = r.number(upper_key) if upper_key in r.t else None
        steps.append((upper, r.number(f"{curve_id}.tier{tier}.pct_of_cap") / 100 * base))
        tier += 1
    if not steps:
        raise KeyError(f"no scarcity curve parameters for {curve_id!r}")
    return tuple(steps)


def asmp(market: Market, product: str, duals: Mapping[str, float], *, region: str,
         short_in_both: bool = False) -> float:
    """An ancillary service marginal price in an AS region (a location set id: `as_expanded_system`, `as_system`,
    `as_sub_region`): the sum of the duals of every capacity requirement whose products contain it, over that region
    or a region it sits within (`reserves.as.region_price_rule`; Tariff 27.1.2.3). Mileage rows are left out: mileage
    has its own clearing price (27.1.3). When supply of the service is short in both the Expanded System Region and a
    Sub-Region the region prices are not summed; the largest applies (the scarcity value)."""
    reader().key("reserves.as.region_price_rule")
    sets = {s.id: s for s in market.location_sets}
    if region not in sets:
        raise KeyError(f"{region!r} is not one of the Market's location sets")
    over, todo = set(), [region]
    while todo:  # the region and every set it sits within
        s = todo.pop()
        if s not in over:
            over.add(s)
            todo.extend(sets[s].within if s in sets else ())
    mine = [duals[q.id] for q in market.requirements
            if product in q.products and q.id in duals and q.kind != "mileage" and q.locations in over]
    if not mine:
        return 0.0
    return max(mine) if short_in_both else sum(mine)


def frp_surplus_curve(baa: str, interval_end, which: Regime):
    """The flexible-ramp surplus demand curve: the ramping price cap applied to the probability density of the
    uncertainty histogram, bounded by `frp.demand_curve.price_ceiling_up` and `.price_floor_down`.

    Needs: a reader of ENE_FLEX_RAMP_DC and the reserve framework's curve builders."""
    raise NeedsEngine("reserves.frp_surplus_curve", "F4 (step-curve builders) and a flex-ramp curve reader",
                      "the curve comes from the published uncertainty histogram, not from parameters")


def mileage_requirement(product: str, day: date):
    """The regulation mileage requirement (Expanded System Region only): the lowest of the capacity requirement ×
    the system mileage multiplier, the prior `reserves.reg_mileage.lookback_days` average hourly mileage, and the sum
    of resource multipliers × bid regulation capacity.

    Needs: mileage rows (a requirement in MW of mileage, priced with `penalty.ifm.reg_mileage_min.*`)."""
    raise NeedsEngine("reserves.mileage_requirement", "F4 (mileage rows)",
                      "mileage requirements are in MW of movement, not capacity")
