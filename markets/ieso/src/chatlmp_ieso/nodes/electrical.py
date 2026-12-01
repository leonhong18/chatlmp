"""Electrical locality: stations whose published loss and congestion series nearly coincide sit close together.

IESO publishes a loss and a congestion component for every location and hour. Divided by the reference price they are
sensitivities: a marginal loss factor and a congestion factor. Two stations on one piece of network follow each other
hour by hour, which gives the matcher an evidence class no station name can supply. A station's **locality** is the
position of its nearest electrical neighbours among stations already placed, with a radius from how close they are.

The calibration (`ElectricalConfig`) comes from the pairs of stations whose names identify their sites without a rival
(the report states the measured distances). It is not a physical law: two far stations on one radial path can have
near-identical series. A locality is one evidence class, and the matcher's own rule (a name or an anchor, plus a
locality or an adjacency) decides.

**A station is never its own evidence**: stations of one family (`family`: `QUILL`, `QUILLBESS1`, `QUILLBESS2`) are
left out of each other's neighbours, so a placement cannot be confirmed by a yard with the same name.
"""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

import numpy as np
from chatlmp_markets.nodes.matcher import Anchor

SOURCE = "mlf-congestion"


@dataclass(frozen=True)
class ElectricalConfig:
    """`bins`: (largest loss-factor RMS distance, radius in km), closest first. `congestion_max`: the largest
    congestion-factor RMS distance for two stations to count as neighbours at all. `k`: how many neighbours make the
    centre. `min_reference`: an hour counts only when the reference price is at least this far from zero (C$/MWh).
    `zones`: how many electrical zones to label stations with (`zones`), as many as Ontario's demand zones.
    `edge_max`: the largest loss-factor RMS distance for two stations to be electrical neighbours in the station graph
    (`edges`). `min_hours`: the fewest hours two stations must both be priced in (after `min_reference`) for their
    distance to count at all: a station priced in one hour that matched a placed station's there read as an RMS of
    0.0000 and got a 30 km locality. Half a day keeps a one-day run usable when the reference price
    sits near zero for some hours."""

    bins: tuple[tuple[float, float], ...] = ((0.001, 30.0), (0.002, 60.0))
    edge_max: float = 0.002
    congestion_max: float = 0.005
    k: int = 5
    min_reference: float = 5.0
    zones: int = 10
    min_hours: int = 12


@dataclass(frozen=True)
class Factors:
    """Loss and congestion factors per station and hour (stations × hours). NaN where a station has no price."""

    stations: tuple[str, ...]
    hours: tuple[object, ...]
    ell: np.ndarray
    cong: np.ndarray

    def index(self) -> dict[str, int]:
        return {s: i for i, s in enumerate(self.stations)}


def factors(records: Iterable, station_of: Mapping[str, str], min_reference: float = 5.0) -> Factors:
    """Station factors from parsed energy prices (`data.prices.energy_lmp`). `station_of` maps each location that
    should count to its station; other locations are left out. A station's factor is the mean of its locations."""
    ell: dict[tuple[str, object], list[float]] = defaultdict(list)
    cong: dict[tuple[str, object], list[float]] = defaultdict(list)
    hours: set = set()
    for r in records:
        st = station_of.get(r.location)
        if st is None or r.reference is None or abs(r.reference) < min_reference:
            continue
        hours.add(r.interval_end)
        ell[(st, r.interval_end)].append(r.loss / r.reference)
        cong[(st, r.interval_end)].append(r.congestion / r.reference)
    st_list = tuple(sorted({s for s, _ in ell}))
    hr_list = tuple(sorted(hours))
    pos = {s: i for i, s in enumerate(st_list)}
    hp = {h: i for i, h in enumerate(hr_list)}
    a, b = np.full((len(st_list), len(hr_list)), np.nan), np.full((len(st_list), len(hr_list)), np.nan)
    for (s, h), v in ell.items():
        a[pos[s], hp[h]] = float(np.mean(v))
    for (s, h), v in cong.items():
        b[pos[s], hp[h]] = float(np.mean(v))
    return Factors(st_list, hr_list, a, b)


def rms(a: np.ndarray, b: np.ndarray, min_n: int = 1) -> np.ndarray:
    """RMS difference along the last axis, ignoring hours missing on either side (NaN when fewer than `min_n` hours are
    shared: too few to tell two series apart)."""
    d = a - b
    n = np.sum(np.isfinite(d), axis=-1)
    with np.errstate(invalid="ignore", divide="ignore"):
        return np.sqrt(np.nansum(d * d, axis=-1) / np.where(n < max(min_n, 1), np.nan, n))


def zones(F: Factors, count: int) -> dict[str, str]:
    """A zone label per station: Ward clustering of the loss-factor series into `count` groups. It is what the matcher's
    zone-consistency check compares: whether a candidate yard's nearest placed stations belong with this station
    electrically. The labels are ours, not IESO's zones (IESO publishes no node-to-zone table)."""
    if len(F.stations) <= count:
        return {s: f"E{i}" for i, s in enumerate(F.stations)}
    from scipy.cluster.hierarchy import fcluster, linkage

    x = np.where(np.isfinite(F.ell), F.ell, np.nanmean(F.ell))
    groups = fcluster(linkage(x, method="ward"), t=count, criterion="maxclust")
    return {s: f"E{int(g)}" for s, g in zip(F.stations, groups)}


def _km(lon0: float, lat0: float, lon1: np.ndarray, lat1: np.ndarray, ref_lat: float) -> np.ndarray:
    return np.hypot((lon1 - lon0) * np.cos(np.radians(ref_lat)), lat1 - lat0) * 111.0


def locality(F: Factors, positions: Mapping[str, tuple[float, float]], family: Mapping[str, str],
             cfg: ElectricalConfig = ElectricalConfig(), ref_lat: float = 46.0) -> dict[str, Anchor]:
    """The locality anchor of every station with close enough placed neighbours (module docstring).

    The centre is the median position of up to `k` nearest neighbours, those within the best neighbour's distance
    bin. The radius is the bin's, grown by how far those neighbours lie from their median (so a spread-out group is a
    wide locality, not a false point). The anchor's `basis` names those neighbours, so wherever one of them is hidden
    (each fold of the blind holdout, `Matcher.holdout`) the anchor is hidden with it: a held-out station is never
    located from a fold-mate's true position. Only pairs priced together in at least
    `cfg.min_hours` hours are compared."""
    idx = F.index()
    refs = [s for s in positions if s in idx]
    if not refs:
        return {}
    ri = np.array([idx[s] for s in refs])
    rlon = np.array([positions[s][0] for s in refs], float)
    rlat = np.array([positions[s][1] for s in refs], float)
    rfam = np.array([family.get(s, s) for s in refs], dtype=object)
    out: dict[str, Anchor] = {}
    for s in F.stations:
        i = idx[s]
        dl = rms(F.ell[ri], F.ell[i], cfg.min_hours)
        dc = rms(F.cong[ri], F.cong[i], cfg.min_hours)
        keep = np.isfinite(dl) & np.isfinite(dc) & (dc <= cfg.congestion_max) & (rfam != family.get(s, s))
        if not keep.any():
            continue
        best = float(dl[keep].min())
        radius = next((r for limit, r in cfg.bins if best <= limit), None)
        if radius is None:
            continue
        limit = next(lim for lim, r in cfg.bins if r == radius)
        pick = np.flatnonzero(keep & (dl <= limit))
        pick = pick[np.argsort(dl[pick], kind="stable")][: cfg.k]
        lon, lat = float(np.median(rlon[pick])), float(np.median(rlat[pick]))
        spread = float(_km(lon, lat, rlon[pick], rlat[pick], ref_lat).max())
        names = ", ".join(f"{refs[j]} ({dl[j]:.4f})" for j in pick)
        out[s] = Anchor(s, "locality", lon=lon, lat=lat, radius_km=radius + spread, source=SOURCE, row=f"electrical:{s}",
                        detail=f"loss and congestion series closest to {names}", confidence="medium",
                        basis=tuple(refs[j] for j in pick))
    return out


def edges(F: Factors, family: Mapping[str, str], cfg: ElectricalConfig = ElectricalConfig(),
          classes: Iterable[float] = (500.0, 230.0, 115.0)) -> list[tuple]:
    """Station pairs that move together electrically, as `StationGraph` rows, one per transmission class: each station to
    its `k` nearest stations within `edge_max` (never its own family). No placement is read, so the pairs
    say nothing about where any station is. The physical side comes from the rebuilt network: the matcher asks whether a
    circuit joins a candidate yard to a placed neighbour's yard. IESO publishes no station graph, so this is what the
    matcher's adjacency class stands on here, and the blind holdout measures it like any other class."""
    limit = cfg.edge_max
    out = []
    for i, s in enumerate(F.stations):
        dl, dc = rms(F.ell, F.ell[i], cfg.min_hours), rms(F.cong, F.cong[i], cfg.min_hours)
        order = np.argsort(np.nan_to_num(dl, nan=np.inf), kind="stable")
        near = [j for j in order if j != i and dl[j] <= limit and dc[j] <= cfg.congestion_max
                and family.get(F.stations[j], F.stations[j]) != family.get(s, s)][: cfg.k]
        for j in near:
            out += [(s, F.stations[j], kv, None, SOURCE) for kv in classes]
    return out


def neighbour_table(F: Factors, station: str, k: int = 5,
                    cfg: ElectricalConfig = ElectricalConfig()) -> list[tuple[str, float, float]]:
    """(station, loss RMS, congestion RMS) of the `k` electrically nearest stations priced with it in at least
    `cfg.min_hours` hours."""
    i = F.index()[station]
    dl, dc = rms(F.ell, F.ell[i], cfg.min_hours), rms(F.cong, F.cong[i], cfg.min_hours)
    order = [j for j in np.argsort(np.nan_to_num(dl, nan=np.inf), kind="stable") if j != i and np.isfinite(dl[j])][: k]
    return [(F.stations[j], float(dl[j]), float(dc[j])) for j in order]


__all__ = ["SOURCE", "ElectricalConfig", "Factors", "factors", "zones", "rms", "locality", "edges", "neighbour_table"]
