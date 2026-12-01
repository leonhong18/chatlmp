"""Invented MISO test files: invented names and values, in the layouts this package reads.

Nothing here comes from a MISO data file. Node names (`SYN.*`, `EXTA`), constraint names, zone loads and prices are
made up, generated from simple formulas so the tests can check them. Two kinds of layout:
- **The Readers' Guides' layouts** (hourly LMP and MCP, binding constraints, supplemental, power balance, scheduled
  flow, zone load, next-day interchange): only what each guide's report layout and column definitions show (the
  reader's module docstring names the guide), with invented values.
- **An invented layout** for every product read through a column mapping (`chatlmp_miso/data/mapped.py`): long tables
  whose column names (`EXAMPLE_*`) are those of the invented example mapping `mapping.example.toml`, never MISO's.
Prices satisfy LMP = MEC + MLC + MCC exactly, with one MEC per interval.

`write_all(folder)` regenerates `tests/fixtures/synthetic/` (the committed copies); the tests also build variants in
memory from these functions.
"""
from __future__ import annotations

import csv
import io
import json
import re
import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path

from biff import xls  # tests/fixtures is on sys.path (tests/conftest.py)

from chatlmp_miso.data._read import INVENTED

# Every file here carries the invented-data mark once: in a title line or cell, or a JSON key. The parser reads it
# into `FileInfo.invented`, and the import and the archive reader refuse such a file outside an archive marked
# invented. No comma in it: it sits in a CSV cell.
MARK = f"{INVENTED}: a chatlmp-miso test file with invented values and never MISO's data"
NODES = (("EXTA", "Interface"), ("SYN.ALPHA", "Gennode"), ("SYN.BRAVO_2", "Gennode"), ("SYN.HUB", "Hub"),
         ("SYN.LZ", "Loadzone"))
ZONES = tuple(f"SYN.RZ{k}" for k in range(1, 4))  # invented reserve zones


def _mdy(d: date) -> str:
    return f"{d.month}/{d.day}/{d.year}"


def _mdy2(d: date) -> str:
    return d.strftime("%m/%d/%Y")


def _n(v: float) -> str:
    """A number as the tests write it: two decimals at most, no trailing zeros."""
    s = f"{v:.2f}".rstrip("0").rstrip(".")
    return "0" if s in ("", "-0") else s


def mec(day: date, k: int) -> float:
    """The invented energy price of interval k (0-based) of `day`."""
    return round(18 + (k % 24) * 0.75 + (day.toordinal() % 5), 2)


def mlc(i: int, k: int) -> float:
    return round((i - 2) * 0.13 + (k % 3) * 0.01, 2)


def mcc(i: int, k: int) -> float:
    return round(((i * 7 + k) % 9 - 4) * 0.37, 2) if i != 3 else 0.0


def lmp(day: date, i: int, k: int) -> float:
    return round(mec(day, k) + mlc(i, k) + mcc(i, k), 2)


def _csv(lines: list[str]) -> bytes:
    return "\n".join(lines).encode() + b"\n"


def _rows_csv(rows: list[list]) -> bytes:
    buf = io.StringIO()
    csv.writer(buf, lineterminator="\n").writerows(rows)
    return buf.getvalue().encode()


PINNED = datetime(2026, 1, 1)  # the one time every .xlsx carries, in its properties and its zip entries


def _xlsx(sheets: dict[str, list[list]]) -> bytes:
    """A workbook with its times pinned (`PINNED`), so the bytes are the same on every run and on every machine:
    openpyxl stamps the document properties with the save time in UTC and the zip entries with the local time."""
    import openpyxl

    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    wb.properties.created = PINNED
    for title, rows in sheets.items():
        ws = wb.create_sheet(title)
        for r in rows:
            ws.append(list(r))
    buf = io.BytesIO()
    wb.save(buf)
    stamp = f"{PINNED:%Y-%m-%dT%H:%M:%S}Z"
    out = io.BytesIO()
    with zipfile.ZipFile(buf) as src, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
        for item in src.infolist():
            body = src.read(item.filename)
            if item.filename == "docProps/core.xml":  # the save time openpyxl writes as `modified`
                body = re.sub(rb"(<dcterms:modified[^>]*>)[^<]*(</dcterms:modified>)",
                              rb"\g<1>" + stamp.encode() + rb"\g<2>", body)
            info = zipfile.ZipInfo(item.filename, date_time=PINNED.timetuple()[:6])
            info.compress_type = zipfile.ZIP_DEFLATED
            dst.writestr(info, body)
    return out.getvalue()


# ---- LMP (the MISO Pricing Reports Readers' Guide's layout) ---------------------------------------------------------
_LMP_TITLE = {"da_exante_lmp": "Day Ahead Market ExAnte LMPs", "da_expost_lmp": "Day Ahead Market ExPost LMPs",
              "rt_lmp_prelim": "Real Time Preliminary Market LMPs", "rt_lmp_final": "Real Time Final Market LMPs"}


def hourly_lmp(source: str, day: date, nodes=NODES) -> tuple[str, bytes]:
    lines = [f"{_LMP_TITLE[source]},{MARK}", _mdy(day), "",
             ",,,All Hours-Ending are Eastern Standard Time (EST)",
             "Node,Type,Value," + ",".join(f"HE {h}" for h in range(1, 25))]
    for value, fn in (("LMP", lambda i, k: lmp(day, i, k)), ("MCC", mcc), ("MLC", mlc)):
        for i, (node, typ) in enumerate(nodes):
            lines.append(f"{node},{typ},{value}," + ",".join(_n(fn(i, k)) for k in range(24)))
    return f"{day:%Y%m%d}_{source}.csv", _csv(lines)


# ---- the five-minute LMP file (an invented layout, read through the example mapping) -------------------------------
FIVE_HEAD = ["EXAMPLE_INTERVAL_START", "EXAMPLE_NODE", "EXAMPLE_PRICE", "EXAMPLE_CONGESTION", "EXAMPLE_LOSS"]


def five_minute_zip(first: date, days: int = 7, nodes=NODES) -> tuple[str, bytes]:
    """`days` market days from `first`, named for the day after the last (an invented convention)."""
    rows = [[MARK], FIVE_HEAD]
    for n in range(days):
        d = first + timedelta(days=n)
        for k in range(288):
            t = datetime(d.year, d.month, d.day) + timedelta(minutes=5 * k)
            for i, (node, _) in enumerate(nodes):
                h = k // 12
                rows.append([f"{t:%Y-%m-%d %H:%M}", node, _n(lmp(d, i, h)), _n(mcc(i, h)), _n(mlc(i, h))])
    named = first + timedelta(days=days)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("example_five_minute_prices.csv", _rows_csv(rows))
    return f"{named:%Y%m%d}_5MIN_LMP.zip", buf.getvalue()


# ---- reserves ----------------------------------------------------------------------------------------------------
# The MCP Type labels the Pricing Reports Readers' Guide's figure shows.
MCP_TYPES = ("DEMREGMCP", "GENREGMCP", "DEMSPINMCP", "GENSPINMCP", "DEMSUPPMCP", "GENSUPPMCP", "SERREGMCP")
_NODE_TYPES = ("GENREGMCP", "GENSPINMCP", "GENSUPPMCP")
_ASM_TITLE = {"asm_exante_damcp": "Day Ahead Market ExAnte MCPs", "asm_expost_damcp": "Day Ahead Market ExPost MCPs",
              "asm_rtmcp_prelim": "Real Time Preliminary Market MCPs", "asm_rtmcp_final": "Real Time Final Market MCPs"}


def mcp(kind_index: int, zone: int, he: int) -> float:
    return round(2 + kind_index * 1.5 + zone * 0.05 + he * 0.1, 2)


def asm_hourly(code: str, day: date) -> tuple[str, bytes]:
    """`asm_rtmcp_prelim`, `asm_rtmcp_final`, `asm_exante_damcp` or `asm_expost_damcp`: the guide's MISO-wide rows,
    then its CPNode section under its own header."""
    hes = ",".join(f"HE {h}" for h in range(1, 25))
    lines = [f"{_ASM_TITLE[code]},{MARK}", "",
             f"{_mdy(day)},,All Hours-Ending are Eastern Standard Time (EST)", "", f",,MCP Type,{hes}"]
    for t, label in enumerate(MCP_TYPES):
        lines.append(f"MISO Wide,-,{label}," + ",".join(_n(mcp(t, 0, h)) for h in range(1, 25)))
    lines += ["", f"Pnode,Zone,MCP Type,{hes}"]
    for n, node in enumerate(("SYN.ALPHA", "SYN.BRAVO_2")):
        for t, label in enumerate(_NODE_TYPES):
            lines.append(f"{node},{ZONES[n]},{label}," + ",".join(_n(mcp(t * 2 + 1, n + 1, h)) for h in range(1, 25)))
    return f"{day:%Y%m%d}_{code}.csv", _csv(lines)


FIVE_MCP_HEAD = ["EXAMPLE_INTERVAL_START", "EXAMPLE_ZONE", "EXAMPLE_PRODUCT_LABEL", "EXAMPLE_PRODUCT", "EXAMPLE_PRICE"]
_FIVE_PRODUCTS = (("example regulation", "reg"), ("example spinning", "spin"), ("example supplemental", "supp"))


def asm_five_minute(kind: str, day: date, zones: int = len(ZONES)) -> tuple[str, bytes]:
    """`exante` or `expost`: one market day `day` in an invented layout, named for the day after."""
    rows = [[MARK], FIVE_MCP_HEAD]
    for k in range(288):
        t = datetime(day.year, day.month, day.day) + timedelta(minutes=5 * k)
        for z in range(1, zones + 1):
            for p, (label, product) in enumerate(_FIVE_PRODUCTS):
                rows.append([f"{t:%Y-%m-%d %H:%M}", ZONES[z - 1], label, product, mcp(p, z, k // 12 + 1)])
    return f"{day + timedelta(days=1):%Y%m%d}_5min_{kind}_mcp.xlsx", _xlsx({"Sheet1": rows})


def zonal_price(he: int, z: int) -> float:
    return 0 if he < 7 else round(he * 0.2 + z * 0.01, 2)


def zonal_hourly(code: str, day: date) -> tuple[str, bytes]:
    """`da_exante_str_mcp`, `da_expost_str_mcp`, `da_exante_ramp_mcp`, `da_expost_ramp_mcp`: an invented long layout."""
    ramp = "_ramp_" in code
    head = ["EXAMPLE_DAY", "EXAMPLE_HOUR_ENDING", "EXAMPLE_ZONE", "EXAMPLE_PRODUCT_LABEL"] + \
        (["EXAMPLE_PRODUCT"] if ramp else []) + ["EXAMPLE_PRICE"]
    rows = [[MARK], head]
    kinds = (("example up", "ramp_up"), ("example down", "ramp_down")) if ramp else (("example short-term", None),)
    for he in range(1, 25):
        for z in range(1, len(ZONES) + 1):
            for j, (label, product) in enumerate(kinds):
                rows.append([f"{day:%Y-%m-%d}", he, ZONES[z - 1], label, *([product] if ramp else []),
                             zonal_price(he, z) + j])
    return f"{day:%Y%m%d}_{code}.xlsx", _xlsx({"Sheet1": rows})


# ---- constraints -------------------------------------------------------------------------------------------------
_CONSTRAINTS = (("100001", "SYNA-SYNB FLO SYNC-SYND", "SYNA SYNA_SYNB_1 1 (LN/SYN/SYN)", "SYNC-SYND 345", None),
                ("100002", "SYNE T1 FLO SYNF TR2", "SYNE T1 T1 (XF/SYN/SYN)", "SYNF 345/138 TR2", None),
                ("100003", "SYNG-SYNH FLO SYNJ", "SYNG SYNGH_1 A (LN/SYN/SYN)", "SYNJ - SYNK 500",
                 "SYN reserve procurement SYN.RZ3"))


def _bc_rows(rt: bool, day: date, override=False):
    rows = []
    hours = [f"{h:02d}:{m:02d}" for h in range(24) for m in range(0, 60, 5)] if rt else [f"{h:02d}" for h in
                                                                                      range(1, 25)]
    for t, hour in enumerate(hours):
        for c, (cid, name, branch, ctg, desc) in enumerate(_CONSTRAINTS):
            if (t + c) % 4:
                continue
            nerc = float(30000 + c) if c == 1 else None
            sp = -round(10 + t * 0.5 + c * 3, 2)
            curve = ["PERCENT", 100.0, None, None, None] if desc else ["PERCENT", 100.0, 700.0, 102.0, 1000.0]
            rows.append([nerc, float(cid), name, branch, ctg, hour, sp, desc, 1.0 if override else 0.0, *curve]
                        + (["synthetic override reason"] if override else []))
    return rows


def daily_bc(kind: str, published: date) -> tuple[str, bytes]:
    """`da` (market day = published + 1), `rt` or `or` (RT overrides; both market day = published - 1)."""
    rt = kind in ("rt", "or")
    day = published + timedelta(days=1) if kind == "da" else published - timedelta(days=1)
    head = ["Flowgate NERC ID", "Constraint_ID" if not rt else "Constraint ID", "Constraint Name",
            "Branch Name ( Branch Type / From CA / To CA )", "Contingency Description", "Hour of Occurrence",
            "Shadow Price" if not rt else "Preliminary Shadow Price", "Constraint Description", "Override",
            "Curve Type", "BP1", "PC1", "BP2", "PC2"] + (["Reason"] if kind == "or" else [])
    title = "Binding Constraints Report - Day-Ahead Market" if kind == "da" else \
        "Binding Constraints Report - Real-Time Market"
    rows = [[title, MARK], [f"Market Date: {_mdy2(day)}"], [f"Publish Date: {_mdy2(published)}"], head]
    rows += _bc_rows(rt, day, override=kind == "or")
    code = {"da": "da_bc", "rt": "rt_bc", "or": "rt_or"}[kind]
    return f"{published:%Y%m%d}_{code}.xls", xls(rows)


def hist_bc(kind: str, year: int, days: list[date]) -> tuple[str, bytes]:
    """An invented long layout (the example mapping's `da_bc_hist` / `rt_bc_hist` tables)."""
    rt = kind == "rt"
    head = ["EXAMPLE_DAY", "EXAMPLE_CLOCK" if rt else "EXAMPLE_HOUR_ENDING", "EXAMPLE_CONSTRAINT_ID",
            "EXAMPLE_CONSTRAINT", "EXAMPLE_SHADOW_PRICE", "EXAMPLE_PURPOSE", "EXAMPLE_STEP1_MW", "EXAMPLE_STEP1_PRICE"]
    rows = [[MARK], head]
    for d in days:
        for r in _bc_rows(rt, d)[:6]:
            _nerc, cid, name, _branch, _ctg, hour, sp, desc, _ov, _ct, bp1, pc1 = r[:12]
            rows.append([f"{d:%Y-%m-%d}", hour if rt else int(hour), str(int(cid)), name, sp, desc or "",
                         "" if bp1 is None else _n(bp1), "" if pc1 is None else _n(pc1)])
    return f"{year}_{kind}_bc_HIST.csv", _rows_csv(rows)


def bcsf(published: date) -> tuple[str, bytes]:
    day = published + timedelta(days=1)
    head = ["Constraint ID", "Constraint Name", "Contingency Name", "Constraint Type", "Flowgate Name",
            "Device Type", "Key1", "Key2", "Key3", "Direction", "From Area", "To Area", "From Station",
            "To Station", "From KV", "To KV"]
    rows = [[MARK], [f"Market Date: {_mdy2(day)}"], [f"Publish Date: {_mdy2(published)}"], head]
    for c, (cid, name, branch, ctg, _) in enumerate(_CONSTRAINTS):
        dev = "XF" if c == 1 else "LN"
        rows.append([float(cid), name, f"SYNCTG{c}", "TR", f"SYNFG{c}", dev, f"SYNST{c}", f"SYNDEV{c}", "1",
                     1.0 if c != 2 else -1.0, "SYN", "SYN", f"SYNST{c}", f"SYNST{c + 1}", 345.0,
                     138.0 if dev == "XF" else 345.0])
    return f"{published:%Y%m%d}_DA_bcsf.xls", xls(rows)


# The power-balance header as the SRPB Readers' Guides' Figure 1 writes it; the RDT constraint names are the ones the
# guides' column definitions give.
PBC_HEAD = ("MARKET_HOUR_EST,CONSTRAINT_NAME,PRELIMINARY_SHADOW_PRICE,CURVETYPE,BP1,PC1,BP2,PC2,BP3,PC3,BP4,PC4,"
            "OVERRIDE,REASON")
RDT_NS, RDT_SN = "RDT_MW_SO (North_South)", "RDT_SO_MW (South_North)"


def pbc_line(stamp: datetime, constraint: str, posted: str, curve: str = "MW,0,500,100,1000,,,,") -> str:
    """One power-balance row: `posted` is the shadow price as written."""
    return f"{stamp.month}/{stamp.day}/{stamp.year} {stamp.hour}:{stamp.minute:02d},{constraint},{posted},{curve},0,"


def pbc(kind: str, published: date, binding: bool = True) -> tuple[str, bytes]:
    rt = kind == "rt"
    day = published - timedelta(days=1) if rt else published + timedelta(days=1)
    title = "Real-Time" if rt else "Day-Ahead"
    lines = [f"{title} Binding Sub-Regional Power Balance Constraints,{MARK}", f"Published Date {_mdy2(published)}",
             f"Market Date {_mdy2(day)}", "", PBC_HEAD]
    if binding:
        stamps = [datetime(day.year, day.month, day.day, 14, 5) + timedelta(minutes=5 * k) for k in range(6)] if rt \
            else [datetime(day.year, day.month, day.day, h) for h in (17, 18, 19)]
        for t in stamps:
            lines.append(pbc_line(t, RDT_NS, f"-{12 + t.minute / 5:.2f}"))
    return f"{published:%Y%m%d}_{kind}_pbc.csv", _csv(lines)


def irsf(published: date) -> tuple[str, bytes]:
    """The three columns the scheduled-flow Readers' Guide defines, for the prior market day; a title line above
    carries the invented-data mark."""
    day = published - timedelta(days=1)
    lines = [MARK, "MKTHOUR_EST,CONSTRAINT_NAME,INTRAREGIONAL_SCHEDULED_FLOW"]
    for k in range(1, 289):
        if k % 7 == 3:
            continue  # an invented file that skips some intervals: the guide does not say every one is listed
        t = datetime(day.year, day.month, day.day) + timedelta(minutes=5 * k)
        lines.append(f"{t:%m/%d/%Y %H:%M},{RDT_SN},{900 - k * 2.5:.2f}")
    return f"{published:%Y%m%d}_rt_irsf.csv", _csv(lines)


# ---- load, generation, margin, interchange -----------------------------------------------------------------------
LRZ = ("SYNZ1", "SYNZ2", "SYNZ3", "SYNZ4", "SYNZ5", "SYNZ6", "MISO")  # invented zone names


def zone_load(z: int, he: int, day: date) -> float:
    return round(4000 + z * 1500 + he * 120 + (day.toordinal() % 3) * 50, 1)


def df_al(published: date) -> tuple[str, bytes]:
    """The load guide's layout: the prior day (actual and forecast), then the publish day and the day after (forecast
    only; an invented span)."""
    first, last = published - timedelta(days=1), published + timedelta(days=1)
    head = ["Market Day", "Hour Ending"]
    for z in LRZ:
        head += [f"{z} MTLF (MWh)", f"{z} ActualLoad (MWh)"]
    rows = [["Forecasted and Actual Load Report", MARK], [f"Published Date: {_mdy2(published)}"],
            [f"Reporting Period: {_mdy2(first)} to {_mdy2(last)}"], head]
    d = first
    while d <= last:
        for he in range(1, 25):
            row = [_mdy2(d), float(he)]
            for z in range(len(LRZ)):
                row += [zone_load(z, he, d), zone_load(z, he, d) - 37.5 if d < published else None]
            rows.append(row)
        d += timedelta(days=1)
    return f"{published:%Y%m%d}_df_al.xls", xls(rows)


REGIONS = ("North", "Central", "South", "MISO")


def region_mw(r: int, he: int, k: int) -> tuple[float, float]:
    return round(15000 + r * 9000 + he * 200 + k * 100, 1), round(7000 + r * 3000 - k * 300, 1)


def la_rg(published: date, days: int = 3) -> tuple[str, bytes]:
    """An invented long layout: forecasts in MW for the publish day and the days after it."""
    rows = [[MARK], ["EXAMPLE_DAY", "EXAMPLE_HOUR_ENDING", "EXAMPLE_AREA", "EXAMPLE_FORECAST_MW", "EXAMPLE_OUT_MW"]]
    for k in range(days):
        d = published + timedelta(days=k)
        for he in range(1, 25):
            for r, region in enumerate(REGIONS):
                rows.append([f"{d:%Y-%m-%d}", he, region, *map(_n, region_mw(r, he, k))])
    return f"{published:%Y%m%d}_sr_la_rg.csv", _rows_csv(rows)


FUELS = ("Coal", "Gas", "Nuclear", "Hydro", "Wind", "Solar", "Other")


def fuel_mw(r: int, f: int, he: int) -> float:
    return round(100 * (r + 1) + f * 10 + he, 1)


def fuel_mix(published: date) -> tuple[str, bytes]:
    """An invented long layout: the prior day's hours by run, region and fuel."""
    day = published - timedelta(days=1)
    rows = [[MARK], ["EXAMPLE_DAY", "EXAMPLE_HOUR_ENDING", "EXAMPLE_RUN", "EXAMPLE_AREA", "EXAMPLE_FUEL", "EXAMPLE_MW"]]
    for run in ("rt", "da"):
        for he in range(1, 25):
            for r, region in enumerate(("Central", "North", "South")):
                for f, fuel in enumerate(FUELS):
                    rows.append([f"{day:%Y-%m-%d}", he, run, region, fuel, fuel_mw(r, f, he)])
    return f"{published:%Y%m%d}_sr_gfm.xlsx", _xlsx({"Sheet1": rows})


MARGIN_LINES = (("EXAMPLE GROUP A", "Example line one"), ("EXAMPLE GROUP A", "Example line two"),
                ("EXAMPLE GROUP B", "Example line one"))


def margin(published: date) -> tuple[str, bytes]:
    """An invented long layout: one hour (HE 17) of each of the three days after `published`."""
    rows = [[MARK], ["EXAMPLE_DAY", "EXAMPLE_HOUR_ENDING", "EXAMPLE_AREA", "EXAMPLE_GROUP", "EXAMPLE_LINE",
                     "EXAMPLE_MW"]]
    for j in range(1, 4):
        d = published + timedelta(days=j)
        for region in ("North", "South", "MISO"):
            for k, (group, line) in enumerate(MARGIN_LINES):
                rows.append([f"{d:%Y-%m-%d}", 17, region, group, line, 1000.0 + 10 * k + j])
    return f"{published:%Y%m%d}_mom.xlsx", _xlsx({"Sheet1": rows})


COUNTERPARTIES = ("SYNBA1", "SYNBA2", "SYNBA3", "SYNBA4", "SYNBA5", "SYNBA6", "SYNBA7", "SYNBA8", "SYNBA9", "Other",
                  "Total")  # invented counterparties


def interchange_mw(k: int, he: int) -> float:
    return float((k * 37 + he * 11) % 900 - 300)


def next_day_interchange(published: date) -> tuple[str, bytes]:
    """The next-day NSI guide's layout: titles, a header of interfaces and Total, `Hour n` rows, a note line."""
    day = published + timedelta(days=1)
    rows = [["Next Day Interchange Report", MARK], [f"Market Date: {_mdy2(day)}"],
            [f"Publish Date: {_mdy2(published)}"], [], [None, *COUNTERPARTIES]]
    for he in range(1, 25):
        vals = [interchange_mw(k, he) for k in range(len(COUNTERPARTIES) - 1)]
        rows.append([f"Hour {he}", *vals, sum(vals)])
    rows += [[], ["*** Note: an invented note line under the table"]]
    return f"{published:%Y%m%d}_sr_nd_is.xls", xls(rows)


def nsi_json(day: date, start_hour: int = 10) -> tuple[str, bytes]:
    """An invented long JSON layout (the example mapping's `nsi_5min` table)."""
    out = []
    t0 = datetime(day.year, day.month, day.day, start_hour, 5)
    for k in range(24):
        t = t0 + timedelta(minutes=5 * k)
        vals = {ba: (k * 13 + j * 101) % 700 - 350 for j, ba in enumerate(COUNTERPARTIES[:5])}
        vals["MISO"] = sum(vals.values())
        out += [{"EXAMPLE_INTERVAL_END": f"{t:%Y-%m-%d %H:%M}", "EXAMPLE_NEIGHBOUR": ba, "EXAMPLE_MW": str(v)}
                for ba, v in vals.items()]
    return (f"{day:%Y%m%d}T{start_hour:02d}00_nsi_5min.json",
            json.dumps({"note": MARK, "example_rows": out}).encode())


def nai_json(day: date) -> tuple[str, bytes]:
    """An invented long JSON layout (the example mapping's `nai` table)."""
    t0 = datetime(day.year, day.month, day.day, 4, 20)
    out = [{"EXAMPLE_INTERVAL_END": f"{t0 + timedelta(minutes=5 * k):%Y-%m-%d %H:%M}",
            "EXAMPLE_MW": f"{-2700 - k * 3.5:.2f}"} for k in range(24)]
    return f"{day:%Y%m%d}_nai.json", json.dumps({"note": MARK, "example_rows": out}).encode()


# ---- the committed set -------------------------------------------------------------------------------------------
SPRING, FALL = date(2026, 3, 8), date(2026, 11, 1)  # the US daylight-saving days (MISO's files are EST: no change)
WEEK = date(2026, 3, 2)  # the first day of the invented five-minute week (it holds SPRING)
EXPOST_DAY = date(2026, 11, 8)  # the invented five-minute ex-post reserve day (its file is named for the day after)


def all_files() -> dict[str, bytes]:
    files = [
        hourly_lmp("da_expost_lmp", SPRING), hourly_lmp("da_exante_lmp", SPRING),
        hourly_lmp("rt_lmp_prelim", FALL), hourly_lmp("rt_lmp_final", FALL), hourly_lmp("da_expost_lmp", FALL),
        five_minute_zip(WEEK),  # market days 2026-03-02 .. 03-08 (the spring day)
        asm_hourly("asm_exante_damcp", SPRING), asm_hourly("asm_expost_damcp", SPRING),
        asm_hourly("asm_rtmcp_prelim", FALL), asm_hourly("asm_rtmcp_final", FALL),
        asm_five_minute("exante", FALL), asm_five_minute("expost", EXPOST_DAY, zones=2),
        zonal_hourly("da_exante_str_mcp", SPRING), zonal_hourly("da_expost_str_mcp", SPRING),
        zonal_hourly("da_exante_ramp_mcp", FALL), zonal_hourly("da_expost_ramp_mcp", FALL),
        daily_bc("da", date(2026, 3, 7)), daily_bc("rt", date(2026, 11, 2)), daily_bc("or", date(2026, 11, 2)),
        hist_bc("da", 2026, [SPRING, FALL]), hist_bc("rt", 2026, [SPRING, FALL]),
        bcsf(date(2026, 3, 7)), pbc("da", date(2026, 3, 7)), pbc("rt", date(2026, 11, 2)), irsf(date(2026, 11, 2)),
        df_al(date(2026, 3, 9)), la_rg(date(2026, 10, 31)), fuel_mix(date(2026, 11, 2)), margin(date(2026, 3, 6)),
        next_day_interchange(date(2026, 10, 31)), nsi_json(FALL), nai_json(SPRING),
    ]
    return dict(files)


# The marker the committed folder carries beside the files (tests/test_adapters.py holds it equal to this).
MARKER = "SYNTHETIC"
MARKER_TEXT = ("Every file in this folder is invented: written by tests/fixtures/miso_synth.py (the .xls ones through\n"
               "tests/fixtures/biff.py) with made-up names and values from simple formulas. Each is in the layout a\n"
               "MISO Readers' Guide shows for its report, or in an invented layout read through the invented example\n"
               "column mapping (chatlmp_miso/data/mapping.example.toml). None is a MISO file or derived from one, and\n"
               f"each carries the invented-data mark {INVENTED}. Regenerate with: python tests/fixtures/miso_synth.py\n")
# Built at test time, never committed (an archive format): tests/conftest.py writes them beside a copy of the folder.
GENERATED = frozenset({"20260309_5MIN_LMP.zip"})


def committed_files() -> dict[str, bytes]:
    """The files `tests/fixtures/synthetic/` holds: every invented file but the generated ones."""
    return {k: v for k, v in all_files().items() if k not in GENERATED}


def generated_files() -> dict[str, bytes]:
    """The invented files built at test time (`GENERATED`)."""
    return {k: v for k, v in all_files().items() if k in GENERATED}


def write_all(folder: Path) -> list[Path]:
    """Write the committed set into `folder`, removing any earlier file of the set that the generator no longer writes
    (a renamed fixture), so the folder holds exactly `committed_files()` and the marker."""
    folder.mkdir(parents=True, exist_ok=True)
    files = committed_files()
    for old in folder.iterdir():
        if old.is_file() and old.name != MARKER and old.name not in files:
            old.unlink()
    out = []
    for name, data in files.items():
        p = folder / name
        p.write_bytes(data)
        out.append(p)
    (folder / MARKER).write_text(MARKER_TEXT)
    return out


if __name__ == "__main__":
    for p in write_all(Path(__file__).parent / "synthetic"):
        print(p.name, p.stat().st_size)
