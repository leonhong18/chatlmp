"""Load: actual and forecast by local resource zone (read out of the box); the regional look-ahead (through your mapping).

**Daily forecast and actual load** (`_df_al.xls`). Guide: "Daily Forecast and Actual Load Report by Local Resource
Zone Readers' Guide" (January 2015), section 5.4: the header lines `Forecasted and Actual Load Report`, `Published
Date: mm/dd/yyyy` and `Reporting Period: mm/dd/yyyy to mm/dd/yyyy`, then the columns `Market Day, Hour Ending` and, per
zone grouping and for MISO, `<zone> MTLF (MWh)` and `<zone> ActualLoad (MWh)`. The reader takes every column of that
`<zone> MTLF (MWh)` / `<zone> ActualLoad (MWh)` form, whatever the zone names, so a change of groupings reads the same.
An actual load cell may be blank (an hour not yet metered). Every day of the reporting period must have all 24 hours,
once (EST: HE 1..24 on every day).

**Look-ahead by region** (`_sr_la_rg.csv`). No Readers' Guide named in `docs/sources.md` documents this per-region
file, so it is read only through your column mapping (`data/mapped.py`: fields `region`, `mtlf_mw`, `outage_mw` and
the hour; `scale` converts a column in another unit). Regions are matched by name, North, Central and South (MISO's
three regions), case-insensitively.
"""
from __future__ import annotations

import re
from datetime import timedelta

from ._meta import info, match, name_day, same_day
from ._read import FormatError, as_day, data_rows, find_header, norm, num, read_xls, text, title_dates
from ._time import he_end
from .records import Parsed, ZoneLoad

_ZONE_COL = re.compile(r"^(?P<zone>.+?) (?P<what>mtlf|actualload) \(mwh\)$")


def parse_df_al(data: bytes, name: str, product: str = "df_al") -> Parsed[ZoneLoad]:
    m = match(product, name)
    grid = read_xls(data, name)
    h = find_header(grid, ("Market Day", "Hour Ending"), name)
    header = grid[h]
    day_col = [j for j, c in enumerate(header) if norm(c) == "market day"][0]
    he_col = [j for j, c in enumerate(header) if norm(c) == "hour ending"][0]
    zones: dict[str, dict[str, int]] = {}
    for j, c in enumerate(header):
        mm = _ZONE_COL.match(norm(c))
        if mm:
            z = text(c)[:len(mm.group("zone"))]
            slot = zones.setdefault(z, {})
            if mm.group("what") in slot:
                raise FormatError(name, f"column {text(c)!r} appears twice")
            slot[mm.group("what")] = j
    if not zones:
        raise FormatError(name, "no '<zone> MTLF (MWh)' columns")
    published = (title_dates(grid, "Published Date", h) or [None])[0]
    same_day(name, "published date", name_day(m), published)
    span = title_dates(grid, "Reporting Period", h)
    width = max(day_col, he_col, *(j for s in zones.values() for j in s.values())) + 1
    recs, seen = [], {}
    for i, row in data_rows(grid, h):
        where = f"row {i + 1}"
        if len(row) < width or row[he_col] is None or row[day_col] is None:
            raise FormatError(name, f"{where}: no Market Day or Hour Ending (truncated row?)")
        day = as_day(row[day_col], name, f"{where} Market Day")
        he = num(row[he_col], name, f"{where} Hour Ending")
        if not he.is_integer():
            raise FormatError(name, f"{where}: Hour Ending {row[he_col]!r} is not a whole hour")
        he = int(he)
        if he in seen.setdefault(day, set()):
            raise FormatError(name, f"{where}: {day} HE {he} appears twice (repeated)")
        seen[day].add(he)
        end = he_end(day, he, name, where)
        for z, slot in zones.items():
            f = num(row[slot["mtlf"]], name, f"{where} {z} MTLF", blank_ok=True) if "mtlf" in slot else None
            a = num(row[slot["actualload"]], name, f"{where} {z} actual", blank_ok=True) \
                if "actualload" in slot else None
            recs.append(ZoneLoad(end, z, f, a))
    if not recs:
        raise FormatError(name, "no load rows")
    short = {d: sorted(set(range(1, 25)) - s) for d, s in seen.items() if s != set(range(1, 25))}
    if short:
        d, miss = next(iter(short.items()))
        raise FormatError(name, f"{d} lacks hours ending {miss} (EST: every day has HE 1..24)")
    days = sorted(seen)
    if len(span) == 2:
        if days[0] != span[0] or days[-1] != span[-1]:
            raise FormatError(name, f"the rows cover {days[0]}..{days[-1]} but the reporting period is "
                                    f"{span[0]}..{span[-1]} (truncated?)")
        # every day of the period, not only its ends: a middle day cut out leaves both ends in place
        want = {span[0] + timedelta(days=k) for k in range((span[-1] - span[0]).days + 1)}
        gone = sorted(want - set(days))
        if gone:
            raise FormatError(name, f"the reporting period is {span[0]}..{span[-1]} but no rows are given for "
                                    f"{', '.join(map(str, gone))} (truncated or cut?)")
    return Parsed(info(product, name, None, days, published), tuple(recs))
