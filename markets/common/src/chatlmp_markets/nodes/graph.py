"""Graph adjacency: the station graph a market publishes, walked on the physical line graph.

Two graphs meet here:

- **The market's station graph** (`StationGraph`): edges between the market's own station names at one voltage,
  from what it publishes, read from the user's own copy: a contingency list whose branches join bus-model substations
  (PJM), binding constraints and contingencies (ERCOT), the from/to stations of a shift-factor file (MISO), constraint
  ids (CAISO). `StationGraph.neighbours(code)` gives (neighbour, kV, filed km, sources).
- **The physical line graph** (`SiteGraph`): buses are (site, kV class) or junctions (taps a circuit passes
  through), joined by lines. `reach(site, kV)` walks it from an anchored site: the sites one site-hop away (through
  junctions only) and, through a site in `free` (no market station sits there), two hops away, with the path length.
  The voltage classes and walk caps are parameters.

A candidate site for a station is **adjacent** when one of the station's published neighbours is already placed and
a circuit at the element's kV runs one site-hop from the neighbour's site to the candidate. That is the `adjacency`
evidence class of the matcher (`matcher.py`).
"""
from __future__ import annotations

import heapq
import math
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

# North American transmission classes; a market narrows them (ERCOT: 345, 138, 115, 69)
KV_CLASSES = (765.0, 500.0, 345.0, 230.0, 161.0, 138.0, 115.0, 100.0, 69.0)
KV_TOL = 0.12
WALK_KM = {765.0: 600.0, 500.0: 500.0, 345.0: 400.0, 230.0: 250.0, 161.0: 200.0, 138.0: 160.0, 115.0: 80.0,
           100.0: 100.0, 69.0: 120.0}


def kv_class(kv: object, classes: Iterable[float] = KV_CLASSES, tol: float = KV_TOL) -> float | None:
    """The transmission class of a kV value (within `tol`, relative), else None."""
    try:
        v = float(kv)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(v) or v <= 0:
        return None
    classes = tuple(classes)
    best = min(classes, key=lambda c: abs(v - c) / c)
    return best if abs(v - best) / best <= tol else None


@dataclass(frozen=True)
class StationEdge:
    """One published element between two market stations: a < b, its kV class, a filed length (NaN when none),
    and the sources that name it."""

    a: str
    b: str
    kv: float
    km: float = math.nan
    sources: tuple[str, ...] = ()


class StationGraph:
    """The market's station adjacency: one edge per (a, b, kV class), its sources merged and the median filed km."""

    def __init__(self, edges: Iterable[tuple] = (), classes: Iterable[float] = KV_CLASSES, tol: float = KV_TOL,
                 stations: set[str] | None = None):
        """`edges`: (a, b, kV[, km[, source]]) rows. A row whose ends are equal or unknown (not in `stations`, when
        given), or whose kV is no class, is left out; transformers (two kVs) are not edges and are never passed."""
        self.classes = tuple(classes)
        acc: dict[tuple[str, str, float], tuple[list[float], set[str]]] = {}
        for row in edges:
            a, b, kv = str(row[0] or "").strip(), str(row[1] or "").strip(), row[2]
            km = float(row[3]) if len(row) > 3 and row[3] is not None else math.nan
            src = str(row[4]) if len(row) > 4 and row[4] is not None else ""
            k = kv_class(kv, self.classes, tol)
            if not a or not b or a == b or k is None or (stations is not None and (a not in stations or b not in stations)):
                continue
            key = (min(a, b), max(a, b), k)
            kms, srcs = acc.setdefault(key, ([], set()))
            if math.isfinite(km):
                kms.append(km)
            if src:
                srcs.add(src)
        self.edges = tuple(StationEdge(a, b, k, _median(kms), tuple(sorted(srcs))) for (a, b, k), (kms, srcs) in sorted(acc.items()))
        nb: dict[str, list[tuple[str, float, float, tuple[str, ...]]]] = defaultdict(list)
        for e in self.edges:
            nb[e.a].append((e.b, e.kv, e.km, e.sources))
            nb[e.b].append((e.a, e.kv, e.km, e.sources))
        self._nb = dict(nb)

    def neighbours(self, code: str) -> list[tuple[str, float, float, tuple[str, ...]]]:
        return list(self._nb.get(code, ()))

    def neighbour_codes(self, code: str) -> set[str]:
        return {n for n, *_ in self._nb.get(code, ())}

    def __len__(self) -> int:
        return len(self.edges)


def _median(xs: list[float]) -> float:
    if not xs:
        return math.nan
    s = sorted(xs)
    m = len(s) // 2
    return s[m] if len(s) % 2 else (s[m - 1] + s[m]) / 2


@dataclass
class SiteGraph:
    """The physical line graph. Build it with `from_tables`."""

    node: list[str]  # bus → site key, "" for a junction
    kv: list[float | None]  # bus → kV class
    adj: list[list[tuple[int, float]]]  # bus → [(bus, km)]
    bus_of: dict[tuple[str, float], int]  # (site, kV class) → bus
    walk_km: Mapping[float, float] = field(default_factory=lambda: dict(WALK_KM))
    default_walk_km: float = 200.0

    @classmethod
    def from_tables(cls, buses: Iterable[tuple], lines: Iterable[tuple], classes: Iterable[float] = KV_CLASSES,
                    tol: float = KV_TOL, walk_km: Mapping[float, float] | None = None) -> "SiteGraph":
        """`buses`: (site key, kV, kind) rows in bus order, `kind` "junction" for a tap (its key is ignored);
        `lines`: (from bus, to bus, km) by bus row (a NaN or missing km counts 0). The first bus of a site at a class
        is that site's bus at the class."""
        classes = tuple(classes)
        node, kvl, bus_of = [], [], {}
        for i, (key, kv, kind) in enumerate(buses):
            junction = str(kind) == "junction"
            node.append("" if junction else str(key))
            k = kv_class(kv, classes, tol)
            kvl.append(k)
            if not junction and k is not None:
                bus_of.setdefault((str(key), k), i)
        adj: list[list[tuple[int, float]]] = [[] for _ in node]
        for f, t, km in lines:
            km = float(km) if km is not None and math.isfinite(float(km)) else 0.0
            adj[int(f)].append((int(t), km))
            adj[int(t)].append((int(f), km))
        return cls(node, kvl, adj, bus_of, dict(walk_km) if walk_km is not None else dict(WALK_KM))

    def sites(self) -> set[str]:
        return {k for k in self.node if k}

    def kvs(self, site: str) -> tuple[float, ...]:
        return tuple(sorted({k for (s, k) in self.bus_of if s == site}))

    def reach(self, site: str, kv: float, free: set[str] | frozenset = frozenset(),
              max_hops: int = 2) -> dict[str, tuple[int, float]]:
        """Sites a circuit at `kv` can run to from `site`: site → (site-hops, path km). One hop passes junctions only;
        a second continues through a site in `free`. Paths longer than the class's walk cap are not walked."""
        b0 = self.bus_of.get((site, kv))
        if b0 is None:
            return {}
        cap = self.walk_km.get(kv, self.default_walk_km)
        best: dict[str, tuple[int, float]] = {}
        done: dict[tuple[int, int], float] = {}
        heap = [(0.0, 0, b0)]
        while heap:
            km, hops, b = heapq.heappop(heap)
            if done.get((b, hops), math.inf) <= km:
                continue
            done[(b, hops)] = km
            for nb, w in self.adj[b]:
                d = km + w
                if d > cap:
                    continue
                y = self.node[nb]
                if not y:
                    heapq.heappush(heap, (d, hops, nb))
                    continue
                if y == site:
                    continue
                h = hops + 1
                if y not in best or (h, d) < best[y]:
                    best[y] = (h, d)
                if h < max_hops and y in free:
                    heapq.heappush(heap, (d, h, nb))
        return best


__all__ = ["KV_CLASSES", "KV_TOL", "WALK_KM", "kv_class", "StationEdge", "StationGraph", "SiteGraph"]
