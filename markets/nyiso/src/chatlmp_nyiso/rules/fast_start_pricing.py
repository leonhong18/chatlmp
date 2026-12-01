"""NYISO's fast-start pricing.

Source: MST 17.1 preamble and 17.1.1.2 (for pricing, the incremental costs of Fast-Start Resources that bid ISO-
Committed Flexible include start-up and minimum-generation costs; they are dispatchable from 0 MW to their upper
limit in the pricing pass), 17.1.2.1.2.2 (RTD's second pass), 17.1.3 (day-ahead passes treat Fast-Start Resources as
dispatchable 0 to UOL); M-12 §6.1.1 and Att. C. Real-time enhanced fast-start pricing since 2020-12-15 (ER20-659-001);
day-ahead fast-start scheduling and pricing since 2025-03-18 (ER24-1655). Tables: `params/fast_start.csv`.

The transform the runs name is `fast_start_flexible`. `active(table, process, day)` says whether it applies; before
the start dates a pricing run is the dispatch run unchanged.

Implemented: the activity dates, `eligible` (start-up time and minimum run time limits) and `FlexibleFastStart`, the
transform the pricing passes run (0-to-UOL dispatch with a relaxed commitment; in real time also the ten-minute Fixed
Block Units RTC did not commit, `flexible(..., ten_minute_blocks=)`). Not built: the adjusted costs that
amortize start-up over output (`fast_start.pricing.adjusted_cost`) and the 15-minute start-up window in real time.
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import date

from chatlmp_markets.params import MissingParam

from . import Builder

TRANSFORM = "fast_start_flexible"
_FLAG = {"rt": "fast_start.rt_pricing.enabled", "da": "fast_start.dam_scheduling.enabled"}


def active(table, process: str, day: date) -> bool:
    """Whether fast-start pricing applies in `process` ("da" or "rt"; RTD-CAM counts as "rt") on `day`."""
    key = _FLAG["da" if process == "da" else "rt"]
    try:
        return bool(table.value(key, day))
    except MissingParam:
        return False  # before the first row: not in effect


def eligible(table, day: date, start_up_min: float, min_run_h: float) -> bool:
    """Whether a unit with this start-up time and minimum run time is a Fast-Start Resource on `day`."""
    return (start_up_min <= float(table.value("fast_start.eligibility.start_up_max_min", day))
            and min_run_h <= float(table.value("fast_start.eligibility.min_run_time_max_h", day)))


@dataclass(frozen=True)
class FlexibleFastStart:
    """The passes' transform (`Run.transforms`' `fast_start_flexible`): each listed Fast-Start Resource that is not off
    is dispatchable from 0 MW to its upper limit, its commitment relaxed to [0, 1]; off units in `units` are left
    alone. Each unit in `offline` is relaxed the same way even when off: RTD's pricing pass treats the Fixed Block
    Units that can start in ten minutes and that RTC has not committed as flexible (MST 17.1.2.1.2.2 (ii))."""

    units: tuple[str, ...] = ()
    offline: tuple[str, ...] = ()

    def __call__(self, problem, ctx):
        done = []
        for oid in sorted({*self.units, *self.offline}):
            o = problem.offers.get(oid)
            if o is None or o.three_part is None:
                continue
            if o.three_part.status == "off" and oid not in self.offline:
                continue
            problem.replace_offer(replace(o, three_part=replace(o.three_part, min_mw=0.0, status="relaxed")))
            done.append(oid)
        ctx.notes["fast_start_flexible"] = sorted(done)
        return problem


def flexible(units: Iterable[str], table, process: str, day: date,
             ten_minute_blocks: Iterable[str] = ()) -> FlexibleFastStart:
    """The transform for `process` on `day`: no units before fast-start pricing took effect there. `units` are the
    Fast-Start Resources; `ten_minute_blocks` the Fixed Block Units meeting Minimum Generation Levels and able to start
    in ten minutes, which RTD's pricing pass relaxes whether or not RTC committed them (real time only: the day-ahead
    passes relax committed Fast-Start Resources, MST 17.1.3)."""
    if not active(table, process, day):
        return FlexibleFastStart()
    offline = tuple(sorted(ten_minute_blocks)) if process != "da" else ()
    return FlexibleFastStart(tuple(sorted(units)), offline)


BUILDERS = (
    Builder(f"nyiso.transform.{TRANSFORM}", active, tuple(_FLAG.values()),
            doc="whether the fast-start pricing transform applies by process and day"),
)
