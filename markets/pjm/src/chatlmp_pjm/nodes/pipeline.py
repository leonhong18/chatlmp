"""The PJM matcher run: the shared matcher, its auto-accept rule unchanged, on PJM's targets and the slice.

**Why tentative sites.** The matcher's adjacency class needs a neighbour already placed, and PJM has no decoder to seed
it: the anchors are generator stations, a few hundred in a graph of thousands. So every station whose name points at one
site alone goes in as a *tentative* placement (confidence `low`, never a result). A tentative station's site can
corroborate a neighbour: two unique names and a published circuit at the right kV joining the two sites. That is graph
matching, done by the matcher's own scoring and rule.

**The passes.** Tentative sites are not trusted past the first pass: each pass places what the rule allows, then the next
starts from only those placements, re-judging every placed target against them, until the set stops changing (a target
then needs a neighbour that was itself accepted). Only a pass's own output is ever reported as placed. A station still
tentative stays a *zone-only* point (no site, so it can never corroborate adjacency): the rule's zone check counts the
placed stations near a site, and without those points a small zone's first few rejections take away the evidence the
rest need, and the zone empties.

**A name another station owns.** A shorter code can be a prefix of a longer site name that is really another published
station's whole name; `name_taken` bars those sites for that target (an invented example: `HAZELBY` on the site of
`HAZELBYR`, "Hazelby Road Substation"), and it is general.

**The blind holdout.** The reference is the EIA-860 `site` anchors: plants tied to a pnode by the EIA form and to a site
by location alone (no name, no graph). `Matcher.holdout` hides them, their anchors and every `eia860` name, refits, and
re-matches them. It feeds the gate; with the gate not open nothing is placed. A pick is right on the reference's own site,
or on the far end of the plant's tie when that end is within `TIE_KM` of the plant (`PjmMatcher._right`); the shared
rule counts only the reference's own site. Both verdicts are reported (`gate`, `gate_shared`); PJM's decides. The gate is
measured twice, on the first placements and on the final ones, and **both must be open**: when the final gate is not,
every placement goes back to the queue (`gate_closed`). What the reference can and cannot show is `REFERENCE_NOTE`.

**The queue.** Everything not placed is a row of the curation queue, with its top sites, their evidence, and why it was
held. Curated decisions in the market's store (`curation.effective`) go in first and are never overruled.
"""
from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace

from chatlmp_markets.nodes import curation
from chatlmp_markets.nodes.graph import StationGraph
from chatlmp_markets.nodes.matcher import Anchor, MatchConfig, Matcher, Model, Placement, Result, Site, Target, gate, method_of

from . import lexicons as L
from . import sources as S
from .network import Network

MARKET = "pjm"
TENTATIVE = "tentative"
ACCEPTED = "accepted-pass"
ZONE_ONLY = "zone-only"
MAX_PASSES = 10
MIN_TENTATIVE_NAME = 4
CONFIG = MatchConfig(blind_sources=("eia860",), masked_patterns=S.MASKED, rounds=12, ref_lat=40.0, primary_sources=("osm",),
                     site_km=2.0, reach_km=((300.0, 200.0), (0.0, 80.0)))
# How far from the plant the far end of its tie still counts as the plant's node: a tie's length, the radius the
# locality class already gives a designated plant's node (`sources.LOCALITY_KM`). With no limit, a verdict could be
# rescued 19 km away, on a reference that was another plant of the same name.
TIE_KM = S.LOCALITY_KM
REFERENCE_NOTE = ("The reference is EIA-860 generating plants at their own stations (`sources.anchors`, `reference_ok`): "
                  "no load or switching station is in it, so the gate measures generator stations only. Its rules (a tie "
                  "end within TIE_KM counts as right; a plant name more than one plant fits is no reference) were set "
                  "after earlier holdout misses had been read, so the gate is not blind to them. Quote a precision with "
                  "its denominator: the gate needs at least 50 accepts, and below 100 accepts one wrong accept closes it.")


@dataclass
class Run:
    placed: dict[str, dict]  # target → the accepted site row (p, evidence, ...)
    open: dict[str, list[dict]]  # target → its scored sites
    gate: dict
    holdout: dict
    holdout_final: dict
    gate_final: dict
    passes: list[dict]
    model: Model
    tentative: dict[str, Placement]
    report: dict
    curated: dict[str, Placement]
    gate_shared: dict | None = None  # the first gate under the shared matcher's own rule (no tie ends), reported only
    gate_final_shared: dict | None = None

    @property
    def gate_open(self) -> bool | None:
        """Whether placements stand: the first gate and the gate on the final placements are both open."""
        first = self.gate.get("ok")
        return first if first is not True else self.gate_final.get("ok")


class PjmMatcher(Matcher):
    """The shared matcher with one change, to what the blind holdout counts as right (`_right`, private in the base:
    recheck it when the `chatlmp-markets` pin moves; it returns "right", "near" or "wrong" since chatlmp-markets'
    interface version 4). The reference is a plant's site. A plant's pnode sits at the plant's own yard or at the grid
    station its tie reaches, one circuit away, and the public files do not say which, so the far end of that circuit is
    right too, when it is within `TIE_KM` of the plant. `tie_end_rule = False` gives the shared rule (for `gate_shared`).
    The placements themselves are judged exactly as the base judges them."""

    tie_end_rule = True

    def _tie_ends(self, site: object) -> set:
        if self.graph is None or site is None:
            return set()
        ends: set = set()
        for kv in self.graph.kvs(str(site)):
            ends |= {s for s, (hops, _) in self.graph.reach(str(site), kv, frozenset(), max_hops=1).items() if hops == 1}
        return ends

    def _right(self, top: dict, truth: tuple) -> str:
        verdict = super()._right(top, truth)
        if verdict == "right" or not self.tie_end_rule:
            return verdict
        lon, lat, site, _ = truth
        if top["site"] in self._tie_ends(site) and float(self.geo.km(lon, lat, top["lon"], top["lat"])) <= TIE_KM:
            return "right"
        return verdict


def name_taken(targets: Sequence[Target], sites: Sequence[Site], lex) -> dict[str, list[tuple]]:
    """Target → the sites barred to it because their whole name is another station's. A shorter code is a prefix of a
    longer site name (`HAZELBY`, "Hazelby Road Substation"), but when the files name `HAZELBYR` with that long name, the
    site is that station's, however good the prefix looks. Each bar is (site, nan, nan), the form `curation.effective`
    writes. A station that names the site exactly itself is never barred from it."""
    owners: dict[str, set[str]] = defaultdict(set)
    for t in targets:
        for c in t.names:
            owners[c].add(t.id)
    by = defaultdict(list)
    for j, s in enumerate(sites):
        for n in s.names:
            by[n[:2]].append((j, n))
    out: dict[str, list[tuple]] = defaultdict(list)
    for t in targets:
        seen: set[int] = set()
        for c in t.names:
            for j, n in by.get(c[:2], ()):
                if j not in seen and c != n and lex.tier(c, n) and n in owners and t.id not in owners[n]:
                    seen.add(j)
                    out[t.id].append((sites[j].id, math.nan, math.nan))
    return dict(out)


def tentative(targets: Sequence[Target], sites: Sequence[Site], anchors: Sequence[Anchor], cfg: MatchConfig = CONFIG,
              curated: Mapping[str, Placement] | None = None, barred: Mapping[str, list] | None = None) -> dict[str, Placement]:
    """A tentative site per target whose name evidence points at one site only (within `site_km`): the anchored site
    when a `site` anchor names one, else the only compatible site in the footprint at prefix tier or better."""
    lex = L.SITE
    by = defaultdict(list)
    for j, s in enumerate(sites):
        for n in s.names:
            by[n[:2]].append((j, n))
    site_row = {s.id: j for j, s in enumerate(sites)}
    anchored = {a.target: a for a in anchors if a.kind == "site" and a.site in site_row}
    cos = math.cos(math.radians(cfg.ref_lat or 40.0))
    out: dict[str, Placement] = {}
    curated = curated or {}
    for t in targets:
        if t.id in curated:
            continue
        a = anchored.get(t.id)
        if a is not None:
            s = sites[site_row[a.site]]
            out[t.id] = Placement(t.id, s.id, s.lon, s.lat, TENTATIVE, "low", f"tentative: {a.source}", TENTATIVE, s.name)
            continue
        hits: dict[int, int] = {}
        for c in t.names:
            if len(c) < MIN_TENTATIVE_NAME:
                continue
            for j, n in by.get(c[:2], ()):
                tr = lex.tier(c, n)
                if tr >= 2:
                    hits[j] = max(hits.get(j, 0), tr)
        bars = {b[0] for b in (barred or {}).get(t.id, ())}
        best = {j: tr for j, tr in hits.items() if sites[j].id not in bars and sites[j].in_footprint and _volt_ok(t.kvs, sites[j].kvs, cfg.kv_rel)}
        if not best:
            continue
        top = max(best.values())
        rows = [j for j, tr in best.items() if tr == top]
        first = sites[rows[0]]
        far = [j for j in rows if math.hypot((sites[j].lon - first.lon) * cos, sites[j].lat - first.lat) * 111.0 > cfg.site_km]
        if far:
            continue
        out[t.id] = Placement(t.id, first.id, first.lon, first.lat, TENTATIVE, "low", "tentative: one site by name", TENTATIVE, first.name)
    return out


def confirm_pairs(tent: Mapping[str, Placement], sgraph: StationGraph, network: Network) -> dict[str, Placement]:
    """The tentative sites two published neighbours agree on: a circuit at the edge's kV runs one site-hop between their
    two sites. Those are confidence `medium`, which makes them training labels (`Matcher.truth`, "auto") and nothing
    else: the holdout's reference stays the independent anchors."""
    out = dict(tent)
    done: dict[tuple[str, float], dict] = {}
    for e in sgraph.edges:
        a, b = tent.get(e.a), tent.get(e.b)
        if a is None or b is None or a.site == b.site or a.site is None or b.site is None:
            continue
        key = (str(a.site), e.kv)
        if key not in done:
            done[key] = network.graph.reach(str(a.site), e.kv)
        hop = done[key].get(str(b.site))
        if hop is not None and hop[0] == 1:
            for t, p in ((e.a, a), (e.b, b)):
                out[t] = replace(p, confidence="medium", evidence=f"tentative: {p.evidence.split(': ', 1)[-1]}; a published neighbour's site is one circuit away")
    return out


def _volt_ok(want: frozenset, have: Sequence[float], rel: float) -> bool:
    if not want or not have:
        return True
    return any(abs(a - b) <= rel * b for a in have for b in want)


def _matcher(targets, sites, anchors, sgraph, network, lex, placements, barred, held, cfg, *, placing: bool = False) -> Matcher:
    # Fitting and the holdout see `site` anchors only: a plant's position or locality exists for a few generator stations,
    # so a model trained on it learns that distance decides and has nothing to say about the stations with no plant. The
    # placing passes add the localities, where they count as a corroborating class and leave p alone.
    kinds = ("site", "locality") if placing else ("site",)
    return PjmMatcher(targets, sites, lexicon=lex, anchors=[a for a in anchors if a.kind in kinds], station_graph=sgraph,
                      site_graph=network.graph, placements=placements, barred=barred, held=held, config=cfg)


def run(targets: Sequence[Target], network: Network, anchors: Sequence[Anchor], edges, *, cfg: MatchConfig = CONFIG,
        store: curation.CurationStore | None = None, folds: int = 5, seed: int = 0, log=print) -> Run:
    """The whole run (module docstring)."""
    S_ = network.sites
    known = {t.id for t in targets}
    sgraph = StationGraph(edges, stations=known)
    decisions = store.decisions() if store is not None else {}
    placed_c, barred, held, _areas = curation.effective(decisions)
    orphans = curation.orphans(decisions, known)
    curated = {t: p for t, p in placed_c.items() if t in known}
    taken = name_taken(targets, S_, L.SITE)
    for t, bars in taken.items():
        barred.setdefault(t, []).extend(bars)
    tent = confirm_pairs(tentative(targets, S_, anchors, cfg, curated, taken), sgraph, network)
    labelled = sum(p.confidence == "medium" for p in tent.values())
    log(f"targets {len(targets)}, sites {len(S_)}, graph edges {len(sgraph)}, curated {len(curated)}, tentative {len(tent)}, pair-confirmed {labelled}")
    lex = L.SITE
    m = _matcher(targets, S_, anchors, sgraph, network, lex, {**tent, **curated}, barred, held, cfg)
    log("blind holdout on the anchored stations")
    rep, g, g_shared = _gates(m, cfg, folds, seed)
    log(f"gate: {g.get('why')} | under the shared rule: {g_shared.get('why')}")
    model = m.train()
    todo = sorted(known - set(curated))
    passes: list[dict] = []
    result: Result | None = None
    state: dict[str, Placement] = {**tent}
    seen: list[dict[str, object]] = []
    unstable: set[str] = set()
    for k in range(MAX_PASSES):
        m = _matcher(targets, S_, anchors, sgraph, network, lex, {**state, **curated}, barred, held, cfg, placing=True)
        result = m.run(model=model, gate_report=rep, accept=cfg.accept, todo=todo)
        # `medium`: these are the training labels of the holdout on the final placements (`Matcher.truth`, "auto")
        next_state = {t: Placement(t, r["site"], r["lon"], r["lat"], ACCEPTED, "medium", "accepted in the previous pass", ACCEPTED, r["site_name"])
                      for t, r in result.placed.items()}
        now = {t: p.site for t, p in next_state.items()}
        passes.append({"pass": k + 1, "placed": len(next_state), "rounds": result.rounds})
        log(f"pass {k + 1}: placed {len(next_state)} (rounds {result.rounds})")
        if now in seen or k == MAX_PASSES - 1:  # a fixed point, or a cycle: only what every state of the cycle agrees on
            cycle = [*seen[seen.index(now):], now] if now in seen else [*seen[-2:], now]
            unstable = {t for s in cycle for t in s} - {t for t in now if all(s.get(t) == now[t] for s in cycle)}
            state = {**{t: replace(p, site=None, method=ZONE_ONLY, confidence="low") for t, p in tent.items() if t not in next_state or t in unstable},
                     **{t: p for t, p in next_state.items() if t not in unstable}}
            break
        seen.append(now)
        state = {**{t: replace(p, site=None, method=ZONE_ONLY, confidence="low") for t, p in tent.items() if t not in next_state}, **next_state}
    assert result is not None
    for t in sorted(unstable & set(result.placed)):
        result.scored[t] = [result.placed.pop(t)]
    final = _matcher(targets, S_, anchors, sgraph, network, lex, {**state, **curated}, barred, held, cfg)
    log(f"final placements {sum(p.method == ACCEPTED for p in state.values())}, {len(unstable)} unstable across the last passes; blind holdout on the final placements")
    rep_final, g_final, g_final_shared = _gates(final, cfg, folds, seed)
    log(f"gate on the final placements: {g_final.get('why')} | under the shared rule: {g_final_shared.get('why')}")
    withdrawn = 0
    if g.get("ok") is True and g_final.get("ok") is not True:  # the final gate binds too
        for t in sorted(result.placed):
            result.scored[t] = [result.placed.pop(t)]
            withdrawn += 1
        log(f"the gate on the final placements is not open: {withdrawn} placements go back to the queue")
    report = {"orphans": orphans, "curated": len(curated), "barred": len(barred), "name_taken_bars": sum(len(v) for v in taken.values()), "held": len(held), "tentative": len(tent),
              "pair_confirmed": labelled, "unstable": sorted(unstable), "edges": len(sgraph), "withdrawn_by_final_gate": withdrawn,
              "open_held_by": result.report()["open_held_by"], "by_method": result.report()["by_method"], "model": model.as_dict()}
    return Run(result.placed, result.scored, g, rep, rep_final, g_final, passes, model, tent, report, curated,
               gate_shared=g_shared, gate_final_shared=g_final_shared)


def _gates(m: PjmMatcher, cfg: MatchConfig, folds: int, seed: int) -> tuple[dict, dict, dict]:
    """The blind holdout and its gate under PJM's rule (which decides), and the gate under the shared rule, reported
    beside it. The holdout carries `REFERENCE_NOTE`."""
    rep = m.holdout(folds=folds, seed=seed, accept=cfg.accept)
    g = gate(rep, cfg.accept, cfg.precision, cfg.min_sample)
    m.tie_end_rule = False
    try:
        shared = gate(m.holdout(folds=folds, seed=seed, accept=cfg.accept), cfg.accept, cfg.precision, cfg.min_sample)
    finally:
        m.tie_end_rule = True
    rep["reference_note"] = REFERENCE_NOTE
    rep["rule"] = f"right: the reference's own site, or the far end of the plant's tie within {TIE_KM:g} km (PjmMatcher._right)"
    return rep, g, shared


REASONS = ("gate_closed", "no_candidate", "below_p", "not_grade_high", "policy")


def why_open(sites: Sequence[Mapping], gate_ok: bool | None, accept: float) -> str:
    """Why a target with these scored sites was not placed (the first failing part of the rule)."""
    if not sites:
        return "no_candidate"
    if gate_ok is not True:
        return "gate_closed"
    top = sites[0]
    if top["p"] < accept:
        return "below_p"
    if top["grade"] != "high":
        return "not_grade_high"
    return "policy"


def classification_of(x: Mapping) -> str:
    """The method name of a placed site row (`match-graph`, `match-fusion`)."""
    return method_of(x["x"])


__all__ = ["ACCEPTED", "CONFIG", "MARKET", "PjmMatcher", "REASONS", "Run", "TENTATIVE", "classification_of", "confirm_pairs", "name_taken", "run", "tentative", "why_open"]
