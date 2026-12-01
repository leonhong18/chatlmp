"""Run PJM's node registry and matcher on this machine, from files you saved yourself, named in an inputs file:

    python -m chatlmp_pjm.nodes.build --inputs INPUTS.yaml --out OUT [--folds 5] [--seed 0]

`INPUTS.yaml` names the saved public files (keys in `Inputs`; `zone_suffixes`, optional, maps a zone to the owner
suffixes its station codes carry, which nothing here ships). Everything written goes to `OUT`, which must be outside
the repository: the results are derived from PJM's files and from OpenStreetMap, are yours alone under PJM's terms,
and never go in git.

    registry/{nodes,aggregates,memberships}.csv   the dated node and aggregate registry
    matches.csv        station → OSM site, with p, evidence classes and evidence (auto-accepted only)
    matches_pnode.csv  one row per bus-model pnode on an auto-accepted station
    queue.csv          every other station: why it was held, its top three sites, each with its evidence
    anchors.csv        the EIA-860 anchors, and which are holdout references
    holdout.json       the blind holdout and the gate, first and on the final placements
    coverage.json      coverage by count and by voltage
    run.json           counts, the passes and the fitted model
"""
from __future__ import annotations

import argparse
import csv
import json
import math
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

import yaml
from chatlmp_markets.nodes.curation import CurationStore

from ..data import contingencies as ct
from ..data import model_files as mf
from . import lexicons as L
from . import network as N
from . import pipeline as P
from . import registry as Reg
from . import sources as S

KV_CLASSES = ((600.0, "765"), (400.0, "500"), (300.0, "345"), (200.0, "230"), (150.0, "161"), (120.0, "138"), (100.0, "115"), (60.0, "69"), (0.0, "<60"))


@dataclass(frozen=True)
class Inputs:
    bus_model: Path
    hub_definitions: Path
    aggregate_definitions: Path
    interface_definitions: Path
    contingency_list: Path
    eia860: Path
    gpkg: Path
    slice_dir: Path
    core_dir: Path
    assignment: Path
    polygon: Path | None = None
    zone_suffixes: Mapping[str, list[str]] | None = None  # the owner suffixes per zone you read in PJM's files (lexicons)

    @classmethod
    def read(cls, path: Path) -> "Inputs":
        d = yaml.safe_load(Path(path).read_text())
        suffixes = d.pop("zone_suffixes", None) or None
        return cls(**{k: S.refuse(v) if v else None for k, v in d.items()}, zone_suffixes=suffixes)


def kv_class(kv: float) -> str:
    if not kv or not math.isfinite(kv):
        return "unknown"
    return next(name for floor, name in KV_CLASSES if kv >= floor)


def csv_write(path: Path, rows: Iterable[Mapping], columns: list[str]) -> int:
    n = 0
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=columns, lineterminator="\n", extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow(r)
            n += 1
    return n


def coverage(st: Mapping[str, S.Station], bus, placed: set[str], hubs: Mapping[str, str]) -> dict:
    """Coverage of the bus model by the placed stations: pnodes and substations, in total, by kV class, zone and type."""
    in_model = {b.substation for b in bus.records}
    groups: dict[str, dict[str, Counter]] = {k: defaultdict(Counter) for k in ("kv", "zone", "type", "hub")}
    tot = Counter()
    station_kv: dict[str, float] = {}
    for b in bus.records:
        ok = b.substation in placed
        tot["pnodes"] += 1
        tot["pnodes_placed"] += ok
        for g, key in (("kv", kv_class(b.voltage_kv or 0.0)), ("zone", b.zone), ("type", b.type), ("hub", hubs.get(str(b.pnode_id), "")) ):
            if not key:
                continue
            groups[g][key]["pnodes"] += 1
            groups[g][key]["placed"] += ok
    for c in in_model:
        tot["stations"] += 1
        tot["stations_placed"] += c in placed
        kv = st[c].top_kv
        station_kv[c] = kv
        groups.setdefault("station_kv", defaultdict(Counter))[kv_class(kv)]["stations"] += 1
        groups["station_kv"][kv_class(kv)]["placed"] += c in placed
    out: dict = {"totals": dict(tot), "share_pnodes": round(tot["pnodes_placed"] / tot["pnodes"], 4), "share_stations": round(tot["stations_placed"] / tot["stations"], 4)}
    for g, d in groups.items():
        out[g] = {k: {**v, "share": round(v["placed"] / (v["pnodes"] or v["stations"]), 4)} for k, v in sorted(d.items())}
    return out


def queue_rows(run: P.Run, st: Mapping[str, S.Station], hubs_at: Mapping[str, list[str]]) -> list[dict]:
    """One row per station not placed: why it was held, and its top three sites with their evidence."""
    rows = []
    for t, sites in run.open.items():
        s = st[t]
        why = P.why_open(sites, run.gate_open, P.CONFIG.accept)
        if t in set(run.report.get("unstable", [])):
            why = "unstable"
        r = {"target": t, "reason": why, "zone": s.zone or "", "top_kv": s.top_kv if s.kvs else "", "pnodes": len(s.pnodes),
             "pnode_types": "+".join(sorted(s.types)), "priced": bool(s.pnodes), "hubs": ";".join(hubs_at.get(t, ())),
             "in_contingency_list": s.in_contingency}
        for k, x in enumerate(sites[:3], 1):
            r.update({f"site{k}": x["site"], f"site{k}_name": x["site_name"], f"site{k}_lon": round(x["lon"], 5), f"site{k}_lat": round(x["lat"], 5),
                      f"site{k}_p": round(x["p"], 4), f"site{k}_grade": x["grade"], f"site{k}_classes": x["classes"], f"site{k}_voltage": x["volt"],
                      f"site{k}_evidence": " · ".join(x["evidence"])})
        rows.append(r)
    rows.sort(key=lambda r: (-int(r["priced"]), -int(bool(r["hubs"])), -r["pnodes"], r["target"]))
    return rows


QUEUE_COLUMNS = ["target", "reason", "zone", "top_kv", "pnodes", "pnode_types", "priced", "hubs", "in_contingency_list",
                 *[f"site{k}{c}" for k in (1, 2, 3) for c in ("", "_name", "_lon", "_lat", "_p", "_grade", "_classes", "_voltage", "_evidence")]]
MATCH_COLUMNS = ["station", "site", "site_name", "lon", "lat", "p", "grade", "classes", "method", "round", "zone", "top_kv", "pnodes", "pnode_types", "evidence"]


def outputs(run: P.Run, st, bus, hubs: Mapping[str, str], anchors_rows: list[dict], out: Path, log=print) -> dict:
    """Write the tables (module docstring). `hubs`: a member pnode's id → its hub's name."""
    hubs_at: dict[str, list[str]] = defaultdict(list)
    for b in bus.records:
        if str(b.pnode_id) in hubs:
            hubs_at[b.substation].append(hubs[str(b.pnode_id)])
    rows = [{"station": t, "site": x["site"], "site_name": x["site_name"], "lon": round(x["lon"], 6), "lat": round(x["lat"], 6), "p": round(x["p"], 4),
             "grade": x["grade"], "classes": x["classes"], "method": P.classification_of(x), "round": x.get("round", 0), "zone": st[t].zone or "",
             "top_kv": st[t].top_kv if st[t].kvs else "", "pnodes": len(st[t].pnodes), "pnode_types": "+".join(sorted(st[t].types)), "evidence": " · ".join(x["evidence"])}
            for t, x in sorted(run.placed.items())]
    n_m = csv_write(out / "matches.csv", rows, MATCH_COLUMNS)
    pn = []
    for b in bus.records:
        x = run.placed.get(b.substation)
        if x is not None:
            pn.append({"pnode_id": b.pnode_id, "station": b.substation, "voltage_kv": b.voltage_kv, "equipment": b.equipment, "type": b.type, "zone": b.zone,
                       "site": x["site"], "site_name": x["site_name"], "lon": round(x["lon"], 6), "lat": round(x["lat"], 6), "p": round(x["p"], 4)})
    n_p = csv_write(out / "matches_pnode.csv", pn, ["pnode_id", "station", "voltage_kv", "equipment", "type", "zone", "site", "site_name", "lon", "lat", "p"])
    q = queue_rows(run, st, hubs_at)
    n_q = csv_write(out / "queue.csv", q, QUEUE_COLUMNS)
    csv_write(out / "anchors.csv", anchors_rows, ["station", "class", "how", "plant", "plant_name", "state", "lon", "lat", "mw", "located_by", "site", "site_km", "reference"])
    cov = coverage(st, bus, set(run.placed) | set(run.curated), hubs)
    (out / "holdout.json").write_text(json.dumps({"gate": run.gate, "gate_shared": run.gate_shared, "holdout": run.holdout,
                                                  "gate_final": run.gate_final, "gate_final_shared": run.gate_final_shared,
                                                  "holdout_final": run.holdout_final, "placing": run.gate_open,
                                                  "reference_note": P.REFERENCE_NOTE}, indent=1))
    (out / "coverage.json").write_text(json.dumps(cov, indent=1))
    summary = {"matches": n_m, "matches_pnode": n_p, "queue": n_q, "reasons": dict(Counter(r["reason"] for r in q)), "passes": run.passes, **run.report}
    (out / "run.json").write_text(json.dumps(summary, indent=1, default=str))
    log(f"matches {n_m} stations, {n_p} pnodes; queue {n_q}: {summary['reasons']}")
    return summary


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--inputs", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--folds", type=int, default=5)
    ap.add_argument("--seed", type=int, default=0)
    a = ap.parse_args(argv)
    i = Inputs.read(a.inputs)
    L.set_zone_suffixes(i.zone_suffixes or {})
    a.out.mkdir(parents=True, exist_ok=True)
    bus = mf.parse_bus_model(i.bus_model)
    hubs_p = mf.parse_definitions("hub_definitions", i.hub_definitions)
    aggs_p = mf.parse_definitions("aggregate_definitions", i.aggregate_definitions)
    ifaces_p = mf.parse_definitions("interface_definitions", i.interface_definitions)
    reg_dir = a.out / "registry"
    reg = Reg.write(Reg.build_rows(bus, hubs_p, aggs_p, ifaces_p), reg_dir)
    print(f"registry: {len(reg.nodes_on(bus.meta['as_of']))} nodes, {len(reg.aggregates_on(bus.meta['as_of']))} aggregates; warnings {len(reg.warnings)}")
    cont = ct.parse(i.contingency_list)
    st = S.stations(bus, cont)
    targets, rep = S.targets(st, cont)
    net = N.load(i.slice_dir, i.core_dir, i.assignment, i.polygon)
    pnodes = {b.pnode_id: b.substation for b in bus.records}
    anchors, anchor_rows = S.anchors(st, S.read_eia860(i.eia860), net.sites, S.osm_plant_refs(i.gpkg), pnodes, {r.site: r.zone for r in net.table.itertuples()})
    hubs = {str(m.bus_id): m.aggregate for m in hubs_p.records}
    store = CurationStore(Reg.curation_dir())  # never the shared default inside the release's asset folder
    run = P.run(targets, net, anchors, S.edges(cont), store=store, folds=a.folds, seed=a.seed)
    s = outputs(run, st, bus, hubs, anchor_rows, a.out)
    s.update({"targets": len(targets), "sites": len(net.sites), "name_records": rep, "registry_warnings": len(reg.warnings), "bus_model_as_of": str(bus.meta["as_of"]),
              "contingency_as_of": str(cont.meta["as_of"]), "gate": run.gate, "gate_final": run.gate_final,
              "gate_shared": run.gate_shared, "gate_final_shared": run.gate_final_shared, "placing": run.gate_open})
    (a.out / "run.json").write_text(json.dumps(s, indent=1, default=str))
    print("gate:", run.gate.get("why"), "| final:", run.gate_final.get("why"))
    print("under the shared rule (reported, not deciding):", (run.gate_shared or {}).get("why"), "| final:",
          (run.gate_final_shared or {}).get("why"))
    print(P.REFERENCE_NOTE)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
