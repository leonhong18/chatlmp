"""Interval kinds and the roll-ups between them.

An `Interval` is [end - seconds, end) on the canonical time base. Regular kinds (5-minute, 15-minute, hourly) end on
multiples of their length from the epoch, which, for every zone the markets use (whole-hour offsets), are the local
5-minute, quarter-hour and hour boundaries too. `irregular` intervals (NYISO's corrective RTD runs, ERCOT's SCED runs)
carry their own length and are weighted by it.

Two roll-ups:
- `time_weighted`: each bucket's value is the average of the intervals overlapping it, weighted by the seconds each
  spends inside it; an interval that straddles a bucket boundary is split (ERCOT's 15-minute settlement point price
  from SCED intervals; NYISO's seconds-weighted RTD intervals).
- `fixed_divisor`: each bucket's value is the sum of the values of the intervals inside it, divided by a fixed count
  (the M2M hourly shadow price = the sum of the active 5-minute values / 12: an interval with no value counts as 0).

Buckets are given by their UTC end too, as epoch-aligned multiples of `period`.
"""
from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Literal

from .bases import TimeError, _utc

UTC_TZ = timezone.utc


@dataclass(frozen=True)
class IntervalKind:
    id: Literal["5min", "15min", "hourly", "irregular"]
    seconds: int | None  # None: each interval carries its own length

    @property
    def regular(self) -> bool:
        return self.seconds is not None


FIVE_MIN = IntervalKind("5min", 300)
FIFTEEN_MIN = IntervalKind("15min", 900)
HOURLY = IntervalKind("hourly", 3600)
IRREGULAR = IntervalKind("irregular", None)
KINDS: dict[str, IntervalKind] = {k.id: k for k in (FIVE_MIN, FIFTEEN_MIN, HOURLY, IRREGULAR)}


def kind(k: IntervalKind | str) -> IntervalKind:
    if isinstance(k, IntervalKind):
        return k
    try:
        return KINDS[k]
    except KeyError:
        raise KeyError(f"unknown interval kind {k!r}; known: {', '.join(KINDS)}") from None


@dataclass(frozen=True, order=True)
class Interval:
    """[end - seconds, end), `end` a timezone-aware UTC datetime on whole seconds."""

    end: datetime
    seconds: int

    def __post_init__(self):
        e = _utc(self.end)
        if e.microsecond:
            raise TimeError(f"interval end {e} is not on a whole second")
        object.__setattr__(self, "end", e)
        if not isinstance(self.seconds, int) or isinstance(self.seconds, bool) or self.seconds <= 0:
            raise TimeError(f"interval length must be a positive int of seconds, not {self.seconds!r}")

    @property
    def start(self) -> datetime:
        return self.end - timedelta(seconds=self.seconds)

    @property
    def end_epoch(self) -> int:
        return int(self.end.timestamp())

    def aligned(self, k: IntervalKind | str) -> bool:
        """Whether it is an interval of regular kind `k`: its length, ending on a multiple of it."""
        kk = kind(k)
        return kk.regular and self.seconds == kk.seconds and self.end_epoch % kk.seconds == 0


def grid(start: datetime, end: datetime, k: IntervalKind | str) -> list[Interval]:
    """The regular intervals of kind `k` that cover [start, end): ends from the first boundary after `start` up to
    and including the first boundary at or after `end`."""
    kk = kind(k)
    if not kk.regular:
        raise TimeError("an irregular kind has no grid")
    s, e = int(_utc(start).timestamp()), int(_utc(end).timestamp())
    first = (s // kk.seconds + 1) * kk.seconds
    last = -(-e // kk.seconds) * kk.seconds
    return [Interval(datetime.fromtimestamp(t, UTC_TZ), kk.seconds) for t in range(first, last + 1, kk.seconds)]


@dataclass(frozen=True)
class SeriesIssue:
    kind: Literal["duplicate", "overlap", "gap", "misaligned"]
    at: datetime
    detail: str


def check_series(intervals: Iterable[Interval], k: IntervalKind | str) -> list[SeriesIssue]:
    """Duplicates, overlaps, gaps and (for a regular kind) misaligned intervals in a series, in time order."""
    kk = kind(k)
    xs = sorted(intervals)
    out = []
    for x in xs:
        if kk.regular and not x.aligned(kk):
            out.append(SeriesIssue("misaligned", x.end, f"{x.seconds} s ending {x.end} is not a {kk.id} interval"))
    for a, b in zip(xs, xs[1:]):
        if a == b:
            out.append(SeriesIssue("duplicate", b.end, "the same interval twice"))
        elif b.start < a.end:
            out.append(SeriesIssue("overlap", b.end, f"starts {b.start}, before the previous ends {a.end}"))
        elif b.start > a.end:
            out.append(SeriesIssue("gap", b.end, f"nothing from {a.end} to {b.start}"))
    return out


@dataclass(frozen=True)
class RollUp:
    """One bucket of a roll-up: its UTC end and length, the value, the seconds of input inside it, and how many
    input intervals contributed."""

    end: datetime
    period: int
    value: float
    covered: int
    count: int

    @property
    def complete(self) -> bool:
        return self.covered == self.period


def _check_period(period: int) -> None:
    if not isinstance(period, int) or period <= 0:
        raise TimeError(f"period must be a positive int of seconds, not {period!r}")


def time_weighted(points: Iterable[tuple[Interval, float]], period: int = 900) -> list[RollUp]:
    """Seconds-weighted averages per bucket of `period` seconds. Input intervals must not overlap; NaN values are
    left out (their seconds are not covered)."""
    _check_period(period)
    items = sorted(((iv, v) for iv, v in points if v is not None and not math.isnan(v)), key=lambda p: p[0])
    for (a, _), (b, _) in zip(items, items[1:]):
        if b.start < a.end:
            raise TimeError(f"intervals overlap: {a} and {b}")
    acc: dict[int, list[float]] = {}  # bucket end -> [Σ v·s, Σ s, count]
    for iv, v in items:
        s, e = int(iv.start.timestamp()), iv.end_epoch
        t = s
        while t < e:
            b_end = (t // period + 1) * period
            seg = min(e, b_end) - t
            a = acc.setdefault(b_end, [0.0, 0, 0])
            a[0] += v * seg
            a[1] += seg
            a[2] += 1
            t += seg
    return [RollUp(datetime.fromtimestamp(b, UTC_TZ), period, a[0] / a[1], a[1], a[2])
            for b, a in sorted(acc.items())]


def fixed_divisor(points: Iterable[tuple[Interval, float]], period: int = 3600, divisor: int | None = None
                  ) -> list[RollUp]:
    """Σ values / `divisor` per bucket (default divisor: period / the intervals' length, e.g. 12 for 5-minute values
    in an hour). Every input interval must lie inside one bucket; a missing interval counts as zero. Input intervals
    must not overlap, as in `time_weighted`: an interval posted twice would add its value twice to the sum."""
    _check_period(period)
    items = sorted(((iv, v) for iv, v in points if v is not None and not math.isnan(v)), key=lambda p: p[0])
    for (a, _), (b, _) in zip(items, items[1:]):
        if b.start < a.end:
            raise TimeError(f"intervals overlap: {a} and {b}" + (" (the same interval twice)" if a == b else ""))
    acc: dict[int, list[float]] = {}
    lengths = set()
    for iv, v in items:
        s, e = int(iv.start.timestamp()), iv.end_epoch
        b_end = -(-e // period) * period
        if s < b_end - period:
            raise TimeError(f"{iv} straddles a {period} s bucket boundary")
        lengths.add(iv.seconds)
        a = acc.setdefault(b_end, [0.0, 0, 0])
        a[0] += v
        a[1] += iv.seconds
        a[2] += 1
    if divisor is None:
        if len(lengths) > 1:
            raise TimeError(f"intervals of several lengths ({sorted(lengths)}): give the divisor")
        if not lengths:
            return []
        n = lengths.pop()
        if period % n:
            raise TimeError(f"{n} s intervals do not divide a {period} s bucket: give the divisor")
        divisor = period // n
    if divisor <= 0:
        raise TimeError("divisor must be positive")
    return [RollUp(datetime.fromtimestamp(b, UTC_TZ), period, a[0] / divisor, a[1], a[2])
            for b, a in sorted(acc.items())]
