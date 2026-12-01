"""Binding constraints, their supplemental device data, and the Sub-Regional Power Balance (RDT) files.

Each reader reads the layout its Readers' Guide shows, and nothing the guide does not show:

**Daily binding constraints** (`_da_bc.xls`, `_rt_bc.xls`, the RT override file `_rt_or.xls`). Guides: "Day-Ahead
Binding Constraints and Day-Ahead Binding Constraints Overrides Report Readers' Guide" and "Real-Time Binding
Constraints and Real-Time Binding Constraints Overrides Report Readers' Guide" (both version 3.3, May 2014), each
section 4.4, "Report Layout" (Figures 1 and 2) and 4.5, "Data Definitions". Title lines `Market Date:` and `Publish Date:` (the name's day is the publish day),
then `Flowgate NERC ID, Constraint ID (the DA figure writes Constraint_ID), Constraint Name, Branch Name (Branch Type /
From CA / To CA), Contingency Description, Hour of Occurrence, Shadow Price (DA) / Preliminary Shadow Price (RT),
Constraint Description, Override, Curve Type, BP1, PC1, BP2, PC2`; an override file adds `Reason` (the guides' Figure
2) and holds the header alone when nothing was overridden.
- `Hour of Occurrence`: DA writes the hour ending (as the DA guide defines it); RT writes a 5-minute clock time
  `HH:MM`, which the RT guide defines as the end of the five-minute period. The adapter reads the RT time as the
  interval's **beginning** (`RT_STAMP_IS`), a convention that is unverified, and E1 re-checks it against the 5-minute
  prices.
- Several rows may share a constraint and interval (the guides say one constraint may take several lines): none is
  dropped.
- A row with a `Constraint Description` is a reserve-procurement constraint (the guides give a description only for
  those); without one, a transmission constraint.

**Year-to-date history** (`YYYY_da_bc_HIST.csv`, `YYYY_rt_bc_HIST.csv`): no guide this package names shows its layout, so
it is read only through your column mapping (`data/mapped.py`, the `BindingConstraint` fields).

**Binding Constraints Supplemental** (`_DA_bcsf.xls`). Guide: "Binding Constraints Supplemental File Readers' Guide"
(version 3.2, July 2014), sections 5 and 6.1: title lines `Market Date:` and `Publish Date:`, then `Constraint ID,
Constraint Name, Contingency Name, Constraint Type, Flowgate Name, Device Type, Key1, Key2, Key3, Direction, From Area,
To Area, From Station, To Station, From KV, To KV`. An `.xls` sheet holds at most 65,536 rows, so every sheet of the
workbook is read, in order, under the first sheet's header.

**Power balance** (`_da_pbc.csv`, `_rt_pbc.csv`). Guides: "DA Binding Sub-Regional Power Balance Constraints Report
Readers' Guide" (version 3.0) and "RT Binding Sub-Regional Power Balance Constraints Report Readers' Guide" (version
3.1; both January 2016),
"Report Layout" (Figure 1) and "Data Definitions" (Figure 2): title lines `Published Date` and `Market Date`, then
`MARKET_HOUR_EST, CONSTRAINT_NAME, PRELIMINARY_SHADOW_PRICE, CURVETYPE, BP1, PC1, .. BP4, PC4, OVERRIDE, REASON` (the
figure's spelling; the column table writes `Market Hour EST`, `Constraint Name`, ...: both are read). The guide lists
binding intervals only, so a file may hold no rows. DA stamps are the market hour, read as the
hour's end (as every hour-ending stamp here); RT stamps are 5-minute times read as the interval's end
(`PBC_RT_STAMP_IS`, unverified).

**Scheduled flow** (`_rt_irsf.csv`). Guide: "Real-Time Intraregional Scheduled Flow Report Readers' Guide" (version
3.0, March 2015), section 4.5: the file holds the prior market day's five-minute flows in three columns,
`MKTHOUR_EST, CONSTRAINT_NAME, INTRAREGIONAL_SCHEDULED_FLOW`. The guide shows no title lines, so the market day is the
one the stamps fall in, and every stamp must fall in one day. Stamps are read as the interval's end (unverified). The
guide does not say every interval is listed, so a gap is not an error; a repeated interval is.
"""
from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta

from ._meta import info, match, name_day, same_day
from ._read import (Cell, Columns, FormatError, as_stamp, data_rows, find_header, num, read_csv, read_xls, text,
                    title_dates, xls_book)
from ._time import FIVE_MIN, HOUR, day_bounds, day_of, he_end, stamp_end
from .records import BindingConstraint, ConstraintInfo, Parsed, ScheduledFlow

RT_STAMP_IS = "begin"  # rt_bc Hour of Occurrence (module docstring)
PBC_RT_STAMP_IS = "end"  # rt_pbc MARKET_HOUR_EST, as rt_irsf

BC_ALIASES = {
    "nerc_id": ["Flowgate NERC ID"],
    "constraint_id": ["Constraint_ID", "Constraint ID"],
    "name": ["Constraint Name"],
    "branch": ["Branch Name*"],
    "contingency": ["Contingency Description"],
    "hour": ["Hour of Occurrence"],
    "shadow": ["Shadow Price"],
    "prelim_shadow": ["Preliminary Shadow Price"],
    "description": ["Constraint Description"],
    "override": ["Override"],
    "curve_type": ["Curve Type"],
    "reason": ["Reason"],
}
for k in range(1, 5):
    BC_ALIASES[f"bp{k}"] = [f"BP{k}"]
    BC_ALIASES[f"pc{k}"] = [f"PC{k}"]


def _opt(cell: Cell) -> str | None:
    s = text(cell)
    return s or None


def _id(cell: Cell) -> str | None:
    if isinstance(cell, float) and cell.is_integer():
        return str(int(cell))
    return _opt(cell)


def _override(cell: Cell, name: str, where: str) -> bool | None:
    v = num(cell, name, f"{where} Override", blank_ok=True)
    if v is None:
        return None
    if v not in (0.0, 1.0):
        raise FormatError(name, f"{where}: Override {cell!r} is not 0 or 1")
    return v == 1.0


def _curve(cols: Columns, row, name: str, where: str) -> tuple[tuple[float, float | None], ...]:
    out = []
    for k in range(1, 5):
        bp = num(cols.get(row, f"bp{k}"), name, f"{where} BP{k}", blank_ok=True)
        pc = num(cols.get(row, f"pc{k}"), name, f"{where} PC{k}", blank_ok=True)
        if bp is None and pc is None:
            continue
        if bp is None:
            raise FormatError(name, f"{where}: PC{k} is given without BP{k}")
        out.append((bp, pc))  # a breakpoint may come without a price (reserve-procurement rows): pc None
    return tuple(out)


_CLOCK = re.compile(r"^(\d{1,2}):(\d{2})(?::(\d{2}))?$")


def occurrence(cell: Cell, day: date, name: str, where: str, stamp_is: str) -> tuple[datetime, int]:
    """(UTC end, seconds) of an `Hour of Occurrence`: an hour ending (` 01`, 1.0) or a 5-minute clock time."""
    if isinstance(cell, datetime):
        cell = cell.strftime("%H:%M")
    if isinstance(cell, time):
        cell = cell.strftime("%H:%M")
    s = text(cell)
    if re.fullmatch(r"\d{1,2}", s):
        return he_end(day, int(s), name, where), HOUR
    m = _CLOCK.match(s)
    if m:
        hh, mm = int(m.group(1)), int(m.group(2))
        if hh > 24 or mm > 59 or mm % 5:
            raise FormatError(name, f"{where}: {s!r} is not a 5-minute time")
        wall = datetime(day.year, day.month, day.day) + timedelta(hours=hh, minutes=mm)
        return stamp_end(wall, FIVE_MIN, stamp_is), FIVE_MIN
    raise FormatError(name, f"{where}: Hour of Occurrence {cell!r} is neither an hour ending nor HH:MM")


def _bc_rows(grid, h, name, product, cols, day_of_row, stamp_is, bounds=None):
    """The rows of a binding-constraint report. A row that repeats another's interval, constraint, branch,
    contingency, description and reason is refused: one constraint posts one shadow price per interval and reason, so a
    second copy would double its weight in any sum (and E1's shift factors would halve)."""
    recs, seen = [], {}
    shadow_key = "shadow" if "shadow" in cols else "prelim_shadow"
    for i, row in data_rows(grid, h):
        where = f"row {i + 1}"
        cname = _opt(cols.get(row, "name"))
        if cname is None:
            raise FormatError(name, f"{where}: no Constraint Name (truncated row?)")
        day = day_of_row(row, where)
        end, secs = occurrence(cols.get(row, "hour"), day, name, where, stamp_is)
        if bounds is not None and not bounds[0] < end <= bounds[1]:
            raise FormatError(name, f"{where}: {cols.get(row, 'hour')!r} is outside market date {day}")
        sp = num(cols.get(row, shadow_key), name, f"{where} shadow price")
        desc = _opt(cols.get(row, "description"))
        key = (end, _id(cols.get(row, "constraint_id")), cname, _opt(cols.get(row, "branch")),
               _opt(cols.get(row, "contingency")), desc, _opt(cols.get(row, "reason")))
        if key in seen:
            raise FormatError(name, f"{where}: constraint {key[1] or cname} at {text(cols.get(row, 'hour'))} repeats "
                                    f"{seen[key]} (repeated row)")
        seen[key] = where
        recs.append(BindingConstraint(
            interval_end=end, seconds=secs, constraint_id=_id(cols.get(row, "constraint_id")), name=cname,
            branch=_opt(cols.get(row, "branch")), contingency=_opt(cols.get(row, "contingency")),
            nerc_id=_id(cols.get(row, "nerc_id")), shadow_price=sp, description=desc,
            override=_override(cols.get(row, "override"), name, where), curve_type=_opt(cols.get(row, "curve_type")),
            curve=_curve(cols, row, name, where), reason=_opt(cols.get(row, "reason")),
            kind="reserve" if desc else "transmission"))
    return recs


def parse_daily_bc(data: bytes, name: str, product: str) -> Parsed[BindingConstraint]:
    m = match(product, name)
    grid = read_xls(data, name)
    h = find_header(grid, ("Constraint Name", "Hour of Occurrence"), name)
    required = ["name", "hour", "constraint_id"]
    cols = Columns.of(grid[h], BC_ALIASES, required, name)
    if "shadow" not in cols and "prelim_shadow" not in cols:
        raise FormatError(name, "no Shadow Price column")
    if product == "rt_bc_override" and "reason" not in cols:
        raise FormatError(name, "an override file has a Reason column")
    day = (title_dates(grid, "Market Date", h) or [None])[0]
    published = (title_dates(grid, "Publish Date", h) or [None])[0]
    if day is None:
        raise FormatError(name, "no 'Market Date:' title")
    same_day(name, "publish date", name_day(m), published)
    stamp_is = "end" if product == "da_bc" else RT_STAMP_IS
    recs = _bc_rows(grid, h, name, product, cols, lambda row, where: day, stamp_is, day_bounds(day))
    return Parsed(info(product, name, None, [day], published), tuple(recs))


BCSF_ALIASES = {
    "constraint_id": ["Constraint ID", "Constraint_ID"], "name": ["Constraint Name"],
    "contingency": ["Contingency Name"], "constraint_type": ["Constraint Type"], "flowgate": ["Flowgate Name"],
    "device_type": ["Device Type"], "key1": ["Key1"], "key2": ["Key2"], "key3": ["Key3"], "direction": ["Direction"],
    "from_area": ["From Area"], "to_area": ["To Area"], "from_station": ["From Station"],
    "to_station": ["To Station"], "from_kv": ["From KV"], "to_kv": ["To KV"],
}


def parse_bcsf(data: bytes, name: str, product: str = "da_bcsf") -> Parsed[ConstraintInfo]:
    m = match(product, name)
    # An .xls sheet holds at most 65,536 rows, so a longer report cannot fit one sheet: every sheet is read, in order,
    # under the first sheet's header (a repeat of that header on a later sheet is skipped, as everywhere).
    grid = [row for sheet in xls_book(data, name) for row in sheet]
    h = find_header(grid, ("Constraint ID", "Constraint Name", "From Station", "To Station"), name)
    cols = Columns.of(grid[h], BCSF_ALIASES, list(BCSF_ALIASES), name)
    day = (title_dates(grid, "Market Date", h) or [None])[0]
    published = (title_dates(grid, "Publish Date", h) or [None])[0]
    if day is None:
        raise FormatError(name, "no 'Market Date:' title")
    same_day(name, "publish date", name_day(m), published)
    recs, seen = [], set()
    for i, row in data_rows(grid, h):
        where = f"row {i + 1}"
        cid = _id(cols.get(row, "constraint_id"))
        cname = _opt(cols.get(row, "name"))
        if cid is None or cname is None:
            raise FormatError(name, f"{where}: no Constraint ID or name (truncated row?)")
        key = (cid, _opt(cols.get(row, "contingency")), _opt(cols.get(row, "key1")), _opt(cols.get(row, "key2")),
               _opt(cols.get(row, "key3")))
        if key in seen:
            raise FormatError(name, f"{where}: constraint {cid} device {key[2:]} appears twice (repeated)")
        seen.add(key)
        d = num(cols.get(row, "direction"), name, f"{where} Direction", blank_ok=True)
        if d is not None and d not in (1.0, -1.0):
            raise FormatError(name, f"{where}: Direction {d!r} is not 1 or -1")
        recs.append(ConstraintInfo(
            day=day, constraint_id=cid, name=cname, contingency=key[1],
            constraint_type=_opt(cols.get(row, "constraint_type")), flowgate=_opt(cols.get(row, "flowgate")),
            device_type=_opt(cols.get(row, "device_type")), key1=key[2], key2=key[3], key3=key[4],
            direction=None if d is None else int(d), from_area=_opt(cols.get(row, "from_area")),
            to_area=_opt(cols.get(row, "to_area")), from_station=_opt(cols.get(row, "from_station")),
            to_station=_opt(cols.get(row, "to_station")),
            from_kv=num(cols.get(row, "from_kv"), name, f"{where} From KV", blank_ok=True),
            to_kv=num(cols.get(row, "to_kv"), name, f"{where} To KV", blank_ok=True)))
    return Parsed(info(product, name, None, [day], published), tuple(recs))


PBC_ALIASES = {
    "hour": ["MARKET_HOUR_EST", "Market Hour EST"], "name": ["CONSTRAINT_NAME", "Constraint Name"],
    "prelim_shadow": ["PRELIMINARY_SHADOW_PRICE", "Preliminary Shadow Price"], "curve_type": ["CURVETYPE",
                                                                                             "Curve Type"],
    "override": ["OVERRIDE", "Override"], "reason": ["REASON", "Reason"],
    **{f"bp{k}": [f"BP{k}"] for k in range(1, 5)}, **{f"pc{k}": [f"PC{k}"] for k in range(1, 5)},
}


def _titles(grid, h, name, m, published_is_name_day=True):
    published = (title_dates(grid, "Published Date", h) or title_dates(grid, "Publish Date", h) or [None])[0]
    day = (title_dates(grid, "Market Date", h) or [None])[0]
    if day is None:
        raise FormatError(name, "no 'Market Date' title")
    same_day(name, "publish date", name_day(m), published)
    return day, published


def _pbc_stamp(cell: Cell, day: date, rt: bool, name: str, where: str) -> tuple[datetime, int]:
    s = text(cell)
    if not rt and re.fullmatch(r"\d{1,2}", s):
        return he_end(day, int(s), name, where), HOUR
    wall = as_stamp(cell, name, where)
    if rt:
        return stamp_end(wall, FIVE_MIN, PBC_RT_STAMP_IS), FIVE_MIN
    if wall.minute or wall.second:
        raise FormatError(name, f"{where}: {s!r} is not on the hour")
    return stamp_end(wall, HOUR, "end"), HOUR


def parse_pbc(data: bytes, name: str, product: str) -> Parsed[BindingConstraint]:
    m = match(product, name)
    rt = product == "rt_pbc"
    grid = read_csv(data, name)
    try:
        h = find_header(grid, ("MARKET_HOUR_EST", "CONSTRAINT_NAME"), name)  # the guide's Figure 1
    except FormatError:
        h = find_header(grid, ("Market Hour EST", "Constraint Name"), name)  # the guide's column table
    cols = Columns.of(grid[h], PBC_ALIASES, ["hour", "name", "prelim_shadow"], name)
    day, published = _titles(grid, h, name, m)
    lo, hi = day_bounds(day)
    recs, seen = [], {}
    for i, row in data_rows(grid, h):
        where = f"line {i + 1}"
        cname = _opt(cols.get(row, "name"))
        if cname is None:
            raise FormatError(name, f"{where}: no CONSTRAINT_NAME (truncated row?)")
        end, secs = _pbc_stamp(cols.get(row, "hour"), day, rt, name, where)
        if not lo < end <= hi:
            raise FormatError(name, f"{where}: {text(cols.get(row, 'hour'))!r} is outside market date {day}")
        key = (end, cname.split()[0], _opt(cols.get(row, "reason")))  # as `rdt_key`: padding is not a new constraint
        if key in seen:
            raise FormatError(name, f"{where}: {cname} at {text(cols.get(row, 'hour'))} repeats {seen[key]} (repeated "
                                    "row)")
        seen[key] = where
        recs.append(BindingConstraint(
            interval_end=end, seconds=secs, constraint_id=None, name=cname, branch=None, contingency=None,
            nerc_id=None, shadow_price=num(cols.get(row, "prelim_shadow"), name, f"{where} shadow price"),
            description=None, override=_override(cols.get(row, "override"), name, where),
            curve_type=_opt(cols.get(row, "curve_type")), curve=_curve(cols, row, name, where),
            reason=_opt(cols.get(row, "reason")), kind="power_balance"))
    return Parsed(info(product, name, None, [day], published), tuple(recs))


def parse_irsf(data: bytes, name: str, product: str = "rt_irsf") -> Parsed[ScheduledFlow]:
    m = match(product, name)
    grid = read_csv(data, name)
    h = find_header(grid, ("MKTHOUR_EST", "CONSTRAINT_NAME", "INTRAREGIONAL_SCHEDULED_FLOW"), name)
    cols = Columns.of(grid[h], {"t": ["MKTHOUR_EST"], "name": ["CONSTRAINT_NAME"],
                                "mw": ["INTRAREGIONAL_SCHEDULED_FLOW"]}, ["t", "name", "mw"], name)
    day = None
    recs, seen = [], set()
    for i, row in data_rows(grid, h):
        where = f"line {i + 1}"
        cname = _opt(cols.get(row, "name"))
        if cname is None or cols.get(row, "mw") is None:
            raise FormatError(name, f"{where}: truncated row")
        end = stamp_end(as_stamp(cols.get(row, "t"), name, where), FIVE_MIN, "end")
        if day is None:
            day = day_of(end)
        elif day_of(end) != day:
            raise FormatError(name, f"{where}: {text(cols.get(row, 't'))!r} is not in market day {day}, which the "
                                    "rows above are in (the report holds one market day)")
        if (cname, end) in seen:
            raise FormatError(name, f"{where}: {cname} at {text(cols.get(row, 't'))} appears twice (repeated)")
        seen.add((cname, end))
        recs.append(ScheduledFlow(end, FIVE_MIN, cname, num(cols.get(row, "mw"), name, f"{where} flow")))
    if day is None:  # no rows: the guide says the report holds the prior market day
        day = name_day(m) - timedelta(days=1)
    return Parsed(info(product, name, None, [day], None), tuple(recs))
