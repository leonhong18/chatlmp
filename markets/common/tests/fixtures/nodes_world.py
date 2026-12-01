"""A synthetic matching world: sites on a grid joined by 138 and 345 kV lines (some through taps), market stations
at most of them with abbreviated codes, filing names, county-like localities and a published station graph. The
truth is known, so precision is measured exactly. Nothing here is market data."""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from chatlmp_markets.nodes.graph import SiteGraph, StationGraph
from chatlmp_markets.nodes.lexicon import Lexicon
from chatlmp_markets.nodes.matcher import Anchor, Placement, Site, Target

LEX = Lexicon(owner="synthetic", suffixes=("SW",))
SYLLABLES = ["ka", "lo", "mir", "ten", "bra", "vo", "sel", "dun", "ra", "pek", "tor", "vin", "gal", "har", "nes", "qui",
             "zor", "bel", "cam", "dro", "fen", "gor", "lum", "mox", "nap", "ost", "pli", "rux", "sav", "tib"]


def _name(rng, used: set[str]) -> str:
    while True:
        n = "".join(rng.choice(SYLLABLES, 2)).title() + " " + "".join(rng.choice(SYLLABLES, 2)).title()
        if n not in used:
            used.add(n)
            return n


def abbrev(name: str) -> str:
    """A market-style code: the first two letters, then the consonants of the rest, at most six characters."""
    k = LEX.norm(name)
    rest = "".join(c for c in k[2:] if c not in "AEIOU")
    return (k[:2] + rest)[:6]


@dataclass
class World:
    sites: list[Site]
    targets: dict[str, Target]
    truth: dict[str, object]  # target → its site id
    placed: dict[str, Placement]
    anchors: list[Anchor]
    sgraph: StationGraph
    graph: SiteGraph
    open: list[str]


def build(seed: int = 0, nx: int = 18, ny: int = 14, share: float = 0.85, curated: float = 0.7,
          named: float = 0.75, twins: int = 8, decoded: float = 0.15) -> World:
    rng = np.random.default_rng(seed)
    used: set[str] = set()
    sites, buses, lines = [], [], []
    bus = {}
    grid = {}
    for i in range(nx):
        for j in range(ny):
            sid = 1000 + i * ny + j
            lon, lat = -100.0 + 0.1 * i + rng.normal(0, 0.01), 40.0 + 0.1 * j + rng.normal(0, 0.01)
            kvs = (345.0, 138.0) if (i % 3 == 0 and j % 3 == 0) else (138.0,)
            name = _name(rng, used)
            sites.append(Site(sid, lon, lat, kvs, {LEX.norm(name): "osm"}, name, True, f"Y{sid}"))
            grid[(i, j)] = sid
            for kv in kvs:
                bus[(f"Y{sid}", kv)] = len(buses)
                buses.append((f"Y{sid}", kv, "station"))
    # a few far-away twins: another site with the same name, on no line (a rival for the grade)
    for k in range(twins):
        src = sites[int(rng.integers(len(sites)))]
        sites.append(Site(5000 + k, src.lon + 3.0, src.lat + 2.0, src.kvs, dict(src.names), src.name, True, None))

    def km(a, b):
        return float(np.hypot((a.lon - b.lon) * np.cos(np.radians(40)), a.lat - b.lat) * 111.0)

    by = {s.id: s for s in sites}
    edges = []
    for (i, j), sid in grid.items():
        for di, dj in ((1, 0), (0, 1)):
            nb = grid.get((i + di, j + dj))
            if nb is None or rng.random() > 0.8:
                continue
            d = km(by[sid], by[nb])
            if rng.random() < 0.3:  # through a tap
                buses.append(("", 138.0, "junction"))
                tap = len(buses) - 1
                lines += [(bus[(f"Y{sid}", 138.0)], tap, d / 2), (tap, bus[(f"Y{nb}", 138.0)], d / 2)]
            else:
                lines.append((bus[(f"Y{sid}", 138.0)], bus[(f"Y{nb}", 138.0)], d))
            edges.append((sid, nb, 138.0, d))
        for di, dj in ((3, 0), (0, 3)):
            nb = grid.get((i + di, j + dj))
            if nb is not None and (f"Y{sid}", 345.0) in bus and (f"Y{nb}", 345.0) in bus:
                d = km(by[sid], by[nb])
                lines.append((bus[(f"Y{sid}", 345.0)], bus[(f"Y{nb}", 345.0)], d))
                edges.append((sid, nb, 345.0, d))
    g = SiteGraph.from_tables(buses, lines, classes=(345.0, 138.0))
    chosen = [sid for sid in grid.values() if rng.random() < share]
    targets, truth, placed, anchors = {}, {}, {}, []
    code_of = {}
    for sid in chosen:
        s = by[sid]
        code = abbrev(s.name)
        while code in targets:
            code = code[:5] + str(len(targets) % 10)
        names = {LEX.norm(code): "code"}
        if rng.random() < named:
            names[LEX.norm(s.name)] = f"filing rec-{sid}"
        zone = f"Z{int((s.lon + 100.0) > 0.9)}{int((s.lat - 40.0) > 0.7)}"
        targets[code] = Target(code, names, frozenset(s.kvs), zone)
        truth[code] = sid
        code_of[sid] = code
        loc = (s.lon + rng.normal(0, 0.05), s.lat + rng.normal(0, 0.04))
        anchors.append(Anchor(code, "locality", float(loc[0]), float(loc[1]), None, "high", "county", "point",
                              radius_km=20.0, row=f"county:{code}"))
    codes = list(targets)
    rng.shuffle(codes)
    ncur = int(curated * len(codes))
    for c in codes[:ncur]:
        s = by[truth[c]]
        placed[c] = Placement(c, s.id, s.lon, s.lat, "curated", "curated", review="owner-curated", site_name=s.name)
    for c in codes[ncur:]:  # a decoder-style record names the site of some of the open targets
        if rng.random() < decoded:
            s = by[truth[c]]
            anchors.append(Anchor(c, "site", s.lon, s.lat, s.id, "high", "decoder", s.name, row=f"decoder:{c}"))
    sg = StationGraph(((code_of[a], code_of[b], kv, d, "contingency") for a, b, kv, d in edges
                       if a in code_of and b in code_of), classes=(345.0, 138.0))
    return World(sites, targets, truth, placed, anchors, sg, g, sorted(codes[ncur:]))


__all__ = ["LEX", "World", "build", "abbrev"]
