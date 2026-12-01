"""Offer caps and price-setting limits.

Source: OA Sch.1 §1.10.1A(d)(viii)-(x) (page eff 2026-10-01, ER26-2446); M11 §2.3.2, §2.3.6.2, §2.3.9; FERC Order 831
(ER17-1567). Rows: `params/caps.csv`.

The rules:
- a market-based energy offer is capped at $1,000; when the cost-based offer lies between $1,000 and $2,000 the market
  offer may rise to it; above $2,000 the market offer is capped at $2,000;
- a cost-based offer above $2,000 is dispatched in merit order but sets at most $2,000 (a price-setting cap, not a
  dispatch cap);
- price-sensitive demand: base + the step-1 primary and synchronized penalty factors, never above the maximum;
- virtual and non-generator bids at most $2,000; demand reduction $1,000, or $2,000 when cost-verified;
- no energy offer floor was found (`offer.energy_floor` = none_found, open).

What the shared engine must provide: offer-curve semantics that keep a segment's dispatch price and its
price-setting price apart, so that a $2,500 verified segment clears in merit order and the LMP it sets is capped.
"""
from __future__ import annotations

from datetime import date

from . import get

READS = ("offer.energy_market_based_cap", "offer.cost_based_price_setting_limit",
         "offer.market_offer_cap_when_cost_above_price_setting_limit", "offer.price_sensitive_demand_cap_base",
         "offer.price_sensitive_demand_cap_max", "reserve_curve.step1_penalty_factor", "offer.virtual_and_nongen_cap",
         "offer.demand_reduction_cap", "offer.demand_reduction_cap_verified_cost", "offer.energy_floor")


def market_offer_cap(t, day: date, cost_based_offer: float) -> float:
    """The highest market-based energy offer allowed, given the unit's cost-based offer."""
    cap = get(t, "offer.energy_market_based_cap", day)
    limit = get(t, "offer.cost_based_price_setting_limit", day)
    if cost_based_offer <= cap:
        return float(cap)
    if cost_based_offer <= limit:
        return float(cost_based_offer)
    return float(get(t, "offer.market_offer_cap_when_cost_above_price_setting_limit", day))


def price_setting(t, day: date, offer_price: float) -> float:
    """The price an offer segment may set the LMP at (it is still dispatched at its own price)."""
    return min(float(offer_price), float(get(t, "offer.cost_based_price_setting_limit", day)))


def price_sensitive_demand_cap(t, day: date) -> float:
    """Base plus the first-step primary and synchronized penalty factors (one shared step-1 key), never above the
    maximum (M11 §2.3.2.1)."""
    step1 = get(t, "reserve_curve.step1_penalty_factor", day)
    total = get(t, "offer.price_sensitive_demand_cap_base", day) + 2 * step1
    return float(min(total, get(t, "offer.price_sensitive_demand_cap_max", day)))


def virtual_cap(t, day: date) -> float:
    return float(get(t, "offer.virtual_and_nongen_cap", day))


def demand_reduction_cap(t, day: date, cost_verified: bool = False) -> float:
    key = "offer.demand_reduction_cap_verified_cost" if cost_verified else "offer.demand_reduction_cap"
    return float(get(t, key, day))


def energy_floor(t, day: date) -> float | None:
    """The energy offer floor, or None where none was found (negative offers allowed)."""
    v = get(t, "offer.energy_floor", day)
    return None if v == "none_found" else float(v)
