"""Virtual bids: INCs, DECs and up-to-congestion (UTC) spreads. Day-ahead only.

Source: M11 §2.3.2, §2.3.8; OA Sch.1 §1.10.1A. Rows: `params/virtuals.csv`, `params/caps.csv`.

The rules:
- INCs, DECs and UTCs exist in the DA only (`virtual.types_da_only`), at most $2,000;
- a UTC buys at its source and sells at its sink on a posted pair list; its bid is the most it pays for the total
  LMP difference (sink - source), within plus or minus $50; it clears when the spread is at or below the bid.

What the shared engine must provide: a spread product in the DA clearing problem, an injection at the
source and a withdrawal at the sink cleared together on the LMP difference. This module checks bids and decides
clearing against given prices.
"""
from __future__ import annotations

from datetime import date

from ..tables import text_list
from . import get

READS = ("virtual.types_da_only", "virtual.utc_clears_on", "offer.utc_spread_limit_abs", "offer.virtual_and_nongen_cap")


def types(t, day: date) -> tuple[str, ...]:
    return text_list(get(t, "virtual.types_da_only", day))


def check_utc_bid(t, day: date, bid: float) -> None:
    limit = get(t, "offer.utc_spread_limit_abs", day)
    if abs(bid) > limit:
        raise ValueError(f"UTC bid {bid} is outside plus or minus {limit} $/MWh")


def check_inc_dec(t, day: date, price: float) -> None:
    cap = get(t, "offer.virtual_and_nongen_cap", day)
    if price > cap:
        raise ValueError(f"virtual bid {price} exceeds the {cap} $/MWh cap")


def utc_clears(t, day: date, bid: float, source_lmp: float, sink_lmp: float) -> bool:
    """Whether a UTC clears at given DA prices: the total LMP spread is at or below the bid."""
    if get(t, "virtual.utc_clears_on", day) != "total_lmp_difference_source_sink":
        raise ValueError("the UTC clearing rule changed; review rules/virtuals.py")
    check_utc_bid(t, day, bid)
    return sink_lmp - source_lmp <= bid
