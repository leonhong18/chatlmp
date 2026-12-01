"""ELMP: MISO's extended pricing pass, with fast-start relaxation and Proxy Offers (BPM-002 r26 Att. B section 7,
Att. D section 6; Tariff Module A 1.F and Schedule 29A).

Dispatch comes from SCED; settled (ex-post) prices come from SCED-Pricing, which relaxes each fast-start
resource's commitment to a continuous 0-1 variable and adds its amortized commitment cost: start-up / N plus
no-load, N an online resource's minimum run time in hours (real time: rounded up to five minutes, BPM-002 r25 Att. D
6.1.2.1, pp. 167-168; day ahead: rounded up to the hour, `amortization`). In a capacity shortage, emergency demand
response and Proxy Offers enter at the Emergency Offer Floors.

Implemented (from the tables, by date): fast-start eligibility (`eligibility`, the core's record that the pricing
run reads, and `eligible`, the same rule for one unit), the amortization of commitment costs (`amortization`, which
the pricing run reads, and `amortized_cost`), the Emergency Offer Floors (`emergency_offer_floor`), and which price
settles (`settles`). Offline fast-start price setting was suspended from 2021-10-30
(`fast_start.offline.price_setting`); the tariff controls over BPM wording that still describes it (open item 4 in
`docs/sources.md`).

The shared engine must provide (not here): the fast-start pricing-run transforms (relax integer commitments of eligible
units to [0, 1], add the amortized cost terms, add Proxy Offers in shortage) applied to a dispatch run's problem
with dispatch held, and the convention that a pricing run's duals are the published prices. Masked offers
carry no start-up or no-load cost (`data.masked_offers.start_up_no_load_ramp_published`), so a back-cast infers
them and flags every ELMP price that depends on them.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from chatlmp_markets.clearing import Amortization, Eligibility, FastStartUnit

from ..tables import value

KEYS = ("elmp.available", "elmp.settlement_price", "elmp.emergency_pricing.available",
        "fast_start.online.max_notify_minutes", "fast_start.max_min_run_hours", "fast_start.offline.price_setting",
        "fast_start.offline.max_notify_minutes", "fast_start.emergency_operations.max_notify_minutes",
        "emergency_offer_floor.tier1_min", "emergency_offer_floor.tier1_max", "emergency_offer_floor.tier2_min",
        "emergency_offer_floor.tier2_max", "data.masked_offers.start_up_no_load_ramp_published")


@dataclass(frozen=True)
class Unit:
    """What eligibility needs to know about a resource (from offers, or inferred and flagged)."""

    online: bool
    notify_minutes: float
    min_run_hours: float
    fuel_limited: bool = False


def settles(day: date) -> str:
    """Which DA/RT price settles on `day`: "ex_post" (the ELMP pricing pass), per `elmp.settlement_price`."""
    if value("elmp.available", day) is not True:
        return "ex_ante"
    return value("elmp.settlement_price", day)


def eligibility(day: date) -> Eligibility:
    """The fast-start eligibility rule in force on `day`, as the clearing core's record (the pricing run's): online
    within `fast_start.online.max_notify_minutes` of notice and a minimum run of at most `fast_start.max_min_run_hours`;
    offline units only while `fast_start.offline.price_setting` is on (the tables' row decides; an open item)."""
    offline = value("fast_start.offline.price_setting", day) is True
    return Eligibility(max_start_min=float(value("fast_start.online.max_notify_minutes", day)),
                       max_min_run_min=60.0 * float(value("fast_start.max_min_run_hours", day)),
                       offline_max_start_min=float(value("fast_start.offline.max_notify_minutes", day)) if offline
                       else None)


def eligible(unit: Unit, day: date) -> bool:
    """Whether `unit` is a Fast Start Resource that the pricing pass relaxes on `day` (`eligibility`, the rule the
    pricing run reads)."""
    if value("elmp.available", day) is not True:
        return False
    rule = eligibility(day)
    u = FastStartUnit("unit", start_min=float(unit.notify_minutes), min_run_min=60.0 * float(unit.min_run_hours),
                      fuel_limited=unit.fuel_limited)
    return rule.online(u) if unit.online else rule.offline(u)


def amortization(process: str) -> Amortization:
    """How the pricing run spreads an online Fast Start Resource's start-up cost (`fast_start.startup_allocation_hours`:
    start-up / N, N the minimum run time in hours). Real time: N rounded up to the nearest five minutes (BPM-002 r25
    Att. D 6.1.2.1, pp. 167-168: start-up / (N x 12) per five-minute interval). Day ahead: N rounded up to whole
    hours, as before. Att. B 7.1.2.1 (p. 257) states no rounding for online units, but day-ahead commitment is hourly
    and eligibility caps the minimum run at one hour, so an unrounded N would charge a 30-minute unit twice its
    start-up in its one committed hour; which reading MISO applies is open (no source settles it), and the whole hour
    recovers the start-up exactly once. The start-up share applies while the unit is within N hours of its
    commitment; no-load always."""
    if process == "da":
        return Amortization("hour")
    if process == "rt":
        return Amortization("twelfth_hour")
    raise ValueError(f"process must be 'da' or 'rt', not {process!r}")


def amortized_cost(start_up: float, no_load: float, min_run_hours: float, process: str = "da") -> float:
    """$/h of commitment cost the pricing pass adds for an online Fast Start Resource within N hours of its
    commitment: start-up / N + no-load, N per `amortization(process)`."""
    n = amortization(process).run_hours(60.0 * float(min_run_hours))
    if not n > 0:
        raise ValueError(f"a minimum run time of {min_run_hours} h gives no N to spread the start-up cost over")
    return start_up / n + no_load


def emergency_offer_floor(tier: int, day: date, highest_economic_offer: float | None = None,
                          highest_emergency_offer: float | None = None) -> float:
    """The Emergency Offer Floor of a Proxy Offer (BPM-002 r25 section 5.2, p. 201). Tier I = the highest available
    economic offer, at least tier1_min, at most tier1_max. Tier II = the highest available economic or emergency
    offer, at least tier2_min, at most tier2_max, and never below the preceding Tier I floor. An offer not given is
    left out of the maximum."""
    if value("elmp.emergency_pricing.available", day) is not True:
        raise ValueError(f"emergency pricing is not in service on {day}")
    if tier not in (1, 2):
        raise ValueError("tier must be 1 or 2")

    def bounded(t: int, *offers: float | None) -> float:
        lo, hi = value(f"emergency_offer_floor.tier{t}_min", day), value(f"emergency_offer_floor.tier{t}_max", day)
        return float(min(max([float(lo), *(float(o) for o in offers if o is not None)]), float(hi)))

    tier1 = bounded(1, highest_economic_offer)
    if tier == 1:
        return tier1
    return bounded(2, highest_economic_offer, highest_emergency_offer, tier1)


def pricing_transforms(day: date):
    """The fast-start transforms of the pricing run on `day`. Needs the run framework in chatlmp-markets."""
    raise NotImplementedError("the ELMP pricing transforms need the fast-start transforms and the run framework of the "
                              "shared market engine (chatlmp-markets), which it does not provide yet")
