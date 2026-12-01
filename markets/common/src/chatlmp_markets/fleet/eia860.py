"""EIA-860 operable generators as one table of units, the public fleet a market case is built from.

EIA's annual release is a zip of workbooks; two of them carry what placement needs: Schedule 2 (plants: location,
balancing authority, grid voltage) and Schedule 3.1 (generators: capacity, energy source, status). Each sheet has a
title row above its header, and blank cells are often a single space, so the header row is found by its names and
every number is coerced (a blank is NaN). Reading the workbooks takes tens of seconds, so `read_units` can keep the
table as a parquet keyed by a hash of the source files.
"""
from __future__ import annotations

import hashlib
import io
import re
import zipfile
from pathlib import Path

import numpy as np
import pandas as pd

FUELS = ("nuclear", "coal", "gas", "oil", "hydro", "wind", "solar", "storage", "biomass", "geothermal", "other")
OPERABLE = ("OP", "SB", "OA", "OS")  # operating, standby, out of service but expected back, out of service

COLUMNS = ("plant_id", "generator_id", "plant_name", "state", "ba", "lat", "lon", "nameplate_mw", "summer_mw",
           "energy_source", "technology", "fuel", "grid_kv", "status", "year")

# EIA-860 energy-source codes by fuel, after EIA's own grouping in the form's instructions (propane and petroleum-coke
# syngas are petroleum products, coal-derived syngas is coal). A code not listed here is "other".
_SOURCES = {
    "nuclear": ("NUC",),
    "coal": ("BIT", "SUB", "LIG", "RC", "WC", "SC", "ANT", "SGC"),
    "gas": ("NG",),
    "oil": ("DFO", "RFO", "JF", "KER", "PC", "WO", "PG", "SGP"),
    "hydro": ("WAT",),
    "wind": ("WND",),
    "solar": ("SUN",),
    "storage": ("MWH",),
    "biomass": ("WDS", "WDL", "BLQ", "AB", "MSW", "LFG", "OBG", "OBS", "OBL", "SLW"),
    "geothermal": ("GEO",),
}
_FUEL_OF = {code: fuel for fuel, codes in _SOURCES.items() for code in codes}

_PLANT_FILE = re.compile(r"(?:^|/)2___Plant_Y(\d{4})(?:_Early_Release)?\.xlsx$", re.IGNORECASE)
_GEN_FILE = re.compile(r"(?:^|/)3_1_Generator_Y(\d{4})(?:_Early_Release)?\.xlsx$", re.IGNORECASE)
_HEADER_SCAN = 30  # rows searched for the header: the title block is one row today
_CACHE_VERSION = "1"  # bump when the table's columns or rules change


def fuel_class(energy_source: str, technology: str = "") -> str:
    """One of FUELS for an EIA energy-source code. Pumped storage reports water (WAT) as its source, so its
    technology decides: a storage plant, not a hydro one."""
    code = str(energy_source or "").strip().upper()
    fuel = _FUEL_OF.get(code, "other")
    if fuel == "hydro" and "pumped storage" in str(technology or "").lower():
        return "storage"
    return fuel


def read_units(path, cache_dir=None) -> pd.DataFrame:
    """Operable generators from an EIA-860 annual zip, or a folder holding its plant and generator workbooks.

    One row per generator with status in OPERABLE, joined to its plant: the plant's balancing authority ("" when
    blank), coordinates and grid voltage (the largest of its Grid Voltage columns). Columns are COLUMNS. With
    `cache_dir`, the table is kept there as a parquet keyed by a hash of the source files; a cache that cannot be read
    is rebuilt, never an error."""
    path = Path(path)
    plant_src, gen_src, year = _sources(path)
    cache = None
    if cache_dir is not None:
        cache = Path(cache_dir) / f"eia860-{year}-{_digest(path, plant_src, gen_src)}.parquet"
        hit = _read_cache(cache)
        if hit is not None:
            return hit
    plants = _plants(_sheet(_open(path, plant_src), None, ("plant code", "latitude", "longitude")))
    gens = _generators(_sheet(_open(path, gen_src), "operable", ("plant code", "generator id")))
    units = gens.merge(plants, on="plant_id", how="left")
    units["ba"] = units["ba"].fillna("").astype(str)
    units["year"] = int(year)
    units = units.sort_values(["plant_id", "generator_id"], kind="stable").reset_index(drop=True)
    units = units[list(COLUMNS)]
    if cache is not None:
        _write_cache(units, cache)
    return units


def footprint(units: pd.DataFrame, ba_codes) -> pd.DataFrame:
    """The units whose plant reports one of `ba_codes` (one code or several) as its balancing authority."""
    codes = {ba_codes} if isinstance(ba_codes, str) else set(ba_codes)
    codes = {str(c).strip().upper() for c in codes}
    return units[units["ba"].astype(str).str.strip().str.upper().isin(codes)].reset_index(drop=True)


# ---- sources ---------------------------------------------------------------------------------------------------
def _sources(path: Path) -> tuple[str, str, int]:
    """(plant workbook, generator workbook, data year): member names in a zip, file names in a folder, found by
    pattern (no fixed year). The latest year that has both wins."""
    if path.is_dir():
        names = [p.name for p in path.iterdir() if p.is_file()]
    elif zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as z:
            names = z.namelist()
    else:
        raise ValueError(f"{path.name}: not an EIA-860 zip or a folder of its workbooks")
    names = sorted(names, key=lambda n: "early_release" not in n.lower())  # a year's final release wins over early
    plants = {int(m.group(1)): n for n in names if (m := _PLANT_FILE.search(n))}
    gens = {int(m.group(1)): n for n in names if (m := _GEN_FILE.search(n))}
    years = sorted(set(plants) & set(gens))
    if not years:
        raise ValueError(f"{path.name}: no 2___Plant_Y<year>.xlsx and 3_1_Generator_Y<year>.xlsx pair")
    return plants[years[-1]], gens[years[-1]], years[-1]


def _open(path: Path, name: str) -> io.BytesIO:
    if path.is_dir():
        return io.BytesIO((path / name).read_bytes())
    with zipfile.ZipFile(path) as z:
        return io.BytesIO(z.read(name))


def _digest(path: Path, *names: str) -> str:
    """A hash of the source's bytes (the zip, or the folder's two workbooks): a copied or touched file still hits."""
    h = hashlib.sha256(_CACHE_VERSION.encode())
    files = [path / n for n in names] if path.is_dir() else [path]
    for f in files:
        with open(f, "rb") as fh:
            for block in iter(lambda: fh.read(1 << 20), b""):
                h.update(block)
    return h.hexdigest()[:20]


def _read_cache(file: Path) -> pd.DataFrame | None:
    try:
        df = pd.read_parquet(file)
    except Exception:  # missing, partial or unreadable: a miss
        return None
    return df if tuple(df.columns) == COLUMNS else None


def _write_cache(df: pd.DataFrame, file: Path) -> None:
    """Atomically, through the markets' hooked primitive (`_atomic.write_atomic`, test-hook point
    `markets.replace.<file name>`): concurrent readers see the old file or the new one, never half of one. A cache
    need not survive a power loss, so it is not flushed. A failure leaves no cache, not an error."""
    from .._atomic import write_atomic

    try:
        write_atomic(file, lambda t: df.to_parquet(t, index=False), durable=False)
    except Exception:
        pass


# ---- sheets ----------------------------------------------------------------------------------------------------
def _norm(v) -> str:
    return " ".join(str(v).split()).lower() if v is not None else ""


def _sheet(buf: io.BytesIO, prefer: str | None, required: tuple[str, ...]) -> pd.DataFrame:
    """The sheet (named `prefer`, else the first) as a frame under its own header row: the first row, within the
    first _HEADER_SCAN, that holds every `required` name. Values stay raw (object)."""
    book = pd.ExcelFile(buf, engine="openpyxl")
    names = book.sheet_names
    name = next((n for n in names if prefer and _norm(n) == prefer), names[0])
    raw = book.parse(name, header=None, dtype=object)
    for i in range(min(_HEADER_SCAN, len(raw))):
        head = [_norm(v) for v in raw.iloc[i]]
        if all(r in head for r in required):
            body = raw.iloc[i + 1:].reset_index(drop=True)
            body.columns = head
            return body.loc[:, ~body.columns.duplicated()]  # a repeated (or blank) header keeps its first column
    raise ValueError(f"sheet {name!r}: no header row with {', '.join(required)}")


def _col(df: pd.DataFrame, *names: str) -> pd.Series:
    for n in names:
        if n in df.columns:
            return df[n]
    raise KeyError(f"no column {names[0]!r} (have {', '.join(map(str, df.columns))})")


def _num(s: pd.Series) -> pd.Series:
    """Numbers; a blank, a lone space or any text becomes NaN."""
    return pd.to_numeric(s.map(lambda v: v.strip() if isinstance(v, str) else v), errors="coerce").astype(float)


def _text(s: pd.Series) -> pd.Series:
    def one(v):
        if v is None or (isinstance(v, float) and np.isnan(v)):
            return ""
        if isinstance(v, float) and v.is_integer():
            return str(int(v))
        return str(v).strip()
    return s.map(one).astype(object)


def _plants(df: pd.DataFrame) -> pd.DataFrame:
    pid = _num(_col(df, "plant code"))
    kv_cols = [c for c in df.columns if c.startswith("grid voltage")]
    kv = (pd.concat([_num(df[c]) for c in kv_cols], axis=1).max(axis=1, skipna=True) if kv_cols
          else pd.Series(np.nan, index=df.index))
    out = pd.DataFrame({
        "plant_id": pid,
        "ba": _text(_col(df, "balancing authority code")),
        "lat": _num(_col(df, "latitude")),
        "lon": _num(_col(df, "longitude")),
        "grid_kv": kv.where(kv > 0),
    })
    out = out[out["plant_id"].notna()].drop_duplicates("plant_id")
    out["plant_id"] = out["plant_id"].astype(np.int64)
    return out


def _generators(df: pd.DataFrame) -> pd.DataFrame:
    pid = _num(_col(df, "plant code"))
    status = _text(_col(df, "status")).str.upper()
    tech = _text(_col(df, "technology"))
    source = _text(_col(df, "energy source 1")).str.upper()
    out = pd.DataFrame({
        "plant_id": pid,
        "generator_id": _text(_col(df, "generator id")),
        "plant_name": _text(_col(df, "plant name")),
        "state": _text(_col(df, "state")),
        "nameplate_mw": _num(_col(df, "nameplate capacity (mw)")),
        "summer_mw": _num(_col(df, "summer capacity (mw)", "net summer capacity (mw)")),
        "energy_source": source,
        "technology": tech,
        "fuel": [fuel_class(s, t) for s, t in zip(source, tech)],
        "status": status,
    })
    out = out[out["plant_id"].notna() & out["status"].isin(OPERABLE)].copy()  # drops the footnote rows too
    out["plant_id"] = out["plant_id"].astype(np.int64)
    return out
