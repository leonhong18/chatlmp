"""The match's outputs, as rows and files: the match table, the curation queue, the coverage tables and the dated registry.

| File | One row per | What it holds |
|---|---|---|
| `match.csv` | pricing point | its class, whether it was priced that day, its station, and where the matcher placed it (`status` `auto`, `would_pass` or `queued`), with the evidence and the slice's bus |
| `queue.csv` | station left open | the reason, the top candidate and the evidence a person needs |
| `suggestions.csv` | station and rank | the top candidate sites with `p`, grade and evidence (`Result.suggestions`) |
| `out_of_scope.csv` | point with no bus | what it is (external, virtual, aggregate), or `inactive` (Active N on the list: not matched) |
| `coverage.json` | | counts by class, kV, zone and for the day's priced points |
| `registry/` | | `nodes.csv` and `aggregates.csv` (`chatlmp_markets.nodes.registry` columns), dated from the lists' day |

Everything here is derived from market files and OpenStreetMap: it is written only under the folder the caller names, and
never into git.

**`status`.** `curated` is a placement by a curated decision (`--curation`), ahead of any automatic one; `review` says
whose: `owner-curated` (a person's) or `agent-curated` (an agent's, which the gate never takes as reference).
It is out of the queue, as a decided target is. `auto` is a placement by the auto-accept rule (`review` `auto`).
`would_pass` is a station whose top site meets every other condition of the rule while the rule's own gate is not
open: it is not placed, and it stays in the queue, marked so a person can see what opening the gate would add.
`queued` is everything else.
"""
from __future__ import annotations

import csv
import json
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

from chatlmp_markets.nodes.lexicon import kv_match
from chatlmp_markets.nodes.matcher import Result, method_of
from chatlmp_markets.nodes.registry import AGGREGATE_COLUMNS, NODE_COLUMNS

from . import names
from .match import Plan, to_json
from .network import Network


@dataclass(frozen=True)
class Tables:
    match: list[dict]
    queue: list[dict]
    suggestions: list[dict]
    out_of_scope: list[dict]
    coverage: dict


def _point_kv(plan: Plan, p) -> float | None:
    q = names.parse_node(p.name) if p.source == "transmission-nodes" else names.parse_generator(p.name, p.zone)
    return q.kv


def _bus(net: Network, site, kv: float | None, eia_kvs: frozenset | set = frozenset()) -> tuple[int | None, float | None, str]:
    """The slice's bus for a placed point: at its own stated voltage when the yard has it, else at the one grid voltage
    EIA-860 reports for its plants, else the yard's highest, and `kv_basis` says which."""
    for want, why in ((kv, "named voltage"), (next(iter(eia_kvs)) if len(eia_kvs) == 1 else None, "EIA-860 grid voltage")):
        if want is not None and want >= 60:
            hit = net.bus_at(site, want)
            if hit is not None and kv_match(hit[1], want):
                return *hit, why
    hit = net.bus_at(site, None)
    if hit is None:
        return None, None, "site not on the slice"
    if kv is not None:
        return *hit, f"the point states {kv:g} kV, not on this yard in the network: the yard's highest bus"
    if eia_kvs:
        return *hit, f"EIA-860 says {', '.join(f'{v:g}' for v in sorted(eia_kvs))} kV, not settled on this yard: the yard's highest bus"
    return *hit, "no voltage published: the yard's highest bus"


def _reason(top: dict | None, force_ok: bool, gate_open: bool, held: bool, fleet: str | None = None) -> str:
    if fleet:
        return f"{fleet}: never placed on one yard by the pass"
    if top is None:
        return "no candidate yard: nothing in the rebuilt network near its published location or by its name"
    if not force_ok:
        if top["p"] < 0.97:
            return f"best yard reaches p={top['p']:.3f}, below the rule's 0.97"
        if top["grade"] != "high":
            return f"best yard grades {top['grade']}: a rival yard or thin name evidence"
        return f"evidence is not two independent classes ({top['classes']})"
    if held:
        return "transmission-node-only station: their own gate is not open"
    return "meets every condition but the holdout gate, which has not measured enough" if not gate_open else "accepted"


def _curated(outcome: dict, plan: Plan) -> dict[str, dict]:
    """The stations a curated decision places (the matcher's starting point, never its pass's output), as the tables
    read a placement: site, position, provenance (`review`: owner-curated or agent-curated) and the decision's words."""
    matcher = outcome.get("matcher")
    out = {}
    for t, p in (getattr(matcher, "placed", None) or {}).items():
        if t in plan.stations and p.method == "curated":
            out[t] = {"site": p.site if p.site is not None else "", "site_name": p.site_name, "lon": p.lon, "lat": p.lat,
                      "p": "", "grade": "", "classes": "", "evidence": [p.evidence] if p.evidence else [],
                      "review": p.review, "method": "curated"}
    return out


def tables(outcome: dict, net: Network, would: dict[str, dict], day: str) -> Tables:
    plan: Plan = outcome["plan"]
    result: Result = outcome["result"]
    tx_result: Result = outcome["tx_result"]
    placed = {**result.placed, **tx_result.placed}
    scored = {**result.scored, **tx_result.scored}
    curated = _curated(outcome, plan)
    gate_open = outcome["gate"].get("ok") is True
    match_rows, queue_rows = [], []
    by_station: dict[str, str] = {}
    for t in sorted(plan.stations):
        s = plan.stations[t]
        top = placed.get(t) or (scored.get(t) or [None])[0]
        status = "curated" if t in curated else "auto" if t in placed else "would_pass" if t in would else "queued"
        by_station[t] = status
        if status not in ("auto", "curated"):
            queue_rows.append({
                "station": t, "kind": s.kind, "zone": s.zone or "", "subzone": s.subzones.most_common(1)[0][0],
                "points": len(s.points), "ptids": " ".join(str(p.ptid) for p in s.points), "status": status,
                "reason": _reason(top, t in would, gate_open, t in outcome["tx_only"] and outcome["tx_gate"].get("ok") is not True,
                                  plan.fleets.get(t)),
                "site": "" if top is None else top["site"], "site_name": "" if top is None else top["site_name"],
                "lon": "" if top is None else round(top["lon"], 6), "lat": "" if top is None else round(top["lat"], 6),
                "p": "" if top is None else round(top["p"], 4), "grade": "" if top is None else top["grade"],
                "classes": "" if top is None else top["classes"], "evidence": "" if top is None else " · ".join(top["evidence"]),
                "reference_notes": "; ".join(plan.reference_notes.get(t, ())),
                "names": " ".join(sorted(s.names)[:8])})
    for t, s in sorted(plan.stations.items()):
        top = curated.get(t) or placed.get(t) or would.get(t) or (scored.get(t) or [None])[0]
        review = top["review"] if t in curated else "auto" if by_station[t] == "auto" else ""  # only a placement has one
        for p in s.points:
            kv = _point_kv(plan, p)
            bus, bus_kv, basis = (None, None, "not placed")
            if top is not None and by_station[t] in ("auto", "would_pass", "curated") and top["site"] != "":
                bus, bus_kv, basis = _bus(net, top["site"], kv, s.eia_kvs)
            match_rows.append({
                "ptid": p.ptid, "name": p.name, "source": p.source, "class": "node" if p.source == "transmission-nodes" else "physical",
                "priced": p.name in outcome["inputs_priced"], "zone": p.zone, "subzone": p.subzone, "station": t, "status": by_station[t],
                "site": "" if top is None or by_station[t] == "queued" else top["site"],
                "site_name": "" if top is None or by_station[t] == "queued" else top["site_name"],
                "bus": bus if bus is not None else "", "bus_kv": bus_kv if bus_kv is not None else "", "kv_stated": kv if kv is not None else "",
                "kv_basis": basis, "p": "" if top is None or top["p"] == "" else round(top["p"], 4),
                "grade": "" if top is None else top["grade"],
                "classes": "" if top is None else top["classes"],
                "method": top.get("method") or (method_of(top["x"]) if "x" in top else "") if top is not None else "",
                "review": review,
                "lon": p.lon if p.lon is not None else "", "lat": p.lat if p.lat is not None else "",
                "evidence": "" if top is None else " · ".join(top["evidence"])[:400]})
    oos = [{"ptid": p.ptid, "name": p.name, "class": c, "zone": p.zone, "priced": p.name in outcome["inputs_priced"]}
           for p, c in plan.out_of_scope]
    rows = [*result.suggestions(), *tx_result.suggestions()]
    rows = [{**r, "evidence": r["evidence"][:400]} for r in rows]
    return Tables(match_rows, queue_rows, rows, oos, coverage(outcome, match_rows, oos, day))


def _by(rows, key) -> dict:
    out = defaultdict(lambda: {"points": 0, "stations": set(), "curated": 0, "auto": 0, "would_pass": 0, "queued": 0})
    for r in rows:
        k = key(r)
        out[k]["points"] += 1
        out[k]["stations"].add(r["station"])
        out[k][r["status"]] += 1
    return {str(k): {**{a: b for a, b in v.items() if a != "stations"}, "stations": len(v["stations"])} for k, v in sorted(out.items(), key=lambda x: str(x[0]))}


def _kv_key(r: dict) -> str:
    v = r["kv_stated"]
    if v == "":
        return "not stated"
    return "below 60 kV" if float(v) < 60 else f"{float(v):g} kV"


def coverage(outcome: dict, rows: list[dict], oos: list[dict], day: str) -> dict:
    """The counts for the report."""
    priced = [r for r in rows if r["priced"]]
    gate = outcome["gate"]
    return {"day": day, "points": len(rows), "out_of_scope": dict(Counter(o["class"] for o in oos)),
            "priced_points": len(priced), "priced_out_of_scope": dict(Counter(o["class"] for o in oos if o["priced"])),
            "by_class": _by(rows, lambda r: r["source"]), "priced_by_class": _by(priced, lambda r: r["source"]),
            "by_kv": _by(rows, _kv_key), "priced_by_kv": _by(priced, _kv_key),
            "by_zone": _by(rows, lambda r: r["zone"]), "priced_by_zone": _by(priced, lambda r: r["zone"]),
            "gate": to_json(gate), "tx_gate": to_json(outcome["tx_gate"]),
            "holdout": to_json(outcome["holdout"]["all"]["blind"]), "not_in_source": to_json(outcome["holdout"]["all"]["not_in_source"]),
            "holdout_wrong": to_json(outcome["holdout"]["wrong"]), "reference": to_json(outcome["holdout"].get("reference")),
            "area_holdout": to_json(outcome["area_holdout"]["all"]["blind"]), "area_reference": to_json(outcome["area_holdout"].get("reference")),
            "tx_holdout": to_json(outcome["tx_holdout"]["all"]["blind"])}


# ---- the registry ----------------------------------------------------------------------------------------------------
def registry_rows(outcome: dict, day: str, source: str, zones: list[dict]) -> tuple[list[dict], list[dict]]:
    """Rows of `nodes.csv` and `aggregates.csv`, dated from the lists' day. Station keys and voltages come from the match
    where a station is placed and from the name where it states one; every active point of the lists is there, external and
    virtual ones marked by `kind`."""
    plan: Plan = outcome["plan"]
    from .. import data

    rows = data.registry.node_rows(plan.source_records, __import__("datetime").date.fromisoformat(day), source)
    station_of = {p.ptid: t for t, s in plan.stations.items() for p in s.points}
    kind_of = {p.ptid: c for p, c in plan.out_of_scope if c != "inactive"}  # an inactive gen stays a gen (ended)
    out = []
    for r in rows:
        ptid = int(r["id"])
        cls = kind_of.get(ptid)
        if cls == "external":
            r["kind"], r["area"] = "external", r["owner"]
        elif cls in ("virtual", "aggregate"):
            r["kind"] = "other"
        r["station"] = station_of.get(ptid, "")
        out.append(r)
    agg = [{"id": z["name"], "kind": "load_zone" if z["name"] in names.NYCA_ZONES else "zone",
            "rule": "load_weighted" if z["name"] in names.NYCA_ZONES else "equal",
            "title": f"PTID {z['ptid']}", "effective_from": day, "effective_to": "", "source": z["source"]} for z in zones]
    return out, agg


def write(out: Path, t: Tables, *, nodes: list[dict], aggregates: list[dict], extra: dict | None = None) -> None:
    """Write the files (module docstring) into `out`, creating it."""
    out = Path(out)
    (out / "registry").mkdir(parents=True, exist_ok=True)
    for name, rows in (("match.csv", t.match), ("queue.csv", t.queue), ("suggestions.csv", t.suggestions), ("out_of_scope.csv", t.out_of_scope)):
        with open(out / name, "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0]) if rows else ["empty"])
            w.writeheader()
            w.writerows(rows)
    for name, rows, cols in (("registry/nodes.csv", nodes, NODE_COLUMNS), ("registry/aggregates.csv", aggregates, AGGREGATE_COLUMNS)):
        with open(out / name, "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=cols)
            w.writeheader()
            w.writerows(rows)
    (out / "coverage.json").write_text(json.dumps({**t.coverage, **(extra or {})}, indent=1, sort_keys=True))


__all__ = ["Tables", "coverage", "registry_rows", "tables", "write"]
