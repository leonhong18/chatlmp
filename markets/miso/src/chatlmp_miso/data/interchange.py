"""Interchange: the next-day scheduled interchange report (read out of the box); NSI and NAI series (through your
mapping).

**Next-day interchange** (`_sr_nd_is.xls`). Guide: "Next Day Net Scheduled Interchange (NSI) Report Readers' Guide"
(version 1.0, March 2021), section 3.4, "Report Layout", and 3.5, "Data Definitions": title lines `Next Day
Interchange Report`, `Market Date: mm/dd/yyyy` and `Publish Date: mm/dd/yyyy` (named by publish day); a header row of
interfaces (one column each, then `Total`); rows `Hour 1` .. `Hour 24` (the market date's hours ending); a note line
under the table. The guide (section 3.3) gives net imports as positive values, so the values are read as imports
positive (`NDI_SIGN`) and every record says `sign="guide"`. The table ends at the first row after the hour
rows that is not an `Hour nn` row (the guide's note line).

**NSI and NAI series** (`_nsi_5min.json`, `_nai.json`: names a person gives files saved from a browser). No Readers'
Guide this package names documents them, so they are read only through your column mapping (`data/mapped.py`: fields
`counterparty`, `posted`, the interval's time, and `net_import_sign`, the sign your file writes imports with); every
record says `sign="mapping"`.
"""
from __future__ import annotations

import re

from ._meta import info, match, name_day, same_day
from ._read import FormatError, find_header, is_blank, norm, num, read_xls, text, title_dates
from ._time import HOUR, he_end
from .records import NDI_SIGN, Interchange, Parsed

_HOUR = re.compile(r"^hour\s+0*(\d{1,2})$")


def parse_next_day(data: bytes, name: str, product: str = "sr_nd_is") -> Parsed[Interchange]:
    m = match(product, name)
    grid = read_xls(data, name)
    h = find_header(grid, ("Total",), name)
    header = grid[h]
    cols = {text(c): j for j, c in enumerate(header) if c is not None}
    if len(cols) != sum(1 for c in header if c is not None):
        raise FormatError(name, "a counterparty column appears twice")
    day = (title_dates(grid, "Market Date", h) or [None])[0]
    published = (title_dates(grid, "Publish Date", h) or [None])[0]
    if day is None:
        raise FormatError(name, "no 'Market Date:' title")
    same_day(name, "publish date", name_day(m), published)
    width = max(cols.values()) + 1
    recs, seen = [], set()
    for i in range(h + 1, len(grid)):
        row = grid[i]
        if is_blank(row):
            continue
        labels = [(j, _HOUR.match(norm(c))) for j, c in enumerate(row) if isinstance(c, str)]
        hit = next(((j, mm) for j, mm in labels if mm), None)
        if hit is None:
            break  # the note line under the table
        where = f"row {i + 1}"
        if len(row) < width:
            raise FormatError(name, f"{where}: truncated row")
        he = int(hit[1].group(1))
        if he in seen:
            raise FormatError(name, f"{where}: hour {he} appears twice (repeated)")
        seen.add(he)
        end = he_end(day, he, name, where)
        for cp, j in cols.items():
            v = num(row[j], name, f"{where} {cp}")
            recs.append(Interchange(end, HOUR, cp, v * NDI_SIGN, v, "next_day_scheduled", "guide"))
    missing = sorted(set(range(1, 25)) - seen)
    if missing:
        raise FormatError(name, f"hours {missing} are missing (EST: every day has HE 1..24)")
    return Parsed(info(product, name, None, [day], published), tuple(recs))
