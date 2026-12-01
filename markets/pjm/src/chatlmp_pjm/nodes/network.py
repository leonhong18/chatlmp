"""The rebuilt network as the matcher sees it: `Site`s and the physical line graph, from a slice and its core.

A slice (`slices/pjm/case.json` and `case.npz` of the interconnection build) names its retained buses; the core's tables
(`core/buses.parquet`, `branches.parquet`, `stations.parquet`) say which node each bus is and how long each line runs, and
`assignment/decisions.parquet` the area of each node. Reduced equivalents are not lines and are left out.

A **site** is a retained station (a substation, a plant tie or an unmapped station); a junction is a tap on the line
graph and no candidate. A site's name is OSM's; a plant tie's the plant's. A site is `in_footprint` when the area
assignment says PJM or it lies within `BUFFER_DEG` of the PJM polygon, the polygon being a yardstick and county-built.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd
from chatlmp_markets.nodes.graph import SiteGraph
from chatlmp_markets.nodes.matcher import Site

from . import lexicons as L

BUFFER_DEG = 0.3
AREA = "PJM"
_TIE = re.compile(r"\s*\(tie\)\s*[\d.]*\s*$")


@dataclass
class Network:
    sites: list[Site]
    graph: SiteGraph
    table: pd.DataFrame  # site key → name, area, confidence, operators, kvs, lon, lat

    def site(self, key: str) -> Site | None:
        return next((s for s in self.sites if s.id == key), None)


def _join_key(frame: pd.DataFrame) -> pd.Series:
    return frame["name"].astype(str) + "|" + frame["lon"].round(6).astype(str) + "|" + frame["lat"].round(6).astype(str)


def slice_buses(slice_dir: Path, buses: pd.DataFrame) -> np.ndarray:
    """The core's bus rows the slice retains (slice and core name a bus the same way; a name is unique with its place)."""
    case = json.loads((slice_dir / "case.json").read_text())
    sl = pd.DataFrame({"name": case["bus_names"], "lon": case["bus_lon"], "lat": case["bus_lat"]})
    key = _join_key(buses)
    if key.duplicated().any():
        raise ValueError("the core's bus table has two buses of one name at one place")
    pos = pd.Series(np.arange(len(buses)), index=key.values)
    found = _join_key(sl).map(pos)
    if found.isna().any():
        raise ValueError(f"{int(found.isna().sum())} slice buses are not in the core's bus table")
    return found.to_numpy(int)


def footprint(polygon: Path | None, lon: np.ndarray, lat: np.ndarray, buffer: float = BUFFER_DEG) -> np.ndarray:
    if polygon is None:
        return np.ones(len(lon), bool)
    import shapely

    g = shapely.from_geojson(polygon.read_text())
    shapes = g.geoms if hasattr(g, "geoms") else [g]
    return shapely.contains_xy(shapely.union_all(list(shapes)).buffer(buffer), lon, lat)


def load(slice_dir: Path | str, core_dir: Path | str, assignment: Path | str, polygon: Path | str | None = None) -> Network:
    """The network of a slice (module docstring)."""
    slice_dir, core_dir = Path(slice_dir), Path(core_dir)
    buses = pd.read_parquet(core_dir / "buses.parquet")
    keep = slice_buses(slice_dir, buses)
    in_slice = np.zeros(len(buses), bool)
    in_slice[keep] = True
    br = pd.read_parquet(core_dir / "branches.parquet", columns=["f", "t", "kind", "km"])
    lines = br[br["kind"].eq("line") & in_slice[br["f"].to_numpy(int)] & in_slice[br["t"].to_numpy(int)]]
    new = -np.ones(len(buses), int)
    order = np.sort(keep)
    new[order] = np.arange(len(order))
    sub = buses.iloc[order]
    bus_rows = [(("" if k == "junction" else n), kv, k) for n, kv, k in zip(sub["node"], sub["kv"], sub["kind"])]
    line_rows = [(int(new[f]), int(new[t]), km) for f, t, km in zip(lines["f"], lines["t"], lines["km"])]
    graph = SiteGraph.from_tables(bus_rows, line_rows)
    stations = pd.read_parquet(core_dir / "stations.parquet").set_index("key")
    dec = pd.read_parquet(assignment).set_index("key")
    nodes = sub[sub["kind"] != "junction"].groupby("node", sort=True).agg(lon=("lon", "first"), lat=("lat", "first"),
                                                                           kind=("kind", "first"), bus=("name", "first"),
                                                                           levels=("kv", lambda v: tuple(sorted({float(x) for x in v}))))
    inside = footprint(Path(polygon) if polygon else None, nodes["lon"].to_numpy(float), nodes["lat"].to_numpy(float))
    sites, rows = [], []
    for j, (key, r) in enumerate(nodes.iterrows()):
        st = stations.loc[key] if key in stations.index else None
        name = st["name"] if st is not None and isinstance(st["name"], str) else ""
        src = "osm"
        if not name and r["kind"] == "plant-tie":
            name, src = _TIE.sub("", str(r["bus"])), "osm_plant"
        tags = tuple(sorted({float(v) for v in st["kvs"]})) if st is not None and st["kvs"] is not None else ()
        kvs = tuple(sorted({*r["levels"], *tags}))
        area = dec["area"].get(key) if key in dec.index else None
        names = {L.SITE.norm(name): src} if L.SITE.norm(name) else {}
        sites.append(Site(key, float(r["lon"]), float(r["lat"]), kvs, names, name or str(r["bus"]),
                          in_footprint=bool(area == AREA or inside[j]), graph_key=key))
        rows.append({"site": key, "site_name": name, "kind": r["kind"], "area": area, "zone": dec["sub"].get(key) if key in dec.index else None,
                     "area_confidence": float(dec["confidence"].get(key)) if key in dec.index else np.nan,
                     "operators": st["operators"] if st is not None else "", "kvs": list(kvs), "lon": float(r["lon"]), "lat": float(r["lat"])})
    return Network(sites, graph, pd.DataFrame(rows))


__all__ = ["AREA", "BUFFER_DEG", "Network", "footprint", "load", "slice_buses"]
