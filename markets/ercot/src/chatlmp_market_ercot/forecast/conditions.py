"""As-of system conditions for each operating day and hour: the features the constraint layer conditions on, from
your own report files.

For operating day T the issue time is 09:00 Central on T−1, and every value is the newest one public by then:

| Feature | Primary source (vintage at or before the issue) | Fallback when you have no such vintage |
|---|---|---|
| system load forecast | EIA-930 ERCO day-ahead forecast (the price layer's input) | NP3-561-CD SystemTotal, put on EIA-930's level over the days before that have both (`lf_scale`) |
| forecast-zone loads (N/S/W/H) | NP3-560-CD forecast-zone forecast | system forecast × zone shares of T−2 (NP6-346-CD actuals) |
| wind, solar | NP4-742-CD STWPF, NP4-745-CD STPPF (system) | EIA-930 ERCO wind and solar generation on T−2 |
| outage capacity | NP3-233-CD aggregate resource outages by zone | none (NaN, imputed by the model) |
| gas | Henry Hub (your file), trade dates at least 8 days before T−1 | — |

ERCOT keeps these vintages online for about 8 days, so the fallbacks carry most of a history unless you kept every
file; `src` says which source every day used.
"""
from __future__ import annotations

import datetime as dt
import zipfile
from functools import lru_cache

import numpy as np
import pandas as pd

from .. import reports
from .tables import fill_spring_he3, hours_in_day, load_market

ISSUE_HOUR = 9
FZONES = ["North", "South", "West", "Houston"]
OUT_ZONES = ["North", "South", "West", "Houston"]
COLUMNS = (["lf"] + [f"lf_{z.lower()}" for z in FZONES] + ["wind", "solar", "net_load", "outage", "outage_irr"]
           + [f"outage_{z.lower()}" for z in OUT_ZONES] + ["gas"])
# the regional reports only (NP4-742-CD, NP4-745-CD): one vintage series per product
REGIONAL = {"wind": r"GEONP4742", "solar": r"GEONP4745"}


def issue_time(target: dt.date) -> dt.datetime:
    return dt.datetime.combine(target - dt.timedelta(days=1), dt.time(ISSUE_HOUR))


def _he(v) -> np.ndarray:
    return pd.Series(v).astype(str).str.strip().str.split(":").str[0].astype(int).to_numpy()


def _family_files(family: str, token: str | None = None) -> tuple:
    import re

    return tuple(p for p in reports.files(family) if token is None or re.search(token, p.name))


@lru_cache(maxsize=16)
def _vintages(files: tuple, date_col: str, he_col: str) -> list[tuple[str, pd.DataFrame]]:
    """[(posted, frame with date/he columns)] for every file, oldest first (the file list is the cache key, so new
    downloads are read)."""
    out = []
    for f in files:
        pub = reports.posted(f.name)
        try:
            d = reports.read_table(f)
        except (zipfile.BadZipFile, ValueError, OSError):
            continue
        if pub is None or date_col not in d:
            continue
        if "DSTFlag" in d:
            d = d[d["DSTFlag"].astype(str).str.strip().str.upper() != "Y"]
        d = d.assign(date=pd.to_datetime(d[date_col].str.strip(), format="%m/%d/%Y").dt.date, he=_he(d[he_col]))
        for c in d.columns:
            if c not in ("date", "he", date_col, he_col, "DSTFlag"):
                d[c] = pd.to_numeric(d[c], errors="coerce")
        out.append((pub, d[d.he.between(1, 24)]))
    out.sort(key=lambda x: x[0])
    return out


def vintage_day(family: str, date_col: str, he_col: str, target: dt.date, issued: dt.datetime | None,
                cols: list[str], token: str | None = None) -> tuple[np.ndarray, str] | None:
    """(24 × len(cols) values for `target`, posting time) from the newest file posted at or before `issued` (None:
    newest) that covers every hour of the day. The spring-forward day's missing hour is interpolated."""
    vs = _vintages(_family_files(family, token), date_col, he_col)
    lim = issued.isoformat() if issued else None
    need = min(hours_in_day(target), 24)
    for pub, d in reversed(vs):
        if lim and pub > lim:
            continue
        g = d[d.date == target]
        if g.he.nunique() < need or not all(c in g for c in cols):
            continue
        g = g.drop_duplicates("he", keep="last").set_index("he").reindex(range(1, 25))[cols].astype(float)
        return g.interpolate(limit_direction="both").to_numpy(float), pub
    return None


@lru_cache(maxsize=2)
def _zone_actuals(files: tuple) -> pd.DataFrame:
    """NP6-346-CD actual load by forecast zone (posted the next morning), as (date, he) rows."""
    rows = [d[["date", "he", "NORTH", "SOUTH", "WEST", "HOUSTON", "TOTAL"]]
            for _, d in _vintages(files, "OperDay", "HourEnding")]
    if not rows:
        return pd.DataFrame(columns=["date", "he", "NORTH", "SOUTH", "WEST", "HOUSTON", "TOTAL"]).set_index(["date", "he"])
    return pd.concat(rows).drop_duplicates(["date", "he"], keep="last").set_index(["date", "he"]).sort_index()


def _mw(x: pd.DataFrame, cols: list[str]) -> pd.Series:
    """The sum of EIA-930 MW columns per row; a row with every column blank is unknown (NaN), never 0 MW."""
    if not cols:
        return pd.Series(np.nan, index=x.index)
    v = pd.concat([pd.to_numeric(x[c].astype(str).str.replace(",", ""), errors="coerce") for c in cols], axis=1)
    return v.sum(axis=1, min_count=1)


@lru_cache(maxsize=2)
def _eia_renewables(files: tuple, year: int) -> pd.DataFrame:
    """EIA-930 ERCO hourly wind and solar generation from the newest copy of this and last year's BALANCE files."""
    newest: dict = {}
    for f in files:
        if str(year) not in f.name and str(year - 1) not in f.name:
            continue
        if f.name not in newest or f.stat().st_mtime_ns > newest[f.name].stat().st_mtime_ns:
            newest[f.name] = f
    out = []
    for i, f in enumerate(sorted(newest.values(), key=lambda p: p.stat().st_mtime_ns)):
        head = pd.read_csv(f, nrows=0).columns
        wind = [c for c in head if c.startswith("Net Generation (MW) from Wind") and "Imputed" not in c and "Adjusted" not in c]
        sun = [c for c in head if c.startswith("Net Generation (MW) from Solar") and "Imputed" not in c and "Adjusted" not in c]
        x = pd.read_csv(f, usecols=["Balancing Authority", "UTC Time at End of Hour"] + wind + sun, low_memory=False,
                        dtype=str)
        x = x[x["Balancing Authority"].str.strip() == "ERCO"]
        date, he, keep = reports.eia_hours(x["UTC Time at End of Hour"])
        out.append(pd.DataFrame({"date": date.dt.date, "he": he, "wind": _mw(x, wind), "solar": _mw(x, sun),
                                 "order": i})[keep])
    if not out:
        return pd.DataFrame(columns=["date", "he", "wind", "solar"]).set_index(["date", "he"])
    d = pd.concat(out, ignore_index=True).sort_values("order", kind="stable").drop_duplicates(["date", "he"], keep="last")
    d = fill_spring_he3(d.drop(columns="order").sort_values(["date", "he"]).reset_index(drop=True), ["wind", "solar"])
    d = d.set_index(["date", "he"])
    return d[(d.wind > 0) | (d.solar > 0)]


def _lookup(table: pd.DataFrame, day: dt.date, cols: list[str]) -> np.ndarray | None:
    try:
        g = table.loc[day]
    except KeyError:
        return None
    if len(g) < 23:
        return None
    g = g.reindex(range(1, 25)).interpolate(limit_direction="both")
    return g[cols].to_numpy(float)


SCALE_DAYS = 14  # the days before the target over which NP3-561-CD is put on EIA-930's level


def lf_scale(target: dt.date, issued: dt.datetime, m=None) -> tuple[float, str]:
    """The factor that puts ERCOT's NP3-561-CD SystemTotal on EIA-930's level: Σ EIA-930 forecast / Σ NP3-561-CD
    SystemTotal (each day's vintage as of that day's own issue) over the days in the `SCALE_DAYS` before `target` that
    have both, from your own files. 1.0, said so, when no day has both."""
    m = m or load_market()
    num = den = 0.0
    for k in range(1, SCALE_DAYS + 1):
        d = target - dt.timedelta(days=k)
        i = m.index(d)
        if not (i < len(m.days) and m.days[i] == np.datetime64(d) and np.isfinite(m.lf[i]).all()):
            continue
        v = vintage_day("lf_weather", "DeliveryDate", "HourEnding", d, min(issue_time(d), issued), ["SystemTotal"])
        if v is None or not np.isfinite(v[0]).all():
            continue
        num += float(m.lf[i].sum())
        den += float(v[0][:, 0].sum())
    if den <= 0:
        return 1.0, "(not rescaled: no earlier day with both)"
    return num / den, f"(x{num / den:.4f} to EIA-930's level)"


def day_conditions(target: dt.date, issued: dt.datetime | None = None, lf_override: np.ndarray | None = None) -> dict:
    """24-hour as-of conditions for one operating day (default issue: 09:00 on T−1)."""
    issued = issued or issue_time(target)
    m = load_market()
    i = m.index(target)
    out: dict[str, np.ndarray] = {}
    src: dict[str, str] = {}
    lf = lf_override
    if lf is None and i < len(m.days) and m.days[i] == np.datetime64(target) and np.isfinite(m.lf[i]).all():
        lf, src["lf"] = m.lf[i].astype(float), "eia930"
    if lf is None:
        v = vintage_day("lf_weather", "DeliveryDate", "HourEnding", target, issued, ["SystemTotal"])
        if v is not None:
            scale, how = lf_scale(target, issued, m)
            lf, src["lf"] = v[0][:, 0] * scale, f"np3561@{v[1]} {how}"
    if lf is None:
        lf, src["lf"] = np.full(24, np.nan), "missing"
    src.setdefault("lf", "given")
    out["lf"] = lf
    v = vintage_day("lf_zone", "DeliveryDate", "HourEnding", target, issued, FZONES + ["SystemTotal"])
    if v is not None:
        share = v[0][:, :4] / v[0][:, 4:5]
        src["zones"] = f"np3560@{v[1]}"
    else:
        za = _zone_actuals(_family_files("load_zone_actual"))
        a = _lookup(za, target - dt.timedelta(days=2), ["NORTH", "SOUTH", "WEST", "HOUSTON", "TOTAL"])
        if a is not None:
            share, src["zones"] = a[:, :4] / a[:, 4:5], "share(T-2 actual)"
        else:
            share, src["zones"] = np.full((24, 4), np.nan), "missing"
    for j, z in enumerate(FZONES):
        out[f"lf_{z.lower()}"] = lf * share[:, j]
    ren = None
    for key, col in (("wind", "STWPF_SYSTEM_WIDE"), ("solar", "STPPF_SYSTEM_WIDE")):
        v = vintage_day(key, "DELIVERY_DATE", "HOUR_ENDING", target, issued, [col], token=REGIONAL[key])
        if v is not None:
            out[key], src[key] = v[0][:, 0], f"{col.split('_')[0].lower()}@{v[1]}"
            continue
        if ren is None:
            ren = _eia_renewables(_family_files("eia930"), dt.date.today().year)
        a = _lookup(ren, target - dt.timedelta(days=2), [key])
        out[key], src[key] = (a[:, 0], "eia930(T-2 actual)") if a is not None else (np.full(24, np.nan), "missing")
    out["net_load"] = out["lf"] - out["wind"] - out["solar"]
    oc = [f"TotalResourceMWZone{z}" for z in OUT_ZONES] + [f"TotalIRRMWZone{z}" for z in OUT_ZONES]
    v = vintage_day("outages", "Date", "HourEnding", target, issued, oc)
    if v is not None:
        out["outage"] = v[0][:, :4].sum(1)
        out["outage_irr"] = v[0][:, 4:].sum(1)
        for j, z in enumerate(OUT_ZONES):
            out[f"outage_{z.lower()}"] = v[0][:, j]
        src["outage"] = f"np3233@{v[1]}"
    else:
        for c in ["outage", "outage_irr"] + [f"outage_{z.lower()}" for z in OUT_ZONES]:
            out[c] = np.full(24, np.nan)
        src["outage"] = "missing"
    g = m.gas[i] if m.gas is not None and i < len(m.gas) else np.nan
    out["gas"] = np.full(24, float(g))
    return {"values": np.column_stack([out[c] for c in COLUMNS]), "src": src, "issued": issued.isoformat()}


def table(days: list[dt.date]) -> tuple[np.ndarray, list[dict]]:
    """(len(days), 24, len(COLUMNS)) conditions and the per-day source notes."""
    vals, srcs = [], []
    for d in days:
        c = day_conditions(d)
        vals.append(c["values"])
        srcs.append({"date": str(d), **c["src"]})
    return np.stack(vals) if vals else np.zeros((0, 24, len(COLUMNS))), srcs
