"""ERCOT's asynchronous ties from public data (DC back-to-back ties, and Laredo's variable-frequency transformer, which
OpenStreetMap tags as a converter too): where they are from OpenStreetMap, what flows on them from EIA-930.

- **Sites.** OpenStreetMap substations whose name or `substation` tag marks a converter (`network.CONVERTER`), merged
  when within `MERGE_M` of each other. A site south of `SOUTH_LAT` faces Mexico (EIA-930's `CEN`); the others face
  SPP (`SWPP`). This package's own rule: ERCOT's ties to Mexico are on the Rio Grande, those to SPP in the north and
  east.
- **Schedule.** EIA-930's interchange of ERCOT (`ERCO`) with each neighbour for the hour (`EIA930_INTERCHANGE_*.csv`,
  public domain), split equally over that neighbour's sites (EIA-930 gives no per-tie split). Positive is an export.
- **Connection.** Each site's schedule is a fixed injection at the nearest station bus of the network within
  `CONNECT_M` (the network itself stops at the converter: `network.CONV_ERCOT_SIDE`). A converter with no ERCOT station
  that near is another system's (New Mexico's ties lie inside the search box) and is left out.
"""
from __future__ import annotations

import datetime as dt
from pathlib import Path

import numpy as np
import pandas as pd

from .network import CONVERTER

MERGE_M, CONNECT_M, SOUTH_LAT = 5000.0, 25000.0, 30.5
BA = "ERCO"


def pairs(eia930_dir: Path, day: str, hour_ending: int, ba: str = BA) -> dict[str, float]:
    """{neighbour: MW exported by `ba`} for the hour, from EIA-930's six-month INTERCHANGE file."""
    d = dt.date.fromisoformat(day)
    half = "Jan_Jun" if d.month <= 6 else "Jul_Dec"
    p = Path(eia930_dir) / f"EIA930_INTERCHANGE_{d.year}_{half}.csv"
    if not p.is_file():
        raise FileNotFoundError(f"{p} missing: download EIA-930's six-month INTERCHANGE file from eia.gov")
    df = pd.read_csv(p, thousands=",", low_memory=False)
    df = df[df["Balancing Authority"] == ba]
    dates = pd.to_datetime(df["Data Date"], format="%m/%d/%Y").dt.date
    df = df[(dates == d) & (df["Hour Number"].astype(int) == int(hour_ending))]
    mw = pd.to_numeric(df["Interchange (MW)"], errors="coerce")
    return {str(k): float(v) for k, v in zip(df["Directly Interconnected Balancing Authority"], mw) if np.isfinite(v)}


def sites(extract: Path) -> pd.DataFrame:
    """Converter sites (x, y in EPSG:3083 metres, lon, lat, names, neighbour) from the extract's substations."""
    import shapely
    from pyproj import Transformer

    S = pd.read_parquet(Path(extract) / "substations.parquet")
    name = S["name"].astype(object).where(S["name"].notna(), "").astype(str)
    kind = S["substation"].astype(object).where(S["substation"].notna(), "").astype(str)
    conv = (name.str.contains(CONVERTER) | (kind.str.lower() == "converter")).to_numpy()
    S, name = S[conv], name.to_numpy(object)[conv]
    if not len(S):
        return pd.DataFrame(columns=["x", "y", "lon", "lat", "names", "neighbour"])
    g = shapely.centroid(shapely.from_wkb(S["wkb"].map(bytes.fromhex).to_numpy()))
    xy = shapely.get_coordinates(g)
    group = list(range(len(xy)))
    for i in range(len(xy)):  # merge yards of one site
        for j in range(i):
            if np.hypot(*(xy[i] - xy[j])) <= MERGE_M:
                group[i] = group[j]
                break
    t = Transformer.from_crs(3083, 4326, always_xy=True)
    rows = []
    for gid in sorted(set(group)):
        m = np.array(group) == gid
        x, y = xy[m].mean(axis=0)
        lon, lat = t.transform(x, y)
        names = sorted({n for n in name[m] if n})
        rows.append({"x": x, "y": y, "lon": round(lon, 4), "lat": round(lat, 4), "names": "; ".join(names) or "(unnamed)",
                     "neighbour": "CEN" if lat < SOUTH_LAT else "SWPP"})
    return pd.DataFrame(rows)


def place(site: pd.DataFrame, flows: dict[str, float], bus_x: np.ndarray, bus_y: np.ndarray,
          station: np.ndarray) -> tuple[list[dict], dict]:
    """One fixed injection per site (MW, negative for an export) at its nearest station bus, and a report."""
    from scipy.spatial import cKDTree

    st = np.flatnonzero(station)
    tree = cKDTree(np.c_[bus_x[st], bus_y[st]])
    out, unplaced = [], []
    if len(site):
        dist, j = tree.query(np.c_[site.x.to_numpy(float), site.y.to_numpy(float)])
        site = site.assign(dist=dist, bus=st[j])
        far = site[site.dist > CONNECT_M]  # a converter of another system inside the box (no ERCOT station near)
        unplaced = [{"site": r.names, "neighbour": r.neighbour, "lon": r.lon, "lat": r.lat,
                     "nearest_m": round(float(r.dist), 0)} for r in far.itertuples()]
        site = site[site.dist <= CONNECT_M]
    by = site.groupby("neighbour").size().to_dict() if len(site) else {}
    for r in site.itertuples():
        export = flows.get(r.neighbour, 0.0) / by[r.neighbour]
        out.append({"site": r.names, "neighbour": r.neighbour, "lon": r.lon, "lat": r.lat, "mw_export": round(export, 1),
                    "bus": int(r.bus), "dist_m": round(float(r.dist), 0), "injection_mw": -export})
    modelled = sorted({t["neighbour"] for t in out})
    rep = {"source": "EIA-930 interchange by neighbour; converter sites from OpenStreetMap",
           "eia930_pairs_mw_export": flows, "sites": len(site), "placed": len(out), "unplaced": unplaced,
           "pairs_modelled": modelled, "model_export_mw": round(float(sum(-t["injection_mw"] for t in out)), 1)}
    return out, rep


__all__ = ["pairs", "sites", "place"]
