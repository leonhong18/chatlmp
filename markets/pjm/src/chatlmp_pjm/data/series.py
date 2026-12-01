"""The other timed Data Miner feeds, as one record type: bids (demand and virtual), load (metered and forecast
vintages), wind and solar forecast vintages, tie and interface flows and limits, regulation results, market-to-market
entitlements. And the daily virtuals totals (`day_inc_dec_utc`), which are dated by operating day.

A `Series` record is one series value for one interval: the feed, the canonical interval end and length, the
series key (the feed's `keys` columns, in order), the forecast vintage where the feed has one (UTC), and the
numeric values by column name. Text columns that are not keys (`nerc_region`, `is_verified`, ...) are kept in
`labels`.

Duplicates: the same key, interval and vintage twice with the same values is dropped (reported); with different
values it is refused. Missing intervals are reported per key, not refused.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from .common import AdapterError, Parsed, number, series_issues, text
from .dataminer import FEEDS, day_cell, read_rows, series_kind

TEXT_COLUMNS = {"nerc_region", "mkt_region", "is_verified", "is_approved", "flowgate_name", "modified_datetime_utc"}


@dataclass(frozen=True)
class Series:
    feed: str
    interval_end: datetime
    seconds: int
    key: tuple[str, ...]
    values: tuple[tuple[str, float | None], ...]
    vintage: datetime | None = None
    labels: tuple[tuple[str, str], ...] = ()

    def value(self, name: str) -> float | None:
        return dict(self.values).get(name)


@dataclass(frozen=True)
class DailyTotal:
    feed: str
    day: date
    values: tuple[tuple[str, float | None], ...]

    def value(self, name: str) -> float | None:
        return dict(self.values).get(name)


def _numeric(spec) -> list[str]:
    timed = {s for s in (spec.time, spec.ending, spec.vintage) if s}
    skip = {f"{s}_{z}" for s in timed for z in ("utc", "ept")} | set(spec.keys) | TEXT_COLUMNS
    return [f for f in spec.fields if f not in skip]


def parse(feed: str, src: str | bytes | Path) -> Parsed:
    spec = FEEDS.get(feed)
    if spec is None or spec.family not in ("series", "daily"):
        raise AdapterError(feed, "not a series feed")
    _spec, rows, issues = read_rows(src, feed)
    nums = _numeric(spec)
    if spec.family == "daily":
        out, seen = [], {}
        for r in rows:
            w = f"{feed} line {r.line}"
            d = day_cell(r.cells, "day_ahead_market_date", w)
            if d is None:
                raise AdapterError(w, "day_ahead_market_date is empty")
            rec = DailyTotal(feed, d, tuple((n, number(r.get(n), f"{w} {n}", blank_ok=True)) for n in nums
                                            if n in r.cells and n != "day_ahead_market_date"))
            if d in seen:
                if seen[d] != rec:
                    raise AdapterError(w, f"{d} appears twice with different totals")
                issues.append(f"{feed} line {r.line}: exact duplicate row dropped")
                continue
            out.append(rec)
            seen[d] = rec
        return Parsed(feed, tuple(out), {"rows": len(rows)}, tuple(issues))
    kept: dict[tuple, Series] = {}
    dupes = 0
    for r in rows:
        w = f"{feed} line {r.line}"
        key = tuple(text(r.get(k)) for k in spec.keys)
        vals = tuple((n, number(r.get(n), f"{w} {n}", blank_ok=True)) for n in nums if n in r.cells)
        labels = tuple((n, text(r.get(n))) for n in sorted(TEXT_COLUMNS) if n in r.cells)
        rec = Series(feed, r.end, r.seconds, key, vals, r.vintage, labels)
        k = (key, rec.interval_end, rec.vintage)
        if k in kept:
            if kept[k] != rec:
                raise AdapterError(w, f"{feed} {key} at {rec.interval_end.isoformat()} appears twice with "
                                      "different values")
            dupes += 1
            continue
        kept[k] = rec
    if dupes:
        issues.append(f"{feed}: {dupes} exact duplicate row(s) dropped")
    by = defaultdict(list)
    for x in kept.values():
        by[(x.key, x.vintage.isoformat() if x.vintage else None)].append((x.interval_end, x.seconds))
    lengths = {x.seconds for x in kept.values()}
    issues += series_issues(feed, by, series_kind(lengths.pop()) if len(lengths) == 1 else None)
    return Parsed(feed, tuple(kept.values()), {"rows": len(rows)}, tuple(issues))
