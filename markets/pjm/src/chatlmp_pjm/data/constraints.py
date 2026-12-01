"""Binding constraints: `da_marginal_value` and `rt_marginal_value` (shadow prices), `da_transconstraints` and
`rt_transn_constraints` (constraint events), and `rt_default_mv_override` (posted penalty-factor overrides).

**The constraint key** is (monitored facility, contingency facility), as PJM writes them. The names match the
public contingency list (`model_files.contingencies`), which is how E1 maps them to stations.

**Sign.** PJM posts the shadow price as a cost of the binding constraint. E1's canonical μ is ≥ 0 (`chatlmp_markets`
"E1: the network at the point"), and the sign PJM uses is confirmed on the first recorded file (E1's
`shadow_sign`); the record keeps the published value unchanged.

**Time.** Both marginal-value feeds carry beginning and ending columns, so the interval is read, not assumed: hourly
day-ahead, five-minute real-time. Constraint events are irregular (one row per event, with its duration).

**Overrides** are dated by operating day (`effective_day` to `terminate_day`, inclusive), not by interval.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from .common import AdapterError, Parsed, dedupe, number, text
from .dataminer import day_cell, read_rows, require


@dataclass(frozen=True)
class ShadowPrice:
    feed: str
    interval_end: datetime
    seconds: int
    monitored: str
    contingency: str
    shadow_price: float

    @property
    def key(self) -> tuple[str, str]:
        return (self.monitored, self.contingency)


@dataclass(frozen=True)
class ConstraintEvent:
    feed: str
    interval_end: datetime
    seconds: int
    monitored: str
    contingency: str
    duration: float | None
    event: str  # da_transconstraints' day_ahead_congestion_event; "" elsewhere


@dataclass(frozen=True)
class PenaltyOverride:
    posted: date | None
    constraint: str
    contingency: str
    penalty_factor: float
    effective_from: date
    effective_to: date | None  # inclusive; None = still in force


def parse_shadow(feed: str, src: str | bytes | Path) -> Parsed:
    spec, rows, issues = read_rows(src, feed)
    kept: dict[tuple, ShadowPrice] = {}
    dupes = 0
    for r in rows:
        w = f"{feed} line {r.line}"
        require(r.cells, ("monitored_facility",), w)
        rec = ShadowPrice(feed, r.end, r.seconds, text(r.get("monitored_facility")),
                          text(r.get("contingency_facility")), number(r.get("shadow_price"), f"{w} shadow_price"))
        k = (rec.key, rec.interval_end)
        if k in kept:
            if kept[k] != rec:
                raise AdapterError(w, f"constraint {rec.key} at {rec.interval_end.isoformat()} appears twice with "
                                      "different shadow prices")
            dupes += 1
            continue
        kept[k] = rec
    if dupes:
        issues.append(f"{feed}: {dupes} exact duplicate row(s) dropped")
    lengths = {x.seconds for x in kept.values()}
    if len(lengths) > 1:
        issues.append(f"{feed}: intervals of several lengths: {sorted(lengths)}")
    return Parsed(feed, tuple(kept.values()), {"rows": len(rows)}, tuple(issues))


def parse_events(feed: str, src: str | bytes | Path) -> Parsed:
    spec, rows, issues = read_rows(src, feed)
    out = []
    seen = set()
    for r in rows:
        w = f"{feed} line {r.line}"
        require(r.cells, ("monitored_facility",), w)
        rec = ConstraintEvent(feed, r.end, r.seconds, text(r.get("monitored_facility")),
                              text(r.get("contingency_facility")),
                              number(r.get("duration"), f"{w} duration", blank_ok=True),
                              text(r.get("day_ahead_congestion_event")))
        if rec in seen:
            issues.append(f"{feed} line {r.line}: exact duplicate row dropped")
            continue
        seen.add(rec)
        out.append(rec)
    return Parsed(feed, tuple(out), {"rows": len(rows)}, tuple(issues))


def parse_overrides(src: str | bytes | Path) -> Parsed:
    feed = "rt_default_mv_override"
    spec, rows, issues = read_rows(src, feed)
    out = []
    for r in rows:
        w = f"{feed} line {r.line}"
        require(r.cells, ("constraint_name", "effective_day"), w)
        rec = PenaltyOverride(day_cell(r.cells, "posted_day", w), text(r.get("constraint_name")),
                              text(r.get("contingency_description")),
                              number(r.get("default_transmission_constraint_penalty_factor"), f"{w} penalty factor"),
                              day_cell(r.cells, "effective_day", w), day_cell(r.cells, "terminate_day", w))
        if rec.effective_to is not None and rec.effective_to < rec.effective_from:
            raise AdapterError(w, f"terminate_day {rec.effective_to} is before effective_day {rec.effective_from}")
        out.append(rec)
    recs, more = dedupe(feed, out, lambda o: (o.constraint, o.contingency, o.effective_from), [r.line for r in rows])
    return Parsed(feed, recs, {"rows": len(rows)}, tuple(issues + more))


def overrides_on(overrides: Parsed | list[PenaltyOverride], day: date) -> dict[tuple[str, str], float]:
    """The penalty factors in force on an operating day, by (constraint, contingency)."""
    recs = overrides.records if isinstance(overrides, Parsed) else overrides
    return {(o.constraint, o.contingency): o.penalty_factor for o in recs
            if o.effective_from <= day and (o.effective_to is None or day <= o.effective_to)}


def by_constraint(prices: Parsed) -> dict[tuple[str, str], list[ShadowPrice]]:
    out: dict[tuple[str, str], list[ShadowPrice]] = defaultdict(list)
    for p in prices.records:
        out[p.key].append(p)
    return dict(out)
