"""The physical side of the match: candidate sites and the line graph, from a network slice and its core.

A slice holds retained buses but only display names, so each bus is joined back to its core bus by position and
voltage, which is exact. The site list is every retained station, unmapped station and plant tie (never a junction).
Reduced-ring equivalents are not physical, so the line graph uses the core's own `line` branches between retained buses.

`in_footprint` is False only for a station the network build placed in another market area on firm evidence (a record or
an operator tag). A weak polygon or graph label stays in the footprint, because such a label cannot rule a site out.
"""
from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd
from chatlmp_markets.nodes.graph import SiteGraph
from chatlmp_markets.nodes.matcher import Site

from .lexicon import SITES

SERVED = ("SPP", "AECI", "SPA", "SIKE", "UNASSIGNED")
FIRM = 0.6  # the assignment confidence below which another area's label cannot exclude a site
PLANT_KM = 1.0
OSM, PLANT = "osm", "osm-plant"


@dataclass
class Network:
    sites: list[Site]
    graph: SiteGraph
    area: dict[str, str | None]
    tier: dict[str, str | None]
    confidence: dict[str, float]

    @property
    def position(self) -> dict[str, tuple[float, float]]:
        return {s.id: (s.lon, s.lat) for s in self.sites}


def _key(lon, lat, kv) -> tuple:
    return (round(float(lon), 7), round(float(lat), 7), float(kv))


def _plants(core: Path, stations: pd.DataFrame) -> dict[str, str]:
    """Station key → the name of the OpenStreetMap plant within PLANT_KM (the closest, when several are)."""
    import shapely
    from scipy.spatial import cKDTree

    plants = pd.read_parquet(core / "extract" / "plants.parquet")
    plants = plants[plants["name"].notna()]
    if plants.empty or stations.empty:
        return {}
    centre = shapely.centroid(shapely.from_wkb(plants["wkb"].to_numpy()))
    xy = np.c_[shapely.get_x(centre), shapely.get_y(centre)]
    tree = cKDTree(stations[["x", "y"]].to_numpy())
    d, i = tree.query(xy, distance_upper_bound=PLANT_KM * 1000.0)
    best: dict[str, tuple[float, str]] = {}
    for dist, j, name in zip(d, i, plants["name"]):
        if np.isfinite(dist):
            key = stations["key"].iloc[int(j)]
            if key not in best or dist < best[key][0]:
                best[key] = (float(dist), str(name))
    return {k: v[1] for k, v in best.items()}


def load(slice_dir: Path | str, core_dir: Path | str, decisions_path: Path | str) -> Network:
    slice_dir, core = Path(slice_dir), Path(core_dir)
    case = json.loads((slice_dir / "case.json").read_text())
    bus_kv = np.load(slice_dir / "case.npz", allow_pickle=True)["bus"][:, 9]
    buses = pd.read_parquet(core / "buses.parquet")
    row_of = {_key(lo, la, kv): i for i, (lo, la, kv) in enumerate(zip(buses["lon"], buses["lat"], buses["kv"]))}
    missing = [i for i in range(len(bus_kv)) if _key(case["bus_lon"][i], case["bus_lat"][i], bus_kv[i]) not in row_of]
    if missing:
        raise ValueError(f"{len(missing)} slice bus(es) have no core bus at the same place and voltage")
    retained = [row_of[_key(case["bus_lon"][i], case["bus_lat"][i], bus_kv[i])] for i in range(len(bus_kv))]
    kept = buses.iloc[retained].reset_index(drop=True)
    kept["core"] = retained
    decisions = pd.read_parquet(decisions_path).drop_duplicates("key").set_index("key")
    stations = pd.read_parquet(core / "stations.parquet").drop_duplicates("key").set_index("key")
    plant_names = _plants(core, stations.reset_index())

    node_kvs: dict[str, set[float]] = defaultdict(set)
    for node, kv in zip(kept["node"], kept["kv"]):
        node_kvs[str(node)].add(float(kv))
    sites: list[Site] = []
    area, tier, conf = {}, {}, {}
    placed = kept[kept["kind"] != "junction"].drop_duplicates("node")
    for bus in placed.itertuples(index=False):
        node = str(bus.node)
        d = decisions.loc[node] if node in decisions.index else None
        st = stations.loc[node] if node in stations.index else None
        raw = None
        if st is not None and isinstance(st["name"], str):
            raw = st["name"]
        elif d is not None and isinstance(d["name"], str):
            raw = d["name"]
        elif bus.kind == "plant-tie" and isinstance(bus.name, str):
            raw = bus.name.split(" (tie)")[0]
        names: dict[str, str] = {}
        for text, src in ((raw, OSM), (plant_names.get(node), PLANT)):
            n = SITES.norm(text) if text else ""
            if n:
                names.setdefault(n, src)
        kvs = set(node_kvs[node])
        if st is not None:
            kvs |= {float(v) for v in st["kvs"]}
        area[node] = None if d is None or d["area"] is None else str(d["area"])
        tier[node] = None if d is None else str(d["tier"])
        conf[node] = 0.0 if d is None else float(d["confidence"])
        firm_elsewhere = area[node] not in SERVED and area[node] is not None and conf[node] >= FIRM
        sites.append(Site(node, float(bus.lon), float(bus.lat), tuple(sorted(kvs)), names, raw or node,
                          in_footprint=not firm_elsewhere, graph_key=node))

    index = {c: i for i, c in enumerate(retained)}
    branches = pd.read_parquet(core / "branches.parquet")
    lines = branches[(branches["kind"] == "line") & branches["f"].isin(index) & branches["t"].isin(index)]
    rows = [(str(n), float(k), str(ki)) for n, k, ki in zip(kept["node"], kept["kv"], kept["kind"])]
    graph = SiteGraph.from_tables(rows, ((index[int(f)], index[int(t)], float(km))
                                         for f, t, km in zip(lines["f"], lines["t"], lines["km"])))
    return Network(sites, graph, area, tier, conf)
