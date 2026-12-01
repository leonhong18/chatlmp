"""Read the user's own public files, run the match, write the results.

    uv run python -m chatlmp_spp.nodes.run --inputs inputs.yaml --out results/

`inputs.yaml` names every file (`INPUT_KEYS`); nothing is fetched. Written to `--out`:

| File | What |
|---|---|
| `registry/nodes.csv`, `aggregates.csv`, `memberships.csv` | the dated registry, with lon and lat on accepted pnodes |
| `match_table.csv` | every accepted station, its site, p, grade, classes and evidence |
| `pnode_match.csv` | every internal pnode, its station and status |
| `queue.csv` | every open station: its priority, why it is open, and its best sites |
| `suggestions.csv` | the top three sites of every station the pass looked at |
| `holdout.json` | the blind holdout and its gate |
| `summary.json` | the counts the report quotes |

Decisions are read from the market's curation store (`CHATLMP_MARKETS_CURATION`, else the data root). Never run this
without those folders pointed where you mean.
"""
from __future__ import annotations

import argparse
import csv
import json
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

import yaml
from chatlmp_markets.nodes import curation as cur
from chatlmp_markets.nodes.graph import KV_CLASSES, kv_class

from ..data import parse as parse_file
from . import anchors as anchors_mod
from . import facilities, match, registry, sites
from .config import CONFIG
from .lexicon import SITES

INPUT_KEYS = ("registry", "hubs", "interfaces", "stations", "eia860", "flowgates", "temp_flowgates", "constraints",
              "slice", "core", "decisions", "evidence", "as_of")
CONSTRAINT_PRODUCTS = {"da": "spp.da-bc", "rt": "spp.rtbm-bc"}
TOP_SITES = 3


def served_areas(pnodes) -> set[str]:
    """The EMS areas of the East slice: those of the East pnodes in your own registry file (`NODE_AREA`). The package
    ships no list of SPP's area codes."""
    return {p.area for p in pnodes.values() if p.east and p.area}


def _facility_items(cfg: dict) -> tuple[list[facilities.Facility], dict]:
    items: list[facilities.Facility] = []
    report = Counter()
    for r in parse_file(cfg["flowgates"], "spp.flowgates").records:
        if r.from_name and r.to_name:
            kv = tuple(v for v in r.voltages if v) or ((r.kv,) if r.kv else ())
            items.append(facilities.Facility("line" if r.from_name != r.to_name else "transformer", r.from_name,
                                             r.to_name if r.from_name != r.to_name else None, r.from_area, r.to_area, kv,
                                             f"flowgate {r.flowgate}"))
            report["permanent_flowgate_elements"] += 1
    for r in parse_file(cfg["temp_flowgates"], "spp.temp-flowgates").records:
        f = facilities.element(r.element, f"temp flowgate {r.flowgate}", r.from_area or None, r.to_area or None, r.kv)
        if f:
            items.append(f)
            report["temporary_flowgate_elements"] += 1
        else:
            report["temporary_flowgate_unread"] += 1
    seen_c, seen_m = set(), set()
    for spec in cfg["constraints"]:
        for r in parse_file(spec["path"], CONSTRAINT_PRODUCTS[spec["market"]]).records:
            if r.contingent and r.contingent not in seen_c and r.contingent.upper() != "BASE":
                seen_c.add(r.contingent)
                f = facilities.contingent(r.contingent, f"contingency {r.name}")
                if f:
                    items.append(f)
                    report["contingencies"] += 1
                else:
                    report["contingencies_unread"] += 1
            if r.monitored and r.monitored not in seen_m:
                seen_m.add(r.monitored)
                f = facilities.element(r.monitored, f"monitored {r.name}")
                if f:
                    items.append(f)
                    report["monitored"] += 1
                else:
                    report["monitored_unread"] += 1
    return items, dict(report)


def _status_rows(build: registry.Build, out: match.Outcome, facts_: match.Facts) -> list[dict]:
    rows = []
    for p in build.pnodes.values():
        a = out.accepted.get(p.target)
        if not p.east:
            status, reason, site = "out-of-slice", "the slice is the Eastern Interconnection: SPP West has no site here", None
        elif a is not None:
            status, reason, site = "accepted", a["how"], a
        else:
            status, reason, site = "queue", out.open.get(p.target, {}).get("reason", ""), None
        rows.append({"pnode": p.pnode, "settlement_location": p.settlement, "sl_type": p.sl_type, "asset": p.asset,
                     "area": p.area, "reserve_zone": p.zone, "enode": p.enode, "target": p.target, "marker": p.marker,
                     "decode_ambiguous": p.ambiguous, "status": status, "reason": reason,
                     "site": site["site"] if site else "", "site_name": site["site_name"] if site else "",
                     "lon": round(site["lon"], 6) if site else "", "lat": round(site["lat"], 6) if site else "",
                     "p": site["p"] if site else ""})
    return rows


def _write(path: Path, rows: list[dict], columns: list[str]) -> None:
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=columns, lineterminator="\n", extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def _coverage(build: registry.Build, out: match.Outcome, facts_: match.Facts, network: sites.Network, status: list[dict]) -> dict:
    east = [r for r in status if r["status"] != "out-of-slice"]
    def share(group: list[dict]) -> dict:
        n = len(group)
        ok = sum(r["status"] == "accepted" for r in group)
        return {"pnodes": n, "accepted": ok, "share": round(ok / n, 4) if n else None}

    by_type = {t: share([r for r in east if r["sl_type"] == t]) for t in sorted({r["sl_type"] for r in east})}
    by_area = {a: share([r for r in east if r["area"] == a]) for a in sorted({r["area"] for r in east})}
    def targets_by_kv() -> dict:
        out_ = {}
        pubt = [t for t in facts_.targets.values() if t.kvs and t.origin == match.ORIGIN_PNODE]
        for c in KV_CLASSES:
            group = [t for t in pubt if any(kv_class(k) == c for k in t.kvs)]
            if group:
                n_ok = sum(t.id in out.accepted for t in group)
                out_[str(c)] = {"stations": len(group), "accepted": n_ok, "share": round(n_ok / len(group), 4)}
        return out_
    site_of = {s.id: s for s in network.sites}
    def sites_by_kv() -> dict:
        taken = {a["site"] for a in out.accepted.values()}
        served = [s for s in network.sites if network.area.get(s.id) == "SPP" and s.kvs]
        r = {}
        for c in KV_CLASSES:
            group = [s for s in served if any(kv_class(k) == c for k in s.kvs)]
            if group:
                n_ok = sum(s.id in taken for s in group)
                r[str(c)] = {"sites": len(group), "with_a_match": n_ok, "share": round(n_ok / len(group), 4)}
        return r
    def accepted_by_kv() -> dict:
        r: Counter = Counter()
        for a in out.accepted.values():
            s = site_of.get(a["site"])
            tops = [kv_class(max(s.kvs))] if s is not None and s.kvs else []
            r[str(tops[0]) if tops else "no kV tag on the site"] += 1
        return dict(r)
    tp = [t for t in facts_.targets if t in facts_.pnodes_at]
    return {"pnodes": {"all": len(status), "out_of_slice": len(status) - len(east), "in_scope": share(east), "by_sl_type": by_type,
                       "by_area": by_area},
            "stations": {"in_scope": len(tp), "accepted": sum(t in out.accepted for t in tp),
                         "share": round(sum(t in out.accepted for t in tp) / len(tp), 4) if tp else None,
                         "constraint_only_stations": sum(t.origin == match.ORIGIN_CONSTRAINT for t in facts_.targets.values()),
                         "constraint_only_accepted": sum(t.origin == match.ORIGIN_CONSTRAINT and t.id in out.accepted
                                                         for t in facts_.targets.values())},
            "by_published_kv_class": targets_by_kv(), "by_site_kv_class": sites_by_kv(), "accepted_by_top_site_kv": accepted_by_kv(),
            "how": dict(Counter(a["how"] for a in out.accepted.values()))}


def _queue_summary(queue: list[dict], facts_: match.Facts, build: registry.Build) -> dict:
    """What the queue holds: why stations are open, and how strong each one's best site is, per station and per pnode."""
    with_pnodes = [q for q in queue if q["pnodes"]]

    def by(rows: list[dict], key: str) -> dict:
        return dict(Counter(str(r[key]) or "none" for r in rows).most_common())

    strength: Counter = Counter()
    strength_pnodes: Counter = Counter()
    for q in with_pnodes:
        k = q["best_grade"] or "no candidate"
        strength[k] += 1
        strength_pnodes[k] += q["pnodes"]
    return {"stations": len(queue), "stations_with_pnodes": len(with_pnodes), "pnodes": sum(q["pnodes"] for q in with_pnodes),
            "holds": by(queue, "hold"), "holds_stations_with_pnodes": by(with_pnodes, "hold"),
            "best_grade_stations": dict(strength.most_common()), "best_grade_pnodes": dict(strength_pnodes.most_common()),
            "best_classes": by(with_pnodes, "best_classes")}


def registry_names(build: registry.Build, rows) -> tuple[dict[str, str], dict]:
    """Every registry string an EIA-860 row may name (an East pnode, its settlement location and ENODE, an internal
    location's parent pnode) → the one station it names, and a report. A string whose pnodes sit at more than one station
    (a load area's settlement location can span many) names none of them and is left out, so a row naming it anchors
    no station; the report counts them."""
    seen: dict[str, set[str]] = defaultdict(set)
    for p in build.pnodes.values():
        if p.east:
            for name in (p.pnode, p.settlement, p.enode):
                if name:
                    seen[name].add(p.target)
    for r in rows:
        if r.sl_type in registry.INTERNAL_TYPES and r.parent_pnode and r.child_pnode in build.pnodes:
            seen[r.parent_pnode].add(build.pnodes[r.child_pnode].target)
    several = sorted(n for n, ts in seen.items() if len(ts) > 1)
    return ({n: next(iter(ts)) for n, ts in seen.items() if len(ts) == 1},
            {"registry_names_on_several_stations": len(several), "several_stations_examples": several[:20]})


def execute(cfg: dict, out_dir: Path) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    as_of = date.fromisoformat(str(cfg["as_of"]))
    rows, weights, stations = registry.read_files(cfg["registry"], cfg["hubs"], cfg["interfaces"], cfg["stations"])
    build = registry.build(rows, weights, stations, as_of)
    names, names_report = registry_names(build, rows)

    network = sites.load(cfg["slice"], cfg["core"], cfg["decisions"])
    anchors, eia_names, eia_report = anchors_mod.build(anchors_mod.read_eia(cfg["eia860"]), names,
                                                       anchors_mod.plant_sites(cfg["evidence"]), network.position, SITES)
    eia_report.update(names_report)
    items, item_report = _facility_items(cfg)
    bus_names: dict[str, set[str]] = defaultdict(set)
    by_location = {s.settlement_location: s for s in stations}
    for p in build.pnodes.values():
        s = by_location.get(p.settlement)
        if s is not None and s.psse_name:
            bus_names[p.target].add(s.psse_name)
    facts_ = match.facts(build.pnodes, build.station_kv, bus_names, eia_names, items, served_areas(build.pnodes))
    from ..files import curation_dir

    store = cur.CurationStore(curation_dir())  # never the shared default inside the release's asset folder
    decisions = store.decisions()
    out = match.run(facts_, network.sites, network.graph, anchors, CONFIG, decisions)

    placed_pos: dict[str, tuple[float, float]] = {}
    for p in build.pnodes.values():
        a = out.accepted.get(p.target)
        if a is not None and p.east:
            placed_pos[p.pnode] = (a["lon"], a["lat"])
    registry.write(build.registry, out_dir / "registry", placed_pos)

    status = _status_rows(build, out, facts_)
    _write(out_dir / "pnode_match.csv", status, list(status[0]) if status else [])

    table = []
    for t, a in sorted(out.accepted.items()):
        target = facts_.targets[t]
        n = len(facts_.pnodes_at.get(t, ()))
        s = next((x for x in network.sites if x.id == a["site"]), None)
        table.append({"target": t, "area": target.zone, "origin": target.origin, "pnodes": n,
                      "kv_published": ";".join(str(k) for k in sorted(target.kvs)), "site": a["site"],
                      "site_name": a["site_name"], "lon": round(a["lon"], 6), "lat": round(a["lat"], 6),
                      "site_kv": ";".join(str(k) for k in (s.kvs if s else ())),
                      "site_area": network.area.get(a["site"], ""), "site_area_tier": network.tier.get(a["site"], ""),
                      "p": a["p"], "grade": a["grade"], "classes": a["classes"], "how": a["how"], "round": a["round"],
                      "evidence": a["evidence"]})
    _write(out_dir / "match_table.csv", table, list(table[0]) if table else ["target"])

    suggestions = []
    for t, sc in out.scored.items():
        for rank, x in enumerate(sc[:TOP_SITES], 1):
            suggestions.append({"target": t, "rank": rank, "site": x["site"], "site_name": x["site_name"],
                                "lon": round(x["lon"], 6), "lat": round(x["lat"], 6), "p": round(x["p"], 4), "grade": x["grade"],
                                "classes": x["classes"], "policy_ok": x["policy_ok"], "evidence": " · ".join(x["evidence"])})
    _write(out_dir / "suggestions.csv", suggestions,
           ["target", "rank", "site", "site_name", "lon", "lat", "p", "grade", "classes", "policy_ok", "evidence"])

    queue = []
    for t, why in out.open.items():
        target = facts_.targets[t]
        n = len(facts_.pnodes_at.get(t, ()))
        tops = out.scored.get(t, [])[:TOP_SITES]
        best = tops[0] if tops else None
        queue.append({"target": t, "area": target.zone, "origin": target.origin, "pnodes": n,
                      "constraint_mentions": facts_.mentions.get(t, 0), "priority": n + 5 * facts_.mentions.get(t, 0),
                      "kv_published": ";".join(str(k) for k in sorted(target.kvs)), "hold": why["hold"], "reason": why["reason"],
                      "anchor_site": why.get("anchor_site", ""), "anchor_site_name": why.get("anchor_site_name", ""),
                      "anchor_evidence": why.get("anchor_evidence", ""),
                      "best_site": best["site"] if best else "", "best_site_name": best["site_name"] if best else "",
                      "best_p": round(best["p"], 4) if best else "", "best_grade": best["grade"] if best else "",
                      "best_classes": best["classes"] if best else "", "best_evidence": " · ".join(best["evidence"]) if best else ""})
    queue.sort(key=lambda r: (-r["priority"], r["target"]))
    _write(out_dir / "queue.csv", queue, list(queue[0]) if queue else ["target"])

    (out_dir / "holdout.json").write_text(json.dumps({"gate": out.gate, "holdout": out.holdout}, indent=1, default=str))
    summary = {"registry": build.report, "registry_warnings": len(build.registry.warnings), "eia860": eia_report,
               "facilities": item_report, "facts": facts_.report, "edges": len(facts_.edges),
               "gate": out.gate, "rounds": out.rounds, "anchors_placed": len(out.anchors_placed),
               "orphan_decisions": out.orphans, "coverage": _coverage(build, out, facts_, network, status),
               "queue": _queue_summary(queue, facts_, build),
               "model": out.model.as_dict() if hasattr(out.model, "as_dict") else None}
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=1, default=str))
    return summary


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="chatlmp_spp.nodes.run", description=__doc__.split("\n", 1)[0])
    ap.add_argument("--inputs", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    args = ap.parse_args(argv)
    cfg = yaml.safe_load(args.inputs.read_text())
    missing = [k for k in INPUT_KEYS if k not in cfg]
    if missing:
        raise SystemExit(f"inputs file is missing: {', '.join(missing)}")
    summary = execute(cfg, args.out)
    print(json.dumps({k: summary[k] for k in ("gate", "anchors_placed", "edges", "queue", "facts")}, indent=1, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
