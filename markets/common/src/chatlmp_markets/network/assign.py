"""Assign stations to market areas from evidence, the first source that answers.

Polygons and maps never draw a seam: a station's area comes from what is known about that station, in tiers, and every
answer keeps the evidence behind it and a confidence.

| tier | what answers | base confidence |
|---|---|---|
| `curated` | a person's decision, or a published named trap (a line that crosses another utility's territory) | 0.99 |
| `record` | a published record about the station: a plant's balancing authority, a market's registry or contingency list, a published constraint or flowgate string | by source, see `Policy.sources` |
| `operator` | OSM `operator` tags, on the station or the lines reaching it, through an operator table | by source |
| `polygon` | a seed polygon, only when exactly one contains the station (a weak prior: overlaps answer nothing) | 0.35 |
| `graph` | nothing above answered: the nearest assigned stations along the network | 0.2, falling with distance |

The rules:

- Each tier answers or passes. A tier's evidence for two areas is a **conflict**: the area with at least `dominance`
  times the next one's weight wins at a reduced confidence and the conflict is recorded; otherwise the tier does not
  answer and the next one is asked, the conflict recorded.
- A lower tier never overrides a higher one that answered.
- The polygon tier is a prior only, and it is confined to stations in exactly one polygon. A station in two polygons
  (PJM ∩ MISO, the SPP ∩ MISO overlap in the Upper Great Plains) gets no polygon answer: the interleaved systems there
  are assigned by operators and records, or by the graph. Even inside one polygon, a label stands only until the
  station's neighbours at the record or operator tiers agree on another area (`Policy.polygon_override`).
- `graph` is reached only when every other tier passed, and never crosses a `barrier` edge (an asynchronous tie). The
  area with the most neighbour confidence wins and the others are recorded as a conflict; a tie between the leading
  areas waits for a later round, and a station still tied when the spread stops stays unassigned with its conflict and
  the source `graph-tie`; the stations reached only through tied ones get `graph-behind-tie`.

This is the one resolver of the repository. What differs by region is data and `Policy`, not code: the East's collectors
(`network.east_evidence`) make `Evidence` rows and use the default policy. The West (`network.west.assign`) and the generic
`nodes.areas.assign` use `Policy(stop_on_conflict=True)`, where any disagreement inside a tier leaves the station unassigned
and listed for curation, and no lower tier is asked. The West then runs `spread_majority` for its junctions and unnamed yards.

Nothing here reads files or knows a market.
"""
from __future__ import annotations

import itertools
import math
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np

TIERS = ("curated", "record", "operator", "polygon", "graph")


@dataclass(frozen=True)
class Evidence:
    """One row of evidence: `source` names it (`eia860-ref`, `pjm-contingency`, `osm-station-operator`, ...), `tier` is
    one of `TIERS`, `weight` scales its vote within its tier, `detail` says what it says, `sub` is a local area when known
    (a MISO local balancing area, a PJM zone, a NYISO zone), and `confidence` overrides the source's base.

    Weights are added within a tier, so the rows of one tier share one scale: in the `record` tier a record is one vote
    (a source with several rows for one station, such as EIA-860's plants, splits its one vote among them)."""

    station: str
    area: str
    source: str
    tier: str
    weight: float = 1.0
    detail: str = ""
    sub: str | None = None
    confidence: float | None = None

    def __post_init__(self):
        if self.tier not in TIERS:
            raise ValueError(f"evidence tier {self.tier!r}: expected one of {TIERS}")
        if not (math.isfinite(self.weight) and self.weight > 0):
            raise ValueError(f"evidence weight {self.weight!r} for {self.station}: expected a positive finite number")


@dataclass(frozen=True)
class Decision:
    """A station's area, with what decided it: `tier`, `sources`, `confidence`, the `sub` area when the deciding tier
    named one, `conflict` (the areas a tier named in disagreement, deciding or not, tagged with the tier) and every
    piece of `evidence` for the station, deciding or not."""

    station: str
    area: str | None
    tier: str
    confidence: float
    sources: tuple[str, ...] = ()
    sub: str | None = None
    conflict: tuple[str, ...] = ()
    evidence: tuple[Evidence, ...] = ()

    @property
    def assigned(self) -> bool:
        return self.area is not None


@dataclass
class Policy:
    """The numbers of the resolver. `sources` overrides the base confidence per evidence source, `dominance` is how
    much heavier the top area must be to win a conflict, `conflict_factor` scales the confidence of a conflict's winner,
    `agreement_bonus` is added for each further distinct source that agrees (capped at 0.99), and `graph_rounds` caps
    the graph tier's rounds: None (the default) spreads until nothing changes; a cap lists each station it left that an
    assigned station still reached, with the source `graph-rounds-limit`. `stop_on_conflict` makes a tier's disagreement final: the station stays unassigned, with
    the areas listed in `conflict`, and neither `dominance` nor a lower tier decides it; overlapping polygons count."""

    sources: Mapping[str, float] = field(default_factory=lambda: {
        "eia860-ref": 0.92, "eia860-near": 0.72, "eia860-owner": 0.65, "pjm-contingency": 0.88, "spp-node-area": 0.88,
        "spp-generator": 0.9, "flowgate-owner": 0.85, "nyiso-generator": 0.9, "nyiso-node": 0.88, "ieso-generator": 0.9,
        "osm-station-operator": 0.75, "osm-line-operator": 0.62})
    base: Mapping[str, float] = field(default_factory=lambda: {"curated": 0.99, "record": 0.8, "operator": 0.7, "polygon": 0.35, "graph": 0.2})
    dominance: float = 2.0
    conflict_factor: float = 0.6
    agreement_bonus: float = 0.04
    graph_rounds: int | None = None
    graph_decay: float = 0.92
    polygon_override: int = 2  # this many strong neighbours agreeing on another area override a polygon label
    stop_on_conflict: bool = False


def _confidence(tier: str, sources: Sequence[str], ev: Sequence[Evidence], pol: Policy) -> float:
    vals = [e.confidence if e.confidence is not None else pol.sources.get(e.source, pol.base[tier]) for e in ev]
    return min(0.99, max(vals) + pol.agreement_bonus * max(0, len(set(sources)) - 1))


def _tier_answer(tier: str, ev: Sequence[Evidence], pol: Policy) -> tuple[str | None, str | None, list[str], tuple[str, ...], float]:
    """(area, sub, sources, conflict, confidence) for the evidence of one tier, area None when the tier does not answer."""
    if not ev:
        return None, None, [], (), 0.0
    votes: dict[str, float] = defaultdict(float)
    for e in ev:
        votes[e.area] += e.weight
    ranked = sorted(votes.items(), key=lambda kv: (-kv[1], kv[0]))
    conflict: tuple[str, ...] = ()
    if len(ranked) > 1:
        conflict = tuple(a for a, _ in ranked)
        if pol.stop_on_conflict or ranked[0][1] < pol.dominance * ranked[1][1]:
            return None, None, sorted({e.source for e in ev}), conflict, 0.0
    area = ranked[0][0]
    agree = [e for e in ev if e.area == area]
    sources = sorted({e.source for e in agree})
    conf = _confidence(tier, sources, agree, pol)
    if conflict:
        conf *= pol.conflict_factor
    subs = sorted({e.sub for e in agree if e.sub})
    sub = subs[0] if len(subs) == 1 else None
    return area, sub, sources, conflict, conf


def resolve(stations: Iterable[str], evidence: Iterable[Evidence], *, polygons: Mapping[str, Any] | None = None,
            positions: Mapping[str, tuple[float, float]] | None = None, adjacency: Iterable[tuple[str, str]] = (),
            barrier: Iterable[tuple[str, str]] = (), policy: Policy | None = None,
            contains: Callable[[Any, np.ndarray, np.ndarray], np.ndarray] | None = None) -> dict[str, Decision]:
    """Station key → `Decision`. `polygons` is area → shapely geometry (lon/lat), `positions` station → (lon, lat) for the
    polygon tier, `adjacency` the station pairs the graph tier walks (line connections), `barrier` those it must not
    cross. Stations with no evidence at all get a `Decision` whose area is None and tier `none`. `contains(polygon, lon, lat)`
    replaces the polygon test when `polygons` are not shapely geometries (`shapely.contains_xy` by default)."""
    pol = policy or Policy()
    stations = list(dict.fromkeys(stations))
    # `adjacency` and `barrier` are read once, here: the polygon override and the graph tier walk the same neighbours
    walk = adjacency is not None
    banned = {frozenset(b) for b in barrier}
    nbrs: dict[str, set[str]] = defaultdict(set)
    for a, b in adjacency if walk else ():
        if a != b and frozenset((a, b)) not in banned:
            nbrs[a].add(b)
            nbrs[b].add(a)
    by_station: dict[str, dict[str, list[Evidence]]] = defaultdict(lambda: defaultdict(list))
    all_ev: dict[str, list[Evidence]] = defaultdict(list)
    for e in evidence:
        by_station[e.station][e.tier].append(e)
        all_ev[e.station].append(e)
    out: dict[str, Decision] = {}
    undecided: list[str] = []
    pending_conflict: dict[str, tuple[str, ...]] = {}
    for s in stations:
        decided = False
        conflict_all: tuple[str, ...] = ()
        for tier in TIERS[:3]:  # curated, record, operator: the tiers that have rows
            ev = by_station[s].get(tier, [])
            area, sub, sources, conflict, conf = _tier_answer(tier, ev, pol)
            if conflict:
                conflict_all = conflict_all + tuple(f"{tier}:{a}" for a in conflict)
            if area is not None or (conflict and pol.stop_on_conflict):
                out[s] = Decision(s, area, tier, conf, tuple(sources), sub, conflict_all, tuple(all_ev[s]))
                decided = True
                break
        if not decided:
            undecided.append(s)
            pending_conflict[s] = conflict_all
    # the polygon tier
    positions = positions or {}
    if polygons and undecided:
        if contains is None:
            import shapely

            contains = shapely.contains_xy
        have = [s for s in undecided if s in positions]
        if have:
            lon = np.array([positions[s][0] for s in have], float)
            lat = np.array([positions[s][1] for s in have], float)
            inside = {a: contains(g, lon, lat) for a, g in polygons.items()}
            still = []
            for i, s in enumerate(have):
                hits = sorted(a for a, v in inside.items() if v[i])
                if len(hits) == 1:
                    ev = Evidence(s, hits[0], "polygon", "polygon", detail="one seed polygon contains the station")
                    out[s] = Decision(s, hits[0], "polygon", pol.base["polygon"], ("polygon",), None,
                                      pending_conflict[s], tuple(all_ev[s]) + (ev,))
                elif len(hits) > 1 and pol.stop_on_conflict:
                    out[s] = Decision(s, None, "polygon", 0.0, ("polygon",), None,
                                      pending_conflict[s] + tuple(f"polygon:{a}" for a in hits), tuple(all_ev[s]))
                else:
                    if len(hits) > 1:
                        pending_conflict[s] = pending_conflict[s] + tuple(f"polygon:{a}" for a in hits)
                    still.append(s)
            undecided = still + [s for s in undecided if s not in positions]
    # a polygon label is a prior: stations it placed whose assigned neighbours, at the tiers above it, agree on another area
    if polygons and walk:
        strong = ("curated", "record", "operator")
        for s, d in list(out.items()):
            if d.tier != "polygon":
                continue
            votes: dict[str, int] = defaultdict(int)
            for n in nbrs.get(s, ()):
                o = out.get(n)
                if o is not None and o.assigned and o.tier in strong:
                    votes[o.area] += 1
            if len(votes) == 1:
                area, count = next(iter(votes.items()))
                if area != d.area and count >= pol.polygon_override:
                    ev = Evidence(s, area, "graph", "graph", detail=f"{count} neighbours at the record or operator tiers name {area}, the polygon said {d.area}")
                    out[s] = Decision(s, area, "graph", pol.base["graph"] + 0.15, ("graph", "polygon-overridden"), None,
                                      d.conflict + (f"polygon:{d.area}",), d.evidence + (ev,))
    # the graph tier: nearest assigned stations along the network
    # neighbours naming several areas are a conflict of this tier, recorded; a tie at the top names no area (it waits for
    # a later round, when a newly assigned neighbour may break it, and is left unassigned if none does)
    undecided = [s for s in undecided if s not in out]
    graph_conflict: dict[str, tuple[str, ...]] = {}
    left_by_limit: set[str] = set()
    if undecided and walk:
        frontier = list(undecided)
        conf = pol.base["graph"]
        rounds = 0
        while frontier:
            if pol.graph_rounds is not None and rounds >= pol.graph_rounds:
                left_by_limit = _reached(frontier, nbrs, {s for s in frontier if any(out.get(n) is not None and out[n].assigned for n in nbrs.get(s, ()))})
                break
            rounds += 1
            assigned_now: dict[str, tuple[str, str | None]] = {}
            for s in frontier:
                votes: dict[str, float] = defaultdict(float)
                subs: dict[str, str] = {}
                for n in sorted(nbrs.get(s, ())):  # sorted: the sub an area keeps must not depend on the hash seed
                    d = out.get(n)
                    if d is not None and d.assigned:
                        votes[d.area] += d.confidence
                        if d.sub:
                            subs.setdefault(d.area, d.sub)
                if not votes:
                    continue
                ranked = sorted(votes.items(), key=lambda kv: (-kv[1], kv[0]))
                if len(ranked) > 1:
                    graph_conflict[s] = tuple(f"graph:{a}" for a, _ in ranked)
                    if math.isclose(ranked[0][1], ranked[1][1], rel_tol=1e-9):
                        continue
                area = ranked[0][0]
                assigned_now[s] = (area, subs.get(area))
            if not assigned_now:
                break
            for s, (area, sub) in assigned_now.items():
                ev = Evidence(s, area, "graph", "graph", detail=f"round {rounds}: nearest assigned stations along the network")
                out[s] = Decision(s, area, "graph", conf, ("graph",), sub, pending_conflict[s] + graph_conflict.get(s, ()), tuple(all_ev[s]) + (ev,))
            frontier = [s for s in frontier if s not in assigned_now]
            conf *= pol.graph_decay
        undecided = frontier
    # what the spread left: a station still tied, and those reached only through tied stations, say so
    tied = {s for s in undecided if s in graph_conflict}
    rest = [s for s in undecided if s not in tied]
    behind_tie = _reached(rest, nbrs, {s for s in rest if nbrs.get(s, set()) & tied})
    for s in undecided:
        why = ("graph-tie",) if s in tied else ("graph-rounds-limit",) if s in left_by_limit else ("graph-behind-tie",) if s in behind_tie else ()
        out.setdefault(s, Decision(s, None, "none", 0.0, why, None, pending_conflict.get(s, ()) + graph_conflict.get(s, ()), tuple(all_ev[s])))
    return out


def _reached(frontier: Sequence[str], nbrs: Mapping[str, set[str]], seeds: set[str]) -> set[str]:
    """`seeds` and the stations of `frontier` they reach through stations of `frontier`."""
    todo = set(frontier)
    seen = set(seeds)
    stack = list(seen)
    while stack:
        for n in nbrs.get(stack.pop(), ()):
            if n in todo and n not in seen:
                seen.add(n)
                stack.append(n)
    return seen


def spread_majority(areas: Mapping[str, str | None], conflicts: Mapping[str, Sequence[str]], adjacency: Iterable[tuple[str, str]],
                    *, admissible: Callable[[str, str], bool] | None = None, rounds: int | None = None) -> dict[str, tuple[str, str]]:
    """The graph step of the strict policy (`Policy.stop_on_conflict`), for nodes no tier answered: node → (area, via),
    only for the nodes it places. `via` is `graph`, or `conflict-graph` for a station whose tier disagreed.

    A node takes the area most of its assigned neighbours have, a round at a time, and a tie between areas leaves it for a
    later round. Nodes in `conflicts` wait; afterwards each takes the leading candidate among its own listed areas (the
    conflict stays listed), and what those stations blocked can then fill in. `admissible(area, node)` refuses an area that
    cannot be at the node, in both steps: a node whose leader is refused stays unplaced. Each spread runs until nothing
    changes, or for at most `rounds` rounds when given."""
    adj: dict[str, set[str]] = defaultdict(set)
    for a, b in adjacency:
        if a != b:
            adj[a].add(b)
            adj[b].add(a)
    now: dict[str, str | None] = dict(areas)
    for n in adj:
        now.setdefault(n, None)
    placed: dict[str, tuple[str, str]] = {}

    def leader(n: str, among: Sequence[str] | None) -> str | None:
        votes = Counter(now[m] for m in adj[n] if now[m] is not None and (among is None or now[m] in among))
        best = votes.most_common(2)
        return best[0][0] if best and (len(best) == 1 or best[0][1] > best[1][1]) else None

    def spread() -> None:
        for _ in (itertools.count() if rounds is None else range(rounds)):  # each round places a node or returns
            changed: dict[str, str] = {}
            for n, area in now.items():
                if area is None and not conflicts.get(n) and n in adj:
                    best = leader(n, None)
                    if best is not None and (admissible is None or admissible(best, n)):
                        changed[n] = best
            if not changed:
                return
            for n, area in changed.items():
                now[n] = area
                placed[n] = (area, "graph")

    spread()
    for n in list(now):
        if conflicts.get(n) and now[n] is None and n in adj:
            best = leader(n, conflicts[n])
            if best is not None and (admissible is None or admissible(best, n)):
                now[n] = best
                placed[n] = (best, "conflict-graph")
    spread()
    return placed


def spread_subareas(decisions: Mapping[str, Decision], adjacency: Iterable[tuple[str, str]], areas: Iterable[str] | None = None,
                    rounds: int = 20) -> dict[str, Decision]:
    """Fills `sub` (a local area: a MISO local balancing area, a PJM zone) along the network: a node in one of `areas`
    (all when None) with no sub takes the most common sub of its neighbours in the same area, one ring per round. Where
    a sub came from is kept (`Decision.sources` gets `sub-adjacent`)."""
    from dataclasses import replace

    out = dict(decisions)
    want = set(areas) if areas is not None else None
    nbrs: dict[str, set[str]] = defaultdict(set)
    for a, b in adjacency:
        if a != b:
            nbrs[a].add(b)
            nbrs[b].add(a)
    todo = [k for k, d in out.items() if d.assigned and not d.sub and (want is None or d.area in want)]
    for _ in range(rounds):
        changes: dict[str, str] = {}
        for k in todo:
            d = out[k]
            votes: dict[str, int] = defaultdict(int)
            for n in nbrs.get(k, ()):
                o = out.get(n)
                if o is not None and o.area == d.area and o.sub:
                    votes[o.sub] += 1
            if votes:
                changes[k] = sorted(votes.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
        if not changes:
            break
        for k, sub in changes.items():
            d = out[k]
            out[k] = replace(d, sub=sub, sources=tuple(dict.fromkeys(d.sources + ("sub-adjacent",))))
        todo = [k for k in todo if k not in changes]
    return out


__all__ = ["Evidence", "Decision", "Policy", "resolve", "spread_majority", "spread_subareas", "TIERS"]
