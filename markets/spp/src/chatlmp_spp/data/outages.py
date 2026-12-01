"""Available outage maintenance margin per balancing area (products `spp.outage-margin-spp`,
`spp.outage-margin-swpw`): a rolling file rewritten in place, so it is a snapshot.

Columns: `MKTDAY, MKTHOUR, Additional MWs of Available Maintenance`. There is no GMT column and no BAA column (the file
name says the area). `MKTHOUR` is read as a CPT hour-ending wall time (inferred: `files.UNVERIFIED`); on
the fall-back day the repeated hour is settled by row order, and an hour in the spring-forward gap is a
`nonexistent_time` issue. A second row for an hour already read is a `duplicate` issue and is left out.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime

from chatlmp_markets import timeline

from ._read import FormatError, Issue, Parsed, first_of_repeats, num, read_table, wall

PRODUCTS = {"spp.outage-margin-spp": "SWPP", "spp.outage-margin-swpw": "SWPW"}


@dataclass(frozen=True, slots=True)
class OutageMargin:
    interval_end: datetime
    area: str
    mw: float | None


def parse(source, product: str, *, day: date | None = None, name: str = "", version: str | None = None
          ) -> Parsed[OutageMargin]:
    if product not in PRODUCTS:
        raise FormatError(f"{product!r} is not an outage-margin product ({', '.join(PRODUCTS)})")
    t = read_table(source, ["MKTDAY", "MKTHOUR"], name=name)
    ch, cv = t.col("MKTHOUR"), t.pick("Additional MWs of Available Maintenance")
    rows = list(t.rows())
    try:
        walls = [wall(cells[ch]) for _, cells in rows]
    except FormatError as e:
        raise FormatError(f"{t.name}: {e}") from None
    try:
        flags = timeline.flags_by_order(walls, timeline.CPT)
    except timeline.TimeError as e:
        raise FormatError(f"{t.name}: {e}") from None
    issues: list[Issue] = []
    recs = []
    for (ln, cells), w, f in zip(rows, walls, flags):
        try:
            end = timeline.to_utc(w, timeline.CPT, repeated=f)
        except timeline.NonexistentTime:
            issues.append(Issue("nonexistent_time", f"{w} is in the spring-forward gap", ln))
            continue
        recs.append((ln, OutageMargin(end, PRODUCTS[product], num(cells[cv], t.name, ln))))
    # One row per hour: a second row for an hour already read is named and left out (the first is kept).
    kept = first_of_repeats(recs, issues, key=lambda r: (r.area, r.interval_end), label=lambda r: r.area)
    return Parsed(product, tuple(kept), tuple(issues), t.name, day, version)
