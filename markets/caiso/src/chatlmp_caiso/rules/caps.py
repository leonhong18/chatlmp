"""Bid caps and floors (template module; offer-curve semantics).

**Sources.** Tariff 39.6.1 (energy, AS, mileage, RUC, IR caps and floors), App. A (soft and hard energy bid caps,
minimum-load cost hard cap), 30.11 (cost verification above the soft cap). Keys: `bid.*`.

**What the shared engine must provide:** offer-curve clipping to these bounds when masked offers are read.

**Implemented here:** the bounds of a bid type on a day, and clipping one price.
"""
from __future__ import annotations

from datetime import date

from . import reader

# bid type -> (floor key, cap key); the energy cap is the soft cap unless the bid is cost-verified (hard cap)
BOUNDS = {
    "energy": ("bid.energy.floor", "bid.energy.soft_cap"),
    "energy_cost_verified": ("bid.energy.floor", "bid.energy.hard_cap"),
    # Virtual Bids are not under the soft cap (39.6.1.1.1) and are rejected above the hard cap (30.7.12.5.2)
    "virtual": ("bid.energy.floor", "bid.energy.hard_cap"),
    "as": ("bid.as.floor", "bid.as.cap"),
    "reg_mileage": ("bid.reg_mileage.floor", "bid.reg_mileage.cap"),
    "ruc_availability": ("bid.ruc_availability.floor", "bid.ruc_availability.cap"),
    "ir": (None, "bid.ir.cap"),  # no IR bid floor is in the tables (a gap; params/KEYS.md)
}


def bounds(bid_type: str, day: date) -> tuple[float | None, float]:
    """(floor, cap) of a bid type ($/MWh or $/MW-h); the floor is None where the tables hold none."""
    lo, hi = BOUNDS[bid_type]
    r = reader(day)
    return (None if lo is None else r.number(lo)), r.number(hi)


def clip(price: float, bid_type: str, day: date) -> float:
    lo, hi = bounds(bid_type, day)
    return min(price if lo is None else max(price, lo), hi)
