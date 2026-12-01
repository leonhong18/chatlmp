"""The IESO matching pipeline, from parsed inputs to accepted matches and the queue.

Targets are **stations**, the part of a location's name before its level (`locations.parse`), since IESO publishes
prices per resource but the network is yards. Each `Target` carries its code-side names, the published generator names
of its family (source `gen-capability`, kept out of the blind holdout), and its kV where the code states one.

**References** are the targets whose site a record identifies, independent of the OSM station-name match the matcher
itself makes (`references`):
- a bus node (invented: `QUILLRIDGE-230:LMP`) names a station and a voltage, and a site must carry that voltage;
- a generator family in `GenOutputCapability` states its fuel and its capability, and an OSM plant at the site must
  agree on the fuel (and on the size, when both are stated).
Exactly one site must qualify; a generator with two candidates is no reference.

**Second evidence class.** Ontario publishes no station graph (the constraint names are circuit names, without their
stations). The second class is the electrical locality, or an adjacency that puts a candidate one circuit from an
electrical neighbour's yard on the rebuilt network (both in `electrical`).

**The gate.** Run first on the references, blind (`Matcher.holdout`). Only an open gate (`gate`) lets a site be placed;
if it is shut, everything goes to the queue. Everything else (below p, below grade high, policy failures, stations the
network has no yard for) goes to the queue with its evidence.
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

import numpy as np
from chatlmp_markets.nodes import Anchor, Matcher, Placement, Site, SiteGraph, StationGraph, Target, gate
from chatlmp_markets.nodes.curation import AGENT_CURATED
from chatlmp_markets.nodes.lexicon import Lexicon, kv_match
from chatlmp_markets.nodes.matcher import Result, method_of

from . import config as C
from . import electrical as E
from .lexicon import FAMILY_LEXICON, LEXICON, code_names
from .locations import Location, parse

FUEL = {"NUCLEAR": {"nuclear"}, "HYDRO": {"hydro", "hydropneumatic"}, "GAS": {"gas", "oil", "diesel", "biogas"},
        "WIND": {"wind"}, "SOLAR": {"solar"}, "BIOFUEL": {"biomass", "biogas", "waste", "wood"},
        "OTHER": {"battery"}}
SIZE_RATIO = 1.8  # a generator family may exceed its plant's stated MW by at most this factor (units differ by the day)
PLANT_LARGER = 8.0  # a plant may be this much larger than the family: one plant can hold several families (OAKA, OAKB)


@dataclass(frozen=True)
class GenFamily:
    """A generator family as `references` needs it: the published name, its fuel and size."""

    key: str
    fuel: str
    mw: float


@dataclass(frozen=True)
class SitePlant:
    """An OSM plant at a site: its fuel and stated output, for corroboration."""

    name: str
    source: str
    mw: float | None
    km: float = 0.0  # from the yard


@dataclass
class Outcome:
    locations: dict[str, Location]
    targets: dict[str, Target]
    references: dict[str, dict]
    anchors: list[Anchor]
    holdout: dict
    gate: dict
    result: Result
    electrical: E.Factors
    held: frozenset = frozenset()
    diagnostic: dict | None = None  # the holdout with agent-curated references counted; never a gate


def family(station: str, lexicon: Lexicon = FAMILY_LEXICON) -> str:
    """A station's family: its code without a yard suffix or trailing unit number (`QUILLBESS1` → `QUILL`)."""
    bare = re.sub(r"\d+$", "", station) or station  # the unit number first: QUILLBESS1 ends in a digit, not in BESS
    return re.sub(r"\d+$", "", min(lexicon.code_names(bare), key=len)) or station


def station_of(locations: Iterable[str]) -> tuple[dict[str, Location], dict[str, str]]:
    """Parsed locations, and location → station for the ones with a station. A demand-response aggregator stays
    priced at its station but does not represent it: it is left out of the station's electrical series when the
    station has any other location (`usable_for_series`)."""
    parsed = {loc: parse(loc) for loc in locations}
    return parsed, {loc: p.station for loc, p in parsed.items() if p.station is not None}


def usable_for_series(parsed: Mapping[str, Location], stations: Mapping[str, str]) -> dict[str, str]:
    has_plain = {stations[l] for l, p in parsed.items() if l in stations and not p.resource.endswith("_DRA")}
    return {l: s for l, s in stations.items() if not parsed[l].resource.endswith("_DRA") or s not in has_plain}


def build_targets(parsed: Mapping[str, Location], gens: Sequence[GenFamily], gen_links: Mapping[str, str],
                  lexicon: Lexicon = LEXICON, zones: Mapping[str, str] | None = None) -> dict[str, Target]:
    """One target per station; names, kVs, the generator family names (`gen_links`: family key → station) and the
    electrical zone (`electrical.zones`)."""
    kvs: dict[str, set[float]] = defaultdict(set)
    stations: set[str] = set()
    for p in parsed.values():
        if p.station is None:
            continue
        stations.add(p.station)
        if p.kv is not None:
            kvs[p.station].add(p.kv)
    fam_names: dict[str, set[str]] = defaultdict(set)
    for g in gens:
        st = gen_links.get(g.key)
        if st:
            fam_names[st].add(g.key)
    out = {}
    for s in sorted(stations):
        names = dict(code_names(s, lexicon))
        for raw in fam_names.get(s, ()):
            n = lexicon.norm(raw)
            if n:
                names.setdefault(n, "gen-capability")
        out[s] = Target(s, names=names, kvs=frozenset(kvs[s]), zone=(zones or {}).get(s), origin="published")
    return out


def link_generators(gens: Sequence[GenFamily], stations: Iterable[str], lexicon: Lexicon = LEXICON) -> dict[str, str]:
    """A generator family's station: the code written the same way (`QUILLRIDGE`), else the one code the family's name
    and the code's stem fit at the prefix tier (`CEDAR BEACH` and `CEDARCGS`, `HERON` and `HERONFLS`). A
    family with no such station, or two, is left unlinked."""
    stems = {s: lexicon.code_names(s) for s in stations}
    exact: dict[str, list[str]] = defaultdict(list)
    for s in stations:
        exact[s.replace(" ", "")].append(s)
    out = {}
    for g in gens:
        key = re.sub(r"[^A-Z0-9]", "", g.key.upper())
        if len(exact.get(key, ())) == 1:
            out[g.key] = exact[key][0]
            continue
        n = lexicon.norm(g.key) or key
        fits = [s for s, names in stems.items()
                if any(lexicon.tier(n, c) >= 2 or lexicon.tier(c, n) >= 2 for c in names if len(c) >= 5)]
        if len(fits) == 1:
            out[g.key] = fits[0]
    return out


def _size_ok(family_mw: float, plant_mw: float | None) -> bool:
    """The published family and the OSM plant are about the same size, when both state one (a family at 0 MW was out)."""
    if not plant_mw or family_mw <= 0:
        return True
    return family_mw <= SIZE_RATIO * plant_mw and plant_mw <= PLANT_LARGER * family_mw


def references(targets: Mapping[str, Target], sites: Sequence[Site], gens: Sequence[GenFamily], gen_links: Mapping[str, str],
               plants_at: Mapping[object, Sequence[SitePlant]], lexicon: Lexicon = LEXICON) -> tuple[dict[str, dict], list[Anchor]]:
    """The reference targets and their `site` anchors (module docstring). A target's reference is its record agreeing
    with exactly one site by name at the prefix tier or better."""
    by_name: dict[str, list[Site]] = defaultdict(list)
    for s in sites:
        for n in s.names:
            by_name[n[:3]].append(s)

    def hits(names: Iterable[str]) -> list[Site]:
        found = {}
        for c in names:
            if len(c) < 4:
                continue
            for s in by_name.get(c[:3], ()):
                if any(lexicon.tier(c, n) >= 2 for n in s.names):
                    found[s.id] = s
        return list(found.values())

    refs: dict[str, dict] = {}
    anchors: list[Anchor] = []

    for t in targets.values():  # bus nodes: the market's own file gives station and voltage
        if not t.kvs:
            continue
        cands = [s for s in hits(n for n, src in t.names.items() if src == "code")
                 if any(kv_match(kv, k, 0.06) for kv in s.kvs for k in t.kvs)]
        if len(cands) == 1:
            s = cands[0]
            anchors.append(Anchor(t.id, "site", s.lon, s.lat, s.id, "high", "market-bus-node",
                                  f"{t.id} at {sorted(t.kvs)} kV", row=f"bus:{t.id}"))
            refs[t.id] = {"site": s.id, "site_name": s.name, "lon": s.lon, "lat": s.lat, "kvs": list(s.kvs),
                          "record": "market-bus-node", "detail": f"{t.id} at {sorted(t.kvs)} kV"}

    for g in gens:  # generators: a public capability record's fuel and size against an OSM plant at the site
        st = gen_links.get(g.key)
        if st is None or st in refs:
            continue
        allowed = FUEL.get(g.fuel, set())
        cands = []
        for s in hits(targets[st].names):
            for p in plants_at.get(s.id, ()):
                if p.source in allowed and _size_ok(g.mw, p.mw):
                    cands.append((s, p))
        # One plant with several yards near it can be one complex (a generating station and its switchyard), so take the
        # nearest yard, but only if the yard is named for the plant itself or no other yard is near that plant. A yard
        # that merely lies beside a plant is no record of where the plant connects.
        plants_found = {p.name for _, p in cands}
        if len(plants_found) == 1:
            s, p = min(cands, key=lambda c: c[1].km)
            yards = sum(any(x.name == p.name for x in v) for v in plants_at.values())
            own = any(lexicon.tier(c, n) >= 2 and src == "osm" for c in targets[st].names for n, src in s.names.items())
            cands = [(s, p)] if own or yards == 1 else []
        else:
            cands = list({s.id: (s, p) for s, p in cands}.values())
        if len(cands) == 1:
            s, p = cands[0]
            d = f"{g.key}: {g.fuel} {g.mw:.0f} MW; OSM plant {p.name}, {p.source}, {p.mw if p.mw is not None else '?'} MW"
            anchors.append(Anchor(st, "site", s.lon, s.lat, s.id, "high", "gen-capability+osm-plant", d, row=f"gen:{g.key}"))
            refs[st] = {"site": s.id, "site_name": s.name, "lon": s.lon, "lat": s.lat, "kvs": list(s.kvs),
                        "record": "gen-capability+osm-plant", "detail": d}
    return refs, anchors


def locality_anchors(F: E.Factors, refs: Mapping[str, Mapping], families: Mapping[str, str],
                     cfg: E.ElectricalConfig = C.ELECTRICAL) -> list[Anchor]:
    positions = {t: (r["lon"], r["lat"]) for t, r in refs.items()}
    return list(E.locality(F, positions, families, cfg).values())


def match(parsed: Mapping[str, Location], records: Iterable, gens: Sequence[GenFamily], sites: Sequence[Site],
          plants_at: Mapping[object, Sequence[SitePlant]], *, lexicon: Lexicon = LEXICON,
          config=C.CONFIG, electrical: E.ElectricalConfig = C.ELECTRICAL, folds: int = C.HOLDOUT_FOLDS,
          seed: int = C.HOLDOUT_SEED, input_kinds: Iterable[str] = ("ieso-public-report", "osm-network", "osm-plants"),
          curated: Mapping[str, Placement] | None = None, site_graph: SiteGraph | None = None,
          barred: Mapping[str, list] | None = None, held: Iterable[str] = (),
          agent_barred: Mapping[str, list] | None = None, agent_held: Iterable[str] = ()) -> Outcome:
    """The whole pipeline over parsed inputs: targets, references, localities, the blind holdout, the gate, then the
    pass the gate allows. `curated`: placements decided in curation (`curation.effective`). A person's are references:
    the matcher never moves them and the holdout hides them fold by fold. An agent's are model judgement, so they feed
    neither the gate nor the pass; they only give `Outcome.diagnostic`, a holdout that counts them (the shared
    `reference="all-curated"` rule), which opens nothing. `site_graph`: the rebuilt network's lines, for the adjacency
    class (`electrical.edges`); without it only the locality can be the second class.

    Curated rejects (`curation.effective`): a barred site is no candidate, a held target is never placed. `barred` and
    `held` are a person's: they shape the holdout, the gate and the pass. `agent_barred` and `agent_held` are an
    agent's: they only withhold placements from the pass (and count in the diagnostic), and never reach the model, the
    holdout or the gate, since a held reference leaves the holdout's count and could open the gate."""
    C.check_inputs(input_kinds)
    stations = {l: p.station for l, p in parsed.items() if p.station is not None}
    gen_links = link_generators(gens, sorted(set(stations.values())), lexicon)
    series = E.factors(records, usable_for_series(parsed, stations), electrical.min_reference)
    targets = build_targets(parsed, gens, gen_links, lexicon, E.zones(series, electrical.zones))
    refs, ref_anchors = references(targets, sites, gens, gen_links, plants_at, lexicon)
    fams = {s: family(s) for s in targets}
    curated = dict(curated or {})
    person = {t: p for t, p in curated.items() if p.review != AGENT_CURATED}
    graph = StationGraph(E.edges(series, fams, electrical) if site_graph is not None else ())
    held, agent_held = frozenset(held), frozenset(agent_held)
    barred, agent_barred = dict(barred or {}), dict(agent_barred or {})
    every_bar = {t: [*barred.get(t, []), *agent_barred.get(t, [])] for t in {*barred, *agent_barred}}

    def build(placements: Mapping[str, Placement], bars: Mapping[str, list], holds: frozenset,
              reference: str = "owner") -> tuple[Matcher, list[Anchor]]:
        known = {**refs, **{t: {"lon": p.lon, "lat": p.lat} for t, p in placements.items() if t not in refs}}
        anchors = [*ref_anchors, *locality_anchors(series, known, fams, electrical)]
        return Matcher(targets.values(), sites, lexicon=lexicon, anchors=anchors, station_graph=graph,
                       site_graph=site_graph, config=config, placements=placements, barred=bars, held=holds,
                       reference=reference), anchors

    m, anchors = build(person, barred, held)  # the gate's: a person's decisions only
    holdout = m.holdout(folds=folds, seed=seed)
    g = gate(holdout, config.accept, config.precision, config.min_sample)
    model = m.train()
    if agent_held or agent_barred:  # the pass withholds an agent's rejects too, on the gate's model
        m = build(person, every_bar, held | agent_held)[0]
    result = m.run(model=model, gate_report=holdout)
    agent_labels = len(person) < len(curated) or agent_held or agent_barred
    diagnostic = (build(curated, every_bar, held | agent_held, "all-curated")[0].holdout(folds=folds, seed=seed)
                  if agent_labels else None)
    return Outcome(parsed, targets, refs, anchors, holdout, g, result, series, held | agent_held, diagnostic)


def queue_reason(target: str, result: Result, placed: Mapping[str, dict], held: Iterable[str] = ()) -> str:
    """Why a target is in the queue, in the matcher's own terms."""
    if target in set(held):
        return "held by a curated reject"
    sites = result.scored.get(target, [])
    if not sites:
        return "no candidate site in the network"
    top = sites[0]
    if not result.gate.get("ok"):
        return "the gate is not open"
    if target in placed:
        return "accepted"
    if top["p"] < result.accept:
        return f"p {top['p']:.3f} below {result.accept}"
    if top["grade"] != "high":
        return f"grade {top['grade']}, not high"
    if not top["policy_ok"]:
        return f"no second evidence class ({top['classes']})"
    return "lost its site to a likelier target"


def coverage(result: Result, targets: Mapping[str, Target], sites: Sequence[Site], parsed: Mapping[str, Location],
             curated: Mapping[str, Placement] | None = None) -> dict:
    """Coverage by station, by location and by the voltage of the placed sites, automatic and curated apart (`auto`,
    and `all` with the curated ones). A location counts as placed when its station is, aggregates being left out of the
    denominator. By voltage, a site counts at its highest level on the network."""
    by_site = {s.id: s for s in sites}
    node_locs = [l for l, p in parsed.items() if p.station is not None]
    by_kind_total = Counter(parsed[l].kind for l in node_locs)
    kv_sites = Counter(_top_class(s.kvs) for s in sites)

    def part(site_of: Mapping[str, object]) -> dict:
        kinds = Counter(parsed[l].kind for l in node_locs if parsed[l].station in site_of)
        kv = Counter(_top_class(by_site[v].kvs) for v in site_of.values() if v in by_site)
        yards = Counter(_top_class(by_site[v].kvs) for v in set(site_of.values()) if v in by_site)
        return {"stations_placed": len(site_of), "locations_placed": sum(parsed[l].station in site_of for l in node_locs),
                "by_kind": {k: {"total": v, "placed": kinds.get(k, 0)} for k, v in sorted(by_kind_total.items())},
                "stations_by_site_kv": _keyed(kv), "yards_used_by_kv": _keyed(yards)}

    auto = {t: top["site"] for t, top in result.placed.items()}
    return {"stations_total": len(targets), "locations_total": len(node_locs), "network_sites_by_kv": _keyed(kv_sites),
            "auto": part(auto), "all": part({**auto, **{t: p.site for t, p in (curated or {}).items()}})}


def _keyed(counts: Counter) -> dict:
    return {str(k): v for k, v in sorted(counts.items(), key=lambda kv: str(kv[0]))}


def _top_class(kvs: Sequence[float]) -> object:
    return float(max(kvs)) if len(kvs) else "unknown"


def plants_at_sites(sites: Sequence[Site], plants: Sequence, km: float = 3.0, ref_lat: float = 46.0) -> dict[object, list[SitePlant]]:
    """Which OSM plants are at each site (within `km` of the yard)."""
    if not plants or not sites:
        return {}
    lon = np.array([p.lon for p in plants], float)
    lat = np.array([p.lat for p in plants], float)
    cos = float(np.cos(np.radians(ref_lat)))
    out: dict[object, list[SitePlant]] = {}
    for s in sites:
        d = np.hypot((lon - s.lon) * cos, lat - s.lat) * 111.0
        rows = [SitePlant(plants[j].name, plants[j].source, plants[j].mw, float(d[j])) for j in np.flatnonzero(d <= km)]
        if rows:
            out[s.id] = rows
    return out


__all__ = ["FUEL", "GenFamily", "SitePlant", "Outcome", "family", "station_of", "usable_for_series", "build_targets",
           "link_generators", "references", "locality_anchors", "match", "queue_reason", "coverage", "plants_at_sites",
           "method_of"]
