"""P1: the model's prices against an ISO's published prices, on the user's machine only.

Both files are the user's own: the published prices they downloaded under the ISO's terms, and a map from each
published location (a hub or zone) to the model buses that stand for it. Nothing from either file is shipped, and a
verification that holds a P1 result is marked `local_only: true`, `publishable: false` (`schema.validate` refuses one
that is not).

- **Prices** (CSV): `location`, `lmp` ($/MWh), `hour` (the UTC end of the hour, ISO 8601) and optionally `congestion`
  (the published congestion component). Several rows for one location in one hour are averaged. A file without
  `hour`, or with a row whose hour does not parse, is refused: a price cannot be matched to a solved hour without it.
- **Map** (CSV): `location` and `bus`, one row per model bus (a bus's external number or its exact name); a location
  with several buses is priced at their mean LMP.

The bar (`schema.P1_BAR`): at least 24 hours compared, the Pearson correlation of model and published location
prices over every compared location-hour at least 0.70, and congestion-sign agreement at least 0.70 (model congestion
= location LMP − that hour's reference price λ; location-hours whose published congestion is under `min_congestion` in
size are left out of the sign test). Each solved hour is one `solves` entry, and the bar counts distinct hours: a
second entry for an hour already solved adds nothing. `markets verify` solves one hour, so until it solves a series P1
can show the figures of that hour but cannot pass, and says so.
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
from chatlmp.model.case import Case

from .schema import P1_BAR, check

MIN_CONGESTION = 0.5  # $/MWh: smaller published congestion is noise for the sign test
LOCAL_ONLY = ("computed on this machine from files the user supplied; published prices and figures derived from "
              "them are never shipped")


def _csv(path: str | Path, need: tuple[str, ...]) -> pd.DataFrame:
    df = pd.read_csv(path, comment="#", skipinitialspace=True)
    df.columns = [str(c).strip().lower() for c in df.columns]
    miss = [c for c in need if c not in df.columns]
    if miss:
        raise ValueError(f"{Path(path).name}: needs the column(s) {', '.join(miss)} (has {', '.join(df.columns)})")
    return df


def read_published(path: str | Path) -> pd.DataFrame:
    """location, hour (UTC end of hour, `%Y-%m-%dT%H:%MZ`), lmp and (when given) congestion, one row per location and
    hour. A ValueError when the file has no `hour` column or a row whose hour does not parse."""
    df = _csv(path, ("location", "lmp", "hour"))
    df["location"] = df["location"].astype(str).str.strip()
    cols = ["lmp"] + (["congestion"] if "congestion" in df.columns else [])
    for c in cols:
        df[c] = pd.to_numeric(df[c], errors="coerce")
    hours = pd.to_datetime(df["hour"], utc=True, errors="coerce")
    if hours.isna().any():
        bad = df.loc[hours.isna(), "hour"].astype(str).iloc[0]
        raise ValueError(f"{Path(path).name}: {int(hours.isna().sum())} row(s) with an hour that does not parse "
                         f"(first {bad!r}); give each row's UTC end of hour, e.g. 2026-07-15T20:00Z")
    df["hour"] = hours.dt.strftime("%Y-%m-%dT%H:%MZ")
    return df.groupby(["location", "hour"], sort=True)[cols].mean().reset_index()


def read_location_map(path: str | Path) -> pd.DataFrame:
    df = _csv(path, ("location", "bus"))
    df["location"] = df["location"].astype(str).str.strip()
    df["bus"] = df["bus"].astype(str).str.strip()
    return df[["location", "bus"]]


def _bus_rows(case: Case, refs: pd.Series) -> dict[str, int]:
    """Each map entry's bus row: an external bus number, else an exact bus name; unknown entries are left out."""
    by_num = {str(int(b)): i for i, b in enumerate(case.bus[:, 0])}
    by_name = {}
    for i, n in enumerate(case.bus_names):
        by_name.setdefault(str(n), i)
    out = {}
    for r in refs.unique():
        i = by_num.get(r, by_name.get(r))
        if i is not None:
            out[r] = i
    return out


def p1(case: Case, solves: list[tuple[str | None, np.ndarray, float]], published: pd.DataFrame,
       location_map: pd.DataFrame, min_congestion: float = MIN_CONGESTION, source: str = "") -> dict:
    """The P1 entry over the solved hours `solves` [(hour, LMP per bus, λ)]: `pass` or `fail` against `P1_BAR` once at
    least 24 distinct hours are compared, else `not_measured` with the compared hours' figures. A solve with no hour,
    or for an hour already counted, is left out (`solves_left_out`), so repeating one hour never fills the bar."""
    rows = _bus_rows(case, location_map["bus"])
    m = location_map.assign(row=location_map["bus"].map(rows)).dropna(subset=["row"])
    pairs, seen, left_out = [], set(), 0
    for hour, lmp, lam in solves:
        if hour is None or hour in seen:
            left_out += 1
            continue
        seen.add(hour)
        mm = m.assign(price=lmp[m["row"].astype(int).to_numpy()])
        model = mm[np.isfinite(mm["price"])].groupby("location")["price"].mean()
        pub = published[published["hour"] == hour]
        both = pub.set_index("location").join(model.rename("model"), how="inner").dropna(subset=["lmp", "model"])
        if len(both) >= 3:
            pairs.append(both.assign(lam=float(lam), solved_hour=hour))
    figs = {"locations_published": int(published["location"].nunique()),
            "map_entries_unknown": int(location_map["bus"].nunique() - len(rows)),
            "hours_solved": len(seen), "hours_compared": len(pairs), "solves_left_out": left_out,
            "bar": dict(P1_BAR), "local_only": True, "note": LOCAL_ONLY}
    if not pairs:
        return check("P1", "not_measured", figures=figs, source=source,
                     reason="fewer than three published locations map to model buses in any solved hour the price "
                            "file holds")
    allp = pd.concat(pairs)
    figs["location_hours"] = int(len(allp))
    corr = (float(np.corrcoef(allp["lmp"], allp["model"])[0, 1])
            if allp["lmp"].std() > 0 and allp["model"].std() > 0 else None)
    figs["price_correlation"] = None if corr is None else round(corr, 4)
    figs["mean_abs_error"] = round(float(np.mean(np.abs(allp["model"] - allp["lmp"]))), 4)
    sign = None
    if "congestion" in allp.columns:
        c = allp.dropna(subset=["congestion"])
        c = c[np.abs(c["congestion"]) >= min_congestion]
        if len(c):
            sign = float((np.sign(c["model"] - c["lam"]) == np.sign(c["congestion"])).mean())
        figs["congestion_location_hours"] = int(len(c))
    figs["congestion_sign_agreement"] = None if sign is None else round(sign, 4)
    if len(pairs) < P1_BAR["hours"]:
        return check("P1", "not_measured", figures=figs, source=source,
                     reason=f"{len(pairs)} hour(s) compared: the bar needs at least {P1_BAR['hours']}, and this run "
                            "solves one hour (a series of hours is not built yet)")
    short = []
    if corr is None or corr < P1_BAR["correlation"]:
        short.append(f"price correlation {figs['price_correlation']} below {P1_BAR['correlation']}")
    if sign is None or sign < P1_BAR["sign_agreement"]:
        short.append(f"congestion-sign agreement {figs['congestion_sign_agreement']} below {P1_BAR['sign_agreement']}")
    return check("P1", "fail" if short else "pass", corr, figs, reason="; ".join(short), source=source)


__all__ = ["read_published", "read_location_map", "p1", "MIN_CONGESTION", "LOCAL_ONLY"]
