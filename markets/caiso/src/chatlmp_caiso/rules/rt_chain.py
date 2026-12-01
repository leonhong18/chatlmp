"""The real-time chain: HASP → STUC → RTUC/FMM → RTD.

**Sources.** BPM-MO V107 2.3.2.2 to 2.3.2.6 and Exhibit 7-3 (`rtm.passes`; HASP hourly intertie blocks, STUC
short-start commitment with no settlement prices, RTUC whose second interval is the binding FMM, RTD with up to
`rtm.rtd.intervals_max` intervals over `rtm.rtd.horizon_max_min`), Tariff 34.6 (STUC horizon), 11.5 (FMM and RTD
both settle). Keys: `rtm.*`, `settlement.*_interval_min`, `time.*`.

**What the shared engine must provide:** a multi-interval look-ahead dispatch whose first interval binds, and
commitments carried from pass to pass (the Market's `carry_from`; `Pass.carry_da` brings the day-ahead commitments into
HASP).

**Implemented here:** each process's interval length and grid (`Market.clock`), the RTD look-ahead window, and hour-ending
labels with OASIS's numbering (HE25 is the repeated hour: `data.clock`) to canonical UTC interval ends.
"""
from __future__ import annotations

from datetime import date, datetime

from chatlmp_markets.timeline import Interval, grid, kind

from . import NeedsEngine, reader

KINDS = {300: "5min", 900: "15min", 3600: "hourly"}


def interval_seconds(process: str, day: date) -> int:
    """The interval length of a process on a day (seconds), from `Market.clock`."""
    from chatlmp_markets import clock_on

    from ..market import MARKET

    return int(clock_on(MARKET, reader().t, day)[process]["interval_min"] * 60)


def intervals(process: str, start: datetime, end: datetime, day: date) -> list[Interval]:
    """The regular intervals of a process over [start, end) (timezone-aware), canonical UTC ends."""
    return grid(start, end, kind(KINDS[interval_seconds(process, day)]))


def rtd_lookahead(day: date) -> tuple[int, int]:
    """(intervals, horizon minutes) of the RTD look-ahead."""
    r = reader(day)
    return int(r.number("rtm.rtd.intervals_max")), int(r.number("rtm.rtd.horizon_max_min"))


def hour_end_utc(day: date, he: int) -> datetime:
    """The UTC end of OASIS's OPR_HR `he` (hour-ending, Pacific) on an operating day, in CAISO's numbering: `data.clock`
    (HE25 is the repeated hour, the third of the fall-back day; `data.clock.REPEATED_HOUR`, the published file format)."""
    from ..data import clock

    try:
        return clock.hour_end(day, he)
    except clock.ClockError as e:
        raise ValueError(str(e)) from e


def look_ahead_dispatch(day: date, network):
    """An RTD or RTUC run over its look-ahead horizon, binding the first interval.

    Needs: multi-interval look-ahead and run pairs in the shared runs."""
    raise NeedsEngine("rt_chain.look_ahead_dispatch", "F9 (multi-interval look-ahead)",
                      "FMM and RTD dispatch over several intervals with the first binding")
