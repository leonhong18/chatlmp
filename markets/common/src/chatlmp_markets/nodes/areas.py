"""Assigning stations to market areas, and finding the ties.

**Assignment.** A station's area comes from the first source that answers, in this order:

0. **Curated**: a person's area decision (the curation store's `area` action) stands above everything.
1. **Records**: what a public record says about the station, such as EIA-860's plant balancing-authority codes and
   EIA-861's utility-to-BA mapping. A market's own files (a registry, a contingency list, generator zones) may add
   records only on the machine of the user who downloaded them, through the local enrich step (`network.enrich`),
   whose output is never shipped. Records that disagree are a **conflict**: the station is left unassigned and listed
   for curation. A lower source never overrides records that answered.
2. **OSM `operator` tags**, through the market's operator → area table (`operator_areas`). Operators that map to two
   areas are a conflict too; an operator the table does not know answers nothing.
3. **Polygons** (market footprints: EIA-861 service territories over Census county points, or outlines drawn by hand;
   `network.footprints`), a weak prior only: exactly one containing polygon assigns the area with `weak=True`;
   overlapping polygons (PJM ∩ MISO, SPP ∩ MISO in the Upper Great Plains) are a conflict.

**Ties.** A tie is any branch whose two terminals sit in different areas (`ties`). A branch with an unassigned
terminal is never a tie: it is listed in `TieReport.unresolved`, so the tie set is checked, by voltage, against the
published tie lists (`tie_counts`, `compare_counts`).
"""
from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal

import numpy as np

from .graph import KV_CLASSES, kv_class

Tier = Literal["curated", "record", "operator", "polygon", "none"]


@dataclass(frozen=True)
class AreaRecord:
    """One record placing a station in an area: `source` names the record (`eia-861`, `eia-860`, or a local file the
    user enriches with), `detail` what it says."""

    station: str
    area: str
    source: str
    detail: str = ""


@dataclass(frozen=True)
class Assignment:
    station: str
    area: str | None
    tier: Tier
    sources: tuple[str, ...] = ()
    conflict: tuple[str, ...] = ()  # the areas the deciding tier named, when they disagree
    weak: bool = False

    @property
    def assigned(self) -> bool:
        return self.area is not None


def norm_operator(op: str) -> str:
    """An operator tag in compare form: upper case, `&` as AND, punctuation and repeated spaces out."""
    s = str(op).upper().replace("&", " AND ")
    return re.sub(r"\s+", " ", re.sub(r"[^A-Z0-9 ]", " ", s)).strip()


def in_rings(lon: np.ndarray, lat: np.ndarray, rings: Sequence[np.ndarray], tol: float = 0.0) -> np.ndarray:
    """Points inside a polygon (the even-odd rule over every ring, so holes and multipolygons work), or within `tol`
    degrees of it (tested at the four offsets). ERCOT's footprint test (`stations._in_rings`)."""
    lon, lat = np.asarray(lon, float), np.asarray(lat, float)
    out = np.zeros(len(lon), bool)
    offsets = [(0, 0)] + ([(tol, 0), (-tol, 0), (0, tol), (0, -tol)] if tol else [])
    for dx, dy in offsets:
        x, y = lon + dx, lat + dy
        hit = np.zeros(len(lon), bool)
        for r in rings:
            r = np.asarray(r, float)
            x0, y0, x1, y1 = r[:-1, 0], r[:-1, 1], r[1:, 0], r[1:, 1]
            cross = ((y0[None] > y[:, None]) != (y1[None] > y[:, None])) & (
                x[:, None] < x0[None] + (y[:, None] - y0[None]) * (x1 - x0)[None] / np.where(y1 == y0, 1e-12, y1 - y0)[None])
            hit ^= cross.sum(1) % 2 == 1
        out |= hit
    return out


def rings_of(geojson: Mapping) -> list[np.ndarray]:
    """Every ring of a GeoJSON geometry, feature or feature collection (Polygon and MultiPolygon)."""
    if geojson.get("type") == "FeatureCollection" or "features" in geojson:
        return [r for f in geojson["features"] for r in rings_of(f)]
    g = geojson.get("geometry", geojson)
    if g["type"] == "Polygon":
        return [np.asarray(r, float) for r in g["coordinates"]]
    if g["type"] == "MultiPolygon":
        return [np.asarray(r, float) for poly in g["coordinates"] for r in poly]
    raise ValueError(f"not a polygon geometry: {g['type']}")


def from_decision(d) -> Assignment:
    """A `network.assign.Decision` in this module's form: the areas of a conflict without their tier tags, sorted, and
    `weak` for the polygon tier."""
    return Assignment(d.station, d.area, d.tier, d.sources, tuple(sorted(c.split(":", 1)[1] for c in d.conflict)),
                      d.tier == "polygon")


def assign(stations: Iterable[str], records: Iterable[AreaRecord] = (), operators: Mapping[str, str] | None = None,
           operator_areas: Mapping[str, str] | None = None, polygons: Mapping[str, Sequence[np.ndarray]] | None = None,
           positions: Mapping[str, tuple[float, float]] | None = None, curated: Mapping[str, str] | None = None,
           polygon_tol: float = 0.0) -> dict[str, Assignment]:
    """Station → Assignment, by the precedence of the module docstring. `operators`: station → its OSM `operator`
    tag (several joined with `;`); `operator_areas`: operator (any spelling; compared by `norm_operator`) → area;
    `polygons`: area → its rings; `positions`: station → (lon, lat), for the polygon step. The tiers are
    `network.assign.resolve` under its strict policy (imported here because `network` is the heavier package)."""
    from ..network.assign import Evidence, Policy, resolve

    opmap = {norm_operator(k): v for k, v in (operator_areas or {}).items()}
    rows = [Evidence(s, a, "curated", "curated") for s, a in (curated or {}).items() if a]
    rows += [Evidence(r.station, r.area, r.source, "record", detail=r.detail) for r in records]
    for s, tag in (operators or {}).items():
        norm = [norm_operator(o) for o in re.split(r"\s*;\s*", tag or "") if o.strip()]
        rows += [Evidence(s, a, "osm-operator", "operator", detail=tag) for a in sorted({opmap[o] for o in norm if o in opmap})]
    decided = resolve(stations, rows, polygons=polygons, positions=positions, policy=Policy(stop_on_conflict=True),
                      contains=lambda rings, lon, lat: in_rings(lon, lat, rings, polygon_tol))
    return {s: from_decision(d) for s, d in decided.items()}


@dataclass(frozen=True)
class Branch:
    """A physical branch between two stations: `kind` line, transformer or dc."""

    id: str
    a: str
    b: str
    kv: float | None = None
    kind: str = "line"


@dataclass(frozen=True)
class Tie:
    branch: str
    a: str
    b: str
    area_a: str
    area_b: str
    kv: float | None
    kind: str
    weak: bool  # an end was assigned only by a polygon

    @property
    def pair(self) -> tuple[str, str]:
        return tuple(sorted((self.area_a, self.area_b)))


@dataclass
class TieReport:
    ties: list[Tie] = field(default_factory=list)
    internal: dict[str, int] = field(default_factory=dict)  # area → branches inside it
    unresolved: list[Branch] = field(default_factory=list)  # an end unassigned (or in conflict)


def ties(branches: Iterable[Branch], assignment: Mapping[str, Assignment]) -> TieReport:
    """Every branch whose two ends are assigned to different areas; the rest counted inside their area or listed
    as unresolved."""
    rep = TieReport()
    internal: Counter = Counter()
    for br in branches:
        a, b = assignment.get(br.a), assignment.get(br.b)
        if a is None or b is None or not a.assigned or not b.assigned:
            rep.unresolved.append(br)
        elif a.area == b.area:
            internal[a.area] += 1
        else:
            rep.ties.append(Tie(br.id, br.a, br.b, a.area, b.area, br.kv, br.kind, a.weak or b.weak))
    rep.internal = dict(sorted(internal.items()))
    return rep


def tie_counts(found: Iterable[Tie], classes: Iterable[float] = KV_CLASSES) -> dict[tuple[str, str, float | None], int]:
    """(area, area, kV class) → number of ties, the area pair sorted; a kV that is no class counts under None."""
    out: Counter = Counter()
    for t in found:
        out[(*t.pair, kv_class(t.kv, classes) if t.kv is not None else None)] += 1
    return dict(sorted(out.items(), key=lambda kv: (kv[0][0], kv[0][1], -(kv[0][2] or 0))))


def compare_counts(ours: Mapping[tuple, int], published: Mapping[tuple, int]) -> list[dict]:
    """Per (area, area, kV class), ours against a published tie list (EIA-930 pairs, SPP's tie flows): only the keys
    that differ, with the difference."""
    out = []
    for k in sorted(set(ours) | set(published), key=lambda k: (k[0], k[1], -(k[2] or 0))):
        a, b = ours.get(k, 0), published.get(k, 0)
        if a != b:
            out.append({"areas": (k[0], k[1]), "kv": k[2], "ours": a, "published": b, "diff": a - b})
    return out


__all__ = ["AreaRecord", "Assignment", "Branch", "Tie", "TieReport", "Tier", "assign", "from_decision", "ties", "tie_counts",
           "compare_counts", "in_rings", "rings_of", "norm_operator"]
