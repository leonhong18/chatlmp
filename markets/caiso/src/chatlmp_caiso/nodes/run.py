"""Match CAISO's pricing nodes to the rebuilt network, and write the match table, the queue and the coverage figures.

    uv run python -m chatlmp_caiso.nodes.run --out <folder> --slice <slice dir> --prices <PRC_LMP group zip> --apnode <ATL_APNODE zip>
        --constraints <zip> [<zip> ...] --outages <zip> --eia860 <EIA-860 folder>

Every number written is computed from public files named on the command line. A target is a CAISO station, the token in its node
names; a station's nodes are placed together.

**The pass** (`match`): the targets with their code-side names, voltages and BAAs; anchors from EIA-860 and prices; the station
graph from constraints and outages; the curated decisions (`$CHATLMP_MARKETS_CURATION/caiso`); the blind holdout, and the shared
auto-accept rule applied at p ≥ 0.97. When the gate does not open nothing is placed, and every station goes to the queue with
what stands against it.

**What is written:** `matches.csv` (one row per station placed), `node_matches.csv` (one row per node), `queue.csv` (every station
not placed: why, its evidence and its top candidates), `suggestions.csv` (every station's top three sites), `holdout.json`,
`kv_digit.csv`, `bus_dictionary.csv`, `station_graph.csv`, `summary.json` and `registry/` (`nodes.csv`, `aggregates.csv`,
`memberships.csv`, as `chatlmp_markets.nodes.registry.load` reads them; `$CHATLMP_CAISO_NODES` points the generic ops at it).

Masked offer codes never reach this module (a masked offer is never attributed to a unit or a location), and it reads no
CEII model. `tests/test_nodes.py` runs the whole pass on
invented rows. Everything it writes stays on your machine: it is derived from your own OASIS and EIA-860 files.
"""
from __future__ import annotations

import argparse
import json
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
from chatlmp_markets.nodes import curation
from chatlmp_markets.nodes.graph import StationGraph, kv_class
from chatlmp_markets.nodes.matcher import Anchor, Matcher, Placement, Result, Target, gate, guard, method_of

from . import anchors as AN
from . import names as NM
from . import registry as RG
from . import sites as ST
from .config import CONFIG, KV_CLASSES, LEXICON

MIN_NAME = 4  # a shorter code-side name (`B`, `SO`) names nothing
TOP = 3
MARKET_ID = "caiso"


@dataclass
class Inputs:
    nodes: list[str]
    day: date
    prices: pd.DataFrame  # node, interval_end, energy, loss, congestion
    apnodes: list
    constraint_ids: list[str]
    causes: list[str]
    notes: list[str]
    designations: pd.DataFrame
    plants: pd.DataFrame  # EIA-860 Schedule 2, as `network.west.evidence.eia860_plants` reads it
    slice: ST.Slice


@dataclass
class Outcome:
    inputs: Inputs
    targets: dict[str, Target]
    station_nodes: dict[str, list[NM.NodeName]]
    anchors: list[Anchor]
    references: dict[str, dict]
    graph: StationGraph
    holdout: dict
    gate: dict
    result: Result
    curated: dict[str, Placement]
    areas: dict[str, str]
    evidence: dict = field(default_factory=dict)

    def placements(self) -> dict[str, Placement]:
        return {**self.result.placements(), **self.curated}


# ---- targets --------------------------------------------------------------------------------------------------------
def node_areas(frame: pd.DataFrame) -> dict[str, str]:
    """Node (base id) → BAA from the published energy price (the provider's `energy_areas`), for the nodes priced in the file."""
    from ..backcast.provider import energy_areas
    from ..market import MARKET

    if frame.empty:
        return {}
    areas = tuple(a.id for a in MARKET.areas)
    known = {loc.id: loc.area for loc in MARKET.locations}
    f = frame.assign(location=[NM.base_id(n) for n in frame.node], energy=frame.energy.astype(float))
    priced = f.energy.fillna(0.0).ne(0.0).groupby(f.location).transform("any")
    f = f[priced]
    if f.empty:
        return {}
    area_of, _ = energy_areas(f[["interval_end", "location", "energy"]], "energy", areas, known)
    return dict(area_of)


def build_targets(nodes: Iterable[str], areas: Mapping[str, str], links: pd.DataFrame, constraint_ids: Sequence[str]) -> tuple[dict[str, Target], dict[str, list[NM.NodeName]]]:
    """Station → `Target`, and station → its parsed nodes. `zone` is the BAA most of a station's nodes price in. A node's
    voltage digit is read with the digit table built from `links` (your own EIA-860 designations, `names.digit_map`):
    the package ships none."""
    by = NM.stations(nodes, NM.digit_map(AN.kv_digit_table(links)))
    eia = AN.eia_names(links)
    kv_of = AN.station_kvs(constraint_ids, by)
    targets: dict[str, Target] = {}
    for st, parsed in by.items():
        nm = {n: "code" for n in LEXICON.code_names(st) if len(n) >= MIN_NAME}
        for n, src in eia.get(st, {}).items():
            nm.setdefault(n, src)
        kvs = {k for p in parsed for k in p.kvs} | set(kv_of.get(st, ()))
        zone = Counter(z for z in (areas.get(p.base) or p.baa for p in parsed) if z)
        targets[st] = Target(st, nm, frozenset(float(k) for k in kvs), zone.most_common(1)[0][0] if zone else None, origin="published")
    guard(targets.values(), CONFIG.masked_patterns)
    return targets, by


def build_graph(inp: Inputs, targets: Iterable[str]) -> StationGraph:
    return StationGraph(AN.graph_edges(inp.constraint_ids, inp.causes, inp.notes, targets), classes=KV_CLASSES, stations=set(targets))


# ---- the pass -------------------------------------------------------------------------------------------------------
def match(inp: Inputs, decisions: Mapping[str, dict] | None = None, folds: int = 5, seed: int = 0) -> Outcome:
    areas = node_areas(inp.prices)
    targets, by = build_targets(inp.nodes, areas, inp.designations, inp.constraint_ids)
    zones = {st: t.zone for st, t in targets.items()}
    named = AN.plant_name_links(inp.plants, targets, zones, set(inp.designations.get("station", ())))
    links = pd.concat([f for f in (inp.designations, named) if not f.empty] or [named], ignore_index=True)
    refs ={k: v for k, v in AN.reference_positions(links).items() if k in targets}
    eia = AN.eia_anchors(refs, inp.slice.sites)
    locality = AN.price_locality(AN.profiles(inp.prices), AN.locality_references(refs)) if len(inp.prices) else []
    placed, barred, held, _ = curation.effective(decisions or {})
    anchors = [*eia.anchors, *locality]
    graph = build_graph(inp, targets)
    m = Matcher(targets.values(), inp.slice.sites, lexicon=LEXICON, anchors=anchors, station_graph=graph, site_graph=inp.slice.graph,
                placements=placed, barred=barred, held=held, config=CONFIG)
    rep = m.holdout(folds=folds, seed=seed)
    gt = gate(rep, CONFIG.accept, CONFIG.precision, CONFIG.min_sample)
    res = m.run(model=m.train(), gate_report=rep)  # `run` would train without its own `todo`: here every reference is in it
    evidence = {**eia.report, "references": len(refs), "reference_by_link": dict(Counter(v["link"] for v in refs.values())), "locality_anchors": len(locality),
                "locality_check": _locality_check(locality, refs)}
    return Outcome(inp, targets, by, anchors, refs, graph, rep, gt, res, placed, areas, evidence)


def _locality_check(locality: Sequence[Anchor], refs: Mapping[str, dict]) -> dict:
    """How often a station's own EIA-860 position falls inside the price locality built without it: the locality's calibration."""
    d, hit = [], 0
    for a in locality:
        r = refs.get(a.target)
        if r is None:
            continue
        cos = np.cos(np.radians(r["lat"]))
        km = float(np.hypot((a.lon - r["lon"]) * cos, a.lat - r["lat"]) * 111.0)
        d.append(km)
        hit += int(km <= a.radius_km)
    return {"references": len(d), "inside_radius": hit, "median_km": round(float(np.median(d)), 1) if d else None}


# ---- output ---------------------------------------------------------------------------------------------------------
def shortlisted(top: Mapping | None) -> bool:
    """The strongest open candidates: the grade and policy of the auto-accept rule hold, and only p (or the gate) is missing."""
    return bool(top and top["grade"] == "high" and top["policy_ok"])


def why(o: Outcome, station: str) -> str:
    """Why a station is not placed, in the rule's own terms; the gate's reason is added when it is closed."""
    tops = o.result.scored.get(station)
    if not tops:
        return "no candidate site"
    t = tops[0]
    if t["p"] < o.result.accept:
        reason = f"p {t['p']:.3f} is below {o.result.accept}"
    elif t["grade"] != "high":
        reason = f"grade {t['grade']}: a same-named rival, a voltage or a footprint problem"
    elif not t["policy_ok"]:
        reason = f"evidence {t['classes']}: not two independent classes, or a voltage or zone problem"
    else:
        reason = "another station took this site"
    return reason if o.gate.get("ok") is True else f"{reason}; gate not open: {o.gate.get('why')}"


def _kvs(values: Iterable[float]) -> str:
    return ";".join(f"{k:g}" for k in sorted(values, reverse=True))


def match_rows(o: Outcome) -> pd.DataFrame:
    rows = []
    for st, top in sorted(o.result.placed.items()):
        rows.append({"station": st, "site": top["site"], "site_name": top["site_name"], "lon": round(top["lon"], 6), "lat": round(top["lat"], 6), "p": round(top["p"], 4),
                     "method": method_of(top["x"]), "review": "auto", "classes": top["classes"], "site_kv": _kvs(top["kv"]), "target_kv": _kvs(o.targets[st].kvs),
                     "area": o.targets[st].zone or "", "nodes": len(o.station_nodes[st]), "evidence": " · ".join(top["evidence"])[:500]})
    # a curated row is a decision, not a score: no p, and `review` names whose (owner-curated or agent-curated)
    for st, p in sorted(o.curated.items()):
        t = o.targets.get(st)
        rows.append({"station": st, "site": p.site, "site_name": p.site_name, "lon": p.lon, "lat": p.lat, "p": None, "method": "curated", "review": p.review,
                     "classes": "curated", "site_kv": "", "target_kv": _kvs(t.kvs) if t else "", "area": (t.zone or "") if t else "",
                     "nodes": len(o.station_nodes.get(st, ())), "evidence": p.evidence})
    return pd.DataFrame(rows, columns=["station", "site", "site_name", "lon", "lat", "p", "method", "review", "classes", "site_kv", "target_kv", "area", "nodes",
                                       "evidence"])


def queue_rows(o: Outcome) -> pd.DataFrame:
    placed = o.placements()
    rows = []
    for st in sorted(o.targets):
        if st in placed:
            continue
        tops = o.result.scored.get(st) or []
        t, ns = o.targets[st], o.station_nodes[st]
        row = {"station": st, "reason": why(o, st), "shortlist": shortlisted(tops[0] if tops else None), "nodes": len(ns), "node_sample": " | ".join(n.id for n in ns[:4]),
               "kv_from_id": _kvs(t.kvs), "area": t.zone or "", "names": ";".join(sorted(t.names)), "eia860_reference": json.dumps(o.references[st]) if st in o.references else ""}
        for i in range(1, TOP + 1):
            s = tops[i - 1] if i <= len(tops) else None
            row.update({f"site_{i}": s["site"] if s else "", f"name_{i}": s["site_name"] if s else "", f"lon_{i}": round(s["lon"], 6) if s else "",
                        f"lat_{i}": round(s["lat"], 6) if s else "", f"p_{i}": round(s["p"], 4) if s else "", f"grade_{i}": s["grade"] if s else "",
                        f"classes_{i}": s["classes"] if s else "", f"kv_{i}": _kvs(s["kv"]) if s else "", f"evidence_{i}": " · ".join(s["evidence"])[:300] if s else ""})
        rows.append(row)
    if not rows:
        return pd.DataFrame(columns=["station", "reason", "shortlist", "nodes"])
    return pd.DataFrame(rows).sort_values(["shortlist", "nodes", "station"], ascending=[False, False, True]).reset_index(drop=True)


def node_table(o: Outcome) -> pd.DataFrame:
    placed = o.placements()
    rows = []
    for st, ns in o.station_nodes.items():
        p = placed.get(st)
        tops = o.result.scored.get(st)
        best = shortlisted(tops[0]) if tops else False
        for n in ns:
            rows.append({"node": n.id, "kind": n.kind, "station": st, "code": n.code or "", "kvs": _kvs(n.kvs), "area": o.areas.get(n.base) or n.baa or "", "placed": p is not None,
                         "shortlist": best and p is None, "site": p.site if p else "", "site_name": p.site_name if p else "", "lon": round(p.lon, 6) if p else "", "lat": round(p.lat, 6) if p else "",
                         "review": p.review if p else ""})
    return pd.DataFrame(rows, columns=["node", "kind", "station", "code", "kvs", "area", "placed", "shortlist", "site", "site_name", "lon", "lat", "review"])


def placed_by(o: Outcome, table: pd.DataFrame) -> dict[str, str]:
    """{node: how its coordinates came}, for the registry's `source`: a curated decision with its provenance and day, or
    the matcher's method (never only the OASIS node list, whoever placed it)."""
    placements = o.placements()
    out = {}
    for r in table[table.placed].itertuples():
        p = placements[r.station]
        out[r.node] = f"placed by {p.evidence}" if p.method == "curated" else f"placed by the matcher ({p.method}, {p.review})"
    return out


def coverage(o: Outcome, table: pd.DataFrame) -> dict:
    """Coverage by count (stations, nodes, per kind and BAA) and by voltage (the id's own, `unknown` when the id says none), placed and shortlisted."""
    def frac(g: pd.DataFrame) -> dict:
        n, a, s = len(g), int(g.placed.sum()), int(g.shortlist.sum())
        return {"of": n, "placed": a, "share": round(a / n, 4) if n else None, "shortlist": s, "shortlist_share": round(s / n, 4) if n else None}

    placed = o.placements()
    t = table.assign(voltage=[_voltage_class(s) for s in table.kvs])
    site_kv: Counter = Counter()
    for p in placed.values():
        j = o.inputs.slice.keys.get(str(p.site))
        if j is not None and o.inputs.slice.sites[j].kvs:
            site_kv[str(kv_class(max(o.inputs.slice.sites[j].kvs), KV_CLASSES))] += 1
    stations = len(o.targets)
    return {"stations": {"of": stations, "placed": len(placed), "share": round(len(placed) / stations, 4) if stations else None,
                         "shortlist": int(sum(shortlisted(v[0]) for s, v in o.result.scored.items() if v and s in o.targets))},
            "nodes": frac(t), "by_voltage": {str(c): frac(g) for c, g in t.groupby("voltage")},
            "by_kind": {str(c): frac(g) for c, g in t.groupby("kind")},
            "by_area": {str(c): frac(g) for c, g in t.groupby(t.area.replace("", "(none)"))},
            "placed_by_site_kv": dict(site_kv)}


def _voltage_class(kvs: str) -> str:
    if not kvs:
        return "unknown"
    levels = {float(k) for k in kvs.split(";")}
    if len(levels) == 4 and levels == {60.0, 66.0, 69.0, 70.0}:
        return "60-70"
    return "/".join(str(int(k)) for k in sorted(levels, reverse=True))


def write(o: Outcome, out: Path | str) -> dict:
    from ..data.registry import to_registry

    d = Path(out)
    d.mkdir(parents=True, exist_ok=True)
    table = node_table(o)
    cov = coverage(o, table)
    matches, queue = match_rows(o), queue_rows(o)
    matches.to_csv(d / "matches.csv", index=False)
    queue.to_csv(d / "queue.csv", index=False)
    table.to_csv(d / "node_matches.csv", index=False)
    pd.DataFrame(o.result.suggestions(TOP)).to_csv(d / "suggestions.csv", index=False)
    digit = AN.kv_digit_table(o.inputs.designations)
    digit.to_csv(d / "kv_digit.csv", index=False)
    pd.DataFrame([{"bus": k, "name": v[0], "kv": v[1]} for k, v in sorted(AN.bus_names(o.inputs.constraint_ids).items())], columns=["bus", "name", "kv"]).to_csv(d / "bus_dictionary.csv", index=False)
    pd.DataFrame([{"a": e.a, "b": e.b, "kv": e.kv, "sources": "; ".join(e.sources)} for e in o.graph.edges], columns=["a", "b", "kv", "sources"]).to_csv(d / "station_graph.csv", index=False)
    (d / "holdout.json").write_text(json.dumps(o.holdout, indent=1, sort_keys=True))
    placed = table[table.placed]
    coords = {r.node: (float(r.lon), float(r.lat), str(r.site_name)) for r in placed.itertuples()}
    reg = RG.build(o.inputs.nodes, to_registry(o.inputs.apnodes), o.inputs.day, o.areas, coords, placed_by(o, table))
    RG.write(d / "registry", reg, o.inputs.day)
    tops = [v[0]["p"] for v in o.result.scored.values() if v]
    summary = {"day": o.inputs.day.isoformat(), "gate": o.gate, "placed": len(matches), "queue": len(queue), "coverage": cov, "evidence": o.evidence, "graph_edges": len(o.graph),
               "bus_dictionary": len(AN.bus_names(o.inputs.constraint_ids)), "aggregates": len(reg.aggregates_on(o.inputs.day)), "registry_nodes": len(reg.nodes_on(o.inputs.day)),
               "rounds": o.result.rounds, "open_held_by": o.result.report()["open_held_by"], "top_p": {"max": round(max(tops), 4) if tops else None,
               "at_least_0.97": sum(p >= 0.97 for p in tops), "at_least_0.8": sum(p >= 0.8 for p in tops), "at_least_0.5": sum(p >= 0.5 for p in tops)},
               "kv_digit_rows": int(digit["rows"].sum()) if len(digit) else 0, "model": o.result.model.as_dict()}
    (d / "summary.json").write_text(json.dumps(summary, indent=1, sort_keys=True))
    return summary


# ---- real inputs ----------------------------------------------------------------------------------------------------
def load_inputs(args: argparse.Namespace) -> Inputs:
    from chatlmp_markets.network.west.evidence import eia860_plants, read_xlsx

    from ..data import constraints as CN
    from ..data import lmp as LP
    from ..data import outages as OT
    from ..data import registry as DR

    res = LP.parse(args.prices)
    prices = pd.DataFrame([{"node": r.node, "interval_end": r.interval_end, "energy": r.energy, "loss": r.loss, "congestion": r.congestion} for r in res.records])
    nodes = sorted(set(prices.node))
    day = date.fromisoformat(args.day) if args.day else min(r.opr_day for r in res.records if r.opr_day)
    con = CN.parse(args.constraints).records
    ids = sorted({r.constraint for r in con})
    causes = sorted({r.cause for r in con if r.cause})
    notes = sorted({r.notes for r in OT.parse(args.outages).records if r.notes}) if args.outages else []
    e = Path(args.eia860)
    plants = eia860_plants(e / "2___Plant_Y2025.xlsx")
    gens = read_xlsx(e / "3_1_Generator_Y2025.xlsx", header=1)
    return Inputs(nodes, day, prices, DR.parse(args.apnode).records, ids, causes, notes, AN.designations(gens, plants, nodes), plants, ST.load(args.slice))


def main(argv: Sequence[str] | None = None) -> int:
    pa = argparse.ArgumentParser(prog="python -m chatlmp_caiso.nodes.run", description="Match CAISO's pricing nodes to the OSM network slice.")
    pa.add_argument("--out", required=True)
    pa.add_argument("--slice", required=True, help="the slice folder holding case.json and case.npz")
    pa.add_argument("--prices", required=True, nargs="+", help="PRC_LMP day-ahead group zip(s)")
    pa.add_argument("--apnode", required=True, help="ATL_APNODE zip")
    pa.add_argument("--constraints", required=True, nargs="+", help="PRC_NOMOGRAM zips")
    pa.add_argument("--outages", default=None, help="TRNS_OUTAGE zip")
    pa.add_argument("--eia860", required=True, help="folder holding the EIA-860 xlsx files")
    pa.add_argument("--day", default=None, help="the registry's day (default: the first operating day in the price file)")
    pa.add_argument("--folds", type=int, default=5)
    args = pa.parse_args(argv)
    o = match(load_inputs(args), curation.CurationStore.for_market(MARKET_ID).decisions(), folds=args.folds)
    print(json.dumps(write(o, args.out), indent=1, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = ["Inputs", "Outcome", "match", "write", "why", "shortlisted", "build_targets", "build_graph", "node_areas", "coverage", "node_table", "queue_rows", "match_rows", "load_inputs", "main"]
