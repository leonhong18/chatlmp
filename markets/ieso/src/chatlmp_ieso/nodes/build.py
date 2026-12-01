"""The dated node and aggregate registry, built from the location lists IESO's own files give.

`nodes.csv`, `aggregates.csv` and `memberships.csv` in the shared registry's columns (`chatlmp_markets.nodes.registry`).
They come from market files, so they are never committed: `IesoData.nodes_dir` reads them from a folder.

**Dating.** A location seen in the earliest file read carries the market's go-live as `effective_from`: "in force since
go-live as far as checked", the convention of the parameter tables, and `source` says which file it was first read
from. One first seen in a later file starts on that file's day. One missing from the latest file ends on the last day
it was seen.

**Aggregates.** The Ontario Zonal Price, the two pricing zones and the nine virtual hubs. IESO publishes no membership
or weight for any of them (`aggregates.zonal_weights.published`), so `memberships.csv` has its header and no rows.
"""
from __future__ import annotations

import csv
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from chatlmp_markets.nodes.registry import AGGREGATE_COLUMNS, MEMBERSHIP_COLUMNS, NODE_COLUMNS

from .locations import ZONAL_PREFIX, parse

AREA = "ONT"
DAY_AHEAD = "IESO DAHourlyEnergyLMP"
INTERTIE = "IESO DAHourlyIntertieLMP"


@dataclass(frozen=True)
class Placed:
    """Where a station was placed, for the registry's coordinates."""

    lon: float
    lat: float


def zone_aggregates(locations: Sequence[str], hubs: Sequence[str], hub_format: str, go_live: date, source: str,
                    hub_source: str) -> list[dict]:
    """The aggregate rows: the pricing zones and the Ontario Zonal Price rows the files name, and the virtual hubs from
    the parameter tables."""
    out = []
    for loc in sorted(set(locations)):
        p = parse(loc)
        if p.station is not None:
            continue
        if loc.startswith(ZONAL_PREFIX):
            kind, rule, title = "zone", "load_weighted", "Ontario Zonal Price (weights unpublished)"
        elif "GEN" in loc:
            kind, rule, title = "zone", "generation", "Pricing zone (weights unpublished)"
        else:
            kind, rule, title = "zone", "load_weighted", "Pricing zone (weights unpublished)"
        out.append({"id": loc, "kind": kind, "rule": rule, "title": title, "effective_from": go_live.isoformat(),
                    "effective_to": "", "source": source})
    for h in hubs:
        out.append({"id": hub_format.replace("<ZONE>", h), "kind": "hub", "rule": "load_weighted",
                    "title": f"Virtual transaction zone {h} (weights unpublished)", "effective_from": go_live.isoformat(),
                    "effective_to": "", "source": hub_source})
    return out


def node_rows(seen: Mapping[str, Sequence[date]], go_live: date, placed: Mapping[str, Placed], *,
              externals: Mapping[str, date] | None = None, source: str = DAY_AHEAD,
              external_source: str = INTERTIE) -> list[dict]:
    """One row per pricing location that is a node (not an aggregate). `seen`: location → the days it appears in the
    energy files read. `placed`: station → its coordinates."""
    days = sorted({d for v in seen.values() for d in v})
    first_file, last_file = days[0], days[-1]
    out = []
    for loc in sorted(seen):
        p = parse(loc)
        if p.station is None:
            continue
        first, last = min(seen[loc]), max(seen[loc])
        start = go_live if first == first_file else first
        where = placed.get(p.station)
        src = f"{source}, first read in the file of {first}"
        out.append({"id": loc, "kind": p.kind, "name": loc, "station": p.station, "kv": "" if p.kv is None else f"{p.kv:g}",
                    "area": AREA, "owner": "", "lon": "" if where is None else f"{where.lon:.6f}",
                    "lat": "" if where is None else f"{where.lat:.6f}", "effective_from": start.isoformat(),
                    "effective_to": "" if last == last_file else last.isoformat(), "source": src})
    for loc, day in sorted((externals or {}).items()):
        out.append({"id": loc, "kind": "external", "name": loc, "station": "", "kv": "", "area": loc.rpartition("_")[2],
                    "owner": "", "lon": "", "lat": "", "effective_from": go_live.isoformat(), "effective_to": "",
                    "source": f"{external_source}, read in the file of {day}"})
    return out


def write(directory: Path, nodes: Sequence[dict], aggregates: Sequence[dict]) -> None:
    """Write the three registry files (`memberships.csv` has its header and no rows)."""
    directory.mkdir(parents=True, exist_ok=True)
    for name, cols, rows in (("nodes.csv", NODE_COLUMNS, nodes), ("aggregates.csv", AGGREGATE_COLUMNS, aggregates),
                             ("memberships.csv", MEMBERSHIP_COLUMNS, ())):
        with open(directory / name, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=cols, lineterminator="\n")
            w.writeheader()
            w.writerows(rows)


__all__ = ["AREA", "DAY_AHEAD", "INTERTIE", "Placed", "zone_aggregates", "node_rows", "write"]
