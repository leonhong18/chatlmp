"""Time bases and adapters: every source's local stamps to the canonical time, UTC interval ends.

The canonical time of an interval is the UTC instant it ends at: a timezone-aware `datetime` in UTC for one value,
int64 epoch seconds for arrays. Never order or join intervals by a local clock: the fall-back day repeats an hour, and
only a flag (ERCOT's DSTFlag, NYISO's time zone column, the order of rows) tells the two passes apart.

The bases the markets' sources use:

| Base | Zone | Sources |
|---|---|---|
| `UTC` | UTC | SPP's and CAISO's GMT columns; anything already canonical |
| `CPT` | America/Chicago, prevailing | ERCOT (DSTFlag / RepeatedHourFlag), SPP local columns |
| `EPT` | America/New_York, prevailing | PJM, NYISO (the repeated 1 AM hour) |
| `EST` | UTC-5 all year, no DST | MISO, IESO |
| `PT` | America/Los_Angeles, prevailing | CAISO (its own hour labels: the fall-back day's second 01:00 is HE25, listed last) |

Two numberings of hour-ending labels:
- `clock` (ERCOT, NYISO, PJM): HE h of day D is the hour that starts at wall time D 00:00 + (h - 1) hours and lasts
  one hour (hours keyed by their beginning). On the fall-back day
  the hour starting at the repeated wall time (01:00, labelled HE02) occurs twice and carries the flag. On the
  spring-forward day the label whose hour would start inside the gap (HE03 in the US zones) does not exist: sources
  omit it; one given is refused (`nonexistent="raise"`, the default) or moved to start at the gap's end
  (`"shift_forward"`, as the core does).
- `sequential`: HE n ends n elapsed hours after local midnight, so the day has HE1..HE23, HE1..HE24 or HE1..HE25 and
  no label is ambiguous. This is not CAISO's numbering: OASIS calls the second pass of the repeated hour HE25 and lists
  it last although it is the day's third hour, so a CAISO package maps its labels on `to_utc` itself.

`repeated` is True for the second pass through a repeated wall time (standard time), False for the first (daylight
time), and ignored where the wall time is not ambiguous; that is ERCOT's flag == "Y".
"""
from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from functools import cached_property
from typing import Literal
from zoneinfo import ZoneInfo

UTC_TZ = timezone.utc
Nonexistent = Literal["raise", "shift_forward"]
Numbering = Literal["clock", "sequential"]
_EPS = timedelta(microseconds=1)


class TimeError(ValueError):
    """A local stamp that cannot be placed on the canonical time base."""


class AmbiguousTime(TimeError):
    """A wall time the fall-back day repeats, given without a flag saying which pass it is."""


class NonexistentTime(TimeError):
    """A wall time the spring-forward day skips."""


@dataclass(frozen=True)
class TimeBase:
    """A source's local time: an id and an IANA zone (a fixed-offset zone for "standard time all year")."""

    id: str
    zone: str
    title: str = ""

    @cached_property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.zone)

    def __str__(self) -> str:
        return self.id


UTC = TimeBase("UTC", "UTC", "UTC (GMT)")
CPT = TimeBase("CPT", "America/Chicago", "Central Prevailing Time")
EPT = TimeBase("EPT", "America/New_York", "Eastern Prevailing Time")
EST = TimeBase("EST", "Etc/GMT+5", "Eastern Standard Time all year (UTC-5, no DST)")
PT = TimeBase("PT", "America/Los_Angeles", "Pacific Prevailing Time")
BASES: dict[str, TimeBase] = {b.id: b for b in (UTC, CPT, EPT, EST, PT)}


def base(b: TimeBase | str) -> TimeBase:
    """A TimeBase from itself or its id."""
    if isinstance(b, TimeBase):
        return b
    try:
        return BASES[b]
    except KeyError:
        raise KeyError(f"unknown time base {b!r}; known: {', '.join(BASES)}") from None


def _naive(wall: datetime) -> datetime:
    if not isinstance(wall, datetime):
        raise TypeError(f"a local wall time is a naive datetime, not {wall!r}")
    if wall.tzinfo is not None:
        raise TypeError(f"{wall!r} is timezone-aware; pass the naive local wall time")
    return wall.replace(fold=0)


def _utc(t: datetime) -> datetime:
    if not isinstance(t, datetime) or t.tzinfo is None:
        raise TypeError(f"a canonical time is a timezone-aware datetime, not {t!r}")
    return t.astimezone(UTC_TZ)


def classify(wall: datetime, b: TimeBase | str) -> Literal["unique", "ambiguous", "nonexistent"]:
    """Whether a naive wall time occurs once, twice (fall-back) or never (spring-forward) in `b`."""
    tz = base(b).tz
    w = _naive(wall)
    d0, d1 = w.replace(tzinfo=tz, fold=0), w.replace(tzinfo=tz, fold=1)
    if d0.utcoffset() == d1.utcoffset():
        return "unique"
    back = d0.astimezone(UTC_TZ).astimezone(tz).replace(tzinfo=None, fold=0)
    return "ambiguous" if back == w else "nonexistent"


def _gap_end(w: datetime, tz: ZoneInfo) -> datetime:
    """The UTC instant a spring-forward gap ends at (where pandas' shift_forward puts any wall time inside it)."""
    lo = w.replace(tzinfo=tz, fold=1).astimezone(UTC_TZ)  # before the transition
    hi = w.replace(tzinfo=tz, fold=0).astimezone(UTC_TZ)  # after it
    after = hi.astimezone(tz).utcoffset()
    while hi - lo > timedelta(seconds=1):
        mid = lo + (hi - lo) / 2
        mid = mid.replace(microsecond=0)
        if mid.astimezone(tz).utcoffset() == after:
            hi = mid
        else:
            lo = mid
    return hi


def to_utc(wall: datetime, b: TimeBase | str, *, repeated: bool | None = None,
           nonexistent: Nonexistent = "raise") -> datetime:
    """The UTC instant of a naive local wall time in base `b`. `repeated` picks the pass through a repeated wall time
    (True: the second, standard-time pass); it is required there and ignored elsewhere. A skipped wall time raises
    `NonexistentTime`, or with `nonexistent="shift_forward"` moves to the end of the gap."""
    tb = base(b)
    w = _naive(wall)
    kind = classify(w, tb)
    if kind == "ambiguous":
        if repeated is None:
            raise AmbiguousTime(f"{w} occurs twice in {tb.id} (fall-back day): say which pass (repeated=True for "
                                "the second, standard-time pass)")
        return w.replace(tzinfo=tb.tz, fold=1 if repeated else 0).astimezone(UTC_TZ)
    if kind == "nonexistent":
        if nonexistent == "shift_forward":
            return _gap_end(w, tb.tz)
        raise NonexistentTime(f"{w} does not occur in {tb.id} (spring-forward day)")
    return w.replace(tzinfo=tb.tz).astimezone(UTC_TZ)


def to_utc_abbrev(wall: datetime, b: TimeBase | str, abbrev: str) -> datetime:
    """The UTC instant of a wall time whose source gives its zone abbreviation (NYISO's "EDT"/"EST" column): the
    abbreviation picks the pass, and one that does not fit the wall time (EST in July) is refused."""
    tb = base(b)
    w = _naive(wall)
    a = abbrev.strip().upper()
    for fold in (0, 1):
        d = w.replace(tzinfo=tb.tz, fold=fold)
        if (d.tzname() or "").upper() == a and d.astimezone(UTC_TZ).astimezone(tb.tz).replace(
                tzinfo=None, fold=0) == w:
            return d.astimezone(UTC_TZ)
    raise TimeError(f"{w} {abbrev} is not a valid time in {tb.id}")


def from_utc(t: datetime, b: TimeBase | str) -> tuple[datetime, bool]:
    """(naive local wall time, repeated) of a canonical instant: the inverse of `to_utc`."""
    tb = base(b)
    local = _utc(t).astimezone(tb.tz)
    w = local.replace(tzinfo=None, fold=0)
    rep = bool(local.fold) and classify(w, tb) == "ambiguous"
    return w, rep


def operating_day(interval_end: datetime, b: TimeBase | str) -> date:
    """The operating day of the interval ending at `interval_end`: the local date it starts in (an interval ending
    at local midnight belongs to the day before)."""
    return (_utc(interval_end) - _EPS).astimezone(base(b).tz).date()


def day_start(day: date, b: TimeBase | str) -> datetime:
    """The UTC instant local midnight starts `day` at."""
    return to_utc(datetime(day.year, day.month, day.day), b, repeated=False, nonexistent="shift_forward")


def hours_in_day(day: date, b: TimeBase | str) -> int:
    """23, 24 or 25: the length of a local day in hours."""
    n = (day_start(day + timedelta(days=1), b) - day_start(day, b)) / timedelta(hours=1)
    if n != int(n):
        raise TimeError(f"{day} in {base(b).id} is not a whole number of hours long")
    return int(n)


def hour_ending_to_utc(day: date, he: int, b: TimeBase | str, *, numbering: Numbering = "clock",
                       repeated: bool | None = None, nonexistent: Nonexistent = "raise") -> datetime:
    """The UTC end of hour-ending `he` of operating day `day` (module docstring: the two numberings)."""
    if isinstance(day, datetime) or not isinstance(day, date):
        raise TypeError(f"day must be a date, not {day!r}")
    if not isinstance(he, int) or isinstance(he, bool):
        raise TypeError(f"he must be an int, not {he!r}")
    if numbering == "sequential":
        n = hours_in_day(day, b)
        if not 1 <= he <= n:
            raise TimeError(f"HE{he} does not exist on {day} in {base(b).id} ({n} hours: HE1..HE{n})")
        return day_start(day, b) + timedelta(hours=he)
    if numbering != "clock":
        raise ValueError(f"numbering must be 'clock' or 'sequential', not {numbering!r}")
    if not 1 <= he <= 24:
        raise TimeError(f"HE{he}: clock numbering runs HE1..HE24")
    start = datetime(day.year, day.month, day.day) + timedelta(hours=he - 1)
    return to_utc(start, b, repeated=repeated, nonexistent=nonexistent) + timedelta(hours=1)


def utc_to_hour_ending(end: datetime, b: TimeBase | str, *, numbering: Numbering = "clock") -> tuple[date, int, bool]:
    """(operating day, hour ending, repeated) of an hour's UTC end: the inverse of `hour_ending_to_utc`. With clock
    numbering, `repeated` flags the second pass of the fall-back day's repeated hour; it is always False for
    sequential numbering."""
    e = _utc(end)
    day = operating_day(e, b)
    if numbering == "sequential":
        h = (e - day_start(day, b)) / timedelta(hours=1)
        if h != int(h):
            raise TimeError(f"{e} is not on an hour boundary of {day} in {base(b).id}")
        return day, int(h), False
    start, rep = from_utc(e - timedelta(hours=1), b)
    if start.minute or start.second or start.microsecond:
        raise TimeError(f"{e} does not end a clock hour in {base(b).id}")
    return start.date(), start.hour + 1, rep


def interval_end(stamp: datetime, b: TimeBase | str, seconds: int, *, stamp_is: Literal["begin", "end"] = "end",
                 repeated: bool | None = None, nonexistent: Nonexistent = "raise") -> datetime:
    """The UTC end of an interval of `seconds` given by a local stamp of its beginning or its end."""
    t = to_utc(stamp, b, repeated=repeated, nonexistent=nonexistent)
    if stamp_is == "begin":
        return t + timedelta(seconds=seconds)
    if stamp_is != "end":
        raise ValueError(f"stamp_is must be 'begin' or 'end', not {stamp_is!r}")
    return t


def flags_by_order(walls: Sequence[datetime], b: TimeBase | str, keys: Sequence | None = None) -> list[bool]:
    """`repeated` flags for stamps that carry none, from their order (NYISO's repeated 1 AM hour): the first
    occurrence of an ambiguous wall time (per key, such as a zone or node) is the daylight pass, the second the
    standard pass. A third occurrence is refused. The rows must be in the source's own time order."""
    tb = base(b)
    seen: dict[tuple, int] = {}
    out = []
    cache: dict[datetime, str] = {}
    for i, w in enumerate(walls):
        w = _naive(w)
        kind = cache.get(w) or cache.setdefault(w, classify(w, tb))
        if kind != "ambiguous":
            out.append(False)
            continue
        k = (keys[i] if keys is not None else None, w)
        n = seen.get(k, 0)
        if n >= 2:
            raise AmbiguousTime(f"{w} appears {n + 1} times for {k[0]!r}; a repeated hour has two passes")
        seen[k] = n + 1
        out.append(n == 1)
    return out


def repeated_from_abbrev(abbrev: str) -> bool:
    """A zone abbreviation's pass: True for standard time (EST, CST, PST), False for daylight (EDT, CDT, PDT)."""
    a = abbrev.strip().upper()
    if len(a) == 3 and a[0] in "ECMP" and a[2] == "T" and a[1] in "SD":
        return a[1] == "S"
    raise TimeError(f"unknown zone abbreviation {abbrev!r}")


# ---- arrays ----------------------------------------------------------------------------------------------------
def to_utc_array(walls, b: TimeBase | str, repeated=None, nonexistent: Nonexistent = "raise"):
    """UTC epoch seconds (int64 array) of naive local wall times, vectorized: the same answer as `to_utc` for each
    stamp. `repeated` is a bool per stamp (or None: an ambiguous stamp then raises)."""
    import numpy as np
    import pandas as pd

    tb = base(b)
    t = pd.DatetimeIndex(pd.to_datetime(walls))
    if t.tz is not None:
        raise TypeError("pass naive local wall times")
    if repeated is None:
        amb = "raise"
    else:
        rep = np.asarray(repeated, dtype=bool)
        if rep.shape != (len(t),):
            raise ValueError(f"repeated has {rep.size} flags for {len(t)} stamps")
        amb = ~rep
    try:
        u = t.tz_localize(tb.zone, ambiguous=amb, nonexistent=nonexistent)
    except Exception as e:  # pandas' AmbiguousTimeError / NonExistentTimeError (the classes move between versions)
        name = type(e).__name__.lower()
        if "ambiguous" in name:
            raise AmbiguousTime(f"{e} in {tb.id}: pass `repeated`") from e
        if "nonexist" in name:
            raise NonexistentTime(f"{e} in {tb.id}") from e
        raise
    return u.tz_convert("UTC").tz_localize(None).to_numpy("datetime64[s]").astype("int64")


def epoch(t: datetime) -> int:
    """Epoch seconds of a canonical instant."""
    return int(_utc(t).timestamp())


def from_epoch(s: int | float) -> datetime:
    return datetime.fromtimestamp(int(s), UTC_TZ)


def ends(values: Iterable[int]) -> list[datetime]:
    """Canonical datetimes of epoch-second ends."""
    return [from_epoch(v) for v in values]
