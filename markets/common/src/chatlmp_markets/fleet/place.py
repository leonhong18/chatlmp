"""Placing EIA units on a case's buses, and the G1 check of how much of the fleet landed.

A plant reports where it is and the voltage it connects at, not the bus. The rule is the simplest one that respects
both: the nearest bus of the plant's own voltage within reach, else the nearest bus of any voltage, else none. Search
runs on unit-sphere coordinates (a chord is monotone in great-circle distance), one KD-tree per bus voltage.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd
from scipy.spatial import cKDTree

from .eia860 import FUELS

EARTH_KM = 6371.0088  # mean radius
TIERS = ("kv", "nearest", "unplaced")
_TIE = 1e-12  # chord length under which two distances are the same one (micrometres): the lower row wins
_K = 4  # neighbours fetched per query, enough to see a tie between distinct sites


@dataclass(frozen=True)
class Placement:
    max_km: float = 25.0  # a unit farther than this from every candidate bus stays unplaced
    kv_tolerance: float = 0.15  # a bus's base kV "matches" a plant's grid kV within ±15%


def place_units(units: pd.DataFrame, lat, lon, kv, candidates, rule: Placement = Placement()) -> pd.DataFrame:
    """A copy of `units` with each unit's bus (case row, -1 when unplaced), distance_km and tier.

    `lat`, `lon`, `kv` are per bus in case-row order; `candidates` (a bool mask or row indices) are the buses a unit
    may go to. Tier "kv": the nearest candidate whose base kV is within `kv_tolerance` of the plant's grid_kv, inside
    `max_km`; "nearest": else the nearest candidate of any kV inside `max_km`; "unplaced" otherwise, or without
    coordinates. An unplaced unit's distance_km is to its nearest candidate (NaN without coordinates), so a far-off
    unit shows how far. Equal distances go to the lowest row."""
    lat, lon, kv = (np.asarray(a, dtype=float) for a in (lat, lon, kv))
    cand = np.asarray(candidates)
    rows = np.flatnonzero(cand) if cand.dtype == bool else np.unique(cand.astype(np.int64))
    rows = rows[np.isfinite(lat[rows]) & np.isfinite(lon[rows])]

    n = len(units)
    ulat = units["lat"].to_numpy(dtype=float) if n else np.zeros(0)
    ulon = units["lon"].to_numpy(dtype=float) if n else np.zeros(0)
    gkv = units["grid_kv"].to_numpy(dtype=float) if "grid_kv" in units and n else np.full(n, np.nan)
    has_xy = np.isfinite(ulat) & np.isfinite(ulon)
    q = _xyz(np.where(has_xy, ulat, 0.0), np.where(has_xy, ulon, 0.0))

    # any voltage
    near_row = np.full(n, -1, dtype=np.int64)
    near_d = np.full(n, np.inf)
    if len(rows) and has_xy.any():
        near_row[has_xy], near_d[has_xy] = _nearest(rows, _xyz(lat[rows], lon[rows]), q[has_xy])
    # the plant's own voltage: one tree per distinct candidate kV, each unit querying those that match
    kv_row = np.full(n, -1, dtype=np.int64)
    kv_d = np.full(n, np.inf)
    ok = has_xy & np.isfinite(gkv) & (gkv > 0)
    ckv = kv[rows]
    for v in np.unique(ckv[np.isfinite(ckv) & (ckv > 0)]):
        m = ok & (np.abs(v - gkv) <= rule.kv_tolerance * gkv)
        if not m.any():
            continue
        rv = rows[ckv == v]
        r, d = _nearest(rv, _xyz(lat[rv], lon[rv]), q[m])
        better = (d < kv_d[m] - _TIE) | ((np.abs(d - kv_d[m]) <= _TIE) & (r < kv_row[m]))
        idx = np.flatnonzero(m)[better]
        kv_row[idx], kv_d[idx] = r[better], d[better]

    kv_km, near_km = _km(kv_d), _km(near_d)
    is_kv = kv_km <= rule.max_km
    is_near = ~is_kv & (near_km <= rule.max_km)
    out = units.copy()
    out["bus"] = np.where(is_kv, kv_row, np.where(is_near, near_row, -1)).astype(np.int64)
    out["distance_km"] = np.where(is_kv, kv_km, np.where(np.isfinite(near_km), near_km, np.nan)).astype(float)
    out["tier"] = np.where(is_kv, "kv", np.where(is_near, "nearest", "unplaced")).astype(object)
    return out


def g1(placed: pd.DataFrame, bar: float = 0.95, fuel_bar: float = 0.90) -> dict:
    """The G1 check: the share of the footprint's nameplate MW placed on a bus, overall (>= `bar`) and per fuel
    (>= `fuel_bar` for every fuel present). An empty footprint is not measurable: share and pass are None."""
    mw = placed["nameplate_mw"].to_numpy(dtype=float) if len(placed) else np.zeros(0)
    mw = np.where(np.isfinite(mw), mw, 0.0)
    on = placed["bus"].to_numpy() >= 0 if len(placed) else np.zeros(0, dtype=bool)
    tier = placed["tier"].to_numpy() if len(placed) else np.zeros(0, dtype=object)
    fuel = placed["fuel"].astype(str).to_numpy() if len(placed) else np.zeros(0, dtype=object)
    km = placed["distance_km"].to_numpy(dtype=float)[on] if len(placed) else np.zeros(0)

    def share(total, got):
        return float(got / total) if total > 0 else None

    by_fuel = {}
    order = [f for f in FUELS if f in set(fuel)] + sorted(set(fuel) - set(FUELS))
    for f in order:
        sel = fuel == f
        tot, got = float(mw[sel].sum()), float(mw[sel & on].sum())
        s = share(tot, got)
        by_fuel[f] = {"footprint_mw": tot, "placed_mw": got, "share": s, "pass": None if s is None else s >= fuel_bar}
    total, got = float(mw.sum()), float(mw[on].sum())
    s = share(total, got)
    fuels_pass = all(v["pass"] for v in by_fuel.values() if v["footprint_mw"] > 0)
    return {
        "footprint_mw": total,
        "placed_mw": got,
        "share": s,
        "units": int(len(placed)),
        "placed_units": int(on.sum()),
        "by_fuel": by_fuel,
        "by_tier_mw": {t: float(mw[tier == t].sum()) for t in TIERS},
        "median_km": float(np.median(km)) if len(km) else None,
        "p95_km": float(np.percentile(km, 95)) if len(km) else None,
        "bar": bar,
        "fuel_bar": fuel_bar,
        "pass": None if s is None else bool(s >= bar and fuels_pass),
    }


def _xyz(lat: np.ndarray, lon: np.ndarray) -> np.ndarray:
    la, lo = np.radians(lat), np.radians(lon)
    c = np.cos(la)
    return np.column_stack([c * np.cos(lo), c * np.sin(lo), np.sin(la)])


def _km(chord: np.ndarray) -> np.ndarray:
    """Great-circle km for a unit-sphere chord; no neighbour (inf) stays inf."""
    chord = np.asarray(chord, dtype=float)
    km = 2.0 * EARTH_KM * np.arcsin(np.clip(np.where(np.isfinite(chord), chord, 0.0) / 2.0, 0.0, 1.0))
    return np.where(np.isfinite(chord), km, np.inf)


def _nearest(rows: np.ndarray, pts: np.ndarray, q: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(row, chord) of the nearest of `pts` (case rows `rows`, ascending) to each query point; equal distances go to
    the lowest row. Buses at one site share coordinates, so each site is kept once, under its lowest row; a tie
    between distinct sites is settled among the `_K` nearest."""
    order = np.argsort(rows, kind="stable")
    rows, pts = rows[order], pts[order]
    _, first = np.unique(pts, axis=0, return_index=True)
    first = np.sort(first)
    rows, pts = rows[first], pts[first]
    k = min(_K, len(rows))
    d, i = cKDTree(pts).query(q, k=k)
    d, i = d.reshape(len(q), k), i.reshape(len(q), k)
    r = rows[i]
    tied = d <= d[:, :1] + _TIE
    pick = np.argmin(np.where(tied, r, np.iinfo(np.int64).max), axis=1)
    at = np.arange(len(q))
    return r[at, pick], d[at, pick]
