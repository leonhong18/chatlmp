"""PJM's public contingency list, `pjm-contingency-list.xml`: every contingency the EMS, FTR, day-ahead and
real-time markets use (LMP Model Information page). Key-free; PJM regenerates it, so a newer copy you save and import
is filed beside the older ones, and the readers pick the vintage for the day asked.

**The format** (the layout only; the timestamp, number and name here are invented):

    <?xml version="1.0" encoding="UTF-8" ?>
    <!-- PJM Contingency list as of 2026-01-01 00:00:00.000000 -->
    <Contingencies Timestamp="2026-01-01T00:00:00">
      <Contingency>
        <SeqNum>1</SeqNum> <Name>L69.Oakmeadow-Pinecrest.0001</Name> <LastEdit Timestamp="..."/>
        <ActiveFlag>Y</ActiveFlag> <DefaultFlag>Y</DefaultFlag>
        <Equipment>
          <ContingencyEquipment Action="L" Type="LN" b1="<station>" b2="69 KV" b3="<equipment id>"/>
          <ContingencyEquipment Action="OP" Type="CB" b1="<station>" b2="69 KV" b3="<breaker id>"/>
          ...

`b1` is the EMS station, `b2` the voltage, `b3` the equipment id. Types: `LN` line, `XF` transformer, `CB` breaker,
`DIS` switch, `CAP`, `GEN`, `LOAD`, `SD`. The timestamps are EPT wall times (the file states no zone); `as_of` is
kept naive as published and converted with `common.utc_from_columns` where a canonical time is needed.

**The station graph.** A line is named at one terminal; the other terminal shows up as the contingency's breakers.
`station_edges` reads the simplest case only: an active contingency with exactly one `LN` and no `XF`, whose
equipment sits at exactly two stations at the line's kV. Each such contingency is one station-to-station branch,
as `(a, b, kV, None, source)` rows for `chatlmp_markets.nodes.graph.StationGraph`. Multi-element and transformer
contingencies are left for later (they would add branches and transformer kV pairs).

The parser refuses a DOCTYPE (no entity expansion from a downloaded file).
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .common import AdapterError, Parsed, kv

TYPES = ("LN", "XF", "CB", "DIS", "CAP", "GEN", "LOAD", "SD")


@dataclass(frozen=True)
class Equipment:
    action: str
    type: str
    station: str
    voltage_kv: float | None
    voltage: str  # as published ("230 KV")
    name: str


@dataclass(frozen=True)
class Contingency:
    seq: int
    name: str
    last_edit: datetime | None
    active: bool
    default: bool
    equipment: tuple[Equipment, ...]

    def stations(self) -> set[str]:
        return {e.station for e in self.equipment}


def _bytes(src) -> tuple[bytes, str]:
    if isinstance(src, Path):
        return src.read_bytes(), src.name
    if isinstance(src, bytes):
        return src, "<bytes>"
    if isinstance(src, str) and "<" not in src and Path(src).is_file():
        return Path(src).read_bytes(), Path(src).name
    return str(src).encode("utf-8"), "<text>"


def _ts(v: str | None, where: str) -> datetime | None:
    if not v:
        return None
    try:
        return datetime.fromisoformat(v.strip())
    except ValueError as e:
        raise AdapterError(where, f"timestamp {v!r} is not ISO") from e


def _yn(v: str | None, where: str) -> bool:
    s = (v or "").strip().upper()
    if s not in ("Y", "N"):
        raise AdapterError(where, f"flag {v!r} is not Y or N")
    return s == "Y"


def peek_as_of(path: Path) -> datetime | None:
    """The list's own timestamp from its first bytes, without parsing the file (None when it has none)."""
    with open(path, "rb") as f:
        head = f.read(4096)
    m = re.search(rb'<Contingencies[^>]*Timestamp="([^"]+)"', head) or re.search(rb"Contingency list as of ([0-9-]+ [0-9:]+)", head)
    try:
        return datetime.fromisoformat(m.group(1).decode()).replace(tzinfo=None) if m else None
    except ValueError:
        return None


def parse(src) -> Parsed:
    data, name = _bytes(src)
    where = f"pjm-contingency-list ({name})"
    if b"<!DOCTYPE" in data[:4096].upper():
        raise AdapterError(where, "has a DOCTYPE; refused")
    try:
        root = ET.fromstring(data)
    except ET.ParseError as e:
        raise AdapterError(where, f"not well-formed XML ({e}); a truncated download?") from e
    if root.tag != "Contingencies":
        raise AdapterError(where, f"root element is <{root.tag}>, not <Contingencies>")
    m = re.search(rb"Contingency list as of ([0-9-]+ [0-9:.]+)", data[:512])
    as_of = _ts(root.get("Timestamp"), where)
    issues = []
    if as_of is None and m:
        as_of = datetime.fromisoformat(m.group(1).decode().split(".")[0])
    if as_of is None:
        issues.append(f"{where}: no as-of timestamp")
    out, seqs = [], set()
    for n, c in enumerate(root.iter("Contingency"), start=1):
        w = f"{where} contingency #{n}"
        seq_t = (c.findtext("SeqNum") or "").strip()
        if not seq_t.isdigit():
            raise AdapterError(w, f"SeqNum {seq_t!r} is not a number")
        seq = int(seq_t)
        if seq in seqs:
            raise AdapterError(w, f"SeqNum {seq} appears twice")
        seqs.add(seq)
        le = c.find("LastEdit")
        eq = []
        for e in c.iter("ContingencyEquipment"):
            t = (e.get("Type") or "").strip().upper()
            if t not in TYPES:
                issues.append(f"{w}: equipment type {t!r} not in {TYPES}")
            st = (e.get("b1") or "").strip()
            if not st:
                raise AdapterError(w, "equipment with no station (b1)")
            v = (e.get("b2") or "").strip()
            eq.append(Equipment((e.get("Action") or "").strip(), t, st, kv(v), v, (e.get("b3") or "").strip()))
        out.append(Contingency(seq, (c.findtext("Name") or "").strip(),
                               _ts(le.get("Timestamp") if le is not None else None, w),
                               _yn(c.findtext("ActiveFlag"), w), _yn(c.findtext("DefaultFlag"), w), tuple(eq)))
    if not out:
        raise AdapterError(where, "no <Contingency> elements")
    return Parsed("pjm_contingency_list", tuple(out), {"as_of": as_of, "count": len(out),
                                                       "active": sum(c.active for c in out)}, tuple(issues))


def edge_reason(c: Contingency) -> str | None:
    """Why a contingency gives no station-to-station branch (module docstring), or None when it gives one."""
    if not c.active:
        return "inactive"
    lines = [e for e in c.equipment if e.type == "LN"]
    if len(lines) != 1:
        return "not_exactly_one_line"
    if any(e.type == "XF" for e in c.equipment):
        return "has_transformer"
    ln = lines[0]
    if ln.voltage_kv is None:
        return "line_has_no_voltage"
    at_kv = {e.station for e in c.equipment if e.voltage_kv == ln.voltage_kv}
    if len(at_kv) != 2 or ln.station not in at_kv:
        return "not_two_stations_at_the_line_kv"
    if len(c.stations()) != 2:
        return "equipment_at_a_third_station"
    return None


def station_edges(parsed: Parsed) -> list[tuple[str, str, float, None, str]]:
    """Station-to-station branches from single-line contingencies (module docstring), one per contingency."""
    out = []
    for c in parsed.records:
        if edge_reason(c) is None:
            ln = next(e for e in c.equipment if e.type == "LN")
            a, b = sorted({e.station for e in c.equipment if e.voltage_kv == ln.voltage_kv})
            out.append((a, b, ln.voltage_kv, None, f"pjm-contingency-list:{c.seq}"))
    return out
