"""MISO's time adapters, on `chatlmp_markets.timeline` (base `EST`: UTC-5 all year).

Every MISO market report is in Eastern Standard Time all year (parameter `time.base`): no daylight saving, so no
day has 23 or 25 hours and no wall time repeats. On the US daylight-saving days the files still have HE 1..24 and
288 five-minute intervals; the prevailing-time clock in Detroit or Indianapolis is an hour off EST from March to
November, and that is the only thing the DST days change.

Two stamp conventions occur, and each adapter states which its product uses (with the evidence in its docstring):
- **hour ending** (`HE 1`..`HE 24`, `Hour 1`, `Market Hour Ending`, the DA binding constraints' ` 01`): HE h of
  day D ends at D 00:00 EST + h hours. `he_end`.
- **a wall-clock stamp** of a five-minute or hourly interval, which is either its beginning (the weekly 5-minute
  LMP zip and the 5-minute reserve prices run 00:00..23:55) or its end (the RDT scheduled-flow file runs
  00:05..24:00). `stamp_end`.
The canonical time of every record is the UTC instant its interval ends.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Literal

from chatlmp_markets.timeline import (hour_ending_to_utc, hours_in_day, interval_end, operating_day,
                                      utc_to_hour_ending)

from ._read import FormatError

BASE = "EST"
HOUR = 3600
FIVE_MIN = 300
StampIs = Literal["begin", "end"]


def he_end(day: date, he: int, name: str = "", where: str = "") -> datetime:
    """The UTC end of hour-ending `he` of operating day `day` (EST: HE 1..24 on every day)."""
    if not isinstance(he, int) or isinstance(he, bool) or not 1 <= he <= 24:
        raise FormatError(name or "?", f"{where}: hour ending {he!r} is not 1..24 (MISO is EST all year)")
    return hour_ending_to_utc(day, he, BASE)


def stamp_end(wall: datetime, seconds: int, stamp_is: StampIs) -> datetime:
    """The UTC end of the interval of `seconds` whose EST wall-clock stamp is its beginning or its end."""
    return interval_end(wall.replace(tzinfo=None), BASE, seconds, stamp_is=stamp_is)


def to_he(end: datetime) -> tuple[date, int]:
    """(operating day, hour ending) of an hour's UTC end: the inverse of `he_end`."""
    d, he, _ = utc_to_hour_ending(end, BASE)
    return d, he


def day_of(end: datetime) -> date:
    """The EST operating day an interval ending at `end` belongs to."""
    return operating_day(end, BASE)


def day_bounds(day: date) -> tuple[datetime, datetime]:
    """(start, end) of an EST operating day in UTC: always 24 hours."""
    start = datetime(day.year, day.month, day.day, 5, tzinfo=timezone.utc)
    assert hours_in_day(day, BASE) == 24
    return start, start + timedelta(hours=24)


def intervals_in_day(seconds: int) -> int:
    return 24 * HOUR // seconds
