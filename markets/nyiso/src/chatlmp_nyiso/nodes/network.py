"""The candidate physical sites: NYISO's slice of the rebuilt Eastern Interconnection, as the matcher's `Site`s.

A site is one yard of the slice inside New York: an OpenStreetMap substation (or an unmapped station) the network kept.
It carries the voltages the network has there, the yard's own name, and the names of any OpenStreetMap power plants within
`PLANT_KM`, because a generator is often known by its plant while the substation beside it has no name of its own.

Only the slice's own files are read (`case.json`, `case.npz`), joined to the core's bus and station tables for the
station keys, plus the OpenStreetMap plant layer, all read-only. Nothing here is written anywhere: everything derived from
OpenStreetMap stays out of git (ODbL).
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd
import shapely
from chatlmp_markets.nodes.graph import SiteGraph
from chatlmp_markets.nodes.matcher import KM, Site
from scipy.spatial import cKDTree

from . import sources
from .lexicon import LEXICON

PLANT_KM = 1.0  # a named plant this close lends its name to a yard
NY_BBOX = (-80.7, 40.3, -71.5, 45.3)


@dataclass
class Network:
    """The sites and how to reach the slice's buses. `buses`: one row per retained bus of a site (`site`, `kv`,
    `bus`, the slice's bus number, `name`, `lon`, `lat`). `plants`: the OpenStreetMap plants read."""

    sites: list[Site]
    graph: SiteGraph
    buses: pd.DataFrame
    plants: list[sources.OsmPlant]

    def bus_at(self, site: object, kv: float | None) -> tuple[int, float] | None:
        """The slice's bus of `site` nearest in voltage to `kv` (the highest bus when `kv` is None), as (bus, kV)."""
        rows = self.buses[self.buses["site"] == site]
        if rows.empty:
            return None
        if kv is None:
            r = rows.loc[rows["kv"].idxmax()]
        else:
            r = rows.loc[(rows["kv"] - kv).abs().idxmin()]
        return int(r["bus"]), float(r["kv"])


def polygon(path: Path):
    """The NYISO footprint polygon (GeoJSON)."""
    doc = json.loads(Path(path).read_text())
    if doc.get("type") == "FeatureCollection":
        geoms = [shapely.geometry.shape(f["geometry"]) for f in doc["features"]]
        return shapely.union_all(geoms)
    return shapely.geometry.shape(doc.get("geometry", doc))


def load(slice_dir: Path, core_dir: Path, decisions: Path, footprint: Path, gpkg: Path) -> Network:
    """The sites of a slice (see the module docstring). `core_dir` holds the core's `buses.parquet`, `stations.parquet`
    and `branches.parquet`; `decisions` the area assignment."""
    slice_dir, core_dir = Path(slice_dir), Path(core_dir)
    case = json.loads((slice_dir / "case.json").read_text())
    kv = np.load(slice_dir / "case.npz", allow_pickle=False)["bus"][:, 9]
    b = pd.DataFrame({"bus": range(1, len(kv) + 1), "name": case["bus_names"], "lon": case["bus_lon"], "lat": case["bus_lat"],
                      "kv": kv})
    core = pd.read_parquet(core_dir / "buses.parquet", columns=["node", "kv", "lon", "lat", "name", "kind"])
    core["bus0"] = range(len(core))
    for f in (b, core):
        f["lon5"], f["lat5"] = f["lon"].round(5), f["lat"].round(5)
    retained = b.merge(core[["node", "kv", "lon5", "lat5", "kind", "bus0"]], on=["lon5", "lat5", "kv"], how="inner")
    area = pd.read_parquet(decisions, columns=["key", "area"])
    retained = retained.merge(area, left_on="node", right_on="key", how="left")
    retained = retained[retained["kind"] != "junction"]
    poly = polygon(footprint)
    inside = shapely.contains_xy(poly, retained["lon"].to_numpy(float), retained["lat"].to_numpy(float))
    keep = inside | (retained["area"] == "NYISO").to_numpy()
    retained = retained[keep].assign(inside=inside[keep])
    stations = pd.read_parquet(core_dir / "stations.parquet", columns=["key", "name"]).set_index("key")["name"]
    plants = sources.osm_plants(gpkg, NY_BBOX)
    per = retained.groupby("node", sort=True).agg(lon=("lon", "first"), lat=("lat", "first"), inside=("inside", "max"))
    keys = per.index.to_numpy(object)
    cos = math.cos(math.radians(float(np.median(per["lat"]))))
    tree = cKDTree(np.c_[per["lon"] * cos, per["lat"]])
    aliases: dict[str, dict[str, str]] = {}
    nearest: dict[str, tuple[float, str]] = {}  # yard → its closest named plant, for the label of an unnamed yard
    for p in plants:
        n = LEXICON.norm(p.name) if p.name else ""
        if not n:
            continue
        d, i = tree.query([p.lon * cos, p.lat])
        if d * KM <= PLANT_KM:
            key = str(keys[int(i)])
            aliases.setdefault(key, {})[n] = "osm-plant"
            if key not in nearest or d < nearest[key][0]:
                nearest[key] = (float(d), str(p.name))
    sites: list[Site] = []
    kvs = retained.groupby("node")["kv"].apply(lambda s: tuple(sorted({float(v) for v in s}, reverse=True)))
    for key, row in per.iterrows():
        nm = stations.get(key)
        own = LEXICON.norm(nm) if isinstance(nm, str) else ""
        site_names = {**aliases.get(key, {}), **({own: "osm"} if own else {})}
        sites.append(Site(id=key, lon=float(row["lon"]), lat=float(row["lat"]), kvs=kvs[key], names=site_names,
                          name=nm if isinstance(nm, str) else (f"unnamed yard near {nearest[key][1]}" if key in nearest else ""),
                          in_footprint=bool(row["inside"]),
                          graph_key=key))
    branches = pd.read_parquet(core_dir / "branches.parquet", columns=["f", "t", "kind", "km"])
    lines = branches[branches["kind"] == "line"]
    graph = SiteGraph.from_tables(core[["node", "kv", "kind"]].itertuples(index=False, name=None),
                                  lines[["f", "t", "km"]].itertuples(index=False, name=None))
    return Network(sites, graph, retained[["node", "kv", "bus", "name", "lon", "lat"]].rename(columns={"node": "site"}), plants)


__all__ = ["Network", "NY_BBOX", "PLANT_KM", "load", "polygon"]
