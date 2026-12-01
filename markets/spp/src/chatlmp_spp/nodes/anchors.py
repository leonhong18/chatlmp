"""What public records say about where a market station is.

**EIA-860** files a generator's RTO node designation next to its plant coordinates. Where that string is exactly a
registry name (a child pnode, parent pnode, settlement location or ENODE), it places the station:

- a `position` anchor at the plant, and a `locality` anchor around it;
- a `site` anchor where the plant is tied to a physical station by the EIA plant code an OpenStreetMap plant carries;
  that link is a shared key, not a name and not a distance. Failing that, a `site` anchor at the only yard within a
  kilometre of the plant, which needs no name either.

All of these come from one EIA row, and the matcher treats them as one record. Their source starts with `eia860`, so the
blind holdout hides them along with the plant name: the holdout then measures what the pass does with no EIA help,
which is the position every load station is in.

The filers mangle node strings (an invented example: `ACMELAKE-RDUN1` for `ACMELAKE_RDUN1`), so a string also joins in its key form when
that form names one station only. A node string matching nothing is reported, never fuzzily joined. Masked offer
codes never enter here.
"""
from __future__ import annotations

import csv
import math
import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from chatlmp_markets.nodes.lexicon import Lexicon, code_key
from chatlmp_markets.nodes.matcher import KM, Anchor
from scipy.spatial import cKDTree

SOURCE = "eia860"
LOCALITY_KM = 5.0
NEAR_KM = 1.0  # a plant's yard, when it is the only one this close
RIVAL_KM = 1.5  # a second yard this close leaves the plant's yard unclear
_PLANT = re.compile(r"EIA-860 plant (\d+)\b")
_NODE_COLUMN = "RTO/ISO LMP Node Designation"
_SALES_COLUMN = "RTO/ISO Location Designation for Reporting Wholesale Sales Data to FERC"


@dataclass(frozen=True)
class EiaRow:
    plant: str
    plant_name: str
    generator: str
    node: str
    lon: float | None
    lat: float | None
    mw: float | None
    state: str
    county: str


def _float(v: str | None) -> float | None:
    try:
        x = float(v or "")
    except ValueError:
        return None
    return x


def read_eia(paths: Iterable[Path | str]) -> list[EiaRow]:
    out = []
    for p in paths:
        with open(p, newline="", encoding="utf-8-sig") as f:
            for r in csv.DictReader(f):
                node = (r.get(_NODE_COLUMN) or "").strip()
                if not node or node.upper() in ("NA", "N/A", "NONE", "X"):
                    alt = (r.get(_SALES_COLUMN) or "").strip()
                    if not alt or alt.upper() in ("NA", "N/A", "NONE", "X", "SWPP", "SPP"):
                        continue
                    node = alt
                out.append(EiaRow((r.get("Plant Code") or "").strip(), (r.get("Plant Name") or "").strip(),
                                  (r.get("Generator ID") or "").strip(), node, _float(r.get("Longitude")),
                                  _float(r.get("Latitude")), _float(r.get("Nameplate Capacity (MW)")),
                                  (r.get("State") or "").strip(), (r.get("County") or "").strip()))
    return out


def plant_sites(evidence_csv: Path | str) -> dict[str, str]:
    """EIA plant code → the physical station an OpenStreetMap plant ties it to, from the network build's evidence
    (`eia860-ref` rows only: the rows made by distance are not keys)."""
    out: dict[str, str] = {}
    with open(evidence_csv, newline="", encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            if r.get("source") != "eia860-ref":
                continue
            m = _PLANT.search(r.get("detail") or "")
            if m:
                out.setdefault(m.group(1), r["station"])
    return out


def loose_names(registry_names: Mapping[str, str]) -> dict[str, str]:
    """Each registry string in the key form EIA-860's filers mangle it to (invented: `ACMELAKE-RDUN1` for `ACMELAKE_RDUN1`), when
    that form still names one station only."""
    seen: dict[str, set[str]] = defaultdict(set)
    for name, target in registry_names.items():
        seen[code_key(name)].add(target)
    return {k: next(iter(v)) for k, v in seen.items() if len(v) == 1 and k}


def _nearest_yards(site_position: Mapping[str, tuple[float, float]], ref_lat: float):
    """A function giving the only yard within NEAR_KM of a point, or None when there is none or the choice is unclear
    (a second yard inside RIVAL_KM)."""
    keys = [k for k in site_position if not str(k).startswith("T")]
    if not keys:
        return lambda lon, lat: None
    scale = math.cos(math.radians(ref_lat))
    xy = np.array([(site_position[k][0] * scale, site_position[k][1]) for k in keys])
    tree = cKDTree(xy)

    def find(lon: float, lat: float) -> tuple[str, float] | None:
        d, i = tree.query([lon * scale, lat], k=min(2, len(keys)))
        d, i = np.atleast_1d(d) * KM, np.atleast_1d(i)
        if d[0] > NEAR_KM or (len(d) > 1 and d[1] <= RIVAL_KM):
            return None
        return keys[int(i[0])], float(d[0])

    return find


def build(rows: Iterable[EiaRow], registry_names: Mapping[str, str], site_of_plant: Mapping[str, str],
          site_position: Mapping[str, tuple[float, float]], site_lexicon: Lexicon, ref_lat: float = 38.0
          ) -> tuple[list[Anchor], dict[str, dict[str, str]], dict]:
    """Anchors, and the plant names as code-side names. `registry_names`: every registry string → target id.
    Returns (anchors, target → {name: source}, a report of what joined)."""
    anchors: list[Anchor] = []
    names: dict[str, dict[str, str]] = defaultdict(dict)
    done: set[tuple[str, str]] = set()
    unmatched: dict[str, str] = {}
    matched_nodes: set[str] = set()
    loose = loose_names(registry_names)
    nearest = _nearest_yards(site_position, ref_lat)
    kinds: Counter = Counter()
    for r in rows:
        target = registry_names.get(r.node) or loose.get(code_key(r.node))
        if target is None:
            unmatched[r.node] = r.plant_name
            continue
        matched_nodes.add(r.node)
        if (target, r.plant) in done:
            continue
        done.add((target, r.plant))
        nm = site_lexicon.norm(r.plant_name)
        if nm:
            names[target].setdefault(nm, f"{SOURCE} {r.plant}")
        if r.lon is None or r.lat is None:
            continue
        row = f"{SOURCE}-{r.plant}"
        detail = f"plant {r.plant} {r.plant_name}, node {r.node}"
        anchors.append(Anchor(target, "position", r.lon, r.lat, source=SOURCE, detail=detail, row=row))
        anchors.append(Anchor(target, "locality", r.lon, r.lat, source=SOURCE, detail=detail, radius_km=LOCALITY_KM, row=row))
        site = site_of_plant.get(r.plant)
        if site is not None and site in site_position:
            lon, lat = site_position[site]
            anchors.append(Anchor(target, "site", lon, lat, site=site, source=f"{SOURCE}-osm-ref",
                                  detail=f"{detail}; the OSM plant carries this EIA code", row=row))
            kinds["osm_ref"] += 1
            continue
        yard = nearest(r.lon, r.lat)
        if yard is not None:
            lon, lat = site_position[yard[0]]
            anchors.append(Anchor(target, "site", lon, lat, site=yard[0], source=f"{SOURCE}-position",
                                  detail=f"{detail}; the only yard within {NEAR_KM:g} km ({yard[1]:.2f} km)", row=row))
            kinds["nearest_yard"] += 1
    report = {"eia_node_strings": len(matched_nodes) + len(unmatched), "matched": len(matched_nodes),
              "unmatched": len(unmatched), "unmatched_examples": sorted(unmatched)[:40],
              "site_anchors": sum(a.kind == "site" for a in anchors), "site_anchor_kinds": dict(kinds)}
    return anchors, dict(names), report
