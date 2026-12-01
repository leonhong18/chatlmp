"""The pricing-location grammar: what a name in IESO's LMP files says about the node.

Almost every location is `<STATION>-<LEVEL>[._]<RESOURCE>`, `<LEVEL>` being `LT` or a voltage (`STATION-115.T1_LFA`):
the part before the level is the station, the part after it the resource at that station. Three other shapes exist:

- bus nodes, `<STATION>-<kV>:LMP`, and the reference bus, `<STATION>-<kV>.REFERENCE:LMP`;
- pricing zones, `<NAME>:PZ`, and the Ontario Zonal Price rows `ONTARIO_ZONAL_PRICE[_REF]`;
- a few with no level (`STATION-LOADS`).

**The station is a reading of the name, not a published mapping**: IESO publishes no table from location to station.
The resource kinds below are likewise read from naming patterns. A demand-response aggregator (`..._DRA`) keeps its
own kind: it is priced at the named station's bus, but the participants behind it are spread over a zone.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

ZONAL_PREFIX = "ONTARIO_ZONAL_PRICE"
PRICING_ZONE = ":PZ"
BUS_SUFFIX = ":LMP"
REFERENCE_MARK = ".REFERENCE"

_LEVEL = re.compile(r"^(?P<station>.+?)-(?P<level>LT|\d+)(?:[._](?P<resource>.+))?$")
_GEN = re.compile(r"^(G\d|GTG|CTG|STG|ST\d|SG\d|AG(\d|_|$)|H\d+$|BATT_TG)")
_LOAD = re.compile(r"(^|_)(LF|LOAD|LOADS|TOTAL_LOAD)|^LF|^T\d*$|^TT\d*$|^L$|BATT_LF|^L_|^[A-Z]+\d*_LF")


@dataclass(frozen=True)
class Location:
    """One pricing location as its name reads. `station` is None for an aggregate. `kind` is a `nodes.registry` node
    kind, or `zone` for an aggregate row."""

    id: str
    station: str | None
    kind: str
    kv: float | None = None
    resource: str = ""


def parse(location: str) -> Location:
    """Read one pricing location (module docstring). A name that fits no shape keeps the whole name as its station
    and the kind `other`, so a new shape shows up in the registry instead of being dropped."""
    name = location.strip()
    if name.startswith(ZONAL_PREFIX) or name.endswith(PRICING_ZONE):
        return Location(name, None, "zone")
    if name.endswith(BUS_SUFFIX):
        body = name[: -len(BUS_SUFFIX)]
        body = body[: -len(REFERENCE_MARK)] if body.endswith(REFERENCE_MARK) else body
        m = _LEVEL.match(body)
        if m and m["level"] != "LT":
            return Location(name, m["station"], "bus", float(m["level"]))
        return Location(name, body, "other")
    m = _LEVEL.match(name)
    if m:
        kv = float(m["level"]) if m["level"] != "LT" else None
        resource = m["resource"] or ""
        return Location(name, m["station"], resource_kind(resource), kv, resource)
    if "-" in name:
        station, resource = name.rsplit("-", 1)
        return Location(name, station, resource_kind(resource), None, resource)
    return Location(name, name, "other")


def resource_kind(resource: str) -> str:
    """`gen`, `load` or `other`, from the resource's naming pattern. A demand-response aggregator is `other`."""
    r = resource.upper()
    if r.endswith("_DRA"):
        return "other"
    if _GEN.match(r):
        return "gen"
    if _LOAD.search(r):
        return "load"
    return "load" if re.fullmatch(r"H\d*|[A-Z]{2,}\d*", r) else "other"


__all__ = ["Location", "parse", "resource_kind", "ZONAL_PREFIX", "PRICING_ZONE"]
