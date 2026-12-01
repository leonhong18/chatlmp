"""SPP's dated node and aggregate registry, read through this package's adapters.

`build` turns the modeling reports into the shared `NodeRegistry`: settlement locations and child pnodes as dated nodes,
hubs, interfaces and Reserve Zones as aggregates (`data.registry.to_registry`), with each pnode's EMS station and, where
the generator station list states it, its voltage.

The registry file is a list of what is in force, with effective dates. A `TERMINATIONDATE` is `12/31/2999` on every
row SPP currently publishes, so a retired node is absent, not dated out: a day before a file's vintage is only as complete
as what SPP still lists.
"""
from __future__ import annotations

import csv
from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path

from chatlmp_markets.nodes import registry as shared

from ..data import parse as parse_file
from ..data.registry import SettlementPnode, Weight, to_registry
from ..data.stations import SettlementStation
from . import enode

INTERNAL_TYPES = ("RES", "LOAD", "NONBID")
WEST_ZONE = "21"
MIN_KV = 60.0
SOURCE = "spp modeling-reports"


@dataclass
class Pnode:
    """One internal pricing node and the station it decodes to."""

    pnode: str
    settlement: str
    sl_type: str
    asset: str
    area: str
    zone: str
    enode: str
    target: str
    station: str
    marker: str
    ambiguous: bool

    @property
    def east(self) -> bool:
        return self.zone != WEST_ZONE


@dataclass
class Build:
    registry: shared.NodeRegistry
    pnodes: dict[str, Pnode]
    weights: list[Weight]
    stations: list[SettlementStation]
    station_kv: dict[str, set[float]]  # target → voltages the generator list states
    report: dict


def read_files(registry_csv: Path | str, hubs_csv: Path | str, interfaces_csv: Path | str, workbook: Path | str
               ) -> tuple[list[SettlementPnode], list[Weight], list[SettlementStation]]:
    sl = list(parse_file(registry_csv, "spp.sl-pnode-registry").records)
    weights = [*parse_file(hubs_csv, "spp.hub-definitions").records,
               *parse_file(interfaces_csv, "spp.interface-definitions").records]
    return sl, weights, list(parse_file(workbook, "spp.sl-station").records)


def pnodes_of(rows: list[SettlementPnode], stations: list[SettlementStation]) -> tuple[dict[str, Pnode], dict]:
    """Each internal child pnode with its decoded station, and how the decoding checks against the station list."""
    internal = [r for r in rows if r.sl_type in INTERNAL_TYPES and r.child_pnode]
    known: dict[str, set[str]] = defaultdict(set)
    for s in stations:
        if s.ems_station:
            known[s.ems_area].add(s.ems_station)
    decoded = enode.decode(((r.enode, r.node_area, r.sl_type) for r in internal), known)
    out: dict[str, Pnode] = {}
    for r in internal:
        d = decoded[f"{r.node_area}|{r.enode}"]
        out.setdefault(r.child_pnode, Pnode(r.child_pnode, r.settlement_location, r.sl_type, r.asset_type, r.node_area,
                                            r.reserve_zone, r.enode, d.target, d.station, d.marker, d.ambiguous))
    by_location = {s.settlement_location: s for s in stations}
    checked = agree = 0
    for p in out.values():
        s = by_location.get(p.settlement)
        if s is not None and s.ems_station:
            checked += 1
            agree += p.station == s.ems_station
    report = {"internal_pnodes": len(out), "settlement_locations": len({r.settlement_location for r in internal}),
              "stations": len({p.target for p in out.values()}),
              "ambiguous_pnodes": sum(p.ambiguous for p in out.values()),
              "no_marker": sum(not p.marker for p in out.values()),
              "generator_list_checked": checked, "generator_list_agree": agree}
    return out, report


def build(rows: list[SettlementPnode], weights: list[Weight], stations: list[SettlementStation], as_of: date,
          source: str = SOURCE) -> Build:
    """The registry on the snapshot day `as_of`: hub and interface weights are not dated by SPP, so they start then."""
    pnodes, report = pnodes_of(rows, stations)
    by_location = {s.settlement_location: s for s in stations}
    station_kv: dict[str, set[float]] = defaultdict(set)
    for p in pnodes.values():
        s = by_location.get(p.settlement)
        if s is not None and s.ems_kv is not None and s.ems_kv >= MIN_KV:
            station_kv[p.target].add(s.ems_kv)
    nodes, aggregates, members = to_registry(rows, weights, as_of, source)
    enriched = []
    for n in nodes:
        p = pnodes.get(n.id)
        if p is not None:
            levels = station_kv.get(p.target)
            n = replace(n, name=p.enode, station=p.target, owner=p.area, kv=max(levels) if levels else None)
        enriched.append(n)
    known = {n.id for n in enriched}
    dropped = [m for m in members if m.node not in known]
    kept = [m for m in members if m.node in known]
    report["members_without_a_node"] = len(dropped)
    report["members_without_a_node_examples"] = sorted({m.node for m in dropped})[:20]
    return Build(shared.NodeRegistry("spp", enriched, aggregates, kept), pnodes, weights, stations, dict(station_kv), report)


def write(reg: shared.NodeRegistry, out: Path | str, positions: dict[str, tuple[float, float]] | None = None) -> None:
    """`nodes.csv`, `aggregates.csv` and `memberships.csv` in the shared reader's columns. `positions`: pnode → (lon, lat),
    for the placed ones only."""
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    positions = positions or {}

    def day(d) -> str:
        return d.isoformat() if d else ""

    def rows(table: dict) -> list:
        return [r for rs in table.values() for r in rs]

    with open(out / "nodes.csv", "w", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(shared.NODE_COLUMNS)
        for n in rows(reg._nodes):
            lon, lat = positions.get(n.id, (n.lon, n.lat))
            w.writerow([n.id, n.kind, n.name, n.station or "", "" if n.kv is None else n.kv, n.area or "", n.owner or "",
                        "" if lon is None else round(lon, 6), "" if lat is None else round(lat, 6), day(n.effective_from),
                        day(n.effective_to), n.source])
    with open(out / "aggregates.csv", "w", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(shared.AGGREGATE_COLUMNS)
        for a in rows(reg._aggs):
            w.writerow([a.id, a.kind, a.rule, a.title, day(a.effective_from), day(a.effective_to), a.source])
    with open(out / "memberships.csv", "w", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(shared.MEMBERSHIP_COLUMNS)
        for m in rows(reg._mem):
            w.writerow([m.aggregate, m.node, "" if m.weight is None else m.weight, day(m.effective_from),
                        day(m.effective_to), m.source])
