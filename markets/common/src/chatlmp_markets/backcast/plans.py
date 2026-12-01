"""Run plans: which hours of which days a back-cast clears. A plan is {operating day: hour labels}.

The default sample is `sample_days` with its defaults: for every month of the window, two consecutive operating days
(consecutive, so a day-to-day control is defined), starting on day 8 + (5 i mod 14) of the i-th month. A scoreboard
adds the hours a market selects on a condition (its hubs all within $0.10 of each other, say), merged with `merge`.
"""
from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Iterable, Mapping, Sequence

Plan = dict[dt.date, list[int]]


def sample_days(days: Iterable[dt.date], consecutive: int = 2, first: int = 8, step: int = 5,
                spread: int = 14) -> list[dt.date]:
    """`consecutive` days per month of `days`, starting on day `first + (step * i) % spread` of the i-th month (the
    months in order), kept only where the day is in `days`."""
    have = set(days)
    months = sorted({(d.year, d.month) for d in have})
    out = []
    for i, (y, m) in enumerate(months):
        d1 = dt.date(y, m, first + (i * step) % spread)
        for k in range(consecutive):
            d = d1 + dt.timedelta(days=k)
            if d in have:
                out.append(d)
    return out


def full(days: Iterable[dt.date], hours: Callable[[dt.date], Sequence[int]]) -> Plan:
    """Every hour of every day."""
    return {d: list(hours(d)) for d in days}


def merge(*plans: Mapping[dt.date, Iterable[int]]) -> Plan:
    """The union of plans, hours sorted."""
    out: dict[dt.date, set[int]] = {}
    for p in plans:
        for d, hs in p.items():
            out.setdefault(d, set()).update(hs)
    return {d: sorted(out[d]) for d in sorted(out)}


def select(rows: Iterable[tuple[dt.date, int]]) -> Plan:
    """A plan from (day, hour) pairs (the hours a condition selects)."""
    return merge(*({d: [h]} for d, h in rows))


def size(plan: Mapping[dt.date, Sequence[int]]) -> int:
    return sum(len(h) for h in plan.values())


__all__ = ["Plan", "full", "merge", "sample_days", "select", "size"]
