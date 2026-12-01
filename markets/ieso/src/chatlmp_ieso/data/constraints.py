"""Constraint adapters: binding security constraints by name, and their shadow prices.

| Adapter | Report | Format | Rows |
|---|---|---|---|
| `security_constraints` | `DASecurityConstraints2` | XML: `HourlyConstraint` (`DeliveryHour`, `Constraint`) | binding constraint × hour |
| `shadow_prices` | `DAConstrShadowPrices` | XML: `HourlyPrice` (`RunNo`, `ConstraintName`, `ShadowPrices` of `Hour`, `ShadowPrice` pairs) | constraint × hour |
| `shadow_prices` | `RealtimeConstrShadowPrices` | XML: `HourlyPrice` (`ConstraintName`, `DeliveryHour`, `IntervalShadowPrices` of `Interval`, `ShadowPrice` pairs) | constraint × 5-minute interval |

Facts that matter downstream (`data_terms.shadow_price_lag_days`):
- Shadow prices are published at least five calendar days after the trading day (Market Rules); the names of
  binding constraints come with the market results.
- **The real-time shadow-price file is issued one hour per version**: `_v1` to `_v24` of a day each hold one delivery
  hour, and the unversioned file repeats only the last. A day is whole only when every version is read
  (`merge_versions`). The day-ahead file holds the whole day in one version.
- No limit, flow, shift factor or station is published per constraint. A name is the contingency, a number IESO
  does not explain, and the monitored element (an invented example: `BASE CASE   0 FX.ALPHA.T1N`). `Constraint`
  splits it; the key is the name with runs of blanks collapsed, so DA names, RT names and the binding-constraint list
  join on it.
- Shadow prices are kept in IESO's posted sign (negative when binding in the files read). E1's `shadow_sign` is the
  ladder's `shadow_sign`, -1 (backcast/ladder.py); `binding_rows` gives E1's binding table without changing the sign.
"""
from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from . import files as F
from .prices import _fname, _need_day
from .result import Parsed, finish

_NAME = re.compile(r"^(?P<contingency>.*?\S)\s+(?P<code>\d+)\s+(?P<element>\S+)$")


@dataclass(frozen=True)
class Constraint:
    """A constraint name split into its parts. `key` is the name with blank runs collapsed; `contingency`,
    `code` and `element` are None when the name does not have the usual three parts."""

    key: str
    contingency: str | None
    code: str | None
    element: str | None


def constraint(name: str) -> Constraint:
    key = " ".join(name.split())
    m = _NAME.match(name.strip())
    if not m:
        return Constraint(key, None, None, None)
    return Constraint(key, " ".join(m.group("contingency").split()), m.group("code"), m.group("element"))


@dataclass(frozen=True)
class BindingConstraint:
    interval_end: datetime
    seconds: int
    constraint: Constraint


@dataclass(frozen=True)
class ShadowPrice:
    """A constraint's shadow price in one hour (DA) or 5-minute interval (RT), in IESO's posted sign. `run` is the
    DA file's `RunNo` (None in RT)."""

    interval_end: datetime
    seconds: int
    constraint: Constraint
    shadow_price: float
    run: int | None = None


def security_constraints(path: Path | str, strict: bool = True) -> Parsed:
    """Parse the DA binding security constraints XML. A constraint repeated within one hour is refused."""
    fname = _fname(path)
    rep = F.read_xml(path, doc_id=fname.report if fname else None)
    F.check_day(rep.name, rep.header.day, fname.day if fname else None)
    day = _need_day(rep)
    records, seen = [], set()
    for h in F.children(rep.body, "HourlyConstraint"):
        where = f"{rep.name} HourlyConstraint"
        he = F.integer(F.text(h, "DeliveryHour", where), f"{where} <DeliveryHour>")
        c = constraint(F.text(h, "Constraint", where))
        if (he, c.key) in seen:
            raise F.ParseError(f"{where}: {c.key!r} repeated in hour {he}")
        seen.add((he, c.key))
        records.append(BindingConstraint(F.hour_end(day, he), F.HOUR_SECONDS, c))
    return finish(path, rep.header.report, rep.header, records, empty_body(rep, "HourlyConstraint", records), strict,
                  reports=("DASecurityConstraints2",))


def empty_body(rep, tag: str, records) -> list[str]:
    """The finding for a body that yields no records: an empty body, or one whose elements are not `<tag>` (a renamed
    element), is an unknown shape and never reads as "nothing binds"."""
    if records:
        return []
    found = sorted({F.local(c.tag) for c in rep.body} - {"DeliveryDate", "DELIVERYDATE", "Date"})
    return [f"{rep.name}: the body holds no <{tag}> element"
            + (f" (it holds {', '.join(found)})" if found else " (it is empty)")
            + ": an unknown shape or a cut file, never read as nothing binding"]


def _pairs(e, first: str, second: str, where: str) -> list[tuple[int, float]]:
    """IESO's flat pair lists: `<Hour>1</Hour><ShadowPrice>0</ShadowPrice><Hour>2</Hour>...` in one parent. Each
    `first` must be followed by its `second`."""
    out, pending = [], None
    for c in e:
        tag = F.local(c.tag)
        if tag == first:
            if pending is not None:
                raise F.ParseError(f"{where}: <{first}>{pending}</{first}> has no <{second}>")
            pending = F.integer(c.text, f"{where} <{first}>")
        elif tag == second:
            if pending is None:
                raise F.ParseError(f"{where}: a <{second}> with no <{first}> before it")
            v = F.number(c.text, f"{where} <{second}> of {first} {pending}")
            if v is None:
                raise F.ParseError(f"{where}: {first} {pending} has an empty <{second}>")
            out.append((pending, v))
            pending = None
        else:
            raise F.ParseError(f"{where}: unexpected <{tag}>")
    if pending is not None:
        raise F.ParseError(f"{where}: <{first}>{pending}</{first}> has no <{second}>")
    return out


def shadow_prices(path: Path | str, strict: bool = True) -> Parsed:
    """Parse a DA or RT constraint shadow-price XML. DA: every constraint must list hours 1 to 24 once. RT: every
    constraint lists the 12 intervals of its delivery hour once; the hours present are in `meta["hours"]`."""
    fname = _fname(path)
    rep = F.read_xml(path, doc_id=fname.report if fname else None, day_tags=("DELIVERYDATE", "DeliveryDate"))
    F.check_day(rep.name, rep.header.day, fname.day if fname else None)
    day = _need_day(rep)
    realtime = rep.header.report.startswith("Realtime")
    records, issues, seen, hours = [], [], set(), set()
    for hp in F.children(rep.body, "HourlyPrice"):
        c = constraint(F.text(hp, "ConstraintName", rep.name))
        where = f"{rep.name} {c.key!r}"
        if realtime:
            he = F.integer(F.text(hp, "DeliveryHour", where), f"{where} <DeliveryHour>")
            pairs = _pairs(F.child(hp, "IntervalShadowPrices", where), "Interval", "ShadowPrice", where)
            ks = [k for k, _ in pairs]
            if sorted(ks) != list(range(1, 13)):
                issues.append(f"{where}: hour {he} has intervals {sorted(ks)}, not 1..12")
            for k, v in pairs:
                if (c.key, he, k) in seen:
                    raise F.ParseError(f"{where}: hour {he} interval {k} repeated")
                seen.add((c.key, he, k))
                records.append(ShadowPrice(F.interval_end(day, he, k), F.INTERVAL_SECONDS, c, v))
            hours.add(he)
        else:
            run_s = F.opt_text(hp, "RunNo")
            run = F.integer(run_s, f"{where} <RunNo>") if run_s is not None else None
            pairs = _pairs(F.child(hp, "ShadowPrices", where), "Hour", "ShadowPrice", where)
            hs = [h for h, _ in pairs]
            if sorted(hs) != list(range(1, 25)):
                issues.append(f"{where}: hours {sorted(hs)}, not 1..24")
            for h, v in pairs:
                if (c.key, run, h) in seen:
                    raise F.ParseError(f"{where}: hour {h} repeated")
                seen.add((c.key, run, h))
                records.append(ShadowPrice(F.hour_end(day, h), F.HOUR_SECONDS, c, v, run))
            hours.update(hs)
    runs = defaultdict(set)
    for r in records:
        runs[r.constraint.key, r.interval_end].add(r.run)
    twice = sorted({k for (k, _t), rs in runs.items() if len(rs) > 1})
    if twice:  # RunNo's meaning is unread: two runs of one constraint-hour are refused, never summed or chosen between
        issues.append(f"{rep.name}: {len(twice)} constraint(s) carry more than one RunNo in an hour (first {twice[0]!r}); "
                      "what a second run means is not read, so the file is refused rather than summed")
    issues += empty_body(rep, "HourlyPrice", records)
    return finish(path, rep.header.report, rep.header, records, issues, strict, hours=sorted(hours),
                  reports=("DAConstrShadowPrices", "RealtimeConstrShadowPrices"))


def merge_versions(parsed: Iterable[Parsed]) -> list[ShadowPrice]:
    """One day's RT shadow prices from all its versions (each holds one hour): each hour is read from the highest
    version that holds it (the one in force), whole, so a re-issue that drops a constraint drops it, and every
    (constraint, interval) appears once. A version that names no hour (`meta["hours"]` empty) adds nothing."""
    best: dict[int, tuple[int, Parsed]] = {}
    for p in parsed:
        v = (p.file.version or 0) if p.file else 0
        for he in p.meta.get("hours", ()):
            if he not in best or v >= best[he][0]:
                best[he] = (v, p)
    out: dict[tuple, ShadowPrice] = {}
    for he, (_v, p) in best.items():
        for r in p.records:
            at = F.delivery_interval(r.interval_end) if r.seconds == F.INTERVAL_SECONDS else F.delivery_hour(r.interval_end)
            if at[1] == he:
                out.setdefault((r.constraint.key, r.interval_end, r.run), r)
    return sorted(out.values(), key=lambda r: (r.interval_end, r.constraint.key))


def binding_rows(records: Iterable[ShadowPrice]) -> list[dict]:
    """E1's binding-constraint table: one row per interval and constraint whose shadow price is not zero, in IESO's
    posted sign (`interval_end`, `constraint`, `shadow_price`)."""
    return [{"interval_end": r.interval_end, "constraint": r.constraint.key, "shadow_price": r.shadow_price}
            for r in records if r.shadow_price != 0]
