"""Hubs and load zones: equal-weight trading hubs and load zones weighted by state-estimator load from OD-7
(BPM-002 r26 sections 5.1.2-5.1.3, eq. 5-12 and 5-13; BPM-010 r22 section 4.2.8).

Implemented: the weight rules as the tables state them (`hub_rule`, `zone_lag_days`), the day whose load weights a
zone on an operating day (`zone_weight_day`), an equal-weight hub price from member prices (`hub_price`), and a
load-weighted zone price from member loads (`zone_price`). The E0 rung uses `hub_price` to recompute each trading
hub from its members.

The shared engine must provide (not here): the aggregate-pricing step over a dated membership registry. The
members themselves are not public at the bus level: hub and zone membership is a node-registry product
(`registry:hub_members`, `registry:load_zone_members`, `<archive>/nodes/`), and member prices come from the reconstructed
network. The first seven operating days after a quarterly model change use offline weights, which the tables do
not hold: `zone_weight_day` cannot see model changes, so the caller flags those days.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, timedelta

from ..tables import value

KEYS = ("hub.trading.weight_rule", "hub.arr_zone.weight_rule", "load_zone.weight_lag_days", "load_zone.weight_basis",
        "settlement.load_zone_price_lag_days")


def hub_rule(day: date) -> str:
    return value("hub.trading.weight_rule", day)


def zone_lag_days(day: date) -> int:
    """The load-zone weight lag, checked against the settlement table's copy of the same rule."""
    lag = value("load_zone.weight_lag_days", day)
    if lag != value("settlement.load_zone_price_lag_days", day):
        raise ValueError(f"load_zone.weight_lag_days and settlement.load_zone_price_lag_days disagree on {day}")
    return int(lag)


def zone_weight_day(operating_day: date) -> date:
    """The operating day whose 24 hourly state-estimator loads (averaged) weight the zones on `operating_day`."""
    return operating_day - timedelta(days=zone_lag_days(operating_day))


def hub_price(member_prices: Sequence[float], day: date) -> float:
    """A trading hub's price: the equal-weight mean of its EPNode prices (component by component, call per
    component)."""
    if hub_rule(day) != "equal":
        raise ValueError(f"hub.trading.weight_rule on {day} is {hub_rule(day)!r}, not 'equal'")
    if not member_prices:
        raise ValueError("a hub needs at least one member price")
    return sum(member_prices) / len(member_prices)


def zone_price(member_prices: Mapping[str, float], member_loads: Mapping[str, float]) -> float:
    """A load zone's price: member prices weighted by their load shares (loads from `zone_weight_day`)."""
    if set(member_prices) != set(member_loads):
        raise ValueError("member prices and member loads name different EPNodes")
    total = sum(member_loads.values())
    if total <= 0:
        raise ValueError("a load zone needs positive member load")
    return sum(member_prices[n] * member_loads[n] for n in member_prices) / total
