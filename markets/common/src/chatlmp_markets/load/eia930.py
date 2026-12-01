"""EIA-930 hourly balancing-authority data: demand, net generation, interchange and generation by fuel.

Reads EIA's six-month BALANCE files (`EIA930_BALANCE_<year>_<Jan_Jun|Jul_Dec>.csv`, about 48 MB each). Only the
asked BA's lines are parsed: the file is scanned for lines that start with its code, and pandas reads those with
the needed columns alone. Parsed frames are cached per (file, size, mtime, BA), so `default_hour` followed by
`read_hour` reads each file once.

EIA's own column names are not uniform (a doubled space before "(Adjusted)", "Solar witho Integrated ..." for
"Solar with ..."), so columns are matched on a normalised name, never the literal header.
"""
from __future__ import annotations

import io
import os
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import numpy as np
import pandas as pd

FUELS = ("nuclear", "coal", "gas", "oil", "hydro", "wind", "solar", "storage", "biomass", "geothermal", "other")

# "Net Generation (MW) from <source>" -> fuel. The last three rows are older files' names. A source not listed is
# left out rather than guessed into "other" (a new breakdown of an existing source would count twice).
_SOURCE_FUEL = {
    "coal": "coal",
    "natural gas": "gas",
    "nuclear": "nuclear",
    "all petroleum products": "oil",
    "hydropower excluding pumped storage": "hydro",
    "pumped storage": "storage",
    "battery storage": "storage",
    "other energy storage": "storage",
    "unknown energy storage": "storage",
    "solar without integrated battery storage": "solar",
    "solar with integrated battery storage": "solar",
    "wind without integrated battery storage": "wind",
    "wind with integrated battery storage": "wind",
    "geothermal": "geothermal",
    "other fuel sources": "other",
    "unknown fuel sources": "other",
    "solar": "solar",
    "wind": "wind",
    "hydropower and pumped storage": "hydro",
}
_TOTALS = {"demand": "demand", "net generation": "net_generation", "total interchange": "interchange"}
_TOTAL_RE = re.compile(r"^(demand|net generation|total interchange) \(mw\)(?: \((adjusted|imputed)\))?$")
_SOURCE_RE = re.compile(r"^net generation \(mw\) from (.+?)(?: \((adjusted|imputed)\))?$")
_BA_COL, _UTC_COL = "balancing authority", "utc time at end of hour"
_FILE_RE = re.compile(r"EIA930_BALANCE_(\d{4})_(Jan_Jun|Jul_Dec)\.csv$", re.IGNORECASE)


@dataclass(frozen=True)
class Hour:
    """One BA-hour of EIA-930. `interchange_mw` is EIA's sign: positive is a net export."""

    ba: str
    utc: pd.Timestamp  # end of hour, tz UTC
    demand_mw: float
    net_generation_mw: float | None
    interchange_mw: float | None
    by_fuel: dict[str, float]  # fuel (names in FUELS) -> MW, only the fuels the file reports for the hour
    adjusted: bool  # the demand came from "Demand (MW) (Adjusted)" (each other figure falls back on its own)
    source: str  # the file's name, no folder


def read_hour(paths, ba: str, utc) -> Hour:
    """The BA's hour ending at `utc` (naive times are UTC). Adjusted figures are preferred cell by cell, the plain
    ones used where the adjusted cell is blank. Raises ValueError when no file has the hour or it has no demand."""
    when = _utc(utc)
    files = [p for p in _files(paths) if _may_hold(p, when)]
    hit = None
    for path in files:
        frame = _frame(*_stamp(path), ba)
        rows = frame[(frame["utc"] == when) & frame["demand"].notna()]
        if len(rows):
            hit = (path, rows.iloc[-1])
    if hit is None:
        raise ValueError(f"EIA-930 has no demand for {ba} in the hour ending {when:%Y-%m-%d %H:%M} UTC "
                         f"(read {', '.join(Path(p).name for p in files) or 'no file covering it'})")
    path, row = hit
    return Hour(
        ba=ba,
        utc=when,
        demand_mw=float(row["demand"]),
        net_generation_mw=_opt(row["net_generation"]),
        interchange_mw=_opt(row["interchange"]),
        by_fuel={f: float(row[f]) for f in FUELS if f in row.index and pd.notna(row[f])},
        adjusted=bool(row["adjusted"]),
        source=Path(path).name,
    )


def default_hour(paths, ba: str, utc_hour: int = 20) -> pd.Timestamp:
    """The latest hour in the files that ends at `utc_hour`:00 UTC and has both demand and interchange for the BA.
    Deterministic for a given set of files; 20 UTC is an afternoon across the US."""
    best = None
    for path in _files(paths):
        f = _frame(*_stamp(path), ba)
        ok = f[f["demand"].notna() & f["interchange"].notna() & (f["utc"].dt.hour == utc_hour)
               & (f["utc"].dt.minute == 0)]
        if len(ok) and (best is None or ok["utc"].max() > best):
            best = ok["utc"].max()
    if best is None:
        raise ValueError(f"EIA-930 has no hour ending {utc_hour:02d}:00 UTC with demand and interchange for {ba}")
    return best


def reported_bas(paths) -> set[str]:
    """The balancing-authority codes the files report (any row), so an area label can be told from a code."""
    out: set[str] = set()
    for path in _files(paths):
        out |= _bas(*_stamp(path))
    return out


@lru_cache(maxsize=64)
def _bas(path: str, size: int, mtime_ns: int) -> frozenset[str]:
    del size, mtime_ns  # cache key only
    with open(path, "rb") as fh:
        fh.readline()
        return frozenset(line.split(b",", 1)[0].strip(b'"').decode() for line in fh if line.strip())


# ---- reading ---------------------------------------------------------------------------------------------------
def _files(paths) -> list[str]:
    """A path, a folder (its BALANCE files) or an iterable of either, as a sorted list of files."""
    items = [paths] if isinstance(paths, (str, os.PathLike)) else list(paths)
    out: list[str] = []
    for p in items:
        p = Path(p)
        if p.is_dir():
            out += [str(q) for q in sorted(p.glob("EIA930_BALANCE_*.csv"))]
        else:
            out.append(str(p))
    if not out:
        raise ValueError("no EIA-930 BALANCE file given")
    return out


def _may_hold(path: str, when: pd.Timestamp) -> bool:
    """Whether a file named for its half-year can hold the hour. Its rows run over local dates, so the UTC window
    reaches a day either side; a file named otherwise is always read."""
    m = _FILE_RE.search(Path(path).name)
    if not m:
        return True
    year, first = int(m.group(1)), m.group(2).lower().startswith("jan")
    start = pd.Timestamp(year, 1 if first else 7, 1, tz="UTC")
    end = pd.Timestamp(year if first else year + 1, 7 if first else 1, 1, tz="UTC")
    return start - pd.Timedelta(days=1) <= when <= end + pd.Timedelta(days=1)


def _stamp(path: str) -> tuple[str, int, int]:
    st = os.stat(path)
    return str(Path(path).resolve()), st.st_size, st.st_mtime_ns


@lru_cache(maxsize=64)
def _frame(path: str, size: int, mtime_ns: int, ba: str) -> pd.DataFrame:
    """The BA's rows of one file: `utc`, the chosen `demand`/`net_generation`/`interchange`, `adjusted` and one
    column per reported fuel (NaN where every source cell is blank). Cached: callers must not modify it."""
    del size, mtime_ns  # cache key only
    want = (ba + ",").encode(), ('"' + ba + '",').encode()
    with open(path, "rb") as fh:
        header = fh.readline()
        body = b"".join(line for line in fh if line.startswith(want))
    raw = pd.read_csv(io.BytesIO(header + body), dtype=str, usecols=lambda c: _wanted(_norm(c)))
    raw.columns = [_norm(c) for c in raw.columns]
    if _UTC_COL not in raw:
        raise ValueError(f"{Path(path).name}: no 'UTC Time at End of Hour' column")

    def col(name: str) -> pd.Series:
        return _num(raw[name]) if name in raw else pd.Series(np.nan, index=raw.index)

    out = pd.DataFrame({"utc": _parse_utc(raw[_UTC_COL])}, index=raw.index)
    for key, name in _TOTALS.items():
        adj = col(f"{key} (mw) (adjusted)")
        out[name] = adj.fillna(col(f"{key} (mw)"))
        if name == "demand":
            out["adjusted"] = adj.notna()
    fuels: dict[str, list[pd.Series]] = {}
    sources = {m.group(1) for c in raw.columns if (m := _SOURCE_RE.match(c)) and m.group(1) in _SOURCE_FUEL}
    for src in sorted(sources):  # each source once: its adjusted cell, else its plain one
        base = f"net generation (mw) from {src}"
        fuels.setdefault(_SOURCE_FUEL[src], []).append(col(f"{base} (adjusted)").fillna(col(base)))
    for fuel in FUELS:
        if fuel in fuels:
            out[fuel] = pd.concat(fuels[fuel], axis=1).sum(axis=1, min_count=1)
    return out


def _norm(name) -> str:
    """A header as matched: lower case, single spaces, EIA's "witho" typo fixed."""
    s = re.sub(r"\s+", " ", str(name)).strip().lower()
    return re.sub(r"\bwitho\b", "with", s)


def _wanted(col: str) -> bool:
    if col in (_BA_COL, _UTC_COL):
        return True
    m = _TOTAL_RE.match(col) or _SOURCE_RE.match(col)
    return bool(m) and m.group(2) != "imputed"


def _num(s: pd.Series) -> pd.Series:
    """Numbers as EIA writes them: thousands separators allowed, blank is NaN."""
    return pd.to_numeric(s.str.replace(",", "", regex=False).str.strip(), errors="coerce").astype(float)


def _parse_utc(s: pd.Series) -> pd.Series:
    try:
        return pd.to_datetime(s, format="%m/%d/%Y %I:%M:%S %p", utc=True)
    except (ValueError, TypeError):
        return pd.to_datetime(s, format="mixed", utc=True, errors="coerce")


def _utc(t) -> pd.Timestamp:
    ts = pd.Timestamp(t)
    return ts.tz_localize("UTC") if ts.tzinfo is None else ts.tz_convert("UTC")


def _opt(v) -> float | None:
    return None if pd.isna(v) else float(v)
