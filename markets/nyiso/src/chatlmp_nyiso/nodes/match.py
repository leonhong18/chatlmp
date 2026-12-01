"""NYISO's pricing-node match: published lists to the rebuilt network, with the shared matcher and its auto-accept rule.

**Targets are stations.** Generators of one station, and transmission nodes named after it, are one `Target`; a
PTID inherits its station's site. Points with no physical bus (`names.classify`: external, virtual, aggregate) are never
targets: they are listed as out of scope with that reason.

**What feeds it** (every source public, `sources`):

| Evidence | Source | Class it gives |
|---|---|---|
| The point's own name | P-19, P-66 | `name` |
| Station names, town, county | Gold Book III-2 | `name`; county `locality` |
| Coordinates | P-19 | `position` and a tight `locality` |
| Owner-reported PTID, plant, grid kV | EIA-860 | `anchor` (the reference set; hidden in the blind holdout) |
| Station pairs with kV | P-511A, P-33, CRPP Appendix 5.1 (names only) | `adjacency` |
| Subzone (transmission nodes) | P-66 and the P-19 coordinates of its subzone | a wide `locality` |

Masked bid files never feed it: `sources.refuse_masked` rejects such a path, and `CONFIG.masked_patterns` refuses a
numeric id or name that looks like one.

**Measuring the rule.** The rule's precision is measured on the reference set: a station whose yard an owner-reported PTID,
or a Gold Book station name joined to its EIA-860 plant, gives without using NYISO's coordinates. The P-19 point on one
yard is deliberately not part of that reference, because the coordinates are the evidence being tested. With the small
reference this makes, the holdout may not reach the rule's 50 accepts: then the gate is not open, and nothing is placed.
`run` also reports what would pass with the gate open (`would`), never applied.

**The two populations.** A station known only by a transmission-node code has neither P-19 coordinates nor a reference of
its own, so `run` measures it apart, by replaying the reference blind with only what a transmission node has (its code-style
name, its subzone), and places those stations only if that replay opens the gate on its own.
"""
from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
from pathlib import Path

import numpy as np
from chatlmp_markets.nodes import curation
from chatlmp_markets.nodes.graph import StationGraph
from chatlmp_markets.nodes.lexicon import kv_match
from chatlmp_markets.nodes.matcher import KM, Anchor, MatchConfig, Matcher, Mode, Model, Placement, Target, fit, gate

from . import names, network, sources
from .lexicon import LEXICON, code_names

CLUSTER_KM = 2.0  # generators of one name this close are one station
LOCALITY_KM = 3.0  # how far from its published coordinates a generator's yard can be
EIA_SITE_KM = 1.5  # an EIA-860 plant names the yard this close
EIA_P19_KM = 3.0  # an EIA-860 plant farther than this from the point's own coordinates is another place
EIA_OSM_KM = 3.0  # a mapped plant carrying the EIA code this close to the reported point gives its position
L2 = 0.05  # the logit's penalty (`NyisoMatcher`): the shared 0.5 holds every weight near zero on a reference this small
P19_SITE_KM = 0.35  # a P-19 point this close to exactly one yard marks that yard as the station's, for the reference
CONFIG = MatchConfig(accept=0.97, precision=0.99, min_sample=50, site_km=2.0, right_km=1.5, pool_km=15.0, pool_n=10,
                     zone_k=12, zone_ok=0.25, position_km=5.0, position_scale_km=2.0, locality_scale_km=50.0,
                     primary_sources=("osm", "osm-plant"), blind_sources=("eia860",),
                     masked_patterns=(r"\d{4,}",), rounds=4)


@dataclass
class Station:
    """One target in the making: its points and what the sources say about it."""

    id: str
    points: list[sources.Point] = field(default_factory=list)
    parsed: list[names.Parsed] = field(default_factory=list)
    names: dict[str, str] = field(default_factory=dict)
    kvs: set[float] = field(default_factory=set)
    zones: Counter = field(default_factory=Counter)
    subzones: Counter = field(default_factory=Counter)
    eia_kvs: set[float] = field(default_factory=set)  # the grid voltages EIA-860 reports for its plants

    @property
    def zone(self) -> str | None:
        return self.zones.most_common(1)[0][0] if self.zones else None

    @property
    def kind(self) -> str:
        return "generator" if any(p.source == "generators" for p in self.points) else "transmission"


@dataclass
class Inputs:
    points: list[sources.Point]
    priced: set[str]
    gold_book: list[sources.GoldBookRow]
    counties: dict[str, sources.County]
    eia860: list[sources.EiaPlant]
    edges: list[tuple[str, str, float, str]]  # (station code, station code, kV, source)
    day: str  # the lists' date
    records: list = field(default_factory=list)  # the adapters' rows of the lists


@dataclass
class Plan:
    """Everything the matcher reads, built from the sources."""

    stations: dict[str, Station]
    targets: list[Target]
    anchors: list[Anchor]
    out_of_scope: list[tuple[sources.Point, str]]
    target_of: dict[int, str]  # PTID → station id
    zone_points: list[sources.Point]
    edges: list[tuple]
    source_records: list = field(default_factory=list)  # the adapters' rows, for the dated registry
    reference_notes: dict[str, list[str]] = field(default_factory=dict)  # station → why a record is no reference
    fleets: dict[str, str] = field(default_factory=dict)  # station → why it is several places (never placed by the pass)


def _cos(lat: float) -> float:
    return math.cos(math.radians(lat))


def _km(lon0: float, lat0: float, lon1: float, lat1: float) -> float:
    return math.hypot((lon1 - lon0) * _cos(lat0), lat1 - lat0) * KM


def _cluster(points: list[sources.Point], km: float = CLUSTER_KM) -> list[list[sources.Point]]:
    """Points of one name, joined when within `km` of another in the group. Points with no coordinates are left to
    the caller."""
    n = len(points)
    parent = list(range(n))

    def find(a: int) -> int:
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    for i in range(n):
        for j in range(i):
            if _km(points[i].lon, points[i].lat, points[j].lon, points[j].lat) <= km:
                parent[find(i)] = find(j)
    groups: dict[int, list[sources.Point]] = defaultdict(list)
    for i, p in enumerate(points):
        groups[find(i)].append(p)
    return list(groups.values())


def _key(station: str) -> str:
    return LEXICON.norm(station) or re.sub(r"[^A-Z0-9]", "", station.upper())


def build_stations(inputs: Inputs) -> tuple[dict[str, Station], list[tuple[sources.Point, str]], dict[int, str]]:
    """Station targets and the out-of-scope points (module docstring). Stations hold only active points; an inactive
    one is out of scope with class `inactive`. A generator with no coordinates joins its name's one cluster, else
    stands alone."""
    gens: dict[str, list[sources.Point]] = defaultdict(list)
    parsed: dict[int, names.Parsed] = {}
    out: list[tuple[sources.Point, str]] = []
    nodes: list[sources.Point] = []
    for p in inputs.points:
        if not p.active:  # not placed, and listed with its reason (output.py: out_of_scope.csv)
            out.append((p, "inactive"))
            continue
        if p.source == "transmission-nodes":
            parsed[id(p)] = names.parse_node(p.name)
            nodes.append(p)
            continue
        q = names.parse_generator(p.name, p.zone)
        parsed[id(p)] = q
        if q.cls in ("external", "virtual", "aggregate"):
            out.append((p, q.cls))
            continue
        gens[_key(q.stations[0])].append(p)
    stations: dict[str, Station] = {}

    def add(sid: str, p: sources.Point) -> None:
        s = stations.setdefault(sid, Station(sid))
        q = parsed[id(p)]
        s.points.append(p)
        s.parsed.append(q)
        for n, src in code_names(q).items():
            s.names.setdefault(n, src)
        if q.kv:
            s.kvs.add(q.kv)
        s.zones[p.zone] += 1
        s.subzones[p.subzone] += 1

    for key, pts in gens.items():
        placed = [p for p in pts if p.lon is not None]
        groups = _cluster(placed) if placed else []
        for i, g in enumerate(groups):
            for p in g:
                add(f"G:{key}" + (f"#{i + 1}" if len(groups) > 1 else ""), p)
        for p in pts:
            if p.lon is not None:
                continue
            same = [i for i, g in enumerate(groups) if g[0].zone == p.zone]
            sid = f"G:{key}" + (f"#{same[0] + 1}" if len(groups) > 1 and len(same) == 1 else "") if len(same) == 1 else f"G:{key}~{p.ptid}"
            add(sid, p)
    for p in nodes:
        key = _key(parsed[id(p)].stations[0])
        gid = next((s for s in (f"G:{key}",) if s in stations and p.zone in stations[s].zones), None)
        add(gid or f"T:{key}", p)
    target_of: dict[int, str] = {}
    for s in stations.values():
        for p in s.points:
            target_of[p.ptid] = s.id
    return stations, out, target_of


def build_plan(inputs: Inputs, sites: list, plants: list[sources.OsmPlant] = ()) -> Plan:
    """Targets and anchors from the sources."""
    stations, out, target_of = build_stations(inputs)
    gb_by_ptid: dict[int, list[sources.GoldBookRow]] = defaultdict(list)
    for r in inputs.gold_book:
        gb_by_ptid[r.ptid].append(r)
    anchors: list[Anchor] = []
    seen: set[tuple] = set()

    def anchor(a: Anchor) -> None:
        k = (a.target, a.kind, a.lon, a.lat, a.source)
        if k not in seen:
            seen.add(k)
            anchors.append(a)

    # the published coordinates: a point (position) and a tight area (locality)
    p19 = [p for p in inputs.points if p.source == "generators" and p.lon is not None and p.active]
    for p in p19:
        sid = target_of.get(p.ptid)
        if sid is None:
            continue
        row = f"p19:{p.ptid}"
        anchor(Anchor(sid, "position", p.lon, p.lat, source="nyiso-p19", detail=p.name, row=row))
        anchor(Anchor(sid, "locality", p.lon, p.lat, source="nyiso-p19", detail=p.name, radius_km=LOCALITY_KM, row=row))
    # Gold Book: the station's own name, and its county
    for sid, s in stations.items():
        for p in s.points:
            for r in gb_by_ptid.get(p.ptid, ()):
                n = LEXICON.norm(r.station)
                if n and not n.isdigit():
                    s.names.setdefault(n, "goldbook")
                c = inputs.counties.get(r.county)
                if c is not None:
                    anchor(Anchor(sid, "locality", c.lon, c.lat, source="goldbook-county", detail=f"{r.station} in {c.name}",
                                  radius_km=c.radius_km, row=f"gb:{r.ptid}"))
    # subzones, from the coordinates of the generators in them: for stations with no coordinates of their own
    subzone_pts: dict[str, list[sources.Point]] = defaultdict(list)
    for p in p19:
        if not names.is_external(p.zone):
            subzone_pts[p.subzone].append(p)
    subzones: dict[str, tuple[float, float, float]] = {}
    for sz, pts in subzone_pts.items():
        lon, lat = float(np.mean([p.lon for p in pts])), float(np.mean([p.lat for p in pts]))
        radius = float(np.percentile([_km(lon, lat, p.lon, p.lat) for p in pts], 90)) + 10.0
        subzones[sz] = (lon, lat, radius)
    for sid, s in stations.items():
        sz = s.subzones.most_common(1)[0][0]
        if sz in subzones:
            lon, lat, r = subzones[sz]
            anchor(Anchor(sid, "locality", lon, lat, source="nyiso-subzone", detail=sz, radius_km=r, row=f"sz:{sz}"))
    # the reference set: where public records independent of the station names say each station is
    site_xy = np.array([[s.lon, s.lat] for s in sites]) if sites else np.zeros((0, 2))

    def site_distances(lon: float, lat: float) -> np.ndarray:
        return np.hypot((site_xy[:, 0] - lon) * _cos(lat), site_xy[:, 1] - lat) * KM if len(site_xy) else np.zeros(0)

    by_target: dict[str, list[tuple[object, float, float, str, str]]] = defaultdict(list)
    p19_of: dict[str, list[tuple[float, float]]] = defaultdict(list)
    for p in p19:
        sid = target_of.get(p.ptid)
        if sid is not None:
            p19_of[sid].append((p.lon, p.lat))
    osm_refs: dict[int, list[tuple[float, float]]] = defaultdict(list)
    for q in plants:
        for code in q.eia:
            osm_refs[code].append((q.lon, q.lat))
    ambiguous: dict[str, list[str]] = defaultdict(list)
    def plant_rows(sid: str, plant: sources.EiaPlant) -> None:
        lon, lat = plant.lon, plant.lat
        near_osm = [q for q in osm_refs.get(plant.plant, ()) if _km(lon, lat, q[0], q[1]) <= EIA_OSM_KM]
        if near_osm:  # the mapper's position of this very plant, the plant's own EIA code on it
            lon, lat = min(near_osm, key=lambda q: _km(lon, lat, q[0], q[1]))
        nm = LEXICON.norm(plant.name)
        if nm and not nm.isdigit():
            stations[sid].names.setdefault(nm, "eia860 plant")
        if plant.grid_kv:
            stations[sid].kvs.add(plant.grid_kv)
            stations[sid].eia_kvs.add(plant.grid_kv)
        d = site_distances(lon, lat)
        order = np.argsort(d)
        near = [int(i) for i in order[:6] if d[int(i)] <= EIA_SITE_KM]
        fit = [i for i in near if plant.grid_kv is None or any(kv_match(k, plant.grid_kv) for k in sites[i].kvs)]
        pick = fit or near
        if not pick:
            ambiguous[sid].append(f"EIA-860 plant {plant.name}: no yard within {EIA_SITE_KM} km")
            return
        i = pick[0]
        by_target[sid].append((sites[i].id, float(sites[i].lon), float(sites[i].lat), plant.name, f"eia:{plant.plant}", lon, lat))

    linked: set[tuple[str, int]] = set()
    for plant in inputs.eia860:
        for ptid in sorted(plant.ptids):
            sid = target_of.get(ptid)
            if sid is not None and (sid, plant.plant) not in linked:
                linked.add((sid, plant.plant))
                plant_rows(sid, plant)
    by_county: dict[str, list[sources.EiaPlant]] = defaultdict(list)
    for plant in inputs.eia860:
        by_county[re.sub(r"[^A-Z]", "", plant.county.upper())].append(plant)
    for sid, s in stations.items():
        for p in s.points:
            for r in gb_by_ptid.get(p.ptid, ()):
                c = inputs.counties.get(r.county)
                pool = by_county.get(re.sub(r"(COUNTY|[^A-Z])", "", c.name.upper()), ()) if c else ()
                key = LEXICON.norm(r.station)
                ranked = sorted(((max(LEXICON.tier(key, LEXICON.norm(q.name)), LEXICON.tier(LEXICON.norm(q.name), key)), q.plant) for q in pool),
                                reverse=True) if key else []
                best = ranked[0][0] if ranked else 0
                hits = [q for q in pool if best >= 1 and q.plant in {pl for ti, pl in ranked if ti == best}]
                if len(hits) == 1 and (sid, hits[0].plant) not in linked:
                    linked.add((sid, hits[0].plant))
                    plant_rows(sid, hits[0])
    # A fleet: one PTID for plants in several towns, or several plants at several yards. Its one price point has no one bus.
    fleets: dict[str, str] = {}
    for sid, s in stations.items():
        for p in s.points:
            towns = sorted({r.town for r in gb_by_ptid.get(p.ptid, ())})
            if len(towns) > 1:
                fleets[sid] = f"PTID {p.ptid} is a fleet: the Gold Book lists it in {len(towns)} towns ({', '.join(towns[:4])})"
    for sid, rows in by_target.items():
        if len({r[0] for r in rows}) > 1:
            fleets.setdefault(sid, f"a fleet: {len(rows)} EIA-860 plants report this point at {len({r[0] for r in rows})} yards")
    eia_site: dict[str, tuple] = {}
    for sid, rows in sorted(by_target.items()):
        own = p19_of.get(sid, ())
        pool = rows
        if len({r[0] for r in rows}) > 1:  # many plants, many yards: the fleet's plant that is at the point, if one is
            pool = [r for r in rows if own and any(_km(r[5], r[6], lo, la) <= EIA_P19_KM for lo, la in own)]
        if len({r[0] for r in pool}) != 1:
            ambiguous[sid].append(f"{len(rows)} EIA-860 plants report this point at {len({r[0] for r in rows})} yards")
            continue
        eia_site[sid] = pool[0]
        if own and not any(_km(pool[0][5], pool[0][6], lo, la) <= EIA_P19_KM for lo, la in own):
            ambiguous[sid].append(f"EIA-860 places it {min(_km(pool[0][5], pool[0][6], lo, la) for lo, la in own):.1f} km from the P-19 point")
    # A P-19 point on exactly one yard marks that yard as its station's, for the reference only. Its row is the P-19
    # locality's, so the policy never counts the two as two classes of evidence.
    p19_site: dict[str, tuple] = {}
    first_ptid = {sid: next((p.ptid for p in stations[sid].points if p.lon is not None), None) for sid in stations}
    for sid, pts in p19_of.items():
        hits: set[int] = set()
        for lon, lat in pts:
            close = np.flatnonzero(site_distances(lon, lat) <= P19_SITE_KM)
            hits |= set(int(i) for i in close) if len(close) == 1 else {-1}
        if len(hits) == 1 and -1 not in hits:
            i = next(iter(hits))
            p19_site[sid] = (sites[i].id, float(sites[i].lon), float(sites[i].lat))
    for sid in sorted({*eia_site, *p19_site}):
        e, q = eia_site.get(sid), p19_site.get(sid)
        if e is not None and q is not None and e[0] != q[0] and _km(e[1], e[2], q[1], q[2]) > CONFIG.right_km:
            ambiguous[sid].append(f"EIA-860 names yard {e[0]}, the P-19 point yard {q[0]}")
            continue
        if e is not None:
            anchor(Anchor(sid, "site", e[1], e[2], e[0], "high", "eia860", e[3], independent=True, row=e[4]))
        if q is not None and (e is None or e[0] == q[0]):
            anchor(Anchor(sid, "site", q[1], q[2], q[0], "medium", "nyiso-p19-site", "P-19 point on one yard", independent=True,
                          row=f"p19:{first_ptid[sid]}"))
    targets = [Target(s.id, dict(s.names), frozenset(s.kvs), s.zone, s.subzones.most_common(1)[0][0])
               for s in sorted(stations.values(), key=lambda x: x.id)]
    # station graph: only pairs whose both ends resolve to one target
    by_name: dict[str, set[str]] = defaultdict(set)
    for s in stations.values():
        for n in s.names:
            by_name[n].add(s.id)
    edges: list[tuple] = []
    for a, b, kv, src in inputs.edges:
        ta, tb = by_name.get(LEXICON.norm(a), set()), by_name.get(LEXICON.norm(b), set())
        if len(ta) == 1 and len(tb) == 1:
            edges.append((next(iter(ta)), next(iter(tb)), kv, None, src))
    zone_points = [p for p in p19 if not names.is_external(p.zone)]
    return Plan(stations, targets, anchors, out, target_of, zone_points, edges, list(inputs.records), dict(ambiguous), fleets)


# ---- station pairs ---------------------------------------------------------------------------------------------------
_FACILITY = re.compile(r"^\s*(\S+)\s+(\d+)\s+(\S+)\s+(\d+)\b")
_APPX = re.compile(r"/\s*([A-Z0-9_.' -]+?)(?:\s+(\d{2,3}))?\s+TO\s+([A-Z0-9_.' -]+?)\s+(\d{2,3})\s*KV?", re.I)


def edges_from_constraints(records) -> list[tuple[str, str, float, str]]:
    """Station pairs from limiting-constraint facility names (`VLKSPRNG 138 DUNE_RD 138 1`, invented)."""
    out = []
    for r in records:
        m = _FACILITY.match(str(r.facility))
        if m and m.group(2) == m.group(4):
            out.append((m.group(1), m.group(3), float(m.group(2)), "limiting-constraints"))
    return out


def edges_from_appendix(path: Path) -> list[tuple[str, str, float, str]]:
    """Station pairs from CRPP Appendix 5.1's line descriptions (`PELTIGH TO MARCHESTER 345KV`, invented); only the names, never
    its bus numbers."""
    out = []
    for line in Path(path).read_text(encoding="utf-8", errors="replace").splitlines():
        m = _APPX.search(line)
        if m:
            out.append((m.group(1).strip(), m.group(3).strip(), float(m.group(4)), "crpp-5.1"))
    return out


# ---- the run ---------------------------------------------------------------------------------------------------------
def _zone_placements(plan: Plan) -> tuple[list[Target], dict[str, Placement]]:
    """The published coordinates as labelled points for zone consistency: pseudo-targets of a method the holdout
    and the training ignore (`METHODS`), never placed on a site."""
    targets, placed = [], {}
    for p in plan.zone_points:
        t = f"z:{p.ptid}"
        targets.append(Target(t, {}, frozenset(), p.zone))
        placed[t] = Placement(t, None, float(p.lon), float(p.lat), "match-fusion", "high", "zone label from the P-19 list")
    return targets, placed


class NyisoMatcher(Matcher):
    """The shared matcher with NYISO's regularisation (`L2`): the reference set here is small (tens of stations, not
    ERCOT's thousands), so the shared penalty holds every weight near zero and no site reaches the rule's p. The blind
    holdout measures the result, as it does the shared default."""

    def train(self, exclude=(), S=None) -> Model:
        exclude = set(exclude)
        S = S or self.state()
        groups = []
        for t, truth in sorted(self.truth().items()):
            if t in exclude or t not in self.targets:
                continue
            for mode in (Mode(located=False), Mode(names=False, located=False), Mode(located=False, drop=truth[:2]),
                         Mode(names=False, located=False, drop=truth[:2])):
                sites, X = self.candidates(t, S, mode)
                if len(X):
                    groups.append((X, -1 if mode.drop is not None else self._label(sites, truth)))
        return fit(groups, l2=L2)


def _matcher(plan: Plan, net: network.Network, *, anchors=None, targets=None, curated=None) -> Matcher:
    zt, zp = _zone_placements(plan)
    placed, barred, held, _ = curation.effective(curated or {})
    known = {t.id for t in plan.targets}
    placed = {k: v for k, v in placed.items() if k in known}
    graph = StationGraph(plan.edges, stations=known)
    return NyisoMatcher([*(targets or plan.targets), *zt], net.sites, lexicon=LEXICON, anchors=plan.anchors if anchors is None else anchors,
                   station_graph=graph, site_graph=net.graph, placements={**zp, **placed},
                   barred={k: v for k, v in barred.items() if k in known}, held=(held & known) | set(plan.fleets), config=CONFIG)


def transmission_regime(plan: Plan) -> tuple[list[Target], list[Anchor], set[str]]:
    """The reference set replayed as if each were a transmission-node station: no coordinates and no Gold Book county,
    only the subzone's wide locality; no Gold Book names; its own truth still in the `site` anchors (hidden blind)."""
    refs = {a.target for a in plan.anchors if a.kind == "site"}
    keep, drop = {"site"}, {"nyiso-p19", "goldbook-county"}
    subzone: dict[str, Anchor] = {}  # (reference anchors are hidden blind, so which of the two sources gave one is immaterial)
    for a in plan.anchors:
        if a.kind == "locality" and a.source == "nyiso-subzone":
            subzone[str(a.detail)] = a
    anchors = [a for a in plan.anchors if a.target in refs and a.kind in keep]
    zones = {s.id: s.subzones.most_common(1)[0][0] for s in plan.stations.values()}
    for t in refs:
        a = subzone.get(zones[t])
        if a is not None:
            anchors.append(replace(a, target=t, row=f"sz:{zones[t]}"))
    targets = [replace(t, names={n: src for n, src in t.names.items() if src.startswith("code")})
               for t in plan.targets if t.id in refs]
    return targets, [a for a in anchors if a.source not in drop], refs


def area_anchors(plan: Plan) -> list[Anchor]:
    """What a station has when its own coordinates are set aside: the reference `site` anchors (hidden blind), county and
    subzone. The model this trains does not know where the published coordinates are."""
    return [a for a in plan.anchors if a.source != "nyiso-p19"]


def eia_anchors(plan: Plan) -> list[Anchor]:
    """Everything but the P-19 yard reference: for the check of the P-19-visible pass against EIA-860 alone."""
    return [a for a in plan.anchors if a.source != "nyiso-p19-site"]


def run(inputs: Inputs, net: network.Network, *, curated: dict | None = None, folds: int = 5, seed: int = 0) -> dict:
    """The whole match (module docstring).

    - `gate`: the blind holdout with everything in view but the reference itself, against EIA-860 (the owner-reported or
      Gold-Book-linked plant's yard, never the coordinates' own yard). It is the auto-accept rule's gate.
    - `area` and `tx`: the name-and-area replays (reported; `tx` also gates stations known only by a transmission code).
    - The pass: generators with the coordinates in view under `gate`; stations known only by a transmission-node code
      with the name-and-area model, under `gate` and `tx` both.
    """
    plan = build_plan(inputs, net.sites, net.plants)
    full = _matcher(plan, net, anchors=eia_anchors(plan), curated=curated)
    gate_rep = full.holdout(folds=folds, seed=seed)
    gate_ok = gate(gate_rep, CONFIG.accept, CONFIG.precision, CONFIG.min_sample)
    area_m = _matcher(plan, net, anchors=area_anchors(plan), curated=curated)
    area_rep = area_m.holdout(folds=folds, seed=seed)
    tx_targets, tx_anchors, refs = transmission_regime(plan)
    tx_m = _matcher(plan, net, anchors=tx_anchors, targets=tx_targets)
    tx_rep = tx_m.holdout(folds=folds, seed=seed)
    tx_gate = gate(tx_rep, CONFIG.accept, CONFIG.precision, CONFIG.min_sample)
    tx_only = {s.id for s in plan.stations.values() if s.kind == "transmission"}
    model = full.train(exclude=(), S=full.state())
    result = full.run(model=model, gate_report=gate_rep, todo=[t.id for t in plan.targets if t.id not in tx_only and t.id not in full.placed])
    area_model = area_m.train(exclude=(), S=area_m.state())
    tx_report = gate_rep if tx_gate.get("ok") is True and gate_ok.get("ok") is True else None  # both, or nothing is placed
    tx_result = area_m.run(model=area_model, gate_report=tx_report, todo=[t for t in sorted(tx_only) if t not in area_m.placed])
    # What the rule would place were its gates open: the same pass with the gate skipped, kept apart and never applied.
    would = {t: top for t, top in full.run(model=model, force=True, todo=[t.id for t in plan.targets if t.id not in tx_only and t.id not in full.placed]).placed.items()}
    would_tx = {t: top for t, top in area_m.run(model=area_model, force=True, todo=[t for t in sorted(tx_only) if t not in area_m.placed]).placed.items()}
    return {"plan": plan, "matcher": full, "area_matcher": area_m, "result": result, "tx_result": tx_result, "model": model,
            "area_model": area_model, "holdout": gate_rep, "gate": gate_ok, "area_holdout": area_rep, "tx_holdout": tx_rep,
            "tx_gate": tx_gate, "tx_only": tx_only, "refs": refs, "would": {**would, **would_tx}, "inputs_priced": inputs.priced}


def to_json(obj):
    """A report's numbers as plain JSON values."""
    if isinstance(obj, dict):
        return {str(k): to_json(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [to_json(v) for v in obj]
    if isinstance(obj, (np.floating,)):
        return float(obj)
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, Path):
        return str(obj)
    return obj


__all__ = ["CLUSTER_KM", "CONFIG", "EIA_P19_KM", "EIA_SITE_KM", "Inputs", "L2", "LOCALITY_KM", "NyisoMatcher", "Plan", "Station", "area_anchors",
           "build_plan", "build_stations", "edges_from_appendix", "edges_from_constraints", "eia_anchors", "run", "to_json", "transmission_regime"]
