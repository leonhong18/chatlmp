"""Run the matching on real inputs and write the results to a folder outside the repository.

    uv run python -m chatlmp_ieso.nodes.run --lmp <day-ahead energy files> --gen <GenOutputCapability file> \\
        --intertie <DAHourlyIntertieLMP file> --decisions <assignment/decisions.parquet> --stations <core/stations.parquet> \\
        --buses <core/buses.parquet> --branches <core/branches.parquet> --osm <Ontario OSM GeoPackage> \\
        [--curated <labels.csv>] [--out <folder>]    # default: $CHATLMP_DATA/ieso/nodes

The outputs: `registry/` (the node registry), `matches.csv` (accepted, automatic and curated), `queue.csv` and
`queue_candidates.csv` (everything else, with its evidence), `references.csv`, `coverage.json`, `gate.json`,
`audit_sample.csv` and `run_report.json`. `--curated` takes a label file (`station,site,decision,note`) and records it
in `<out>/curation` as agent-curated decisions. Those are model judgement: they appear in `matches.csv` and in the
queue under their label, and they neither open the gate nor give the registry a coordinate.

Inputs are read only. Set `CHATLMP_DATA` and `CHATLMP_AGENT_DATA` to a sandbox before running this, as with any
`chatlmp` command.
"""
from __future__ import annotations

import argparse
import csv
import json
import random
import re
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import NamedTuple

from chatlmp_markets.nodes.curation import AGENT_CURATED

from .. import MARKET_ID
from . import build as B
from . import config as C
from . import pipeline as Pl
from . import sources as Sr

MATCH_COLUMNS = ["station", "basis", "site", "site_name", "lon", "lat", "kvs", "p", "grade", "classes", "method", "round",
                 "locations", "kinds", "evidence"]
QUEUE_COLUMNS = ["station", "reason", "locations", "kinds", "generators", "priority_mw", "candidates", "top_site", "top_site_name",
                 "top_p", "top_grade", "top_classes", "top_evidence", "electrical_neighbours", "agent_label", "agent_site",
                 "agent_note"]
CANDIDATE_COLUMNS = ["station", "rank", "site", "site_name", "lon", "lat", "kvs", "p", "grade", "classes", "policy_ok", "evidence"]
AUDIT_SEED = 20261108
AUDIT_N = 60


def _write_csv(path: Path, cols: Sequence[str], rows: Sequence[Mapping]) -> None:
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols, lineterminator="\n", extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def _go_live() -> tuple:
    from ..market import table

    t = table()
    return t.history("timeline.time_base")[0].effective_from, t


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--lmp", nargs="+", required=True, type=Path)
    ap.add_argument("--gen", required=True, type=Path)
    ap.add_argument("--intertie", required=True, type=Path)
    ap.add_argument("--decisions", required=True, type=Path)
    ap.add_argument("--stations", required=True, type=Path)
    ap.add_argument("--buses", required=True, type=Path)
    ap.add_argument("--branches", required=True, type=Path)
    ap.add_argument("--osm", required=True, type=Path)
    ap.add_argument("--curated", type=Path)
    ap.add_argument("--out", type=Path, default=None,
                    help="the output folder (default: $CHATLMP_DATA/ieso/nodes, outside the asset folder a fetch replaces)")
    a = ap.parse_args(argv)
    if a.out is None:
        from ..data.market_data import nodes_out

        a.out = nodes_out()
    a.out.mkdir(parents=True, exist_ok=True)

    files, records = Sr.price_files(a.lmp)
    seen: dict[str, list] = defaultdict(list)
    for f in files:
        for loc in f.locations:
            seen[loc].append(f.day)
    gens = [Pl.GenFamily(g.key, g.fuel, g.mw) for g in Sr.gen_stations(a.gen)]
    plants = Sr.osm_plants(a.osm)
    sites = Sr.network_sites(a.decisions, a.stations, a.buses, plants)
    plants_at = Pl.plants_at_sites(sites, plants)
    parsed, _ = Pl.station_of(list(seen))
    cur = _curated(a.curated, a.out, sites)
    curated = cur.placed
    graph = Sr.network_graph(a.decisions, a.buses, a.branches)
    out = Pl.match(parsed, records, gens, sites, plants_at, curated=curated, site_graph=graph, barred=cur.barred,
                   held=cur.held, agent_barred=cur.agent_barred, agent_held=cur.agent_held)
    _report(a, files, seen, parsed, sites, curated, out, gens, _labels(a.curated))
    print(json.dumps({"gate": out.gate, "placed": len(out.result.placed), "curated": len(curated),
                      "references": len(out.references), "stations": len(out.targets)}, default=str, indent=1))
    return 0


class Curation(NamedTuple):
    """The curated decisions as `pipeline.match` takes them: every placement (its `review` says whose), a person's
    rejects (`barred`, `held`) and an agent's (`agent_barred`, `agent_held`), which only withhold placements."""

    placed: dict
    barred: dict
    held: set
    agent_barred: dict
    agent_held: set


def _curated(path: Path | None, out: Path, sites: Sequence) -> Curation:
    """Curated decisions from a label file, kept in the market's generic curation store under `out` (agent-curated):
    the placements, and the barred sites and held targets apart by whose decision they are. A label of `match` places
    its target; a `reject` keeps the target out of every automatic pass; any other label records nothing. Only a
    person's rejects reach the gate's holdout (`pipeline.match`), so a label never replaces a person's
    decision on its target: the store keeps one row per target, and an agent's row written over a person's would take
    it out of the gate's references."""
    from chatlmp_markets.nodes.curation import OWNER_CURATED, CurationStore, effective

    if path is None:
        return Curation({}, {}, set(), {}, set())
    by_id = {s.id: s for s in sites}
    store = CurationStore(out / "curation")
    have = store.decisions()
    items = []
    with open(path, newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            target, decision, note = r["station"], r.get("decision"), r.get("note") or None
            if have.get(target, {}).get("provenance") == OWNER_CURATED:
                continue  # a person's decision stands; the label still shows in the queue (`agent_label`)
            if decision == "match":
                s = by_id.get(r["site"])
                if s is None:
                    raise ValueError(f"curated label {target}: site {r['site']!r} is not in the network")
                if have.get(target, {}).get("site") != s.id:
                    items.append({"target": target, "action": "match", "site": s.id, "lon": s.lon, "lat": s.lat,
                                  "site_name": s.name, "note": note})
            elif decision == "reject" and have.get(target, {}).get("action") != "reject":
                items.append({"target": target, "action": "reject", "note": note})
    if items:
        store.decide(items, actor="agent-seed", op="seed")
    decisions = store.decisions()
    placed = effective(decisions)[0]
    own = {k: r for k, r in decisions.items() if r["provenance"] == OWNER_CURATED}
    _p, barred, held, _a = effective(own)
    _p, agent_barred, agent_held, _a = effective({k: r for k, r in decisions.items() if k not in own})
    return Curation(placed, barred, held, agent_barred, agent_held)


def _labels(path: Path | None) -> dict[str, dict]:
    """Every row of a label file by station, `unsure` ones included, for the queue."""
    if path is None:
        return {}
    with open(path, newline="", encoding="utf-8") as f:
        return {r["station"]: r for r in csv.DictReader(f)}


def _report(a, files, seen, parsed, sites, curated, out, gens, labels) -> None:
    res = out.result
    by_site = {s.id: s for s in sites}
    fam: dict[str, list] = defaultdict(list)
    links = Pl.link_generators(gens, sorted(out.targets))
    for g in gens:
        st = links.get(g.key)
        if st:
            fam[st].append(g)
    locs: dict[str, list] = defaultdict(list)
    for l, p in parsed.items():
        if p.station is not None:
            locs[p.station].append(p)
    matches = []
    for t, top in sorted(res.placed.items()):
        s = by_site[top["site"]]
        matches.append({"station": t, "basis": "auto", "site": top["site"], "site_name": top["site_name"], "lon": round(top["lon"], 6),
                        "lat": round(top["lat"], 6), "kvs": "/".join(f"{k:g}" for k in s.kvs), "p": round(top["p"], 4),
                        "grade": top["grade"], "classes": top["classes"], "method": Pl.method_of(top["x"]), "round": top["round"],
                        "locations": len(locs[t]), "kinds": ",".join(sorted({p.kind for p in locs[t]})),
                        "evidence": " · ".join(top["evidence"])})
    for t, p in sorted(curated.items()):
        s = by_site.get(p.site)
        matches.append({"station": t, "basis": p.review, "site": p.site, "site_name": p.site_name, "lon": round(p.lon, 6),
                        "lat": round(p.lat, 6), "kvs": "/".join(f"{k:g}" for k in s.kvs) if s else "", "p": "", "grade": "",
                        "classes": "curated", "method": p.method, "round": "", "locations": len(locs.get(t, ())),
                        "kinds": ",".join(sorted({x.kind for x in locs.get(t, ())})), "evidence": p.evidence})
    _write_csv(a.out / "matches.csv", MATCH_COLUMNS, matches)

    # The registry's coordinates are the rule's and a person's. An agent's label stays out: `markets nodes` shows a
    # position with no provenance, so a label there would read as a placement.
    person = {t: p for t, p in curated.items() if p.review != AGENT_CURATED}
    placed_all = {**{t: B.Placed(v["lon"], v["lat"]) for t, v in res.placed.items()},
                  **{t: B.Placed(p.lon, p.lat) for t, p in person.items()}}
    go_live, table = _go_live()
    inter_day, inter = Sr.intertie_locations(a.intertie)
    node_rows = B.node_rows(seen, go_live, placed_all, externals={l: inter_day for l in inter})
    aggs = B.zone_aggregates(list(seen), table.history("aggregates.virtual_hubs")[0].value.split("|"),
                             table.history("aggregates.virtual_hub_location_format")[0].value, go_live, B.DAY_AHEAD,
                             "IESO Market Manual 4.1, Appendix E, Table E-2")
    B.write(a.out / "registry", node_rows, aggs)

    q_rows, cand_rows = [], []
    from .electrical import neighbour_table

    has = set(out.electrical.stations)
    for t in sorted(res.scored):
        cands = res.scored[t]
        top = cands[0] if cands else None
        gs = fam.get(t, [])
        nbs = "; ".join(f"{n} ({d:.4f})" for n, d, _ in neighbour_table(out.electrical, t, 3, C.ELECTRICAL)) if t in has else ""
        q_rows.append({"station": t, "reason": Pl.queue_reason(t, res, res.placed, out.held), "locations": len(locs[t]),
                       "kinds": ",".join(sorted({p.kind for p in locs[t]})), "generators": "; ".join(f"{g.key} {g.fuel} {g.mw:.0f}MW" for g in gs),
                       "priority_mw": sum(g.mw for g in gs), "candidates": len(cands),
                       "top_site": top["site"] if top else "", "top_site_name": top["site_name"] if top else "",
                       "top_p": round(top["p"], 4) if top else "", "top_grade": top["grade"] if top else "",
                       "top_classes": top["classes"] if top else "", "top_evidence": " · ".join(top["evidence"]) if top else "",
                       "electrical_neighbours": nbs, "agent_label": labels.get(t, {}).get("decision", ""),
                       "agent_site": labels.get(t, {}).get("site", ""), "agent_note": labels.get(t, {}).get("note", "")})
        for i, x in enumerate(cands[:3], 1):
            cand_rows.append({"station": t, "rank": i, "site": x["site"], "site_name": x["site_name"], "lon": round(x["lon"], 6), "lat": round(x["lat"], 6),
                              "kvs": "/".join(f"{k:g}" for k in x["kv"]), "p": round(x["p"], 4), "grade": x["grade"], "classes": x["classes"],
                              "policy_ok": x["policy_ok"], "evidence": " · ".join(x["evidence"])})
    q_rows.sort(key=lambda r: (-r["priority_mw"], -r["locations"], r["station"]))
    _write_csv(a.out / "queue.csv", QUEUE_COLUMNS, q_rows)
    _write_csv(a.out / "queue_candidates.csv", CANDIDATE_COLUMNS, cand_rows)

    _write_csv(a.out / "references.csv", ["station", "site", "site_name", "lon", "lat", "kvs", "record", "detail"],
               [{"station": t, **{k: v for k, v in r.items() if k != "kvs"}, "kvs": "/".join(f"{k:g}" for k in r["kvs"])} for t, r in sorted(out.references.items())])
    (a.out / "gate.json").write_text(json.dumps({"gate": out.gate, "holdout": out.holdout,
                                                 "diagnostic_with_agent_labels_not_a_gate": out.diagnostic},
                                                indent=1, default=str))
    cov = Pl.coverage(res, out.targets, sites, parsed, person)
    cov["with_agent_labels_unreviewed"] = Pl.coverage(res, out.targets, sites, parsed, curated)["all"]
    (a.out / "coverage.json").write_text(json.dumps(cov, indent=1))

    auto = [m for m in matches if m["basis"] == "auto"]
    _write_csv(a.out / "audit_sample.csv", MATCH_COLUMNS, random.Random(AUDIT_SEED).sample(auto, min(AUDIT_N, len(auto))))
    report = {"market": MARKET_ID, "price_files": [{"day": f.day.isoformat(), "file": f.path.name} for f in files],
              "stations": len(out.targets), "locations": len(parsed), "sites": len(sites),
              "references": dict(Counter(v["record"] for v in out.references.values())), "curated": len(curated),
              "anchors": dict(Counter(x.kind for x in out.anchors)), "gate": out.gate, "result": res.report(), "coverage": cov,
              "queue_reasons": dict(Counter(re.sub(r"\d+(\.\d+)?", "#", r["reason"]) for r in q_rows))}
    (a.out / "run_report.json").write_text(json.dumps(report, indent=1, default=str))


if __name__ == "__main__":
    raise SystemExit(main())
