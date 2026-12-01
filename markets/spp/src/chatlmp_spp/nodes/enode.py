"""SPP's ENODE names: which EMS station a pricing node sits at.

The registry names every pnode `<NODE_AREA><ENODE>`, and an ENODE is `<station><marker><element>`: at most eight
characters of EMS station, then `LD` for a load, `UN` for a unit or `ND` for a non-bid node, then the element.
`OKGEKOPRALD1` is OKGE's station `KOPRA`, load 1; `WFECQUARRYTNLDAUX_G10` is WFEC's station `QUARRYTN` (both
invented, in SPP's shape).

There is no separator, so a marker can sit inside the station or the element: `TEAL_RDGLDLDR17`, `TARNWDUNUN2_TARNWD`.
`decode` reads every ENODE of an area together and settles a doubtful one in this order:

1. the marker the settlement location's type expects (`LD` for LOAD, `UN` for RES);
2. a station already known in that area, from an ENODE with one possible split or from the generator station list;
3. otherwise the last marker in reach, flagged `ambiguous`.

Checked against the generator station list, the station-list agreement is reported by the run.
"""
from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

MARKERS = re.compile(r"(?=(LD|UN|ND))")
MAX_STATION = 8
MIN_STATION = 2
EXPECTED = {"LOAD": "LD", "RES": "UN"}


@dataclass(frozen=True)
class Decoded:
    enode: str
    area: str
    station: str
    marker: str  # LD, UN, ND, or "" when no marker was found
    element: str
    ambiguous: bool = False

    @property
    def target(self) -> str:
        return target_id(self.area, self.station)


def target_id(area: str, station: str) -> str:
    """One market station: EMS station codes are unique within an EMS area, not across areas."""
    return f"{area}/{station}"


def splits(enode: str) -> list[tuple[str, str, str]]:
    """Every (station, marker, element) reading of an ENODE, earliest marker first."""
    return [(enode[:m.start()], m.group(1), enode[m.start() + 2:]) for m in MARKERS.finditer(enode)
            if MIN_STATION <= m.start() <= MAX_STATION and m.start() + 2 <= len(enode)]


def decode(rows: Iterable[tuple[str, str, str]], known: Mapping[str, Iterable[str]] | None = None) -> dict[str, Decoded]:
    """(ENODE, area, settlement location type) rows → ENODE and area's reading. `known`: area → stations another
    source names (the generator station list)."""
    rows = list(dict.fromkeys(rows))
    seen: dict[str, set[str]] = defaultdict(set)
    for area, stations in (known or {}).items():
        seen[area] |= set(stations)
    for enode, area, _ in rows:
        options = splits(enode)
        if len(options) == 1:
            seen[area].add(options[0][0])
    out: dict[str, Decoded] = {}
    for enode, area, sl_type in rows:
        options = splits(enode)
        if not options:
            out[f"{area}|{enode}"] = Decoded(enode, area, enode, "", "", ambiguous=True)
            continue
        expected = EXPECTED.get(sl_type)
        by_type = [o for o in options if o[1] == expected] or options
        pool = [o for o in by_type if o[0] in seen[area]]
        doubtful = len(by_type) > 1 and len(pool) != 1
        pick = max(pool or by_type, key=lambda o: len(o[0]))
        out[f"{area}|{enode}"] = Decoded(enode, area, pick[0], pick[1], pick[2], ambiguous=doubtful)
    return out
