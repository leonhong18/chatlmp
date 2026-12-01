"""P1 for ERCOT, on the user's machine: the case's DC-OPF prices against ERCOT's published hub prices for the same hour,
from public price reports the user downloaded (nothing is fetched).

Files read (any mix):

- **DAM Settlement Point Prices** (NP4-190-CD): CSV, or the zip ERCOT serves it in, with `DeliveryDate`,
  `HourEnding`, `SettlementPoint`, `SettlementPointPrice` and `DSTFlag`;
- **Historical DAM Load Zone and Hub Prices** (NP4-180-ER): the yearly workbook, sheets with `Delivery Date`,
  `Hour Ending`, `Settlement Point` and `Settlement Point Price`.

Every price is read with its delivery date and hour ending: a table without those columns is no price table, and a
row whose date or hour does not parse refuses the file by name. One price is kept per point and hour.

The comparison is this package's own approximation. ERCOT's trading hubs are averages over 345 kV buses of their
regions; the case's are the mean DC-OPF price of its 345 kV buses in `HUB_REGIONS`, drawn here by distance from a
centre or by a lon/lat box. Reported whatever the result: the correlation of model and published prices over the hubs,
whether each hub's spread to HB_NORTH has the same sign (congestion direction), the mean absolute difference, and the
distinct hours compared (`hours_compared`, as the shared bar counts them: the case's one hour at most).

ERCOT's website Terms of Use (https://www.ercot.com/help/terms, item 5, quoted in the repository's THIRD_PARTY.md)
allow raw data from the public website to be used, reproduced and redistributed in compilations, charts and analyses,
and say ERCOT does not guarantee their accuracy; read the current terms before publishing any figure. The shared verification schema marks a
document with a P1 result `publishable: false`, so publishing is a separate, deliberate step.
"""
from __future__ import annotations

import io
import math
import zipfile
from pathlib import Path

import numpy as np
import pandas as pd

HUBS = ("HB_HOUSTON", "HB_NORTH", "HB_SOUTH", "HB_WEST", "HB_PAN")
REFERENCE = "HB_NORTH"
# (kind, parameters): "near" = within km of (lon, lat); "box" = lon/lat bounds (west, south, east, north)
HUB_REGIONS = {
    "HB_HOUSTON": ("near", (-95.37, 29.76, 100.0)),
    "HB_NORTH": ("near", (-97.04, 32.90, 120.0)),
    "HB_SOUTH": ("near", (-98.20, 27.80, 250.0)),
    "HB_WEST": ("box", (-106.7, 29.0, -100.0, 33.6)),
    "HB_PAN": ("box", (-103.1, 33.6, -99.5, 36.6)),
}
CITATION = ("ERCOT public reports (NP4-190-CD / NP4-180-ER), downloaded by the user. ERCOT's website Terms of Use (item 5) "
            "allow raw data in compilations, charts and analyses, and ERCOT does not guarantee their accuracy; check the "
            "current terms before publishing")


def _frame(df: pd.DataFrame) -> pd.DataFrame | None:
    """date, he, point, price from one table in either layout, or None when it is neither."""
    cols = {c.strip(): c for c in df.columns.astype(str)}
    if {"DeliveryDate", "HourEnding", "SettlementPoint", "SettlementPointPrice"} <= set(cols):
        d = df.rename(columns={v: k for k, v in cols.items()})
        if "DSTFlag" in d:
            d = d[d["DSTFlag"].astype(str).str.strip().str.upper() != "Y"]
        date, he, point, price = d["DeliveryDate"], d["HourEnding"], d["SettlementPoint"], d["SettlementPointPrice"]
    elif {"Delivery Date", "Hour Ending", "Settlement Point", "Settlement Point Price"} <= set(cols):
        d = df.rename(columns={v: k for k, v in cols.items()})
        if "Repeated Hour Flag" in d:
            d = d[d["Repeated Hour Flag"].astype(str).str.strip().str.upper() != "Y"]
        date, he, point, price = d["Delivery Date"], d["Hour Ending"], d["Settlement Point"], d["Settlement Point Price"]
    else:
        return None
    return pd.DataFrame({"date": pd.to_datetime(date.astype(str).str.strip(), format="%m/%d/%Y").dt.date,
                         "he": he.astype(str).str.strip().str.split(":").str[0].astype(int),
                         "point": point.astype(str).str.strip(), "price": pd.to_numeric(price, errors="coerce")})


def _tables(p: Path) -> list[pd.DataFrame]:
    tables = []
    if p.suffix.lower() == ".zip":
        with zipfile.ZipFile(p) as z:
            for n in z.namelist():
                if n.lower().endswith(".csv"):
                    tables.append(pd.read_csv(io.BytesIO(z.read(n)), dtype=str))
                elif n.lower().endswith(".xlsx"):
                    tables += list(pd.read_excel(io.BytesIO(z.read(n)), sheet_name=None, engine="calamine",
                                                 dtype=str).values())
    elif p.suffix.lower() == ".csv":
        tables.append(pd.read_csv(p, dtype=str))
    elif p.suffix.lower() in (".xlsx", ".xls"):
        tables += list(pd.read_excel(p, sheet_name=None, engine="calamine", dtype=str).values())
    return tables


def read_published(paths) -> pd.DataFrame:
    """The settlement point prices in the user's files: date, he (hour ending), point, price. A file that is missing or
    cannot be read as one of ERCOT's price reports is refused with its name and why (a ValueError, or
    FileNotFoundError when it is not there)."""
    frames = []
    for p in [Path(x) for x in (paths if isinstance(paths, (list, tuple)) else [paths])]:
        if not p.is_file():
            raise FileNotFoundError(f"{p.name}: no such file")
        if p.suffix.lower() not in (".zip", ".csv", ".xlsx", ".xls"):
            raise ValueError(f"{p.name}: expected an ERCOT price report as .csv, .zip or .xlsx")
        try:
            got = [f for f in (_frame(t) for t in _tables(p)) if f is not None]
        except Exception as e:  # noqa: BLE001: a damaged zip, a text encoding, a date format: name the file and why
            raise ValueError(f"{p.name}: could not be read as an ERCOT DAM price report ({type(e).__name__}: {e})") \
                from e
        if not got:
            raise ValueError(f"{p.name}: no settlement point price table (NP4-190-CD or NP4-180-ER layout) in it")
        frames += got
    out = pd.concat(frames, ignore_index=True).dropna(subset=["price"])
    return out.drop_duplicates(["date", "he", "point"], keep="last").reset_index(drop=True)


def region_mask(name: str, lon: np.ndarray, lat: np.ndarray) -> np.ndarray:
    kind, p = HUB_REGIONS[name]
    if kind == "near":
        x0, y0, km = p
        d = np.hypot((lon - x0) * math.cos(math.radians(y0)), lat - y0) * 111.2
        return d <= km
    w, s, e, n = p
    return (lon >= w) & (lon <= e) & (lat >= s) & (lat <= n)


def p1(lmp: np.ndarray, kv: np.ndarray, lon: np.ndarray, lat: np.ndarray, published: pd.DataFrame, day,
       hour_ending: int) -> dict:
    """The P1 figures for the hour: model and published price per hub, their correlation, spread signs, the mean
    absolute difference. A hub with no model bus or no published price is left out (and named)."""
    import datetime as dt

    d = dt.date.fromisoformat(str(day))
    pub = published[(published.date == d) & (published.he == int(hour_ending))].set_index("point")["price"]
    rows, skipped = {}, {}
    hv = kv >= 300.0
    for h in HUBS:
        m = hv & region_mask(h, lon, lat) & np.isfinite(lmp)
        if not m.any():
            skipped[h] = "no 345 kV bus of the case in its region"
        elif h not in pub.index:
            skipped[h] = "not in the published file for the hour"
        else:
            rows[h] = {"model": round(float(lmp[m].mean()), 2), "published": round(float(pub[h]), 2),
                       "buses": int(m.sum())}
    out = {"hour": f"{d.isoformat()} HE{int(hour_ending)}", "hubs": rows, "skipped": skipped, "source": CITATION,
           "method": "case hub = mean DC-OPF price of its 345 kV buses in the hub's region (HUB_REGIONS: this "
                     "package's approximation of ERCOT's hub definitions)",
           "hours_in_files": int(published[["date", "he"]].drop_duplicates().shape[0]), "hours_compared": 0}
    if len(rows) >= 2:
        mod = np.array([r["model"] for r in rows.values()])
        pubv = np.array([r["published"] for r in rows.values()])
        out["mean_abs_diff"] = round(float(np.abs(mod - pubv).mean()), 2)
        out["correlation"] = (round(float(np.corrcoef(mod, pubv)[0, 1]), 3)
                              if len(rows) >= 3 and mod.std() > 0 and pubv.std() > 0 else None)
        # distinct hours compared, as the shared bar counts them: the case's one hour, once it has a correlation (the
        # reader keeps one price per point and hour, so a repeated row never adds an hour)
        out["hours_compared"] = int(out["correlation"] is not None)
        if REFERENCE in rows:
            ref_m, ref_p = rows[REFERENCE]["model"], rows[REFERENCE]["published"]
            signs = {h: bool(np.sign(r["model"] - ref_m) == np.sign(r["published"] - ref_p))
                     for h, r in rows.items() if h != REFERENCE}
            out["spread_sign_agreement"] = signs
            out["spread_sign_share"] = round(sum(signs.values()) / len(signs), 3) if signs else None
    return out


__all__ = ["read_published", "p1", "HUBS", "HUB_REGIONS", "CITATION"]
