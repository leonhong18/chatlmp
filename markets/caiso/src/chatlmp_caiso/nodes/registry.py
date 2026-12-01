"""CAISO's dated node and aggregate registry, built through this package's adapters.

- **Aggregates and their dates** come from `ATL_APNODE` (`data.registry.to_registry`).
- **Pricing nodes** come from the day's price file (this package has no reader for `ATL_PNODE`), so a node's row
  starts on that day, and `source` says so.
- **Memberships** are empty: `ATL_PNODE_MAP` is XML-only and has no reader here.

Every row comes from your own files at run time; the package carries none.

Nothing built here goes in git: `write` puts the CSVs where `chatlmp_markets.nodes.registry.load` reads them.
"""
from __future__ import annotations

import csv
from collections.abc import Iterable, Mapping
from datetime import date
from pathlib import Path

from chatlmp_markets.nodes.registry import (AGGREGATE_COLUMNS, MEMBERSHIP_COLUMNS, NODE_COLUMNS, Aggregate, Node, NodeRegistry)

from . import names as NM

KIND = {"gen": "gen", "load": "load", "pnode": "pnode", "other": "other"}


def nodes(ids: Iterable[str], day: date, areas: Mapping[str, str] | None = None, coords: Mapping[str, tuple[float, float, str]] | None = None,
          source: str = "CAISO OASIS PRC_LMP DAM node list", placed_by: Mapping[str, str] | None = None) -> list[Node]:
    """`Node` rows for the price file's non-aggregate ids (`-APND` ids are the aggregates' side). `areas`: node → BAA (from the
    published energy price, `backcast.provider.energy_areas`); `coords`: node → (lon, lat, station's site name) where it is
    placed; `placed_by`: node → how those coordinates came (a curated decision's provenance and day, or the matcher's
    method), added to the row's `source` so an agent's placement never reads as the node list's."""
    areas = areas or {}
    coords = coords or {}
    placed_by = placed_by or {}
    out = []
    for n in sorted(set(ids)):
        p = NM.parse(n)
        if n.endswith(NM.APND) or p.kind == "aggregate" or p.kind == "interface":
            continue
        loc = coords.get(n)
        kv = p.kvs[0] if len(p.kvs) == 1 else None
        out.append(Node(id=p.id, kind=KIND.get(p.kind, "pnode"), name=loc[2] if loc else "", station=p.station, kv=kv, area=areas.get(n) or p.baa,
                        lon=loc[0] if loc else None, lat=loc[1] if loc else None, effective_from=day,
                        source=f"{source}, listed on {day}" + (f"; {placed_by[n]}" if loc and n in placed_by else "")))
    return out


def build(ids: Iterable[str], aggregates: Iterable[Aggregate], day: date, areas: Mapping[str, str] | None = None,
          coords: Mapping[str, tuple[float, float, str]] | None = None, placed_by: Mapping[str, str] | None = None) -> NodeRegistry:
    return NodeRegistry("caiso", nodes(ids, day, areas, coords, placed_by=placed_by), aggregates, ())


def write(directory: Path | str, reg: NodeRegistry, on: date) -> Path:
    """Write `nodes.csv`, `aggregates.csv` and `memberships.csv` for the rows in force on `on`; returns the folder."""
    d = Path(directory)
    d.mkdir(parents=True, exist_ok=True)
    with open(d / "nodes.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(NODE_COLUMNS)
        for n in reg.nodes_on(on):
            w.writerow([n.id, n.kind, n.name, n.station or "", "" if n.kv is None else n.kv, n.area or "", n.owner or "",
                        "" if n.lon is None else n.lon, "" if n.lat is None else n.lat, n.effective_from, n.effective_to or "", n.source])
    with open(d / "aggregates.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(AGGREGATE_COLUMNS)
        for a in reg.aggregates_on(on):
            w.writerow([a.id, a.kind, a.rule, a.title, a.effective_from, a.effective_to or "", a.source])
    with open(d / "memberships.csv", "w", newline="") as f:
        csv.writer(f).writerow(MEMBERSHIP_COLUMNS)
    return d


__all__ = ["nodes", "build", "write"]
