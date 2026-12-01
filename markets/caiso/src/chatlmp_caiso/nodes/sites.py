"""CAISO's candidate sites and the line graph, from the network slice (`network.west`, slice `caiso`).

A slice has one substation record per physical station: its name (OSM's, or a placeholder for an unnamed one), its buses
(one per voltage), and its coordinates. A **site** here is every station that is not a junction (`Junction n`) or a
placeholder for a tap. Its names come from OSM (source `osm`); a station without a name stays a site with no names, so a
published coordinate can still anchor it.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from chatlmp_markets.nodes.graph import WALK_KM, SiteGraph
from chatlmp_markets.nodes.matcher import Site

from .config import KV_CLASSES, LEXICON

_NOT_A_NAME = re.compile(r"^(Junction\b|Unmapped station\b|OSM -?\d+|P\d+$|G-?\d+$|plant tie\b)")
_KV_TAIL = re.compile(r"\s+[\d.]+$")


@dataclass
class Slice:
    sites: list[Site]
    graph: SiteGraph
    keys: dict[str, int]  # site id → site row
    meta: dict


def is_name(text: str) -> bool:
    return bool(text) and not _NOT_A_NAME.match(text)


def load(directory: Path | str) -> Slice:
    """The slice in `directory` (`case.json`, `case.npz`; bus columns as MATPOWER, `branch_kind` per branch)."""
    d = Path(directory)
    c = json.loads((d / "case.json").read_text())
    arrays = np.load(d / "case.npz")
    bus, branch = arrays["bus"], arrays["branch"]
    return build(c, bus, branch)


def build(c: dict, bus: np.ndarray, branch: np.ndarray) -> Slice:
    sub = np.asarray(c["bus_sub"], int)
    lon, lat = np.asarray(c["bus_lon"], float), np.asarray(c["bus_lat"], float)
    kv = bus[:, 9].astype(float)
    number = {int(n): i for i, n in enumerate(bus[:, 0])}
    subs: dict[int, list[int]] = {}
    for i, s in enumerate(sub):
        subs.setdefault(int(s), []).append(i)
    name_of = {int(k): str(v) for k, v in c["sub_names"].items()}
    junction = {s for s in subs if _junction(c["bus_names"][subs[s][0]], name_of.get(s, ""))}
    sites: list[Site] = []
    keys: dict[str, int] = {}
    for s in sorted(subs):
        if s in junction:
            continue
        idx = subs[s]
        name = _KV_TAIL.sub("", c["bus_names"][idx[0]]).replace(" (tie)", "")
        names = {LEXICON.norm(name): "osm"} if is_name(name) and LEXICON.norm(name) else {}
        key = str(s)
        keys[key] = len(sites)
        sites.append(Site(id=key, lon=float(np.mean(lon[idx])), lat=float(np.mean(lat[idx])),
                          kvs=tuple(sorted({float(kv[i]) for i in idx}, reverse=True)), names=names,
                          name=name if is_name(name) else "", graph_key=key))
    bus_rows = [(str(int(sub[i])), float(kv[i]), "junction" if int(sub[i]) in junction else "site") for i in range(len(sub))]
    lines = []
    for b, kind in zip(branch, c["branch_kind"]):
        if kind != "line":
            continue
        f, t = number[int(b[0])], number[int(b[1])]
        lines.append((f, t, _km(lon[f], lat[f], lon[t], lat[t])))
    walk = dict(WALK_KM) | {60.0: 80.0, 287.0: 300.0}
    graph = SiteGraph.from_tables(bus_rows, lines, classes=KV_CLASSES, walk_km=walk)
    return Slice(sites, graph, keys, c.get("meta", {}))


def _junction(bus_name: str, sub_name: str) -> bool:
    return bus_name.startswith("Junction ") or sub_name.startswith("Junction ")


def _km(lon0: float, lat0: float, lon1: float, lat1: float) -> float:
    cos = np.cos(np.radians((lat0 + lat1) / 2))
    return float(np.hypot((lon1 - lon0) * cos, lat1 - lat0) * 111.0)


__all__ = ["Slice", "load", "build", "is_name"]
