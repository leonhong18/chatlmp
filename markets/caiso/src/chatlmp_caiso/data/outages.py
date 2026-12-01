"""Transmission outages (`TRNS_OUTAGE`) and aggregated generation outages (`AGGR_OUTAGE_SCH_GRP`).

**`TRNS_OUTAGE` layout** (the published file format): one row per outage record, `TI_ID, TI_DIRECTION, EQUIPMENT_OUTAGE,
OUTAGE_NOTES, AUDIT_TYPE, START_DATE, END_DATE, START_HOUR, END_HOUR, CURTAILED_OTC_MW, UPD_DATE, UPD_DATE_GMT,
UPD_BY, OASIS_REC_STAT, INTERVALSTARTTIME_GMT, INTERVALENDTIME_GMT`.
- The outage's span is the GMT interval pair (an irregular interval, often weeks long); the local `START_DATE` and
  `START_HOUR` are not used.
- `TI_ID` is the transmission interface (intertie or path) whose operating transfer capability is curtailed, and
  `TI_DIRECTION` the direction (`I`, `E`). One interface carries many records over time. The first `|`-separated part
  of `EQUIPMENT_OUTAGE` looks like a record id but is not unique: one (interface, direction, id, end, update) key can
  repeat over several rows with different `OUTAGE_NOTES` (a different OMS outage) and a different start, so the reader
  keys nothing on it. A row is a repeat only when every cell matches.
- Notes are free text and may contain commas inside quotes.

**`AGGR_OUTAGE_SCH_GRP`** was not sampled and is read by the generic long parser.
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from . import clock
from . import oasis as O
from .long import LongRow, _paths, parse_long

REQUIRED = ("TI_ID", "TI_DIRECTION", "EQUIPMENT_OUTAGE", "CURTAILED_OTC_MW", O.START, O.END)


@dataclass(frozen=True, slots=True)
class TransmissionOutage:
    interface: str  # TI_ID
    direction: str
    record: str  # the first part of EQUIPMENT_OUTAGE (not unique: see the module docstring)
    equipment: str
    notes: str
    audit_type: str
    start: datetime  # UTC
    end: datetime  # UTC
    curtailed_mw: float | None
    updated: datetime | None  # UPD_DATE_GMT
    status: str  # OASIS_REC_STAT


def parse(paths: Path | str | Iterable[Path | str]) -> O.ParseResult[TransmissionOutage]:
    out: list[TransmissionOutage] = []
    issues: list[O.Issue] = []
    files: list[str] = []
    for p in _paths(paths):
        for t in O.tables(p, required=REQUIRED):
            files.append(t.name)
            issues.extend(t.issues)
            seen: set[tuple] = set()
            for line, row in t.rows:
                st = O.stamp(row, issues, t.name, line, labels=False)
                if st is None:
                    continue
                upd = None
                if row.get("UPD_DATE_GMT"):
                    try:
                        upd = clock.gmt(row["UPD_DATE_GMT"])
                    except clock.ClockError as e:
                        issues.append(O.Issue("bad_time", t.name, line, f"UPD_DATE_GMT: {e}"))
                eq = row["EQUIPMENT_OUTAGE"]
                rec = eq.split("|", 1)[0]
                key = tuple(row.values())
                if key in seen:
                    issues.append(O.Issue("duplicate", t.name, line, f"{row['TI_ID']} {eq} listed twice"))
                    continue
                seen.add(key)
                out.append(TransmissionOutage(
                    row["TI_ID"], row["TI_DIRECTION"], rec, eq, row.get("OUTAGE_NOTES", ""),
                    row.get("AUDIT_TYPE", ""), st.end - timedelta(seconds=st.seconds), st.end,
                    O.number(row["CURTAILED_OTC_MW"], issues, t.name, line, "CURTAILED_OTC_MW"), upd,
                    row.get("OASIS_REC_STAT", "")))
    out.sort(key=lambda r: (r.interface, r.start, r.record))
    return O.ParseResult(out, issues, files, O.terms_code())


def parse_aggregated(paths: Path | str | Iterable[Path | str]) -> O.ParseResult[LongRow]:
    return parse_long(paths)


__all__ = ["TransmissionOutage", "parse", "parse_aggregated"]
