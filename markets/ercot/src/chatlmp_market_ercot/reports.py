"""Your own ERCOT public reports: where they are, which report each file is, and readers for the report families the
DAM back-cast and the day-ahead forecast read (`docs/dam.md` in this package).

ERCOT's public reports are read from files you downloaded yourself, on your machine, and are never shipped: this
package fetches nothing, holds no downloader, and writes nothing where your reports are. ERCOT's terms are not stored
with this package (`TERMS_NOTE` says what is known of them, and that it is unverified).

**Where.** `CHATLMP_MARKET_ERCOT_REPORTS` names one or more folders (separated by `os.pathsep`), default
`<data>/market-ercot/reports`. Any layout below them works: every file is recognised by the report token ERCOT writes
into its download name (a name such as `cdr.00012331.0000000000000000.20260101.123000000.DAMSPNP4190_csv.zip` is
NP4-190-CD, posted 2026-01-01 12:30:00 Central), so a folder per report, per day or none at all is the same. Folders
named `venv`, `.venv`, `parquet`, `logs` and hidden ones are skipped. What this package derives (parsed tables, caches,
stored back-cast rows) goes under its own folder, `<data>/market-ercot` (`paths.OUT`; `CHATLMP_MARKET_ERCOT_DIR` moves
it), never beside your reports and never in the folder a data-release asset replaces.

**Which.** `FAMILIES` lists every report read, with ERCOT's report id. Two EIA files sit beside them: the EIA-930
BALANCE files (public domain; also read from `CHATLMP_MARKET_ERCOT_EIA930`, default `<data>/eia930`) and,
optionally, EIA's Henry Hub daily spot (`RNGWHHDd.xls`, in your report folders), which EIA republishes with its
suppliers' permission: read only from your own download, never redistributed.
"""
from __future__ import annotations

import io
import logging
import os
import re
import threading
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

from chatlmp.config import DATA, env_path

from .paths import OUT

log = logging.getLogger(__name__)

CPT = "America/Chicago"  # ERCOT's market clock (Central Prevailing Time)
WORK = OUT  # this package's own folder: what the back-cast and the forecast derive goes in subfolders of it

# Carried by every result the back-cast and the forecast give (CLI output, scoreboards, saved boards).
NOTICE = ("Chat LMP's own models, run on your machine over ERCOT public reports you downloaded yourself. Not ERCOT's "
          "and not reviewed or endorsed by ERCOT; not for operational, planning, investment or trading decisions.")
TERMS_NOTE = ("ERCOT's website Terms of Use (www.ercot.com/help/terms, item 5) allow raw data from the public website "
              "to be used, reproduced and redistributed in compilations, charts and analyses, and say ERCOT does not "
              "guarantee their accuracy. A note made when this package was written also says the Data Access Portal's "
              "terms allow each report to be downloaded at most three times in 12 months; that part was not checked "
              "against ercot.com, so read the current terms yourself before you download a report or publish a "
              "figure from one.")


def roots() -> tuple[Path, ...]:
    """The folders holding your ERCOT report files (read-only to this package)."""
    raw = os.environ.get("CHATLMP_MARKET_ERCOT_REPORTS")
    if raw:
        return tuple(Path(p).expanduser() for p in raw.split(os.pathsep) if p.strip())
    return (OUT / "reports",)


@dataclass(frozen=True)
class Family:
    key: str
    report: str      # the publisher's id for the report
    title: str
    pattern: str     # a regular expression on the file name
    note: str = ""


FAMILIES: dict[str, Family] = {f.key: f for f in (
    Family("dam_spp", "NP4-190-CD", "DAM Settlement Point Prices", r"DAMSPNP4190",
           "daily; hub and load-zone prices for the forecast, every point's price for the back-cast's controls"),
    Family("dam_spp_yearly", "NP4-180-ER", "Historical DAM Load Zone and Hub Prices", r"DAMLZHBSPP_\d{4}",
           "yearly workbook (zip), 2010 onward: the forecast's history"),
    Family("dam_lambda", "NP4-523-CD", "DAM System Lambda", r"DAMSYSLAMBDANP4523",
           "daily; ERCOT keeps about a month online, so keep every copy"),
    Family("dam_mcpc", "NP4-188-CD", "DAM Clearing Prices for Capacity", r"DAMCPCNP4188", "daily (optional)"),
    Family("dam_shadow", "NP4-191-CD", "DAM Shadow Prices", r"DASPBCNP4191",
           "daily; which hours had a binding constraint (the back-cast's hour classes)"),
    Family("disclosure", "NP3-966-ER", "60-Day DAM Disclosure Reports", r"60_Day_DAM_Disclosure",
           "daily, about 60 days after the Operating Day: the offers, bids and awards the back-cast re-clears"),
    Family("as_plan", "NP4-33-CD", "DAM Ancillary Service Plan", r"ASPLANNP433", "daily (the AS demand curves' plan)"),
    Family("asdc", "NP4-212-CD", "DAM AS Demand Curves", r"ASDCNP4212", "daily, from RTC+B (optional)"),
    Family("as_quantities", "NP3-783-M", "Ancillary Service quantities workbook",
           r"AS[ _]Quantities.*\.(xlsx|zip)$", "yearly; the AS plan for days with no NP4-33-CD file (optional)"),
    Family("wind", "NP4-732-CD / NP4-742-CD", "Wind Power Production, hourly averaged actual and forecast values",
           r"WPPHRLYAVGACT(GEO)?NP47(32|42)", "hourly postings; STWPF, the physical simulation's wind as of its issue"),
    Family("solar", "NP4-737-CD / NP4-745-CD", "Solar Power Production, hourly averaged actual and forecast values",
           r"PVGRHRLYAVGACT(GEO)?NP47(37|45)", "hourly postings; STPPF, the physical simulation's solar as of its issue"),
    Family("lf_weather", "NP3-561-CD", "Seven-Day Load Forecast by Weather Zone", r"LFCWEATHERNP3561",
           "hourly vintages; the constraint layer's load forecast where EIA-930 has none"),
    Family("lf_zone", "NP3-560-CD", "Seven-Day Load Forecast by Forecast Zone", r"LFCCONGESTNP3560",
           "hourly vintages; the constraint layer's forecast-zone loads"),
    Family("load_zone_actual", "NP6-346-CD", "Actual System Load by Forecast Zone", r"ACTUALSYSLOADFZNP6346",
           "daily; the zone shares the constraint layer falls back on"),
    Family("outages", "NP3-233-CD", "Hourly Resource Outage Capacity", r"HRLYRESOUTCAPNP3233",
           "hourly vintages; the constraint layer's outage features"),
    Family("sp_mapping", "NP4-160-SG", "Settlement Points List and Electrical Buses Mapping",
           r"SP_List_and_EB_Mapping", "each station's settlement load zone (the constraint layer's zone feature)"),
    Family("eia930", "EIA-930", "EIA-930 BALANCE files", r"^EIA930_BALANCE_\d{4}_\w+\.csv$",
           "public domain: ERCOT's day-ahead load forecast as EIA archives it (also read from <data>/eia930)"),
    Family("henry_hub", "EIA RNGWHHDd", "Henry Hub natural gas spot price, daily", r"^RNGWHHDd\.xlsx?$",
           "optional; EIA republishes it with permission: your own download, never redistributed"),
)}

SKIP_DIRS = frozenset({"venv", ".venv", "parquet", "logs", "__pycache__", "node_modules"})
_POSTED = re.compile(r"\.(\d{8})\.(\d{9})\.")  # ...<YYYYMMDD>.<HHMMSSmmm>... in ERCOT's file names (Central time)
_TTL = 30.0  # seconds before the folders are walked again (a long-running process sees new downloads)
_LOCK = threading.Lock()
_CACHE: dict = {"key": None, "at": -1e9, "index": {}}


def posted(name: str) -> str | None:
    """When ERCOT posted a file, from its download name (ISO, Central time), or None."""
    m = _POSTED.search(name)
    if not m:
        return None
    d, t = m.groups()
    return f"{d[:4]}-{d[4:6]}-{d[6:]}T{t[:2]}:{t[2:4]}:{t[4:6]}"


def _classify(name: str) -> str | None:
    for f in FAMILIES.values():
        if re.search(f.pattern, name, re.I if f.key in ("as_quantities", "henry_hub") else 0):
            return f.key
    return None


def index(refresh: bool = False) -> dict[str, list[Path]]:
    """{family: files}, each list sorted by posting time then name (newest last). Walked once per `_TTL`. The EIA-930
    files are also looked for in `CHATLMP_MARKET_ERCOT_EIA930`, default `<data>/eia930` (where the case build reads
    them)."""
    extra = (env_path("CHATLMP_MARKET_ERCOT_EIA930") or DATA / "eia930",)
    key = (roots(), extra)
    with _LOCK:
        if not refresh and _CACHE["key"] == key and time.monotonic() - _CACHE["at"] < _TTL:
            return _CACHE["index"]
        out: dict[str, list[Path]] = {}
        seen: set[Path] = set()
        for top in (*key[0], *key[1]):
            if not top.is_dir():
                continue
            for d, dirs, files in os.walk(top):
                dirs[:] = sorted(x for x in dirs if x not in SKIP_DIRS and not x.startswith("."))
                for n in files:
                    fam = _classify(n)
                    p = Path(d) / n
                    if fam and p not in seen and (top in key[0] or fam == "eia930"):
                        seen.add(p)
                        out.setdefault(fam, []).append(p)
        for v in out.values():
            v.sort(key=lambda p: (posted(p.name) or "", p.name))
        _CACHE.update(key=key, at=time.monotonic(), index=out)
        return out


def files(family: str) -> list[Path]:
    if family not in FAMILIES:
        raise KeyError(f"unknown report family {family!r}; known: {', '.join(FAMILIES)}")
    return list(index().get(family, []))


def describe() -> list[dict]:
    """Every family with its report id, the count of your files and the newest one's posting time (no paths)."""
    idx = index()
    out = []
    for f in FAMILIES.values():
        fs = idx.get(f.key, [])
        out.append({"family": f.key, "report": f.report, "title": f.title, "files": len(fs),
                    "newest_posted": posted(fs[-1].name) if fs else None, "note": f.note})
    return out


def read_table(path: Path) -> pd.DataFrame:
    """The first CSV in an ERCOT zip (or a bare CSV), every column as text, names stripped."""
    if path.suffix.lower() == ".zip":
        with zipfile.ZipFile(path) as z:
            names = [n for n in z.namelist() if n.lower().endswith(".csv")]
            if not names:
                raise ValueError(f"{path.name}: no CSV inside")
            d = pd.read_csv(io.BytesIO(z.read(names[0])), dtype=str, skipinitialspace=True)
    else:
        d = pd.read_csv(path, dtype=str, skipinitialspace=True)
    d.columns = [c.strip() for c in d.columns]
    return d


def _tables(family: str):
    """(file, posted, frame) for every readable file of a family; a file that cannot be read is skipped and logged."""
    for p in files(family):
        try:
            yield p, posted(p.name), read_table(p)
        except (zipfile.BadZipFile, ValueError, OSError, pd.errors.ParserError) as e:
            log.warning("%s: skipped (%s)", p.name, e)


def hour_ending(s: pd.Series) -> pd.Series:
    """`1:00`, `01:00` or `24:00` as 1..24."""
    return s.astype(str).str.strip().str.split(":").str[0].astype(int)


def _delivery(s: pd.Series) -> pd.Series:
    return pd.to_datetime(s.astype(str).str.strip(), format="%m/%d/%Y")


def _not_repeated(d: pd.DataFrame) -> pd.DataFrame:
    """Rows outside the fall-back day's repeated hour (ERCOT's DSTFlag or RepeatedHourFlag "Y")."""
    for c in ("DSTFlag", "RepeatedHourFlag", "Repeated Hour Flag"):
        if c in d:
            return d[d[c].astype(str).str.strip().str.upper() != "Y"]
    return d


def _newest(d: pd.DataFrame, keys: list[str]) -> pd.DataFrame:
    """One row per key, from the newest-posted file (a re-download replaces, never averages)."""
    if not len(d):
        return d
    d = d.sort_values("posted", kind="stable", na_position="first")
    return d.drop_duplicates(keys, keep="last").sort_values(keys).reset_index(drop=True)


def dam_lambda() -> pd.DataFrame:
    """DAM System Lambda (NP4-523-CD): date, he, price, posted."""
    parts = []
    for _, pub, d in _tables("dam_lambda"):
        d = _not_repeated(d)
        parts.append(pd.DataFrame({"date": _delivery(d["DeliveryDate"]), "he": hour_ending(d["HourEnding"]),
                                   "price": pd.to_numeric(d["SystemLambda"], errors="coerce"), "posted": pub}))
    if not parts:
        return pd.DataFrame(columns=["date", "he", "price", "posted"])
    return _newest(pd.concat(parts, ignore_index=True).dropna(subset=["price"]), ["date", "he"])


def dam_spp_daily(points=None) -> pd.DataFrame:
    """DAM settlement point prices (NP4-190-CD): date, he, point, price, posted; `points` keeps only those."""
    want = set(points) if points is not None else None
    parts = []
    for _, pub, d in _tables("dam_spp"):
        d = _not_repeated(d)
        pt = d["SettlementPoint"].astype(str).str.strip()
        keep = pt.isin(want) if want is not None else np.ones(len(d), bool)
        d, pt = d[keep], pt[keep]
        parts.append(pd.DataFrame({"date": _delivery(d["DeliveryDate"]), "he": hour_ending(d["HourEnding"]),
                                   "point": pt, "price": pd.to_numeric(d["SettlementPointPrice"], errors="coerce"),
                                   "posted": pub}))
    if not parts:
        return pd.DataFrame(columns=["date", "he", "point", "price", "posted"])
    return _newest(pd.concat(parts, ignore_index=True).dropna(subset=["price"]), ["date", "he", "point"])


def _yearly_one(p: Path) -> pd.DataFrame:
    """One NP4-180-ER yearly workbook (zip of an xlsx, a sheet per month), cached as parquet under WORK by name, size
    and modification time (parsing the workbooks is the slow part)."""
    st = p.stat()
    cache = WORK / "tables" / "yearly" / f"{p.stem}-{st.st_size}-{st.st_mtime_ns}.parquet"
    if cache.is_file():
        try:
            return pd.read_parquet(cache)
        except (OSError, ValueError):
            pass  # unreadable: parse again
    with zipfile.ZipFile(p) as z:
        name = next(n for n in z.namelist() if n.lower().endswith((".xlsx", ".xls")))
        sheets = pd.read_excel(io.BytesIO(z.read(name)), sheet_name=None, engine="calamine", dtype=str)
    rows = []
    for df in sheets.values():
        df.columns = [str(c).strip() for c in df.columns]
        if not {"Delivery Date", "Hour Ending", "Settlement Point", "Settlement Point Price"} <= set(df.columns):
            continue
        df = _not_repeated(df)
        rows.append(pd.DataFrame({"date": _delivery(df["Delivery Date"]), "he": hour_ending(df["Hour Ending"]),
                                  "point": df["Settlement Point"].astype(str).str.strip(),
                                  "price": pd.to_numeric(df["Settlement Point Price"], errors="coerce")}))
    out = pd.concat(rows, ignore_index=True).dropna(subset=["price"]) if rows else pd.DataFrame(
        columns=["date", "he", "point", "price"])
    cache.parent.mkdir(parents=True, exist_ok=True)
    tmp = cache.with_name(f".{cache.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    out.to_parquet(tmp, index=False)
    os.replace(tmp, cache)
    return out


def dam_hub_prices(points) -> pd.DataFrame:
    """DAM prices of `points` (hubs and load zones): the yearly workbooks, then the daily files for every day they do
    not cover (a daily file's value wins where both have one: it is the later posting). date, he, point, price."""
    want = list(points)
    parts = []
    for p in files("dam_spp_yearly"):
        try:
            y = _yearly_one(p)
        except (zipfile.BadZipFile, StopIteration, ValueError, OSError) as e:
            log.warning("%s: skipped (%s)", p.name, e)
            continue
        parts.append(y[y.point.isin(want)].assign(posted=""))
    daily = dam_spp_daily(want)
    if len(daily):
        parts.append(daily.assign(posted="~" + daily.posted.fillna("")))  # sorts after every yearly row
    if not parts:
        return pd.DataFrame(columns=["date", "he", "point", "price"])
    out = _newest(pd.concat(parts, ignore_index=True), ["date", "he", "point"])
    return out[["date", "he", "point", "price"]]


def henry_hub() -> pd.DataFrame | None:
    """EIA's daily Henry Hub spot from your own `RNGWHHDd.xls`: date, hh. None without the file."""
    fs = files("henry_hub")
    if not fs:
        return None
    x = pd.read_excel(fs[-1], sheet_name="Data 1", skiprows=2, engine="calamine").iloc[:, :2]
    x.columns = ["date", "hh"]
    x["date"] = pd.to_datetime(x["date"], errors="coerce")
    x["hh"] = pd.to_numeric(x["hh"], errors="coerce")
    return x.dropna().sort_values("date").reset_index(drop=True)


def asof_column(family: str, column: str, day, issue: str) -> tuple[np.ndarray, str | None]:
    """A day's 24 hourly values of `column` from the newest file of `family` posted at or before `issue` (ISO, Central)
    that covers the day: an as-of forecast vintage. (NaN array, None) when no such file exists."""
    target = pd.Timestamp(day)
    for p in reversed(files(family)):
        pub = posted(p.name)
        if pub is None or pub > issue:
            continue
        try:
            d = _not_repeated(read_table(p))
        except (zipfile.BadZipFile, ValueError, OSError):
            continue
        dcol = "DELIVERY_DATE" if "DELIVERY_DATE" in d else "DeliveryDate"
        hcol = "HOUR_ENDING" if "HOUR_ENDING" in d else "HourEnding"
        if column not in d or dcol not in d:
            continue
        d = d[_delivery(d[dcol]) == target]
        if not len(d):
            continue
        out = np.full(24, np.nan)
        he = hour_ending(d[hcol]).to_numpy()
        ok = (he >= 1) & (he <= 24)
        out[he[ok] - 1] = pd.to_numeric(d[column], errors="coerce").to_numpy()[ok]
        return out, pub
    return np.full(24, np.nan), None


def eia_hours(utc_end: pd.Series) -> tuple[pd.Series, pd.Series, np.ndarray]:
    """(Central date, hour ending, keep) of EIA-930 rows from `UTC Time at End of Hour`. `keep` is False on the
    fall-back day's repeated hour, which this package drops everywhere (ERCOT's DSTFlag "Y")."""
    end = pd.to_datetime(utc_end, format="%m/%d/%Y %I:%M:%S %p")
    begin = (end - pd.Timedelta(hours=1)).dt.tz_localize("UTC").dt.tz_convert(CPT).dt.tz_localize(None)
    date, he = begin.dt.normalize(), begin.dt.hour + 1
    keep = ~pd.DataFrame({"d": date, "h": he}).duplicated(keep="first").to_numpy()
    return date, he, keep


def load_forecast() -> pd.DataFrame:
    """ERCOT's day-ahead load forecast as EIA-930 archives it (`Demand Forecast (MW)`, balancing authority ERCO):
    date, he, mw. Copies of one file name are vintages of the same file: only the newest (by modification time) is
    read, and where two files cover an hour the newer one wins."""
    newest: dict[str, Path] = {}
    for f in files("eia930"):
        if f.name not in newest or f.stat().st_mtime_ns > newest[f.name].stat().st_mtime_ns:
            newest[f.name] = f
    parts = []
    for i, f in enumerate(sorted(newest.values(), key=lambda p: p.stat().st_mtime_ns)):
        x = pd.read_csv(f, usecols=["Balancing Authority", "UTC Time at End of Hour", "Demand Forecast (MW)"],
                        low_memory=False, dtype=str)
        x = x[x["Balancing Authority"].str.strip() == "ERCO"]
        v = pd.to_numeric(x["Demand Forecast (MW)"].str.replace(",", ""), errors="coerce")
        date, he, keep = eia_hours(x["UTC Time at End of Hour"])
        parts.append(pd.DataFrame({"date": date, "he": he, "mw": v, "posted": f"{f.stat().st_mtime_ns:020d}{i:06d}"})[keep])
    if not parts:
        return pd.DataFrame(columns=["date", "he", "mw"])
    out = _newest(pd.concat(parts, ignore_index=True).dropna(subset=["mw"]), ["date", "he"])
    return out[["date", "he", "mw"]]


__all__ = ["FAMILIES", "Family", "WORK", "NOTICE", "TERMS_NOTE", "roots", "index", "files", "describe", "posted",
           "read_table", "hour_ending", "dam_lambda", "dam_spp_daily", "dam_hub_prices", "henry_hub", "load_forecast", "eia_hours",
           "asof_column"]
