"""CAISO's time base and its adapters onto the canonical timeline (`chatlmp_markets.timeline`: an interval's time is
the UTC instant it ends at).

**What OASIS publishes.**
- Every price, schedule and forecast report carries `INTERVALSTARTTIME_GMT` and `INTERVALENDTIME_GMT`, ISO stamps with
  a `-00:00` offset. **These are authoritative**: the adapters take the interval end from the GMT column.
- Alongside them, the Pacific operating day `OPR_DT`, hour `OPR_HR` and interval `OPR_INTERVAL` (0 in hourly reports,
  1 to 4 in fifteen-minute ones, 1 to 12 in five-minute ones). They are cross-checked against the GMT stamps, and a
  disagreement is reported, never silently trusted.
- Bid files (`PUB_BID`) carry local wall stamps without an offset plus their GMT twins; reference lists (`ATL_*`)
  carry effective dates in both.

**CAISO's hour numbering ("clock, repeated hour 25").** The published file format of a fall-back day (checked against
your own files when they are read: a mismatch is an `hour_label` issue): `OPR_HR` h is the hour that starts at local 00:00 + (h - 1) h, the first (daylight) pass of 01:00 is
HE2, and the second (standard) pass is labelled **HE25**, listed last although it is the third hour of the day.
- This is *not* the timeline's `sequential` numbering, whose HE n ends n elapsed hours after midnight (that would put
  HE3 at 09:00-10:00 GMT instead of 10:00-11:00, and HE25 on the next day). This module therefore builds the mapping
  on `timeline.to_utc` itself.
- The spring-forward day was not sampled. The clock reading has 23 labels there (HE3 does not exist); a file that
  numbers it HE1..HE23 instead shows up as `hour_label` issues against the GMT stamps, which still parse.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from chatlmp_markets import timeline as tl

BASE = "PT"  # the Pacific operating day (timeline base PT, America/Los_Angeles)
GMT = "UTC"  # the time base of the *_GMT columns
REPEATED_HOUR = 25  # the label of the second pass through 01:00 on the fall-back day
UTC = timezone.utc


class ClockError(ValueError):
    """A stamp or label that does not name an instant on CAISO's clock."""


def gmt(stamp: str) -> datetime:
    """An OASIS GMT stamp (`2026-10-01T07:00:00-00:00`, also `...Z` or `+00:00`) as a timezone-aware UTC datetime.
    A stamp without an offset is refused: the *_GMT columns always carry one."""
    s = (stamp or "").strip()
    if not s:
        raise ClockError("empty GMT stamp")
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        t = datetime.fromisoformat(s)
    except ValueError as e:
        raise ClockError(f"not an ISO stamp: {stamp!r}") from e
    if t.tzinfo is None:
        raise ClockError(f"GMT stamp {stamp!r} carries no offset")
    return t.astimezone(UTC)


def opr_day(text: str) -> date:
    """`OPR_DT` (`YYYY-MM-DD`, sometimes with a time part) as a date."""
    s = (text or "").strip()
    try:
        return date.fromisoformat(s[:10])
    except ValueError as e:
        raise ClockError(f"not an operating day: {text!r}") from e


def is_fall_back(day: date) -> bool:
    return tl.hours_in_day(day, BASE) == 25


def is_spring_forward(day: date) -> bool:
    return tl.hours_in_day(day, BASE) == 23


def hour_labels(day: date) -> list[int]:
    """The day's `OPR_HR` labels in time order: 1..24; without 3 on the spring-forward day; 1, 2, 25, 3..24 on the
    fall-back day."""
    if is_spring_forward(day):
        return [h for h in range(1, 25) if h != 3]
    if is_fall_back(day):
        return [1, 2, REPEATED_HOUR, *range(3, 25)]
    return list(range(1, 25))


def hour_end(day: date, he: int) -> datetime:
    """The UTC end of `OPR_HR` `he` of operating day `day`, in CAISO's numbering (module docstring)."""
    if not isinstance(he, int) or isinstance(he, bool):
        raise ClockError(f"OPR_HR must be an int, not {he!r}")
    if he not in hour_labels(day):
        raise ClockError(f"OPR_HR {he} does not exist on {day} (labels {hour_labels(day)})")
    if he == REPEATED_HOUR:
        start = tl.to_utc(datetime(day.year, day.month, day.day, 1), BASE, repeated=True)
    else:
        wall = datetime(day.year, day.month, day.day) + timedelta(hours=he - 1)
        start = tl.to_utc(wall, BASE, repeated=False)
    return start + timedelta(hours=1)


def hour_of(end: datetime) -> tuple[date, int]:
    """The (`OPR_DT`, `OPR_HR`) of the hour that ends at UTC `end` (any instant inside the hour, exclusive of its
    start, maps to that hour)."""
    if end.tzinfo is None:
        raise ClockError("hour_of takes a timezone-aware datetime")
    start = (end.astimezone(UTC) - timedelta(microseconds=1)).replace(minute=0, second=0, microsecond=0)
    wall, repeated = tl.from_utc(start, BASE)
    day = wall.date()
    if repeated:
        return day, REPEATED_HOUR
    return day, wall.hour + 1


def interval_end(day: date, he: int, interval: int, seconds: int) -> datetime:
    """The UTC end of sub-hourly interval `interval` (1-based; 0 means the hour itself) of `OPR_HR` `he`."""
    end = hour_end(day, he)
    if interval == 0 or seconds == 3600:
        return end
    per = 3600 // seconds
    if 3600 % seconds or not 1 <= interval <= per:
        raise ClockError(f"OPR_INTERVAL {interval} does not fit {seconds}-second intervals ({per} per hour)")
    return end - timedelta(seconds=seconds * (per - interval))


def interval_of(end: datetime, seconds: int) -> tuple[date, int, int]:
    """(`OPR_DT`, `OPR_HR`, `OPR_INTERVAL`) of the interval ending at UTC `end` (`OPR_INTERVAL` 0 when hourly)."""
    day, he = hour_of(end)
    if seconds >= 3600:
        return day, he, 0
    into = (end.astimezone(UTC) - (hour_end(day, he) - timedelta(hours=1))).total_seconds()
    return day, he, int(round(into / seconds))


def local_wall(stamp: str) -> datetime:
    """A local wall stamp without an offset (`PUB_BID`'s `STARTTIME`), as a naive datetime. Repeated wall times are
    ambiguous by nature; use the GMT twin column for the instant."""
    s = (stamp or "").strip().replace(" ", "T")
    try:
        t = datetime.fromisoformat(s)
    except ValueError as e:
        raise ClockError(f"not a wall stamp: {stamp!r}") from e
    if t.tzinfo is not None:
        raise ClockError(f"wall stamp {stamp!r} unexpectedly carries an offset")
    return t


def operating_day(end: datetime) -> date:
    """The Pacific operating day an interval ending at `end` belongs to."""
    return tl.operating_day(end, BASE)


__all__ = ["BASE", "GMT", "REPEATED_HOUR", "ClockError", "gmt", "opr_day", "is_fall_back", "is_spring_forward",
           "hour_labels", "hour_end", "hour_of", "interval_end", "interval_of", "local_wall", "operating_day"]
