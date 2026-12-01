"""Reserve prices: the hourly MCP files (read out of the box), and the MCP label classifier the generic reader shares.

**Hourly MCP CSVs** (`_asm_exante_damcp.csv`, `_asm_expost_damcp.csv`, `_asm_rtmcp_prelim.csv`, `_asm_rtmcp_final.csv`).
The layout is the one the MISO Pricing Reports Readers' Guide (version 3.0 of April 2015 and 3.1 of March 2016) shows
in section 4.4, "Report Layout" (Figure 1, the day-ahead MCP example): title lines (the report name, the operating day,
"All Hours-Ending are Eastern Standard Time (EST)") above a header `<location>, <zone>, MCP Type, HE 1 ..`, whose first
two columns are unnamed; MISO-wide rows (zone `-`); then a CPNode section with its own header `Pnode, Zone, MCP Type,
HE 1 ..`. The reader re-reads the columns at that second header, and a file without the CPNode section is refused. A
file cut exactly at a row boundary inside the CPNode section cannot be told from a shorter one (a cut inside a row is
refused: the CSV reader refuses a file that does not end with a line break).
`MCP Type` is MISO's label; the guide's figure shows `GENREGMCP`, `DEMREGMCP`, `GENSPINMCP`, `DEMSPINMCP`,
`GENSUPPMCP`, `DEMSUPPMCP` and `SERREGMCP` (`mcp_type` reads those). A label this module does not know is kept with
product `other` and a note, never dropped or guessed.

**Five-minute, STR and ramp prices** (`_5min_exante_mcp.xlsx`, `_5min_expost_mcp.xlsx`, `_da_ex{ante,post}_str_mcp.xlsx`,
`_da_ex{ante,post}_ramp_mcp.xlsx`). No Readers' Guide this package names shows a layout these files can be read by, so
they are read only through your column mapping (`data/mapped.py`): fields `location`, `zone`, `mcp_type`, `price` and
`product` (when your file does not carry a label `mcp_type` knows).
"""
from __future__ import annotations

import re

from ._meta import info, match, name_day, same_day
from ._read import FormatError, data_rows, dates_in, find_header, hour_columns, norm, num, read_csv, text, too_wide
from ._time import HOUR, he_end
from .records import Parsed, ReservePrice

_TYPE = re.compile(r"^(?P<side>GEN|DEM|SER)(?P<prod>REG|SPIN|SUPP)MCP$")
_PRODUCT = {"REG": "reg", "SPIN": "spin", "SUPP": "supp"}


def mcp_type(label: str) -> tuple[str, str | None]:
    """(product, side) of an MCP Type label as the Pricing Reports Readers' Guide's figure writes them (`GENSPINMCP`:
    spin, gen); ("other", None) for any other label."""
    m = _TYPE.match(label.strip().upper().replace(" ", ""))
    if not m:
        return "other", None
    return _PRODUCT[m.group("prod")], m.group("side").lower()


def parse_hourly(data: bytes, name: str, product: str) -> Parsed[ReservePrice]:
    m = match(product, name)
    version = m.groupdict().get("version")
    grid = read_csv(data, name)
    h = find_header(grid, ("MCP Type",), name)
    header = grid[h]
    hours = hour_columns(header, name)
    t = [j for j, c in enumerate(header) if norm(c) == "mcp type"][0]
    if t < 2:
        raise FormatError(name, "the location and zone columns before 'MCP Type' are missing")
    days = [d for row in grid[:h] for c in row for d in dates_in(c)]
    if not days:
        raise FormatError(name, "no operating day in the title lines")
    day = days[0]
    same_day(name, "operating day", name_day(m), day)
    ends = [he_end(day, he, name) for he in range(1, 25)]
    width = max(max(hours.values()), t) + 1
    seen, recs, unknown, sections = set(), [], set(), 0
    for i, row in data_rows(grid, h):
        where = f"line {i + 1}"
        if any(norm(c) == "mcp type" for c in row):  # a section's own header: re-read the columns
            sections += 1
            header = row
            hours = hour_columns(header, name)
            t = [j for j, c in enumerate(header) if norm(c) == "mcp type"][0]
            if t < 2:
                raise FormatError(name, f"{where}: the location and zone columns before 'MCP Type' are missing")
            width = max(max(hours.values()), t) + 1
            continue
        if len(row) < width:
            raise FormatError(name, f"{where}: {len(row)} cells, the header has {width} (truncated row)")
        too_wide(row, header, name, where)
        loc, zone, label = text(row[t - 2]), text(row[t - 1]), text(row[t])
        if not loc or not label:
            raise FormatError(name, f"{where}: no location or MCP Type")
        if (loc, label) in seen:
            raise FormatError(name, f"{where}: {loc} {label} appears twice (repeated)")
        seen.add((loc, label))
        prod, side = mcp_type(label)
        if prod == "other":
            unknown.add(label)
        for he in range(1, 25):
            recs.append(ReservePrice(ends[he - 1], HOUR, loc, None if zone in ("", "-") else zone, label, prod, side,
                                     num(row[hours[he]], name, f"{where} HE {he}")))
    if not recs:
        raise FormatError(name, "no price rows")
    if not sections:
        raise FormatError(name, "no CPNode section (its own 'Pnode, Zone, MCP Type' header; truncated?)")
    notes = tuple(f"unknown MCP Type {u!r} kept as product 'other'" for u in sorted(unknown))
    return Parsed(info(product, name, version, [day], None), tuple(recs), notes)
