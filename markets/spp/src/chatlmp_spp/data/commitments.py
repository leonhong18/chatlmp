"""Operator-initiated commitments, manual and RUC (product `spp.operator-commitments`): the only public record of
commitment decisions; there is no resource-level commitment schedule.

Columns (quoted, with a trailing comma): `"Location","Size","Start Time","Commitment Reason",`. `Location` is a
zone or area name (e.g. a transmission owner's code), never a unit. `Start Time` has no GMT twin and no seconds; it
is read as CPT (assumed: `files.UNVERIFIED`). On the fall-back day a wall time in the repeated hour cannot be
settled: nothing marks the pass, and a location may repeat a stamp for several commitments, so row order says
nothing. Such a row is kept, read on its first (daylight) pass, and named as an `ambiguous_time` issue giving both
instants. A time in the spring-forward gap is a `nonexistent_time` issue (that row is dropped). The file's date is the
day it was posted, not the commitment's day.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime

from chatlmp_markets import timeline

from ._read import FormatError, Issue, Parsed, req, read_table, text, wall


@dataclass(frozen=True, slots=True)
class Commitment:
    start: datetime  # UTC
    location: str
    size_mw: float
    reason: str
    posted: date | None


def parse(source, product: str = "spp.operator-commitments", *, day: date | None = None, name: str = "",
          version: str | None = None) -> Parsed[Commitment]:
    if product != "spp.operator-commitments":
        raise FormatError(f"{product!r} is not spp.operator-commitments")
    t = read_table(source, ["Location", "Size", "Start Time", "Commitment Reason"], name=name)
    cl, cs, ct, cr = (t.col(c) for c in ("Location", "Size", "Start Time", "Commitment Reason"))
    issues: list[Issue] = []
    recs = []
    for ln, cells in t.rows():
        try:
            w = wall(cells[ct])
        except FormatError as e:
            raise FormatError(f"{t.name}: line {ln}: {e}") from None
        loc = text(cells[cl])
        kind = timeline.classify(w, timeline.CPT)
        if kind == "nonexistent":
            issues.append(Issue("nonexistent_time", f"{w} is in the spring-forward gap", ln, loc))
            continue
        start = timeline.to_utc(w, timeline.CPT, repeated=False if kind == "ambiguous" else None)
        if kind == "ambiguous":  # either pass; nothing in the file says which
            other = timeline.to_utc(w, timeline.CPT, repeated=True)
            issues.append(Issue("ambiguous_time", f"{w} is in the repeated hour: read as {start.isoformat()} (daylight "
                                f"time), but it may be {other.isoformat()}", ln, loc))
        recs.append(Commitment(start, loc, req(cells[cs], t.name, ln), text(cells[cr]), day))
    return Parsed(product, tuple(recs), tuple(issues), t.name, day, version)
