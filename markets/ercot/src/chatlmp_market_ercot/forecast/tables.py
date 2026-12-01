"""Market history for the forecast: your report files into cached tables, loaded as aligned day × hour arrays.

Sources, all read from your own files (`reports`):
- DAM hub and load-zone prices: the NP4-180-ER yearly workbooks (2010 onward) and the NP4-190-CD daily files for the
  days after them;
- DAM System Lambda: NP4-523-CD. ERCOT keeps about a month of it online, so `build()` merges every file into the table
  it built before: the λ history keeps growing after your older files are gone;
- ERCOT's day-ahead load forecast as EIA-930 archives it (public domain);
- optionally EIA's Henry Hub daily spot (`RNGWHHDd.xls`, your own download): without it the ridge has no gas feature.

`build()` writes `<data>/market-ercot/forecast/tables/*.parquet` and `meta.json`.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from .. import reports

TABLES = reports.WORK / "forecast" / "tables"
LAMBDA = "SYSTEM_LAMBDA"
HUBS = ["HB_NORTH", "HB_HOUSTON", "HB_WEST", "HB_SOUTH", "HB_PAN", "HB_BUSAVG", "HB_HUBAVG"]
ZONES = ["LZ_NORTH", "LZ_HOUSTON", "LZ_WEST", "LZ_SOUTH", "LZ_AEN", "LZ_CPS", "LZ_LCRA", "LZ_RAYBN"]
POINTS = HUBS + ZONES
SPREADS = [("HB_WEST", "HB_NORTH"), ("HB_HOUSTON", "HB_NORTH"), ("HB_SOUTH", "HB_NORTH"), ("HB_PAN", "HB_NORTH")]
RTC_B = np.datetime64("2025-12-05")  # real-time co-optimization plus batteries went live


def available() -> tuple[bool, str]:
    if (TABLES / "dam_spp.parquet").exists():
        return True, ""
    if not (reports.files("dam_spp_yearly") or reports.files("dam_spp")):
        return False, ("no DAM price files (NP4-180-ER 'DAMLZHBSPP_<year>.zip' or NP4-190-CD) under "
                       + ", ".join(str(r) for r in reports.roots()))
    return False, "forecast tables not built: run `python -m chatlmp_market_ercot.forecast build`"


def hours_in_day(day: dt.date) -> int:
    """Hours in a Central operating day: 23 on the spring-forward day, 25 on the fall-back day, else 24."""
    a, b = (pd.Timestamp(d).tz_localize(reports.CPT) for d in (day, day + dt.timedelta(days=1)))
    return int((b - a) / pd.Timedelta(hours=1))


def fill_spring_he3(d: pd.DataFrame, cols: list[str]) -> pd.DataFrame:
    """Add hour ending 3 to each spring-forward day as the mean of HE2 and HE4, so the day keeps 24 slots (a NaN hour
    would drop the whole day's daily features)."""
    add = []
    for x in sorted(set(d["date"])):
        if hours_in_day(pd.Timestamp(x).date()) != 23:
            continue
        g = d[d["date"] == x].set_index("he")
        if 3 in g.index or not {2, 4} <= set(g.index):
            continue
        add.append({"date": x, "he": 3, **{c: (g.at[2, c] + g.at[4, c]) / 2 for c in cols}})
    if not add:
        return d
    return pd.concat([d, pd.DataFrame(add)], ignore_index=True).sort_values(["date", "he"]).reset_index(drop=True)


def _write(df: pd.DataFrame, name: str) -> None:
    import os

    p = TABLES / name
    tmp = p.with_name(f".{name}.{os.getpid()}.tmp")
    df.to_parquet(tmp, index=False)
    os.replace(tmp, p)


def build(verbose: bool = True) -> dict:
    """Parse your files into `TABLES`. Returns the meta written to meta.json."""
    def say(*a):
        if verbose:
            print(*a, flush=True)

    TABLES.mkdir(parents=True, exist_ok=True)
    dam = reports.dam_hub_prices(POINTS)
    if not len(dam):
        raise FileNotFoundError(available()[1])
    dam = dam.sort_values(["date", "he", "point"]).reset_index(drop=True)
    _write(dam, "dam_spp.parquet")
    say(f"DAM hub and zone prices: {dam.date.nunique()} days, {dam.date.min().date()} to {dam.date.max().date()}")

    lam = reports.dam_lambda()[["date", "he", "price", "posted"]]
    old = TABLES / "dam_lambda.parquet"
    if old.exists():  # keep history whose files are gone
        prev = pd.read_parquet(old)
        lam = pd.concat([prev, lam], ignore_index=True).drop_duplicates(["date", "he"], keep="last")
    lam = lam.sort_values(["date", "he"]).reset_index(drop=True)
    _write(lam, "dam_lambda.parquet")
    say(f"DAM System Lambda: {lam.date.nunique()} days"
        + (f", {lam.date.min().date()} to {lam.date.max().date()}" if len(lam) else ""))

    lf = reports.load_forecast()
    if len(lf):
        lf = fill_spring_he3(lf.sort_values(["date", "he"]).reset_index(drop=True), ["mw"])
    _write(lf, "load_forecast.parquet")
    say(f"EIA-930 load forecast: {lf.date.nunique()} days" if len(lf) else "EIA-930 load forecast: none")

    gas = reports.henry_hub()
    if gas is not None:
        _write(gas, "gas.parquet")
        say(f"Henry Hub: {len(gas):,} days to {gas.date.max().date()}")
    elif (TABLES / "gas.parquet").exists():
        (TABLES / "gas.parquet").unlink()
    meta = {"built": dt.datetime.now().isoformat(timespec="seconds"),
            "dam": {"first": str(dam.date.min().date()), "last": str(dam.date.max().date())},
            "lambda": {"days": int(lam.date.nunique()), "first": str(lam.date.min().date()) if len(lam) else None,
                       "last": str(lam.date.max().date()) if len(lam) else None,
                       "last_posted": lam.posted.dropna().max() if len(lam) else None},
            "load_forecast": {"first": str(lf.date.min().date()) if len(lf) else None,
                              "last": str(lf.date.max().date()) if len(lf) else None},
            "gas": {"last": str(gas.date.max().date())} if gas is not None else None}
    (TABLES / "meta.json").write_text(json.dumps(meta, indent=1, default=str))
    return meta


# ---- loading -------------------------------------------------------------------------------------------------------
@dataclass
class Market:
    """Day × hour-ending arrays on one daily calendar, plus one extra (empty) day after the last DAM day, so a forecast
    for the next operating day takes the backtest's own code path."""
    days: np.ndarray                 # datetime64[D], continuous
    series: dict[str, np.ndarray]    # (n, 24) $/MWh; NaN where unknown
    observed: dict[str, np.ndarray]  # (n, 24) bool: a published value
    gas: np.ndarray | None           # (n,) Henry Hub as of each target day, or None without your file
    gas_date: np.ndarray | None
    lf: np.ndarray                   # (n, 24) ERCOT's day-ahead load forecast (EIA-930), MW
    meta: dict = field(default_factory=dict)
    fingerprint: str = ""

    def index(self, day) -> int:
        return int(np.searchsorted(self.days, np.datetime64(day, "D")))


def _grid(df: pd.DataFrame, days: np.ndarray, value: str = "price") -> tuple[np.ndarray, np.ndarray]:
    """Pivot (date, he, value) onto the calendar. Gaps inside a day (the spring-forward hour) are filled from the
    neighbouring hours; missing days stay NaN. Returns (values, observed)."""
    out = np.full((len(days), 24), np.nan)
    if len(df):
        d = df.date.values.astype("datetime64[D]")
        i = np.searchsorted(days, d)
        ok = (i < len(days)) & (df.he.values >= 1) & (df.he.values <= 24)
        ok[ok] &= days[i[ok]] == d[ok]
        out[i[ok], df.he.values[ok] - 1] = df[value].values[ok]
    obs = np.isfinite(out)
    for r in np.where(obs.any(1) & ~obs.all(1))[0]:
        x = out[r]
        good = np.isfinite(x)
        out[r] = np.interp(np.arange(24), np.where(good)[0], x[good])
    return out, obs


# EIA posts the daily Henry Hub series about weekly, so the as-of rule takes no trade date later than 8 days before the
# issue day (a weekly posting that runs to the day before it leaves the newest trade date up to 8 days behind).
GAS_LAG_DAYS = 8


def asof_gas(days: np.ndarray, trade_dates: np.ndarray, values: np.ndarray, lag: int = GAS_LAG_DAYS):
    """Henry Hub as known at the 09:00 issue on T−1 for each target day T: the last trade date at least `lag` days
    before the issue day."""
    newest = days - np.timedelta64(1 + lag, "D")
    j = np.searchsorted(trade_dates, newest, side="right") - 1
    gas = np.where(j >= 0, values[np.clip(j, 0, None)], np.nan)
    gas_date = np.where(j >= 0, trade_dates[np.clip(j, 0, None)], np.datetime64("NaT"))
    return gas, gas_date


def _key() -> tuple:
    return tuple((p.name, p.stat().st_mtime_ns) for p in sorted(TABLES.glob("*.parquet")))


_LOADED: dict = {}


def load_market(gas: bool = True) -> Market:
    """The aligned arrays from the built tables (kept until the tables change); `gas=False` leaves Henry Hub out even
    when you have it."""
    ok, why = available()
    if not ok:
        raise FileNotFoundError(why)
    key = (str(TABLES),) + _key() + (("gas", gas),)
    if key in _LOADED:
        return _LOADED[key]
    m = _load(gas, key)
    _LOADED.clear()
    _LOADED[key] = m
    return m


def _load(gas: bool, key: tuple) -> Market:
    dam = pd.read_parquet(TABLES / "dam_spp.parquet")
    lam = pd.read_parquet(TABLES / "dam_lambda.parquet")
    first = dam.date.min().to_datetime64().astype("datetime64[D]")
    last = dam.date.max().to_datetime64().astype("datetime64[D]")
    days = np.arange(first, last + np.timedelta64(2, "D"))  # + the next operating day
    series: dict[str, np.ndarray] = {}
    observed: dict[str, np.ndarray] = {}
    for p, g in dam.groupby("point"):
        series[p], observed[p] = _grid(g, days)
    # Published λ only exists as far back as your files go. Before it the series is spliced with HB_NORTH (the hub
    # closest to λ) so the lag features and the ridge's window exist; only hours with a published λ are ever scored.
    lam_v, lam_obs = _grid(lam, days)
    series[LAMBDA] = np.where(lam_obs, lam_v, series["HB_NORTH"])
    observed[LAMBDA] = lam_obs
    for a, b in SPREADS:
        series[f"{a}-{b}"] = series[a] - series[b]
        observed[f"{a}-{b}"] = observed[a] & observed[b]
    g, gd = None, None
    if gas and (TABLES / "gas.parquet").exists():
        gt = pd.read_parquet(TABLES / "gas.parquet")
        g, gd = asof_gas(days, gt.date.values.astype("datetime64[D]"), gt.hh.values)
    lf_t = pd.read_parquet(TABLES / "load_forecast.parquet").rename(columns={"mw": "price"})
    lf, lf_obs = _grid(lf_t, days)
    lf[~lf_obs.any(1)] = np.nan
    meta = json.loads((TABLES / "meta.json").read_text()) if (TABLES / "meta.json").exists() else {}
    return Market(days, series, observed, g, gd, lf, meta, hashlib.sha1(repr(key).encode()).hexdigest()[:16])
