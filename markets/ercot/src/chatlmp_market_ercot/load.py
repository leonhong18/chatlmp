"""ERCOT's load for one hour from EIA-930 (U.S. Energy Information Administration, public domain), allocated to buses.

`ba_hour` reads the hour from EIA's six-month BALANCE files (`EIA930_BALANCE_<year>_<Jan_Jun|Jul_Dec>.csv`): demand,
net generation, total interchange, and wind and solar generation. `allocate` spreads the demand over the counties
of the footprint by their EIA-861 sales (`footprint.py`), and within a county over its station buses at 138 kV and
below in proportion to the rating of the branches at each (a yard the network can feed more takes more); a county
with sales and no such bus gives its share to the nearest one. This is this package's own allocation method, not any
utility's or ERCOT's load model.
"""
from __future__ import annotations

import datetime as dt
from pathlib import Path

import numpy as np
import pandas as pd

BA = "ERCO"
LOAD_KV_MAX = 138.0
POWER_FACTOR_Q = 0.2  # Q = 0.2 P at every load (a power factor of about 0.98)
CAP_SHARE = 0.4  # a bus's load at most this share of the summed rating of its branches
PREFER_KV = 138.0  # a county with stations at this voltage takes its load there; 69 kV only where it has none
COLS = {"demand_mw": "Demand (MW)", "net_generation_mw": "Net Generation (MW)",
        "interchange_mw": "Total Interchange (MW)"}


def _file(eia930_dir: Path, day: dt.date) -> Path:
    half = "Jan_Jun" if day.month <= 6 else "Jul_Dec"
    p = Path(eia930_dir) / f"EIA930_BALANCE_{day.year}_{half}.csv"
    if not p.is_file():
        raise FileNotFoundError(f"{p} missing: download EIA-930's six-month BALANCE file for {day.year} {half} "
                                "from eia.gov (docs/markets/ercot.md)")
    return p


def ba_hour(eia930_dir: Path, day: str, hour_ending: int, ba: str = BA) -> dict:
    """The hour (local hour ending `hour_ending` of `day`) of balancing authority `ba` from EIA-930."""
    d = dt.date.fromisoformat(day)
    path = _file(eia930_dir, d)
    df = pd.read_csv(path, thousands=",", low_memory=False)
    df = df[df["Balancing Authority"] == ba]
    dates = pd.to_datetime(df["Data Date"], format="%m/%d/%Y").dt.date
    row = df[(dates == d) & (df["Hour Number"].astype(int) == int(hour_ending))]
    if not len(row):
        raise ValueError(f"EIA-930 has no {ba} row for {day} hour ending {hour_ending} in {path.name}")
    r = row.iloc[0]
    num = lambda c: float(pd.to_numeric(r.get(c), errors="coerce")) if c in r.index else float("nan")  # noqa: E731
    wind = sum(np.nan_to_num(num(c)) for c in r.index if c.startswith("Net Generation (MW) from Wind")
               and "Imputed" not in c and "Adjusted" not in c)
    solar = sum(np.nan_to_num(num(c)) for c in r.index if c.startswith("Net Generation (MW) from Solar")
                and "Imputed" not in c and "Adjusted" not in c)
    out = {k: num(c) for k, c in COLS.items()}
    if not np.isfinite(out["demand_mw"]):
        raise ValueError(f"EIA-930 gives no {ba} demand for {day} hour ending {hour_ending} in {path.name} (a day "
                         "EIA has only forecast so far): pick an earlier hour")
    out.update(wind_mw=float(wind), solar_mw=float(solar), date=day, hour_ending=int(hour_ending), ba=ba,
               file=path.name, utc_end=str(r.get("UTC Time at End of Hour")))
    return out


def incident_capacity(nb: int, f: np.ndarray, t: np.ndarray, rate: np.ndarray) -> np.ndarray:
    """Per bus, the summed rating (MVA) of the branches at it: how much the network can carry to it."""
    cap = np.zeros(nb)
    np.add.at(cap, f, rate)
    np.add.at(cap, t, rate)
    return cap


def allocate(demand_mw: float, bus_x: np.ndarray, bus_y: np.ndarray, bus_kv: np.ndarray, station: np.ndarray,
             counties: pd.DataFrame, weight: np.ndarray | None = None) -> tuple[np.ndarray, dict]:
    """Bus loads (MW) summing to `demand_mw`, and the allocation report. `counties` is `footprint.Footprint.counties`
    (only ERCOT counties carry load); within a county the share goes to its station buses in proportion to `weight`
    (`incident_capacity`), or equally without one."""
    import shapely
    from scipy.spatial import cKDTree

    nb = len(bus_x)
    pd_ = np.zeros(nb)
    load_bus = np.flatnonzero(station & (bus_kv <= LOAD_KV_MAX))
    C = counties[counties.ercot & (counties.ercot_mwh > 0)].reset_index(drop=True)
    w = C.ercot_mwh.to_numpy(float)
    w = w / w.sum()
    pts = shapely.points(bus_x[load_bus], bus_y[load_bus])
    cells = np.array([g if g is not None else shapely.Polygon() for g in C.cell], dtype=object)
    hit_pt, hit_cell = shapely.STRtree(cells).query(pts, predicate="within")
    county_of = np.full(len(load_bus), -1)
    county_of[hit_pt] = hit_cell
    tree = cKDTree(np.c_[bus_x[load_bus], bus_y[load_bus]])
    moved_mw, moved_counties = 0.0, 0
    wt = np.ones(nb) if weight is None else np.maximum(np.asarray(weight, float), 0.0)
    for k in range(len(C)):
        mw = demand_mw * w[k]
        mine = load_bus[county_of == k]
        if PREFER_KV is not None and (bus_kv[mine] >= PREFER_KV).any():  # the county's higher-voltage stations first
            mine = mine[bus_kv[mine] >= PREFER_KV]
        if len(mine) and wt[mine].sum() > 0:
            pd_[mine] += mw * wt[mine] / wt[mine].sum()
        elif len(mine):
            pd_[mine] += mw / len(mine)
        else:
            _, j = tree.query([C.x.iat[k], C.y.iat[k]])
            pd_[load_bus[j]] += mw
            moved_mw += mw
            moved_counties += 1
    spilled = 0.0
    if weight is not None:  # no bus takes more than CAP_SHARE of what its branches carry: the excess goes to the
        cap = CAP_SHARE * wt  # nearest load buses with headroom (a county whose own network is too weak spills over)
        over = np.maximum(pd_ - cap, 0.0)
        over[cap <= 0] = 0.0
        spilled = float(over.sum())
        pd_ -= over
        room_bus = load_bus[cap[load_bus] > 0]
        room_tree = cKDTree(np.c_[bus_x[room_bus], bus_y[room_bus]])
        for i in np.flatnonzero(over > 0):
            left = over[i]
            k = min(len(room_bus), 64)
            while left > 1e-6:
                _, js = room_tree.query([bus_x[i], bus_y[i]], k=k)
                for j in np.atleast_1d(js):
                    b = room_bus[j]
                    take = min(left, max(cap[b] - pd_[b], 0.0))
                    pd_[b] += take
                    left -= take
                    if left <= 1e-6:
                        break
                if left > 1e-6 and k >= len(room_bus):  # every bus is full: spread the rest by capacity
                    pd_[room_bus] += left * cap[room_bus] / cap[room_bus].sum()
                    left = 0.0
                k = min(len(room_bus), k * 4)
    rep = {"method": "EIA-930 demand spread over ERCOT counties by EIA-861 sales, then over each county's station "
                     f"buses at {LOAD_KV_MAX:g} kV and below "
                     + (f"in proportion to the rating of the branches at each bus, at most {CAP_SHARE:.0%} of it, the "
                        "excess at the nearest buses with room" if weight is not None else "equally"),
           "mw_spilled_to_neighbours": round(spilled, 1),
           "demand_mw": round(float(demand_mw), 1), "allocated_mw": round(float(pd_.sum()), 1),
           "load_buses": int((pd_ > 0).sum()), "counties": int(len(C)),
           "counties_without_a_load_bus": moved_counties, "mw_moved_to_nearest_bus": round(moved_mw, 1)}
    return pd_, rep


__all__ = ["ba_hour", "allocate", "POWER_FACTOR_Q", "LOAD_KV_MAX"]
