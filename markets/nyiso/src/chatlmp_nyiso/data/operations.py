"""Operator-initiated commitments (P-26, `<day>OpInCommit.csv`) and day-ahead scheduled transmission outages (P-54C,
`<day>outSched.csv`).

| Product | Columns | Times |
|---|---|---|
| `op-commitments` | `Insert Time, Event Start Time, Event End Time, PTID, Resource Name, Requestor (NYISO or TO), Commitment Type, Load Zone of Resource, Commitment Reason, ARR, UOL (of committed resource)/USL(MWh)/POI INJ (MW), MW Committed/LSL(MWh)/POI WDL (MW)` | `14-Jul-2026 09:37`; the end is the event's last minute (07:00 to 07:59 is one hour) |
| `outages-da` | `Timestamp, PTID, Equipment Name, Scheduled Out Date/Time, Scheduled In Date/Time` | `07/14/2026 00:00:00`; `Timestamp` is the posting's as-of time |

These events are not interval series: each record has UTC start and end instants. The stamps carry no zone and
the rows are not in time order, so a time in the fall-back day's repeated hour cannot be told apart: it is read as
the first (daylight) pass and the record is flagged `ambiguous`. Commitments are of named resources (the PTID and
name are posted); they are operator actions, not offers.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from chatlmp_markets import timeline as tl

from ._base import BASE, AdapterError, Table, file_name, integer, load, num, table, wall


@dataclass(frozen=True, slots=True)
class CommitmentRecord:
    inserted: datetime
    start: datetime
    end: datetime
    ptid: int
    resource: str
    requestor: str
    commitment_type: str  # DARU, SRE, ...
    zone: str
    reason: str
    upper_mw: float | None
    committed_mw: float | None
    ambiguous: bool = False


@dataclass(frozen=True, slots=True)
class OutageRecord:
    posted: datetime
    ptid: int
    equipment: str
    out_start: datetime
    out_end: datetime
    ambiguous: bool = False


def _at(v: str, where: str) -> tuple[datetime, bool]:
    w = wall(v, where)
    kind = tl.classify(w, BASE)
    try:
        return tl.to_utc(w, BASE, repeated=False, nonexistent="shift_forward"), kind == "ambiguous"
    except tl.TimeError as e:
        raise AdapterError(f"{where}: {e}") from e


PRODUCTS = ("op-commitments", "outages-da")


def parse(product: str, source, *, name: str | None = None) -> Table:
    raw = load(source, name)
    recs = []
    if product == "op-commitments":
        want = {"ins": "Insert Time", "start": "Event Start Time", "end": "Event End Time", "ptid": "PTID",
                "res": "Resource Name", "req": "Requestor (NYISO or TO)", "type": "Commitment Type",
                "zone": "Load Zone of Resource", "reason": "Commitment Reason",
                "uol": "UOL (of committed resource)/USL(MWh)/POI INJ (MW)",
                "mw": "MW Committed/LSL(MWh)/POI WDL (MW)"}
        for rs in table(raw, want):
            for li, f in rs.rows:
                w = f"{rs.member} line {li}"
                ins, a0 = _at(f["ins"], f"{w} insert")
                s, a1 = _at(f["start"], f"{w} start")
                e, a2 = _at(f["end"], f"{w} end")
                e += timedelta(minutes=1)  # the posted end is the event's last minute
                if e <= s:
                    raise AdapterError(f"{w}: the event ends before it starts")
                recs.append(CommitmentRecord(ins, s, e, integer(f["ptid"], w), f["res"], f["req"], f["type"],
                                             f["zone"], f["reason"], num(f["uol"], w, blank=True),
                                             num(f["mw"], w, blank=True), a0 or a1 or a2))
    elif product == "outages-da":
        want = {"ts": ("Timestamp", "Time Stamp"), "ptid": "PTID", "eq": "Equipment Name",
                "out": "Scheduled Out Date/Time", "in": "Scheduled In Date/Time"}
        for rs in table(raw, want):
            for li, f in rs.rows:
                w = f"{rs.member} line {li}"
                p, a0 = _at(f["ts"], w)
                o, a1 = _at(f["out"], f"{w} out")
                i, a2 = _at(f["in"], f"{w} in")
                if i < o:
                    raise AdapterError(f"{w}: back in service before it goes out")
                recs.append(OutageRecord(p, integer(f["ptid"], w), f["eq"], o, i, a0 or a1 or a2))
    else:
        raise AdapterError(f"{product!r} is not an operations product ({', '.join(PRODUCTS)})")
    # a row repeated whole is one event posted twice: it is read once (a differing row is its own event)
    return Table(product, file_name(raw), tuple(dict.fromkeys(recs)))
