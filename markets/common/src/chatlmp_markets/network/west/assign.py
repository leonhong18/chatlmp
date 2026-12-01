"""A station's balancing authority: the Western evidence on the shared resolver, `network.assign.resolve`.

The tiers, their order and the conflict rule are the resolver's, under its strict policy (`WEST_POLICY`: a conflict among
records leaves a station unassigned and listed). What is here is Western:

- operator tags resolved through `evidence.operator_area`, which reads a station's state, because WAPA, PacifiCorp and
  Tri-State each span several BAs;
- `plant_prior`, a weak hint from the EIA-860 plants nearby, for stations nothing answered;
- `BA_EXTENT`, which keeps a stray polygon ring, a plant prior or the graph from putting a BA where it cannot be;
- `propagate`, a last, weak step for nodes nothing answered (junctions and unnamed yards), through
  `network.assign.spread_majority`. It is marked `weak=True`, source `graph`, so a tie it creates is reported as weak.

Both weak steps record tier `polygon` on the `Assignment` (the weakest tier it has); the reports (`summarize`'s `by_tier`,
`assignment.csv`'s `tier`) name the step instead: `plant-prior` or `graph` (`report_tier`).
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field

import numpy as np
import pandas as pd
import shapely
from scipy.spatial import cKDTree

from ...nodes.areas import Assignment, AreaRecord, Branch, from_decision, in_rings, rings_of
from ..assign import Evidence, Policy, resolve as resolve_tiers, spread_majority
from .evidence import ALIAS, BA_EXTENT, GENERATION_ONLY, WEAK_PRIOR_OUTLINES, Stations, _metres, in_extent, operator_area

SIMPLIFY_DEG = 0.02
NEARBY_KM = 40.0  # how far the weak plant prior looks
NEARBY_MIN = 3  # plants that must vote
NEARBY_SHARE = 2 / 3  # the share the leading BA needs
LINE_SHARE = 0.6  # of the lines reaching a station that name a BA
WEST_POLICY = Policy(stop_on_conflict=True)
# WEAK_PRIOR_OUTLINES (evidence.py): hand-drawn, rough, for stations outside the United States that no record or
# operator tag places


def weak_prior_rings() -> dict[str, list[np.ndarray]]:
    return {a: [np.asarray(v, float)] for a, v in WEAK_PRIOR_OUTLINES.items()}


def rings_from(footprints: Mapping[str, shapely.Geometry], simplify_deg: float = SIMPLIFY_DEG) -> dict[str, list[np.ndarray]]:
    """Area → rings, from footprint geometries in lon/lat (`network.footprints`). A footprint is only a weak prior, so it
    is simplified first (`SIMPLIFY_DEG`); the point test multiplies points by vertices. An empty footprint gives no ring."""
    out: dict[str, list[np.ndarray]] = {}
    for area, geom in footprints.items():
        if geom is None or shapely.is_empty(geom):
            continue
        geom = shapely.make_valid(shapely.simplify(geom, simplify_deg))
        rings = [r for r in rings_of(shapely.geometry.mapping(geom)) if len(r) >= 4]
        if rings:
            out[area] = rings
    return out


@dataclass
class Resolved:
    assignment: dict[str, Assignment]
    records: list[AreaRecord] = field(default_factory=list)
    counts: dict = field(default_factory=dict)


def _operator_areas(ops: str | None, state: str | None, lat: float, lon: float) -> set[str]:
    return {a for a in (operator_area(o, state, float(lat), float(lon)) for o in str(ops or "").split(";") if o.strip()) if a}


def _line_area(line_ops: Mapping[str, int] | None, state: str | None, lat: float, lon: float) -> set[str]:
    """The BA most of the lines reaching a station are operated by (`LINE_SHARE` of the lines naming a BA), or nothing: a
    hub has several owners' lines, and only a clear majority of them says whose station it is."""
    votes: Counter = Counter()
    for op, n in (line_ops or {}).items():
        a = operator_area(op, state, float(lat), float(lon))
        if a:
            votes[a] += n
    if not votes:
        return set()
    area, n = votes.most_common(1)[0]
    return {area} if n / sum(votes.values()) >= LINE_SHARE else set()


def resolve(stations: Stations, records: Iterable[AreaRecord], polygons: Mapping[str, Sequence[np.ndarray]],
            state_of: Mapping[str, str], curated: Mapping[str, str] | None = None,
            line_operators: Mapping[str, Mapping[str, int]] | None = None) -> Resolved:
    """The assignment of every station (module docstring). `line_operators`: station → {operator tag: lines} of the OSM
    ways that reach it, read only when the station's own tag names no BA (`_line_area`)."""
    records = list(records)
    f = stations.frame
    line_operators = line_operators or {}
    rows = [Evidence(k, a, "curated", "curated") for k, a in (curated or {}).items() if a]
    rows += [Evidence(r.station, r.area, r.source, "record", detail=r.detail) for r in records]
    for key, ops, lon, lat in zip(f.key, f.operators, f.lon, f.lat):
        st = state_of.get(key)
        areas = _operator_areas(ops, st, lat, lon) or _line_area(line_operators.get(key), st, lat, lon)
        rows += [Evidence(key, a, "osm-operator", "operator") for a in sorted(areas)]
    positions = {k: (float(x), float(y)) for k, x, y in zip(f.key, f.lon, f.lat)}
    decided = resolve_tiers(f.key.tolist(), rows, polygons=polygons, positions=positions, policy=WEST_POLICY,
                            contains=lambda rings, x, y: in_rings(x, y, rings))
    assignment = {k: from_decision(d) for k, d in decided.items()}
    for k, a in assignment.items():  # a stray ring of a polygon does not reach across the map (`BA_EXTENT`)
        if a.tier == "polygon" and a.assigned and not in_extent(a.area, *positions[k]):
            assignment[k] = Assignment(k, None, "none")
    return Resolved(assignment, records, summarize(assignment, records))


def plant_prior(assignment: dict[str, Assignment], plants: pd.DataFrame, stations: Stations) -> dict[str, Assignment]:
    """Stations nothing answered take the BA of the EIA-860 plants within `NEARBY_KM`, when at least `NEARBY_MIN` of them
    vote and one BA has `NEARBY_SHARE`. Weak, like a polygon: it is a geographic hint, not a record of this station."""
    p = plants[plants.ba.ne("") & ~plants.ba.isin(GENERATION_ONLY)]
    if not len(p):
        return assignment
    tree = cKDTree(_metres(p.lon.to_numpy(float), p.lat.to_numpy(float)))
    f = stations.frame
    want = [i for i, k in enumerate(f.key) if not assignment.get(k, Assignment(k, None, "none")).assigned and not assignment.get(k, Assignment(k, None, "none")).conflict]
    if not want:
        return assignment
    hits = tree.query_ball_point(stations.xy[want], r=NEARBY_KM * 1000)
    ba = p.ba.to_numpy(object)
    out = dict(assignment)
    for i, near in zip(want, hits):
        if len(near) < NEARBY_MIN:
            continue
        v = Counter(ba[near]).most_common(1)[0]
        area = ALIAS.get(v[0], v[0])
        if v[1] / len(near) >= NEARBY_SHARE and in_extent(area, float(f.lon.iat[i]), float(f.lat.iat[i])):
            key = f.key.iat[i]
            out[key] = Assignment(key, area, "polygon", ("eia-860-nearby",), weak=True)
    return out


def propagate(assignment: dict[str, Assignment], branches: Iterable[Branch], positions: Mapping[str, tuple[float, float]] | None = None,
              rounds: int | None = None) -> dict[str, Assignment]:
    """Unanswered nodes (never a conflict) take the area most assigned neighbours have, a round at a time; a tie between
    areas leaves the node for a later round; a conflict then takes the leading candidate among its neighbours, weakly, and
    stays listed. With `positions`, a node only takes an area that can be there (`BA_EXTENT`). It spreads until nothing
    changes (`rounds` caps it)."""
    out = dict(assignment)
    pairs = [(b.a, b.b) for b in branches if b.a != b.b]
    for pair in pairs:
        for n in pair:
            out.setdefault(n, Assignment(n, None, "none"))
    guard = None if positions is None else (lambda area, n: in_extent(area, *positions[n]))
    placed = spread_majority({n: a.area for n, a in out.items()}, {n: a.conflict for n, a in out.items()}, pairs,
                             admissible=guard, rounds=rounds)
    for n, (area, via) in placed.items():
        out[n] = Assignment(n, area, "polygon", (via,), conflict=out[n].conflict, weak=True)
    return out


# the weak steps after the resolver record tier `polygon` on an `Assignment` (the weakest tier `nodes.areas` has); a
# report names the step itself, from the placement's source
WEAK_STEP = {"eia-860-nearby": "plant-prior", "graph": "graph", "conflict-graph": "graph"}


def report_tier(a: Assignment) -> str:
    """The tier a report gives a station: the resolver's, or `plant-prior` / `graph` for the weak steps after it."""
    if a.tier == "polygon" and len(a.sources) == 1 and a.sources[0] in WEAK_STEP:
        return WEAK_STEP[a.sources[0]]
    return a.tier


def summarize(assignment: Mapping[str, Assignment], records: Iterable[AreaRecord] = ()) -> dict:
    tiers = Counter(report_tier(a) if a.assigned else "unassigned" for a in assignment.values())
    conflicts = sum(1 for a in assignment.values() if a.conflict)
    return {"stations": len(assignment), "by_tier": dict(tiers), "conflicts": conflicts,
            "records_by_source": dict(Counter(r.source for r in records)),
            "by_area": dict(Counter(a.area for a in assignment.values() if a.assigned).most_common())}


def areas_frame(assignment: Mapping[str, Assignment]) -> pd.DataFrame:
    rows = [{"station": k, "area": a.area, "tier": report_tier(a), "weak": a.weak, "sources": ";".join(a.sources),
             "conflict": ";".join(a.conflict)} for k, a in assignment.items()]
    return pd.DataFrame(rows, columns=["station", "area", "tier", "weak", "sources", "conflict"])


__all__ = ["Resolved", "resolve", "plant_prior", "propagate", "summarize", "areas_frame", "rings_from", "weak_prior_rings",
           "WEAK_PRIOR_OUTLINES", "WEAK_STEP", "report_tier"]
