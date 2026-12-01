"""Fast-start (extended) pricing: eligibility and composite offers.

Source: M11 §2.1.1-2.1.3 (eligibility), §2.7.1, §2.7.3-2.7.5 and §5.2.7.2 (composite offers, screening, cap); OA
Sch.1 §2.4; live 2021-09-01 (EL18-34, ER19-2722). Rows: `params/fast_start.csv`, `params/caps.csv`.

The rules:
- eligible when notification + start-up time and minimum run (or down) time are each at most 1 hour, the unit is
  committed on such an offer, and it is none of the excluded kinds (self-scheduled, pumped storage under the DA
  hydro optimizer, partial pseudo-tie, dynamically scheduled);
- relaxed to [0, 1] in the pricing run only, at the composite offer: incremental offer + start-up / (economic max x
  minimum run time, rounded up to twelfths of an hour; only during the minimum run time) + no-load / economic max;
- composites above $1,000 are screened component by component; the composite is held to $2,000, start-up adjusted
  down first, then no-load (OA Sch.1 §2.4(e)(i) real time, §2.4A(e)(i) day ahead: each is trimmed to what makes
  the composite at economic maximum $2,000, not dropped; `cap_adders`). The screen's verdict (reasonably expected costs) is not public, so the costs are
  taken as passing it, the case (e)(i) prices.

Day ahead the start-up is amortized over one hour whatever the unit's minimum run time (M11 §5.2.7.2,
`fast_start.da_min_run_hours`), and only during it: `da_composite_offer`. The engine's relaxation of the units this
module marks eligible is `chatlmp_markets.clearing.FastStartPricing` (`backcast/runs.py`), whose own cap drops a whole
component; `backcast/runs.py` trims the units' costs by `cap_adders` first. What the shared engine must provide:
nothing more.
"""
from __future__ import annotations

import math
from datetime import date

from ..tables import text_list
from . import get

READS = ("fast_start.eligible_notify_plus_startup_max", "fast_start.eligible_min_run_or_min_down_max",
         "fast_start.exclusions", "fast_start.startup_amortization_rounding", "fast_start.da_min_run_hours",
         "offer.fast_start_composite_screen_threshold", "offer.fast_start_composite_cap")


def eligible(t, day: date, notify_plus_startup_h: float, min_run_or_down_h: float, kinds: set[str] = frozenset()
             ) -> bool:
    """Whether a committed offer makes the unit an Eligible Fast-Start Resource. `kinds` are the unit's exclusion
    kinds, spelled as `fast_start.exclusions` spells them."""
    if set(kinds) & set(text_list(get(t, "fast_start.exclusions", day))):
        return False
    return (notify_plus_startup_h <= get(t, "fast_start.eligible_notify_plus_startup_max", day)
            and min_run_or_down_h <= get(t, "fast_start.eligible_min_run_or_min_down_max", day))


def amortization_hours(t, day: date, min_run_h: float) -> float:
    """The minimum run time the start-up is amortized over, in hours: rounded up to the grain (a twelfth of an hour),
    and at least one grain, so a minimum run time under five minutes counts as five minutes (M11 §2.7.1)."""
    n = get(t, "fast_start.startup_amortization_rounding", day)
    return max(math.ceil(min_run_h * n - 1e-9), 1) / n


def composite_offer(t, day: date, incremental: float, startup: float, noload: float, eco_max: float, min_run_h: float,
                    within_min_run: bool = True) -> float:
    """The composite energy offer ($/MWh) before screening and the cap."""
    if eco_max <= 0:
        raise ValueError("economic max must be > 0")
    start = startup / (eco_max * amortization_hours(t, day, min_run_h)) if within_min_run else 0.0
    return incremental + start + noload / eco_max


def da_composite_offer(t, day: date, incremental: float, startup: float, noload: float, eco_max: float) -> float:
    """The day-ahead composite energy offer: start-up over one hour, no-load over the economic maximum."""
    if eco_max <= 0:
        raise ValueError("economic max must be > 0")
    return incremental + startup / (eco_max * float(get(t, "fast_start.da_min_run_hours", day))) + noload / eco_max


def screened(t, day: date, composite: float) -> bool:
    return composite > get(t, "offer.fast_start_composite_screen_threshold", day)


def cap_adders(cap: float, incremental: float, startup: float, noload: float) -> tuple[float, float]:
    """The amortized (start-up, no-load) in $/MWh after the composite cap, for an offer whose incremental offer at
    economic maximum is `incremental` (OA Sch.1 §2.4(e)(i) real time, §2.4A(e)(i) day ahead, when the submitted costs are
    not above the reasonably expected ones): the composite at economic maximum is held to `cap`, made of the
    incremental, the no-load up to what reaches the cap, then the start-up up to what still remains. An incremental at
    or above the cap leaves no room for either (the incremental itself is held to the cap, §2.4(d), §2.4A(d))."""
    room = max(cap - incremental, 0.0)
    noload = min(noload, room)
    return min(startup, room - noload), noload


def capped(t, day: date, incremental: float, startup: float, noload: float, eco_max: float, min_run_h: float
           ) -> tuple[float, float, float]:
    """(start-up $, no-load $/h, composite $/MWh) after the composite cap (`cap_adders`): start-up is cut first, then
    no-load, and the composite never exceeds the cap, even when the incremental does (OA Sch.1 §2.4(d), (e)(i))."""
    if eco_max <= 0:
        raise ValueError("economic max must be > 0")
    cap = float(get(t, "offer.fast_start_composite_cap", day))
    hours = amortization_hours(t, day, min_run_h)
    su, nl = startup / (eco_max * hours), noload / eco_max
    su_kept, nl_kept = cap_adders(cap, incremental, su, nl)
    composite = min(incremental, cap) + su_kept + nl_kept
    if (su_kept, nl_kept) == (su, nl):
        return startup, noload, composite
    return su_kept * eco_max * hours, nl_kept * eco_max, composite
