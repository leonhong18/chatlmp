"""The generic reader: a product no Readers' Guide named in this package documents is read through a column mapping you
supply.

MISO's Readers' Guides (`docs/sources.md`) document the layouts of some reports, and those have their own readers (the
table in `data/__init__.py`). This package knows no layout for the other products (`MAPPED`), so it reads them only
through a mapping from your file's column names to the package's fields. The mapping is a TOML file with one table per
product (the product keys of `files.PATTERNS`). `mapping.example.toml` beside this module is a worked example: its
column names (`EXAMPLE_*`) are invented, and none of them is MISO's. A table for a product that has its own reader is
refused, naming the product: that product is read in its guide's layout only.

**Where the mapping is.** `$CHATLMP_MISO_MAPPING`, else `<archive>/mapping.toml` (`mapping_path`).

**What a table holds.**
- `columns`: your column name -> field (each product's fields are in `FIELDS`); `fixed`: field -> one value for
  every row (for example `market = "rt"`). Every required field is mapped or fixed.
- `time`: how a row's time is written, in one of three ways:
  - `column` and `format` (a `strptime` format), with `stamp_is` (`begin` or `end` of its interval) and `minutes` (the
    interval's length);
  - `day_column`, `day_format` and `hour_ending_column` (hours ending 1 to 24);
  - `day_column`, `day_format` and `clock_column` (`clock_format`, default `%H:%M`), with `stamp_is` and `minutes`.
  `zone` is `EST` (UTC-5 all year, MISO's time base, parameter `time.base`; the default) or `UTC`.
- `header_row` (1-based; default: the first row holding every mapped column name), `sheet` (a workbook's sheet;
  default: the first) and `records` (a JSON file: the key whose value is the list of rows; default: the file is the
  list).
- `scale`: field -> factor, for a column written in another unit than the field's (a column in kW maps to a `_mw`
  field with `scale = { <field> = 0.001 }`), and
  `net_import_sign` for the interchange products (`1` when your file writes imports as positive, `-1` when exports).

The file must be long: one row per record. A wide file (hours or zones across columns) is reshaped to that first. A
blank row is skipped; a cell that does not convert (a number, a time, a day) is refused with the file, the row and the
column; two rows for one record are refused. Nothing is defaulted or guessed.
"""
from __future__ import annotations

import json
import math
import os
import tomllib
from collections.abc import Mapping
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from .. import files
from ._meta import info, match, name_day
from ._read import (FormatError, find_header, read_csv, read_xls, read_xlsx, text, zip_member)
from .records import (BindingConstraint, FuelMix, Interchange, NodePrice, OperatingMargin, Parsed, RegionForecast,
                      ReservePrice)

MAPPING_ENV = "CHATLMP_MISO_MAPPING"
MAPPING_FILE = "mapping.toml"
EXAMPLE = Path(__file__).with_name("mapping.example.toml")

# field kinds: required text, optional text, required number, optional number, optional day, optional 0/1 flag
T, T_, N, N_, D_, B_ = "text", "text?", "number", "number?", "day?", "flag?"
_PRICE = {"node": T, "lmp": N, "mcc": N, "mlc": N}
_RESERVE = {"location": T, "zone": T_, "mcp_type": T, "price": N, "product": T_}
_BC = {"name": T, "shadow_price": N, "constraint_id": T_, "branch": T_, "contingency": T_, "nerc_id": T_,
       "description": T_, "override": B_, "curve_type": T_, "reason": T_,
       **{f"{p}{k}": N_ for k in range(1, 5) for p in ("bp", "pc")}}
_REGION = {"region": T, "mtlf_mw": N, "outage_mw": N_, "published": D_}
_FUEL = {"market": T, "region": T, "fuel": T, "mw": N}
_MARGIN = {"region": T, "item": T, "mw": N, "section": T_, "flag": T_, "published": D_}
_INTERCHANGE = {"counterparty": T, "posted": N}

# The products read only through a mapping, with their fields, and the fields that identify one record (with its time).
FIELDS: dict[str, dict[str, str]] = {
    "rt_5min_expost_lmp": _PRICE,
    "rt_5min_exante_asm_mcp": _RESERVE, "rt_5min_expost_asm_mcp": _RESERVE,
    "da_exante_str_mcp": _RESERVE, "da_expost_str_mcp": _RESERVE,
    "da_exante_ramp_mcp": _RESERVE, "da_expost_ramp_mcp": _RESERVE,
    "da_bc_hist": _BC, "rt_bc_hist": _BC,
    "sr_la_rg": _REGION, "sr_gfm": _FUEL, "mom": _MARGIN,
    "nsi_5min": _INTERCHANGE, "nai": _INTERCHANGE,
}
MAPPED = tuple(FIELDS)
_KEYS = {id(_PRICE): ("node",), id(_RESERVE): ("location", "mcp_type"),
         id(_BC): ("constraint_id", "name", "branch", "contingency", "description", "reason"),
         id(_REGION): ("region",), id(_FUEL): ("market", "region", "fuel"), id(_MARGIN): ("region", "section", "item"),
         id(_INTERCHANGE): ("counterparty",)}
_TABLE_KEYS = {"columns", "fixed", "time", "header_row", "sheet", "records", "scale", "net_import_sign"}
_TIME_KEYS = {"column", "format", "day_column", "day_format", "hour_ending_column", "clock_column", "clock_format",
              "stamp_is", "minutes", "zone"}
_ZONES = {"EST": 5, "UTC": 0}  # hours to add to a wall-clock stamp for UTC


def mapping_path() -> Path:
    """The mapping file: `$CHATLMP_MISO_MAPPING`, else `<archive>/mapping.toml`."""
    v = os.environ.get(MAPPING_ENV, "").strip()
    return Path(v).expanduser() if v else files.files_root() / MAPPING_FILE


_CACHE: dict[tuple, dict] = {}


def load_mappings(path: Path | str | None = None) -> dict[str, dict]:
    """The tables of a mapping file by product ({} when there is no file). A table naming no product, or a product with
    no reader here, is refused when it is used (`table_for`)."""
    p = Path(path) if path is not None else mapping_path()
    try:
        st = p.stat()
    except (FileNotFoundError, NotADirectoryError):
        return {}
    key = (str(p), st.st_mtime_ns, st.st_size)
    if key not in _CACHE:
        try:
            doc = tomllib.loads(p.read_text(encoding="utf-8"))
        except (tomllib.TOMLDecodeError, UnicodeDecodeError, OSError) as e:
            raise FormatError(str(p), f"the column mapping cannot be read ({e})") from e
        unknown = sorted(k for k in doc if k not in files.PATTERNS)
        if unknown:
            raise FormatError(str(p), f"the column mapping names no MISO product: {unknown} (products: "
                                      f"{', '.join(files.PATTERNS)})")
        _CACHE.clear()
        _CACHE[key] = doc
    return _CACHE[key]


def table_for(product: str, path: Path | str | None = None) -> dict | None:
    """The mapping table for `product`, or None."""
    t = load_mappings(path).get(product)
    return t if isinstance(t, dict) else None


def missing(product: str) -> str:
    """Why a mapped product cannot be read without a mapping."""
    return (f"no column mapping for {product}: no Readers' Guide this package names documents its layout, so it is read "
            f"only through a mapping you supply ({mapping_path()}; ${MAPPING_ENV} names another file). "
            f"chatlmp_miso/data/mapping.example.toml is an example with invented column names")


# ---- the mapping, checked -----------------------------------------------------------------------------------------
def _spec(product: str, table: Mapping, name: str) -> dict:
    def bad(why: str) -> FormatError:
        return FormatError(name, f"column mapping for {product}: {why}")

    fields = FIELDS.get(product)
    if fields is None:
        raise bad("this product has its own reader (its Readers' Guide's layout) and takes no mapping; remove its "
                  "table")
    extra = set(table) - _TABLE_KEYS
    if extra:
        raise bad(f"unknown keys {sorted(extra)} (allowed: {sorted(_TABLE_KEYS)})")
    columns = dict(table.get("columns") or {})
    fixed = dict(table.get("fixed") or {})
    scale = dict(table.get("scale") or {})
    for col, field in columns.items():
        if field not in fields:
            raise bad(f"column {col!r} maps to {field!r}, which is not a field of {product} (fields: {sorted(fields)})")
    if len(set(columns.values())) != len(columns):
        raise bad("two columns map to one field")
    for field in [*fixed, *scale]:
        if field not in fields:
            raise bad(f"{field!r} is not a field of {product}")
    for field, factor in scale.items():
        if fields[field] not in (N, N_) or not isinstance(factor, (int, float)) or isinstance(factor, bool):
            raise bad(f"scale.{field} must be a number on a number field")
    have = set(columns.values()) | set(fixed)
    need = [f for f, kind in fields.items() if not kind.endswith("?") and f not in have]
    if need:
        raise bad(f"required fields not mapped or fixed: {need}")
    if set(columns.values()) & set(fixed):
        raise bad(f"fields both mapped and fixed: {sorted(set(columns.values()) & set(fixed))}")
    time = dict(table.get("time") or {})
    if set(time) - _TIME_KEYS:
        raise bad(f"unknown time keys {sorted(set(time) - _TIME_KEYS)} (allowed: {sorted(_TIME_KEYS)})")
    zone = time.get("zone", "EST")
    if zone not in _ZONES:
        raise bad(f"time.zone {zone!r} is not one of {sorted(_ZONES)}")
    if "column" in time:
        if "format" not in time:
            raise bad("time.column needs time.format")
        mode = "stamp"
    elif "day_column" in time and "hour_ending_column" in time:
        mode = "hour_ending"
    elif "day_column" in time and "clock_column" in time:
        mode = "clock"
    else:
        raise bad("time needs column + format, or day_column + hour_ending_column, or day_column + clock_column")
    minutes = 60 if mode == "hour_ending" else time.get("minutes")
    if not isinstance(minutes, int) or isinstance(minutes, bool) or not 1 <= minutes <= 1440:
        raise bad("time.minutes (the interval's length) must be a whole number of minutes")
    stamp_is = "end" if mode == "hour_ending" else time.get("stamp_is")
    if stamp_is not in ("begin", "end"):
        raise bad("time.stamp_is must be 'begin' or 'end'")
    sign = table.get("net_import_sign")
    if fields is _INTERCHANGE:
        if sign not in (1, -1) or isinstance(sign, bool):
            raise bad("net_import_sign must be 1 (your file writes imports positive) or -1 (exports positive)")
    elif sign is not None:
        raise bad("net_import_sign applies to the interchange products only")
    header_row = table.get("header_row")
    if header_row is not None and (not isinstance(header_row, int) or isinstance(header_row, bool) or header_row < 1):
        raise bad("header_row is a 1-based row number")
    return {"fields": fields, "columns": columns, "fixed": fixed, "scale": scale, "time": time, "mode": mode,
            "minutes": minutes, "stamp_is": stamp_is, "offset": _ZONES[zone], "sign": sign,
            "header_row": header_row, "sheet": table.get("sheet"), "records": table.get("records")}


def _time_columns(spec: dict) -> list[str]:
    t = spec["time"]
    return [t[k] for k in ("column", "day_column", "hour_ending_column", "clock_column") if k in t]


# ---- the file, as a table of cells ----------------------------------------------------------------------------------
def _rows(data: bytes, name: str, spec: dict) -> tuple[list, list[list]]:
    """(header, rows) of the file, by its container (the file name's extension)."""
    suffix = name.lower().rsplit(".", 1)[-1]
    if suffix == "json":
        try:
            obj = json.loads(data.decode("utf-8-sig"))
        except (UnicodeDecodeError, json.JSONDecodeError) as e:
            raise FormatError(name, f"not whole JSON ({e})") from e
        key = spec["records"]
        rows = obj.get(key) if key is not None and isinstance(obj, dict) else obj
        if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
            raise FormatError(name, "expected a list of objects" + (f" under {key!r}" if key else ""))
        header: list = []
        for r in rows:
            header += [k for k in r if k not in header]
        return header, [[r.get(k) for k in header] for r in rows]
    if suffix == "zip":
        _, data = zip_member(data, name)
        suffix = "csv"
    if suffix == "csv":
        grid = read_csv(data, name)
    elif suffix == "xlsx":
        grid = read_xlsx(data, name, spec["sheet"] if spec["sheet"] is not None else 0)
    elif suffix == "xls":
        grid = read_xls(data, name, spec["sheet"] if spec["sheet"] is not None else 0)
    else:
        raise FormatError(name, f"no reader for a .{suffix} file")
    want = [*spec["columns"], *_time_columns(spec)]
    if spec["header_row"] is not None:
        h = spec["header_row"] - 1
        if h >= len(grid):
            raise FormatError(name, f"header_row {spec['header_row']} is past the end of the file")
    else:
        h = find_header(grid, want, name)
    return grid[h], grid[h + 1:]


def _cell(row: list, j: int | None):
    return row[j] if j is not None and j < len(row) else None


def _text(v) -> str:
    return "" if v is None else text(v)


def _number(v, name: str, where: str, optional: bool) -> float | None:
    if v is None or (isinstance(v, str) and v.strip() == ""):
        if optional:
            return None
        raise FormatError(name, f"{where}: empty where a number is required")
    if isinstance(v, bool):
        raise FormatError(name, f"{where}: {v!r} is not a number")
    try:
        x = float(v) if isinstance(v, (int, float)) else float(str(v).strip().replace(",", ""))
    except ValueError:
        raise FormatError(name, f"{where}: {v!r} is not a number") from None
    if not math.isfinite(x):
        raise FormatError(name, f"{where}: {v!r} is not a finite number")
    return x


def _wall(v, fmt: str, name: str, where: str) -> datetime:
    if isinstance(v, datetime):
        return v.replace(tzinfo=None, microsecond=0)
    if isinstance(v, date):
        return datetime(v.year, v.month, v.day)
    try:
        return datetime.strptime(_text(v), fmt)
    except ValueError:
        raise FormatError(name, f"{where}: {v!r} does not match the format {fmt!r}") from None


def _end(row: list, idx: dict, spec: dict, name: str, where: str) -> datetime:
    t = spec["time"]
    if spec["mode"] == "stamp":
        wall = _wall(_cell(row, idx[t["column"]]), t["format"], name, f"{where} {t['column']}")
    else:
        day = _wall(_cell(row, idx[t["day_column"]]), t.get("day_format", "%Y-%m-%d"), name,
                    f"{where} {t['day_column']}")
        day = datetime(day.year, day.month, day.day)
        if spec["mode"] == "hour_ending":
            he = _number(_cell(row, idx[t["hour_ending_column"]]), name, f"{where} {t['hour_ending_column']}", False)
            if not he.is_integer() or not 1 <= he <= 24:
                raise FormatError(name, f"{where}: hour ending {he!r} is not a whole hour 1..24")
            wall = day + timedelta(hours=int(he))
        else:
            clock = _wall(_cell(row, idx[t["clock_column"]]), t.get("clock_format", "%H:%M"), name,
                          f"{where} {t['clock_column']}")
            wall = day + timedelta(hours=clock.hour, minutes=clock.minute, seconds=clock.second)
    if spec["stamp_is"] == "begin":
        wall += timedelta(minutes=spec["minutes"])
    return (wall + timedelta(hours=spec["offset"])).replace(tzinfo=timezone.utc)


def _fields(row: list, idx: dict, spec: dict, name: str, where: str) -> dict:
    out = {}
    for field, kind in spec["fields"].items():
        col = next((c for c, f in spec["columns"].items() if f == field), None)
        v = spec["fixed"][field] if field in spec["fixed"] else _cell(row, idx[col]) if col is not None else None
        at = f"{where} {col or field}"
        if kind in (T, T_):
            s = _text(v)
            if not s and kind == T:
                raise FormatError(name, f"{at}: empty where a value is required")
            out[field] = s or None
        elif kind in (N, N_):
            x = _number(v, name, at, kind == N_)
            out[field] = None if x is None else round(x * spec["scale"].get(field, 1), 9)
        elif kind == D_:
            out[field] = None if v is None or _text(v) == "" else \
                _wall(v, spec["time"].get("day_format", "%Y-%m-%d"), name, at).date()
        else:  # B_
            x = _number(v, name, at, True)
            if x is not None and x not in (0.0, 1.0):
                raise FormatError(name, f"{at}: {v!r} is not 0 or 1")
            out[field] = None if x is None else x == 1.0
    return out


# ---- records ------------------------------------------------------------------------------------------------------
def _record(product: str, f: dict, end: datetime, seconds: int, spec: dict, day: date | None):
    fields = spec["fields"]
    if fields is _PRICE:
        return NodePrice(end, seconds, f["node"], None, f["lmp"], f["mcc"], f["mlc"], product)
    if fields is _RESERVE:
        from .asm import mcp_type

        kind, side = mcp_type(f["mcp_type"])
        if f["product"]:
            kind = f["product"]
        elif kind == "other" and "_str_" in product:
            kind = "str"
        return ReservePrice(end, seconds, f["location"], f["zone"], f["mcp_type"], kind, side, f["price"])
    if fields is _BC:
        curve = []
        for k in range(1, 5):
            bp, pc = f[f"bp{k}"], f[f"pc{k}"]
            if bp is None and pc is None:
                continue
            if bp is None:
                raise ValueError(f"pc{k} is given without bp{k}")
            curve.append((bp, pc))
        return BindingConstraint(end, seconds, f["constraint_id"], f["name"], f["branch"], f["contingency"],
                                 f["nerc_id"], f["shadow_price"], f["description"], f["override"], f["curve_type"],
                                 tuple(curve), f["reason"], "reserve" if f["description"] else "transmission")
    if fields is _REGION:
        return RegionForecast(end, f["region"], f["mtlf_mw"], f["outage_mw"], f["published"] or day)
    if fields is _FUEL:
        if f["market"] not in ("rt", "da"):
            raise ValueError(f"market {f['market']!r} is not 'rt' or 'da'")
        return FuelMix(end, f["market"], f["region"], f["fuel"], f["mw"])
    if fields is _MARGIN:
        return OperatingMargin(f["published"] or day, f["region"], f["section"], end, f["item"], f["mw"], f["flag"])
    return Interchange(end, seconds, f["counterparty"], f["posted"] * spec["sign"] or 0.0, f["posted"], product,
                       "mapping")


def parse(data: bytes, name: str, product: str, table: Mapping | None = None) -> Parsed:
    """Read one file of `product` through its mapping table (`table_for(product)` when not given)."""
    m = match(product, name)
    if table is None:
        table = table_for(product)
        if table is None:
            raise FormatError(name, missing(product))
    spec = _spec(product, table, name)
    header, rows = _rows(data, name, spec)
    idx: dict[str, int] = {}
    for j, c in enumerate(header):
        k = _text(c)
        if k in idx and k in [*spec["columns"], *_time_columns(spec)]:
            raise FormatError(name, f"the header repeats the column {k!r}")
        idx.setdefault(k, j)
    lacking = [c for c in [*spec["columns"], *_time_columns(spec)] if c not in idx]
    if lacking:
        raise FormatError(name, f"the header lacks the mapped columns {lacking} (has {[_text(c) for c in header]})")
    day = name_day(m)
    seconds = spec["minutes"] * 60
    keys = _KEYS[id(spec["fields"])]
    recs, seen = [], {}
    for i, row in enumerate(rows):
        if all(c is None or (isinstance(c, str) and c.strip() == "") for c in row):
            continue
        where = f"data row {i + 1}"
        end = _end(row, idx, spec, name, where)
        f = _fields(row, idx, spec, name, where)
        k = (end, *(f.get(x) for x in keys))
        if k in seen:
            raise FormatError(name, f"{where}: repeats {seen[k]} (the same record twice)")
        seen[k] = where
        try:
            recs.append(_record(product, f, end, seconds, spec, day))
        except ValueError as e:
            raise FormatError(name, f"{where}: {e}") from None
    from ._time import day_of

    days = sorted({day_of(r.interval_end) for r in recs}) or ([day] if day else [])
    source = product if spec["fields"] is _PRICE else None
    return Parsed(info(product, name, None, days, None, source), tuple(recs))


__all__ = ["EXAMPLE", "FIELDS", "MAPPED", "MAPPING_ENV", "MAPPING_FILE", "load_mappings", "mapping_path", "missing",
           "parse", "table_for"]
