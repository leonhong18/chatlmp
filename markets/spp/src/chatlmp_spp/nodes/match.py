"""Putting SPP's targets, anchors and graphs through the shared matcher.

**Targets.** One per EMS station within an EMS area: every station a pnode decodes to, plus stations only the constraint
text names (they carry no price, but they connect the graph). West stations are not targets: the network slice is
the Eastern Interconnection, so they are reported as out of the slice.

**Order of work** (`run`):
1. **Anchors.** A record that locates a generator places it first (`place_anchored`). These placements are references:
   the training set, the holdout truth and the first neighbours for adjacency. They are not auto-accepts.
2. **The blind holdout** on the record-located stations, with every EIA-860 record hidden. It is the auto-accept
   rule's gate; while it is shut, nothing is accepted.
3. **The pass** over every other station, placing only what the shared rule allows.
4. **Anchored stations are scored too**, with their own placement left out. An anchor is accepted only when its site
   passes the same rule. The rest go to the queue with the anchor as evidence.

Everything not accepted goes to the curation queue with its best sites and the reason it was held. Curated decisions
come first and are never touched. Only a person's decision (provenance `owner-curated`) is accepted as a coordinate; an
agent's (`agent-curated`) places its station for the matcher's neighbours but waits in the queue (hold `agent-placed`,
its site as the evidence) until a person decides, so the registry never carries it as published data.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

from chatlmp_markets.nodes import curation as cur
from chatlmp_markets.nodes.graph import SiteGraph, StationGraph
from chatlmp_markets.nodes.lexicon import code_key
from chatlmp_markets.nodes.matcher import (OWNER_CURATED, Anchor, MatchConfig, Matcher, Placement, Site, Target,
                                           auto_accept, gate, guard, place_anchored)

from . import facilities
from .config import CONFIG
from .enode import target_id
from .lexicon import LEXICONS, SITES, code_names
from .registry import Pnode

ORIGIN_PNODE, ORIGIN_CONSTRAINT = "published", "constraint"
_MIN_CODE = 3


@dataclass
class Facts:
    """What the market publishes about its stations, ready for the matcher."""

    targets: dict[str, Target]
    edges: list[tuple]
    pnodes_at: dict[str, list[Pnode]]
    mentions: Counter
    report: dict = field(default_factory=dict)


def _bus_stems(names: Iterable[str]) -> dict[str, str]:
    out = {}
    lex = LEXICONS.default
    for b in names:
        stem = lex.bus_stem(code_key(b) if "_" not in b else b)
        if len(stem) >= lex.min_abbrev:
            out.setdefault(stem, f"psse {b}")
    return out


def facts(pnodes: Mapping[str, Pnode], station_kv: Mapping[str, Iterable[float]], bus_names: Mapping[str, Iterable[str]],
          extra_names: Mapping[str, Mapping[str, str]], items: Iterable[facilities.Facility], served: set[str]) -> Facts:
    """`bus_names`: target → PSS/E bus names (names only); `extra_names`: target → {name: source}; `items`: the parsed
    constraint and flowgate text; `served`: the EMS areas of the East slice."""
    east = [p for p in pnodes.values() if p.east]
    at: dict[str, list[Pnode]] = defaultdict(list)
    for p in east:
        at[p.target].append(p)
    area_of = {t: rows[0].area for t, rows in at.items()}
    code_of = {t: rows[0].station for t, rows in at.items()}
    by_code: dict[str, set[str]] = defaultdict(set)
    for t, c in code_of.items():
        by_code[c].add(t)

    def usable(code: str | None) -> bool:
        return bool(code) and len(code_key(code)) >= _MIN_CODE and not code.isdigit()

    pair_kv: dict[frozenset, set[float]] = defaultdict(set)
    items = list(items)
    for f in items:
        if f.kind == "line" and f.b and f.kvs:
            pair_kv[frozenset((f.a, f.b))].update(k for k in f.kvs if k >= facilities.LOW_SIDE_KV)

    created: dict[str, tuple[str, str]] = {}

    def resolve(area: str | None, code: str | None) -> str | None:
        if not usable(code):
            return None
        if area is not None:
            t = target_id(area, code)
            if t in at or t in created:
                return t
            if area in served:
                created[t] = (area, code)
                return t
            return None
        hits = by_code.get(code, set())
        return next(iter(hits)) if len(hits) == 1 else None

    kvs: dict[str, set[float]] = defaultdict(set)
    for t, v in station_kv.items():
        kvs[t] |= {float(k) for k in v}
    edges: list[tuple] = []
    mentions: Counter = Counter()
    report = Counter()
    for f in items:
        a = resolve(f.area_a, f.a)
        if f.kind == "transformer":
            if a:
                kvs[a].update(k for k in f.kvs if k >= facilities.LOW_SIDE_KV)
                mentions[a] += 1
                report["transformer"] += 1
            continue
        b = resolve(f.area_b, f.b)
        if not a or not b or a == b:
            report["line_unresolved"] += 1
            continue
        levels = [k for k in f.kvs if k >= facilities.LOW_SIDE_KV] or sorted(pair_kv.get(frozenset((f.a, f.b)), ()))
        if not levels:
            report["line_no_kv"] += 1
            continue
        kv = max(levels)
        kvs[a].add(kv)
        kvs[b].add(kv)
        mentions[a] += 1
        mentions[b] += 1
        edges.append((a, b, kv, None, f.source))
        report["line"] += 1

    codes_in: dict[str, set[str]] = defaultdict(set)  # each area's station codes, published and constraint-only
    for t, c in code_of.items():
        codes_in[area_of[t]].add(c)
    for area, code in created.values():
        codes_in[area].add(code)
    targets: dict[str, Target] = {}
    for t, rows in at.items():
        names = code_names(code_of[t], area_of[t], codes_in[area_of[t]] - {code_of[t]})
        for src in (_bus_stems(bus_names.get(t, ())), extra_names.get(t, {})):
            for n, s in src.items():
                names.setdefault(n, s)
        targets[t] = Target(t, names, frozenset(kvs.get(t, ())), area_of[t], area_of[t], ORIGIN_PNODE)
    for t, (area, code) in created.items():
        targets[t] = Target(t, code_names(code, area, codes_in[area] - {code}), frozenset(kvs.get(t, ())), area, area,
                            ORIGIN_CONSTRAINT)
    report = dict(report)
    report["targets_with_a_pnode"] = len(at)
    report["targets_constraint_only"] = len(created)
    report["pnodes_in_slice_scope"] = len(east)
    return Facts(targets, edges, dict(at), mentions, report)


# ---- the run ------------------------------------------------------------------------------------------------------
@dataclass
class Outcome:
    accepted: dict[str, dict]  # target → the accepted site, p, grade, classes, how
    open: dict[str, dict]  # target → why it is open
    scored: dict[str, list[dict]]  # target → its best sites
    anchors_placed: dict[str, Placement]
    holdout: dict
    gate: dict
    model: object
    rounds: list[int]
    orphans: list[str]


HOLDS = ("no-candidate", "below-p", "not-grade-high", "one-evidence-class", "gate-only", "site-taken", "agent-placed")


def hold(top: dict | None, accept: float, gate_ok, anchored: bool = False) -> tuple[str, str]:
    """Why a station is open: (a kind in HOLDS, the words). The rule's own conditions come first, so that a station
    held only by a shut gate is told apart from one the rule would refuse anyway."""
    if top is None:
        return "no-candidate", "no candidate site: no name, position or neighbour points anywhere"
    prefix = "anchor record, but " if anchored else ""
    if top["p"] < accept:
        return "below-p", f"{prefix}p {top['p']:.3f} is below {accept}"
    if top["grade"] != "high":
        return "not-grade-high", f"{prefix}grade {top['grade']}: no exact or prefix name from the map, or a rival site"
    if not top["policy_ok"]:
        return "one-evidence-class", (f"{prefix}one kind of evidence only ({top['classes']}): needs a name or anchor plus "
                                      "adjacency or locality")
    if gate_ok is not True:
        return "gate-only", f"{prefix}meets the rule; the blind holdout gate is shut"
    return "site-taken", f"{prefix}meets the rule; another station took this site in the same round"


def run(facts_: Facts, sites: list[Site], graph: SiteGraph, anchors: Iterable[Anchor],
        config: MatchConfig = CONFIG, decisions: Mapping[str, dict] | None = None, folds: int = 5, seed: int = 0) -> Outcome:
    anchors = list(anchors)
    # every decision's target too, before orphans are set aside: a curated row on a masked code is refused, not dropped
    guard(facts_.targets.values(), config.masked_patterns, anchors,
          ids=[r["target"] for r in (decisions or {}).values()])
    curated, barred, held, _areas = cur.effective(decisions or {})
    orphans = cur.orphans(decisions or {}, facts_.targets)
    curated = {t: p for t, p in curated.items() if t in facts_.targets}
    placed = place_anchored(facts_.targets, sites, [a for a in anchors if a.kind in ("site", "position")], curated,
                            check_kv=False, method="anchor", ref_lat=config.ref_lat, masked=config.masked_patterns)
    matcher = Matcher(facts_.targets.values(), sites, lexicon=SITES, anchors=anchors,
                      station_graph=StationGraph(facts_.edges), site_graph=graph, placements={**curated, **placed},
                      barred=barred, held=held, config=config)
    report = matcher.holdout(folds=folds, seed=seed)
    result = matcher.run(gate_report=report)
    verdict = gate(report, config.accept, config.precision, config.min_sample)
    gate_ok = verdict["ok"]
    accepted: dict[str, dict] = {}
    for t, top in result.placed.items():
        accepted[t] = {"site": top["site"], "site_name": top["site_name"], "lon": top["lon"], "lat": top["lat"],
                       "p": round(top["p"], 4), "grade": top["grade"], "classes": top["classes"],
                       "evidence": " · ".join(top["evidence"]), "how": "matcher", "round": top["round"]}
    openings: dict[str, dict] = {}
    scored: dict[str, list[dict]] = dict(result.scored)
    state = matcher.state()
    for t, p in placed.items():
        sites_ = matcher.score(t, state, result.model)
        scored[t] = sites_
        same = [s for s in sites_ if s["site"] == p.site]
        top = sites_[0] if sites_ else None
        if same and top is same[0] and t not in matcher.held and auto_accept(top, gate_ok, config.accept):
            accepted[t] = {"site": top["site"], "site_name": top["site_name"], "lon": top["lon"], "lat": top["lat"],
                           "p": round(top["p"], 4), "grade": top["grade"], "classes": top["classes"],
                           "evidence": " · ".join(top["evidence"]), "how": "anchor", "round": 0}
        else:
            kind, why = hold(same[0] if same else top, config.accept, gate_ok, True)
            openings[t] = {"hold": kind, "reason": why, "anchor_site": p.site, "anchor_site_name": p.site_name,
                           "anchor_evidence": p.evidence}
    for t in facts_.targets:
        if t in accepted or t in openings or t in curated:
            continue
        sites_ = scored.get(t, [])
        kind, why = hold(sites_[0] if sites_ else None, config.accept, gate_ok)
        openings[t] = {"hold": kind, "reason": why}
    for t, p in curated.items():
        if p.review != OWNER_CURATED:  # an agent's placement: only a person's decision makes it a coordinate
            accepted.pop(t, None)
            actor = decisions[t].get("actor") if t in (decisions or {}) else None
            openings[t] = {"hold": "agent-placed", "reason": f"placed by an agent ({actor or p.review}) on {p.site_name or p.site}: "
                           "a person's decision makes it a coordinate", "anchor_site": p.site,
                           "anchor_site_name": p.site_name, "anchor_evidence": p.evidence}
            continue
        accepted[t] = {"site": p.site, "site_name": p.site_name, "lon": p.lon, "lat": p.lat, "p": 1.0, "grade": "curated",
                       "classes": "curated", "evidence": p.evidence, "how": "curated", "round": 0}
    return Outcome(accepted, openings, scored, placed, report, verdict, result.model, result.rounds, orphans)
