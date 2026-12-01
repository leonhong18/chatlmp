"""PJM's static model files on pjm.com, and their Data Miner counterparts (`pnode`, `agg_definitions`), as rows the
node registry (`chatlmp_markets.nodes.registry`) can load.

| File | Layout (as posted) | Record |
|---|---|---|
| `lmp-bus-model.xlsx` | a title line carrying the as-of date (`<Month D, YYYY>`), a blank line, then `Pnode ID, Transmission Zone, Substation, Voltage, Equipment, Type` (`LOAD`, `GEN`, `EHV`) | `BusRow` |
| `lmp-hub-definitions.xlsx` | sheet `Hub_Definitions_<MMDDYYYY>`; title lines, one carrying the date, a blank line, then `Hub Pnode ID, Hub, Hub Type, Bus Pnode ID, Station, Voltage, Equipment, Factor, Bus Type` | `MemberRow` (with factor) |
| `lmp-aggregate-definitions.xlsx` | sheet `Aggregate_Definitions_<MMDDYYYY>`; title lines, one carrying the date, then `Aggregate Pnode ID, Aggregate, Aggregate Type (ZONE, AGGREGATE, INTERFACE), Zone, Bus Pnode ID, Station, Voltage, Equipment, Bus Type`; **no weights** | `MemberRow` (factor None) |
| `lmp-interface-definitions.xlsx` | sheet `Interface_Definitions_<MMDDYYYY>`; title lines, one carrying the date, then `Aggregate Pnode ID, Aggregate, Aggregate Type, Bus Pnode ID, Station, Voltage, Bus Type, Weight`; member-less rows (a name marked `*`) and a footnote under the table | `MemberRow` (with weight) |
| `<YYYYMMDD>-network-model-update.xlsx` | a title line carrying the date, then sections "Buses Added", "Buses Deleted", "Changed From: / Changed To:" (two five-column blocks side by side), "Aggregates Added", "Aggregates Deleted" | `ModelChange` |
| `<YYYY>-<YYYY+3>-long-term-ftr-auction-contingencies-modeled.csv` | "Date Posted - <YYYYMMDD>," then `Contingency Description, Contingency ID` | `FtrContingency` |

Headers are found by name below the title lines (PJM wraps some: "Hub\\nPnode ID"), so a moved column or an added
title line does not break the read. Station and voltage cells are padded with spaces in the posted files; they are
stripped, and voltages read as kV (`"138 KV  "` -> 138.0).

**To the registry.** `registry_rows(...)` turns a bus model plus definition files into the registry's three CSV
tables (`NODE_COLUMNS`, `AGGREGATE_COLUMNS`, `MEMBERSHIP_COLUMNS`), dated from the file's own as-of day:
- every bus-model row is a `pnode` node at its substation and kV, owner = its transmission zone, area `PJM`;
- a definition's member the bus model does not list is a node from the definition row, with its `source` saying so: the
  posted bus model leaves out the hubs' `EHV` pricing points and the external buses of the interfaces and of a few
  aggregates (`Bus Type` `EXT`, kind `external`, no area);
- hubs are `hub` aggregates with rule `fixed` and the posted factors;
- interfaces are `interface` aggregates with rule `sensitivity` and the posted weights;
- zones are `zone` aggregates with rule `load_weighted`, and other aggregates `aggregate` with rule
  `load_weighted`: the aggregate file posts membership only. The weights PJM uses are in Data Miner's
  `agg_definitions` (`bus_pnode_factor`); `registry_rows` uses them when given.
No coordinates: PJM treats them as CEII, and this module never asks for or derives them.
"""
from __future__ import annotations

import csv
import io
import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from . import xlsx
from .common import AdapterError, Parsed, as_of_from_title, csv_rows, dedupe, find_header, integer, kv, norm, \
    number, read_text, text
from .dataminer import day_cell, read_rows, require

AREA = "PJM"


@dataclass(frozen=True)
class BusRow:
    pnode_id: int
    zone: str
    substation: str
    voltage_kv: float | None
    equipment: str
    type: str  # LOAD, GEN, EHV


@dataclass(frozen=True)
class MemberRow:
    """One bus in one hub, zone, aggregate or interface."""

    file: str  # hub_definitions, aggregate_definitions, interface_definitions, agg_definitions
    aggregate_id: int
    aggregate: str
    kind: str  # HUB, ZONE, AGGREGATE, INTERFACE (as PJM types it)
    bus_id: int
    station: str
    voltage_kv: float | None
    equipment: str
    bus_type: str
    factor: float | None  # hub factor or interface weight; None where the file posts none
    zone: str = ""
    effective_from: date | None = None  # agg_definitions only
    effective_to: date | None = None


@dataclass(frozen=True)
class ModelChange:
    section: str  # buses_added, buses_deleted, buses_changed, aggregates_added, aggregates_deleted
    pnode_id: int
    zone: str = ""
    substation: str = ""
    voltage_kv: float | None = None
    equipment: str = ""
    name: str = ""  # aggregates
    to: BusRow | None = None  # buses_changed: the new row (the record's own fields are the old one)


@dataclass(frozen=True)
class FtrContingency:
    description: str
    contingency_id: int


@dataclass(frozen=True)
class PnodeRow:
    """Data Miner's `pnode` directory row."""

    pnode_id: int
    name: str
    type: str
    subtype: str
    zone: str
    voltage: str
    effective_from: date
    effective_to: date | None


# ---- workbook helpers ------------------------------------------------------------------------------------------
def _sheet(src, where: str) -> xlsx.Sheet:
    sheets = xlsx.read(src)
    if not sheets:
        raise AdapterError(where, "the workbook has no sheet")
    return sheets[0]


def _sheet_date(name: str) -> date | None:
    m = re.search(r"_(\d{2})(\d{2})(\d{4})$", name or "")
    if not m:
        return None
    try:
        return date(int(m.group(3)), int(m.group(1)), int(m.group(2)))
    except ValueError:
        return None


def _cols(rows, required: Iterable[str], where: str) -> tuple[int, dict[str, int]]:
    h = find_header(rows, required, where)
    cols = {}
    for j, c in enumerate(rows[h]):
        n = norm(c)
        if n and n not in cols:
            cols[n] = j
    return h, cols


def _as_of(rows, h: int, sheet_name: str) -> tuple[date | None, list[str]]:
    issues = []
    title = as_of_from_title(c for r in rows[:h] for c in r)
    from_sheet = _sheet_date(sheet_name)
    if title and from_sheet and title != from_sheet:
        issues.append(f"the title says {title} but the sheet is named for {from_sheet}; using the title")
    return title or from_sheet, issues


def _id(cell: str, where: str) -> int:
    return integer(cell, where)


def _src_name(src) -> str:
    return Path(src).name if isinstance(src, (str, Path)) and not isinstance(src, bytes) else "<xlsx>"


# ---- the files -------------------------------------------------------------------------------------------------
BUS_COLUMNS = ("pnode id", "transmission zone", "substation", "voltage", "equipment", "type")


def parse_bus_model(src) -> Parsed:
    where = f"lmp-bus-model ({_src_name(src)})"
    sh = _sheet(src, where)
    rows = sh.rows
    h, c = _cols(rows, BUS_COLUMNS, where)
    as_of, issues = _as_of(rows, h, sh.name)
    out, seen = [], set()
    for i, r in enumerate(rows[h + 1:], start=h + 2):
        if not any(str(x).strip() for x in r):
            continue
        w = f"{where} row {i}"
        cell = lambda n: text(r[c[n]]) if c[n] < len(r) else ""  # noqa: E731
        if not cell("pnode id"):
            raise AdapterError(w, "Pnode ID is empty (a truncated or reshaped file?)")
        rec = BusRow(_id(cell("pnode id"), w), cell("transmission zone"), cell("substation"), kv(cell("voltage")),
                     cell("equipment"), cell("type").upper())
        if rec.pnode_id in seen:
            raise AdapterError(w, f"pnode {rec.pnode_id} appears twice")
        seen.add(rec.pnode_id)
        if rec.voltage_kv is None:
            issues.append(f"{w}: voltage {cell('voltage')!r} is not in kV")
        out.append(rec)
    if as_of is None:
        issues.append(f"{where}: no as-of date in the title")
    return Parsed("lmp_bus_model", tuple(out), {"as_of": as_of, "sheet": sh.name}, tuple(issues))


_DEF = {
    "hub_definitions": (("hub pnode id", "hub", "hub type", "bus pnode id", "station", "factor"),
                        {"agg": "hub pnode id", "name": "hub", "kind": "hub type", "factor": "factor"}),
    "aggregate_definitions": (("aggregate pnode id", "aggregate", "aggregate type", "bus pnode id", "station"),
                              {"agg": "aggregate pnode id", "name": "aggregate", "kind": "aggregate type",
                               "factor": None}),
    "interface_definitions": (("aggregate pnode id", "aggregate", "aggregate type", "bus pnode id", "weight"),
                              {"agg": "aggregate pnode id", "name": "aggregate", "kind": "aggregate type",
                               "factor": "weight"}),
}


def parse_definitions(file: str, src) -> Parsed:
    """A hub, aggregate or interface definitions workbook (`file`: `hub_definitions`, `aggregate_definitions`,
    `interface_definitions`)."""
    if file not in _DEF:
        raise AdapterError(file, f"not a definitions file; known: {', '.join(_DEF)}")
    required, m = _DEF[file]
    where = f"{file} ({_src_name(src)})"
    sh = _sheet(src, where)
    rows = sh.rows
    h, c = _cols(rows, required, where)
    as_of, issues = _as_of(rows, h, sh.name)
    out, seen, empty = [], set(), []
    for i, r in enumerate(rows[h + 1:], start=h + 2):
        if not any(str(x).strip() for x in r):
            continue
        w = f"{where} row {i}"
        cell = lambda n: text(r[c[n]]) if n in c and c[n] < len(r) else ""  # noqa: E731
        if not cell(m["agg"]):  # a footnote under the table (kept in meta["notes"])
            continue
        agg_id = _id(cell(m["agg"]), f"{w} {m['agg']}")
        if not cell("bus pnode id"):
            empty.append(f"{cell(m['name'])} ({agg_id})")
            continue
        fac = number(cell(m["factor"]), f"{w} {m['factor']}") if m["factor"] else None
        rec = MemberRow(file, agg_id, cell(m["name"]), cell(m["kind"]).upper(), _id(cell("bus pnode id"), w),
                        cell("station"), kv(cell("voltage")), cell("equipment"), cell("bus type").upper(), fac,
                        zone=cell("zone"))
        k = (rec.aggregate_id, rec.bus_id)
        if k in seen:
            raise AdapterError(w, f"bus {rec.bus_id} appears twice in {rec.aggregate}")
        seen.add(k)
        out.append(rec)
    if empty:
        issues.append(f"{where}: aggregates with no member rows (defined elsewhere): {', '.join(empty)}")
    notes = [" ".join(str(x).strip() for x in r if str(x).strip()) for r in rows[h + 1:]
             if not (c[m["agg"]] < len(r) and str(r[c[m["agg"]]]).strip()) and any(str(x).strip() for x in r)]
    if as_of is None:
        issues.append(f"{where}: no as-of date in the title or the sheet name")
    if m["factor"]:
        sums: dict[int, float] = {}
        for x in out:
            sums[x.aggregate_id] = sums.get(x.aggregate_id, 0.0) + (x.factor or 0.0)
        off = [f"{a}: {s:.6f}" for a, s in sums.items() if abs(s - 1.0) > 1e-3]
        if off:
            issues.append(f"{where}: factors that do not sum to 1: {', '.join(off)}")
    return Parsed(file, tuple(out), {"as_of": as_of, "sheet": sh.name, "notes": tuple(notes)}, tuple(issues))


_SECTIONS = {"buses added": "buses_added", "buses deleted": "buses_deleted", "changed from:": "buses_changed",
             "aggregates added": "aggregates_added", "aggregates deleted": "aggregates_deleted"}


def parse_model_update(src) -> Parsed:
    """A quarterly network model update workbook: the buses and aggregates added, deleted and changed."""
    where = f"network-model-update ({_src_name(src)})"
    sh = _sheet(src, where)
    rows = sh.rows
    as_of = as_of_from_title(c for r in rows[:4] for c in r)
    issues = [] if as_of else [f"{where}: no date in the title"]
    out = []
    section = None
    cols: dict[str, int] | None = None
    for i, r in enumerate(rows, start=1):
        first = norm(r[0]) if r else ""
        if first in _SECTIONS:
            section, cols = _SECTIONS[first], None
            continue
        if section is None or not any(str(x).strip() for x in r):
            continue
        if cols is None:
            names = [norm(x) for x in r]
            if "pnode id" not in names:
                raise AdapterError(f"{where} row {i}", f"section {section}: expected a header with Pnode ID")
            cols = {}
            for j, n in enumerate(names):
                cols.setdefault(n, j)
            second = [j for j, n in enumerate(names) if n == "pnode id"]
            cols["#to"] = second[1] if len(second) > 1 else -1
            continue
        w = f"{where} row {i}"
        cell = lambda n, off=0: text(r[cols[n] + off]) if n in cols and cols[n] + off < len(r) else ""  # noqa: E731
        if not cell("pnode id"):
            raise AdapterError(w, f"section {section}: Pnode ID is empty")
        pid = _id(cell("pnode id"), w)
        if section.startswith("aggregates"):
            out.append(ModelChange(section, pid, name=cell("name")))
            continue
        to = None
        if section == "buses_changed":
            off = cols["#to"] - cols["pnode id"]
            if cols["#to"] < 0:
                raise AdapterError(w, "the changed section has no 'Changed To' block")
            to = BusRow(_id(cell("pnode id", off), w), cell("tx zone", off), cell("substation", off),
                        kv(cell("voltage", off)), cell("equipment", off), "")
        out.append(ModelChange(section, pid, cell("tx zone"), cell("substation"), kv(cell("voltage")),
                               cell("equipment"), to=to))
    return Parsed("network_model_update", tuple(out), {"as_of": as_of}, tuple(issues))


def parse_ftr_contingencies(src) -> Parsed:
    """A long-term FTR auction's modeled-contingency list."""
    body, name = read_text(src)
    where = f"ftr-contingencies-modeled ({name})"
    rows = csv_rows(body)
    h = find_header(rows, ("contingency description", "contingency id"), where, scan=5)
    posted = None
    for r in rows[:h]:
        m = re.search(r"Date Posted\s*-\s*(\d{8})", ",".join(r))
        if m:
            posted = datetime.strptime(m.group(1), "%Y%m%d").date()
    c = {norm(x): j for j, x in enumerate(rows[h])}
    out, seen = [], set()
    for i, r in enumerate(rows[h + 1:], start=h + 2):
        if not any(x.strip() for x in r):
            continue
        w = f"{where} line {i}"
        if len(r) <= max(c["contingency description"], c["contingency id"]):
            raise AdapterError(w, "fewer cells than the header (truncated file?)")
        rec = FtrContingency(text(r[c["contingency description"]]), _id(r[c["contingency id"]], w))
        if rec.contingency_id in seen:
            raise AdapterError(w, f"contingency id {rec.contingency_id} appears twice")
        seen.add(rec.contingency_id)
        out.append(rec)
    issues = () if posted else (f"{where}: no 'Date Posted' line",)
    # PJM posts this file with no final line break, so a missing break alone says nothing. A cut inside the last row shows as
    # an id of another length than the other rows' (a cut before the comma is refused above); a single row has nothing to
    # compare with, so it stays flagged.
    lengths = {len(str(x.contingency_id)) for x in out[:-1]}
    if out and body and not body.endswith(("\n", "\r")) and len(str(out[-1].contingency_id)) not in lengths:
        issues += (f"{where}: the file does not end with a line break and its last id is not as long as the others; the "
                   "last row may be truncated",)
    return Parsed("ftr_contingencies_modeled", tuple(out), {"posted": posted}, issues)


# ---- Data Miner's dated model feeds ----------------------------------------------------------------------------
def parse_agg_definitions(src) -> Parsed:
    feed = "agg_definitions"
    _spec, rows, issues = read_rows(src, feed)
    out = []
    for r in rows:
        w = f"{feed} line {r.line}"
        require(r.cells, ("agg_pnode_id", "bus_pnode_id", "effective_date_ept"), w)
        out.append(MemberRow(feed, _id(r.get("agg_pnode_id"), w), text(r.get("agg_pnode_name")), "",
                             _id(r.get("bus_pnode_id"), w), text(r.get("bus_pnode_name")), None, "", "",
                             number(r.get("bus_pnode_factor"), f"{w} bus_pnode_factor"),
                             effective_from=day_cell(r.cells, "effective_date_ept", w),
                             effective_to=day_cell(r.cells, "terminate_date_ept", w)))
    recs, more = dedupe(feed, out, lambda m: (m.aggregate_id, m.bus_id, m.effective_from), [r.line for r in rows])
    return Parsed(feed, recs, {"rows": len(rows)}, tuple(issues + more))


def parse_pnodes(src) -> Parsed:
    feed = "pnode"
    _spec, rows, issues = read_rows(src, feed)
    out = []
    for r in rows:
        w = f"{feed} line {r.line}"
        require(r.cells, ("pnode_id", "effective_date"), w)
        out.append(PnodeRow(_id(r.get("pnode_id"), w), text(r.get("pnode_name")), text(r.get("pnode_type")),
                            text(r.get("pnode_subtype")), text(r.get("zone")), text(r.get("voltage_level")),
                            day_cell(r.cells, "effective_date", w), day_cell(r.cells, "termination_date", w)))
    recs, more = dedupe(feed, out, lambda n: (n.pnode_id, n.effective_from), [r.line for r in rows])
    return Parsed(feed, recs, {"rows": len(rows)}, tuple(issues + more))


# ---- to the node registry --------------------------------------------------------------------------------------
_KIND = {"HUB": ("hub", "fixed"), "INTERFACE": ("interface", "sensitivity"), "ZONE": ("zone", "load_weighted"),
         "AGGREGATE": ("aggregate", "load_weighted")}


# On zones and aggregates: the market's weight sets say `fixed` (`market.py`), and they are, at the factors of Data Miner
# `agg_definitions`. The aggregate file posts membership only, so without those factors a row says `load_weighted`,
# meaning "no factors recorded", and E0 leaves that aggregate out rather than price it on placeholder weights.
def registry_rows(bus: Parsed, *definitions: Parsed, factors: Parsed | None = None,
                  source: str = "pjm.com LMP model information") -> dict[str, list[dict]]:
    """The registry's `nodes`, `aggregates` and `memberships` rows (module docstring), each dated from its file's
    as-of day and open-ended. Interface rows of the aggregate file are skipped when an interface file is given (it
    carries the weights). `factors` (Data Miner `agg_definitions`) supplies the weights the aggregate file lacks."""
    from chatlmp_markets.nodes.registry import AGGREGATE_COLUMNS, MEMBERSHIP_COLUMNS, NODE_COLUMNS
    day = bus.meta.get("as_of")
    if day is None:
        raise AdapterError("registry_rows", "the bus model has no as-of date")
    nodes = [{"id": str(b.pnode_id), "kind": "pnode", "name": f"{b.substation} {b.equipment}".strip(),
              "station": b.substation, "kv": "" if b.voltage_kv is None else f"{b.voltage_kv:g}", "area": AREA,
              "owner": b.zone, "lon": "", "lat": "", "effective_from": day.isoformat(), "effective_to": "",
              "source": f"{source}: lmp-bus-model {day}"} for b in bus.records]
    known = {r["id"] for r in nodes}
    weighted = {m.aggregate_id for d in definitions if d.product == "interface_definitions" for m in d.records}
    fac: dict[tuple[int, int], float] = {}
    if factors is not None:
        # the factor in force on the bus model's day: started on or before it, not ended before it
        for f in factors.records:
            if (f.effective_from is not None and f.effective_from > day) or (f.effective_to is not None
                                                                               and f.effective_to < day):
                continue
            k = (f.aggregate_id, f.bus_id)
            if k in fac and fac[k] != f.factor:
                raise AdapterError(factors.product, f"aggregate {f.aggregate_id} bus {f.bus_id}: two factors in force on "
                                                    f"{day} ({fac[k]} and {f.factor})")
            fac[k] = f.factor
    aggs: dict[str, dict] = {}
    mems: list[dict] = []
    for d in definitions:
        dday = d.meta.get("as_of") or day
        for m in d.records:
            if m.kind == "INTERFACE" and d.product == "aggregate_definitions" and m.aggregate_id in weighted:
                continue  # the interface file has this one, with weights; IMO and the merchant ties are only here
            kind, rule = _KIND.get(m.kind, ("aggregate", "load_weighted"))
            aid = str(m.aggregate_id)
            weight = m.factor if m.factor is not None else fac.get((m.aggregate_id, m.bus_id))
            if rule == "load_weighted" and weight is not None and factors is not None:
                rule = "fixed"
            a = aggs.setdefault(aid, {"id": aid, "kind": kind, "rule": rule, "title": m.aggregate,
                                      "effective_from": dday.isoformat(), "effective_to": "",
                                      "source": f"{source}: {d.product} {dday}"})
            if a["rule"] == "fixed" and weight is None:
                raise AdapterError(d.product, f"{m.aggregate}: some members have factors and some do not")
            mems.append({"aggregate": aid, "node": str(m.bus_id),
                         "weight": "" if weight is None or a["rule"] in ("load_weighted", "equal") else repr(weight),
                         "effective_from": max(dday, day).isoformat(), "effective_to": "",
                         "source": f"{source}: {d.product} {dday}"})
            if str(m.bus_id) not in known:
                known.add(str(m.bus_id))
                external = m.bus_type == "EXT"
                nodes.append({"id": str(m.bus_id), "kind": "external" if external else "pnode",
                              "name": f"{m.station} {m.equipment}".strip(), "station": m.station,
                              "kv": "" if m.voltage_kv is None else f"{m.voltage_kv:g}", "area": "" if external else AREA,
                              "owner": m.zone, "lon": "", "lat": "", "effective_from": day.isoformat(), "effective_to": "",
                              "source": f"{source}: {d.product} {dday}, not listed in lmp-bus-model {day}"})
    return {"nodes": [{k: r[k] for k in NODE_COLUMNS} for r in nodes],
            "aggregates": [{k: r[k] for k in AGGREGATE_COLUMNS} for r in aggs.values()],
            "memberships": [{k: r[k] for k in MEMBERSHIP_COLUMNS} for r in mems]}


def write_registry(rows: dict[str, list[dict]], directory: Path) -> None:
    """Write `registry_rows` output as the registry's CSV files (into a private folder; never into the
    repository: these are derived from PJM data)."""
    from chatlmp_markets.nodes.registry import AGGREGATE_COLUMNS, MEMBERSHIP_COLUMNS, NODE_COLUMNS
    directory.mkdir(parents=True, exist_ok=True)
    for name, cols in (("nodes", NODE_COLUMNS), ("aggregates", AGGREGATE_COLUMNS),
                       ("memberships", MEMBERSHIP_COLUMNS)):
        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=cols, lineterminator="\n")
        w.writeheader()
        w.writerows(rows[name])
        (directory / f"{name}.csv").write_text(buf.getvalue(), encoding="utf-8")
