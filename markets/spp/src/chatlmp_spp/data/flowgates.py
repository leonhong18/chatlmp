"""Flowgate definitions, the M2M list and transfer capability (products `spp.flowgates`, `spp.temp-flowgates`,
`spp.m2m-flowgates`, `spp.ttc`). Definitions and ratings only: SPP publishes no shift factors (CEII).

- **Flowgates** (`Flowgates.csv`, `Temp_Flowgate.csv`; rewritten in place): quoted, trailing comma, one row per
  element: `IDC, Flowgate, Owner, Type, Number of Elements, M2M Monitoring RTO, ElementType, From Area, From_Name,
  To Area, To_Name, Voltage, IROLLimit, Spring Normal, Spring Emergency, Summer Normal, ..., Winter Emergency, FGType,
  Element, TRM, IDC_From_Name, IDC_From_Number, ..., EMS NETMOM Key, Interconnect`. A transformer's `Voltage` holds each
  winding (`765/345`): `voltages` keeps them all, in file order, and `kv` is the highest.
- **M2M list** (daily): `NERCID, Constraint Name, Monitoring RTO, NON Monitoring RTO`.
- **TTC** (rewritten in place): two tables, each a title line and a header: `Active TTC Values` (`Path, Status, Required
  Outages, Present Outage Ranges, Overlap Range, TTC, SWPW STFC, Other Party STFC`), a blank line, then `Upcoming TTC
  Updates`, whose fifth column is `Effective Window` instead. A record says which table it came from (`section`).

Snapshot records carry no time of their own; the caller dates them by the snapshot's fetch time. A row equal to an
earlier one (a flowgate element, a TTC row) or an M2M NERCID seen before is named as a `duplicate` issue and left out.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from ._read import FormatError, Issue, Parsed, first_of_repeats, norm, num, read_table, text

SEASONS = ("Spring", "Summer", "Fall", "Winter")


def _voltages(cell: str, label: str, line: int) -> tuple[float, ...]:
    """A `Voltage` cell: empty, one number, or one per winding joined by `/`. A part that is empty or not a number raises
    `FormatError` (`num`), so a damaged cell is never read as a shorter list."""
    if not cell.strip().strip('"'):
        return ()
    parts = [num(p, label, line) for p in cell.strip().strip('"').split("/")]
    if any(p is None for p in parts):
        raise FormatError(f"{label}: line {line}: {cell!r} has an empty voltage")
    return tuple(parts)  # type: ignore[arg-type]


@dataclass(frozen=True, slots=True)
class FlowgateElement:
    idc: str
    flowgate: str
    owner: str
    type: str
    elements: int | None
    m2m_rto: str
    element_type: str
    from_area: str
    from_name: str
    to_area: str
    to_name: str
    kv: float | None  # the highest of `voltages`
    irol_limit: float | None
    ratings: tuple[tuple[str, float | None, float | None], ...]  # (season, normal MW, emergency MW)
    fg_type: str
    element: str
    trm: float | None
    interconnect: str
    voltages: tuple[float, ...] = ()  # one per winding, as written (`765/345`)


@dataclass(frozen=True, slots=True)
class M2MFlowgate:
    nerc_id: str
    name: str
    monitoring_rto: str
    non_monitoring_rto: str


@dataclass(frozen=True, slots=True)
class TtcPath:
    path: str
    status: str
    required_outages: str
    present_outage_ranges: str
    overlap_range: str
    ttc: float | None
    swpw_stfc: float | None
    other_party_stfc: float | None
    section: str = "active"  # active | upcoming
    effective_window: str = ""  # the upcoming table's fifth column


def _o(t, cells, col) -> str:
    return text(cells[t.col(col)]) if t.has(col) else ""


def _ttc(t) -> list[tuple[int, TtcPath]]:
    """(line, record) for every row of the TTC file's tables: the one `read_table` found, then any later table (a title
    line, then a header naming `Path` and `TTC`), each read under its own header."""
    out: list[tuple[int, TtcPath]] = []
    index, width, section, want_header = t.index, len(t.header), "active", False
    for i, cells in enumerate(t.lines):
        ln = t.first_line + i
        if not cells or all(not c.strip() for c in cells):
            continue
        if want_header:
            names = [norm(c) for c in cells]
            if "path" not in names or "ttc" not in names:
                raise FormatError(f"{t.name}: line {ln}: expected a TTC table header after a title line")
            index, width, want_header = {n: j for j, n in enumerate(names) if n}, len(cells), False
            continue
        if len(cells) == 1:  # a table's title line
            section, want_header = text(cells[0]).split(" ", 1)[0].lower(), True
            continue
        if len(cells) < width:
            raise FormatError(f"{t.name}: line {ln} has {len(cells)} of {width} cells (a truncated file?)")
        get = lambda col: text(cells[index[col]]) if col in index else ""  # noqa: E731
        val = lambda col: num(cells[index[col]], t.name, ln) if col in index else None  # noqa: E731
        out.append((ln, TtcPath(get("path"), get("status"), get("required outages"), get("present outage ranges"),
                                get("overlap range"), val("ttc"), val("swpw stfc"), val("other party stfc"), section,
                                get("effective window"))))
    t.refuse_if_cut()
    return out


def parse(source, product: str, *, day: date | None = None, name: str = "", version: str | None = None) -> Parsed:
    issues: list[Issue] = []
    recs = []
    if product in ("spp.flowgates", "spp.temp-flowgates"):
        t = read_table(source, ["IDC", "Flowgate", "Owner"], name=name)
        for ln, cells in t.rows():
            fg = text(cells[t.col("Flowgate")])
            if not fg:
                raise FormatError(f"{t.name}: line {ln}: empty Flowgate")
            ne = num(cells[t.col("Number of Elements")], t.name, ln) if t.has("Number of Elements") else None
            ratings = tuple((s, num(cells[t.col(f"{s} Normal")], t.name, ln) if t.has(f"{s} Normal") else None,
                             num(cells[t.col(f"{s} Emergency")], t.name, ln) if t.has(f"{s} Emergency") else None)
                            for s in SEASONS)
            volts = _voltages(cells[t.col("Voltage")], t.name, ln) if t.has("Voltage") else ()
            recs.append((ln, FlowgateElement(
                text(cells[t.col("IDC")]), fg, text(cells[t.col("Owner")]), _o(t, cells, "Type"),
                int(ne) if ne is not None else None, _o(t, cells, "M2M Monitoring RTO"), _o(t, cells, "ElementType"),
                _o(t, cells, "From Area"), _o(t, cells, "From_Name"), _o(t, cells, "To Area"),
                _o(t, cells, "To_Name"), max(volts) if volts else None,
                num(cells[t.col("IROLLimit")], t.name, ln) if t.has("IROLLimit") else None, ratings,
                _o(t, cells, "FGType"), _o(t, cells, "Element"),
                num(cells[t.col("TRM")], t.name, ln) if t.has("TRM") else None, _o(t, cells, "Interconnect"), volts)))
        recs = first_of_repeats(recs, issues, label=lambda r: r.flowgate)  # a repeated row would double an element
    elif product == "spp.m2m-flowgates":
        t = read_table(source, ["NERCID", "Constraint Name", "Monitoring RTO"], name=name)
        seen = {}
        for ln, cells in t.rows():
            r = M2MFlowgate(text(cells[t.col("NERCID")]), text(cells[t.col("Constraint Name")]),
                            text(cells[t.col("Monitoring RTO")]), _o(t, cells, "NON Monitoring RTO"))
            if r.nerc_id in seen:
                issues.append(Issue("duplicate", f"NERCID repeats line {seen[r.nerc_id]}", ln, r.nerc_id))
                continue
            seen[r.nerc_id] = ln
            recs.append(r)
    elif product == "spp.ttc":
        t = read_table(source, ["Path", "Status", "TTC"], name=name)
        recs.extend(first_of_repeats(_ttc(t), issues, label=lambda r: r.path))
    else:
        raise FormatError(f"{product!r} is not a flowgate product")
    return Parsed(product, tuple(recs), tuple(issues), t.name, day, version)
