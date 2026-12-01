"""Reading the real inputs: IESO's files through this package's adapters, the rebuilt network, and OSM's plants.

Everything here is read-only and takes paths; nothing is copied into the package. Run only by `nodes.run`.
"""
from __future__ import annotations

import re
import sqlite3
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import numpy as np
from chatlmp_markets.nodes.matcher import Site

from ..data import prices as P
from ..data import system as Y
from .lexicon import LEXICON, TAIL_SOURCE, plant_tails, site_aliases

GRID_KINDS = ("station", "plant-tie", "unmapped-station")
SAME_COMPLEX_KM = 1.0  # two yards this close to one plant are one complex: its station and its switchyard


@dataclass(frozen=True)
class PriceFile:
    day: date
    path: Path
    locations: tuple[str, ...]


@dataclass(frozen=True)
class GenStation:
    """A generator or generator family in `GenOutputCapability`. `mw` is the largest capability or available capacity
    seen (0 when none was published); `names` the published unit names."""

    key: str
    fuel: str
    mw: float
    names: tuple[str, ...]


@dataclass(frozen=True)
class Plant:
    """An OSM power plant: where it is, its fuel and its stated output (MW), for corroboration."""

    osm_id: int
    name: str
    lon: float
    lat: float
    source: str
    mw: float | None


def price_files(paths: list[Path]) -> tuple[list[PriceFile], list]:
    """Each day-ahead energy file through the adapter (strict): its day, locations and records."""
    out, records = [], []
    for p in paths:
        r = P.energy_lmp(p, strict=True)
        out.append(PriceFile(r.header.day, Path(p), tuple(P.locations(r.records))))
        records.extend(r.records)
    return sorted(out, key=lambda f: f.day), records


def family_key(generator: str) -> str:
    """A unit's generator family: its name without a level and resource (invented examples: `QUILL-G1`, `QUILL-LT.G1`,
    `QUILL-T1`, `QUILLWF-LT.AG_T1`), left whole when no unit part is there (`FERN BAY 2`, `WREN`)."""
    return re.sub(r"-(LT\.[A-Z0-9_.]+|[A-Z]{1,4}\d+[A-Z]?)$", "", generator).strip()


def gen_stations(path: Path) -> list[GenStation]:
    """The units of a `GenOutputCapability` file, grouped into generator families by name without the unit number
    (`QUILLA-G1` → `QUILLA`, `FERN BAY 2` → itself): the file names the plant, and the plants have one or more units."""
    r = Y.generator_output(path, strict=False)
    unit_mw: dict[str, float] = defaultdict(float)
    fuel_of: dict[str, str] = {}
    for x in r.records:
        unit_mw[x.generator] = max(unit_mw[x.generator], x.capability_mw or 0.0, x.available_mw or 0.0, x.output_mw or 0.0)
        fuel_of[x.generator] = x.fuel
    fams: dict[str, dict] = {}
    for unit, mw in unit_mw.items():
        f = fams.setdefault(family_key(unit), {"fuel": fuel_of[unit], "mw": 0.0, "names": set()})
        f["names"].add(unit)
        f["mw"] += mw  # the family's size is the sum over its units of each unit's largest stated value
    return [GenStation(k, v["fuel"], float(v["mw"]), tuple(sorted(v["names"]))) for k, v in sorted(fams.items())]


def intertie_locations(path: Path) -> tuple[date, tuple[str, ...]]:
    r = P.intertie_lmp(path, strict=False)
    return r.header.day, tuple(P.locations(r.records))


def osm_plants(gpkg: Path) -> list[Plant]:
    """Named OSM plants of the Ontario extract, read directly (sqlite, read-only; the geometry's bounding box centre)."""
    from pyproj import Transformer

    conn = sqlite3.connect(f"file:{gpkg}?mode=ro", uri=True)
    try:
        rows = conn.execute("""SELECT p.osm_id, p.name, p.source, p.output_mw, (r.minx + r.maxx) / 2, (r.miny + r.maxy) / 2
                               FROM plant p JOIN rtree_plant_geom r ON p.fid = r.id
                               WHERE p.name IS NOT NULL""").fetchall()
    finally:
        conn.close()
    tr = Transformer.from_crs(3347, 4326, always_xy=True)
    out = []
    for oid, name, src, mw, x, y in rows:
        lon, lat = tr.transform(x, y)
        out.append(Plant(int(oid), str(name), float(lon), float(lat), str(src or ""), float(mw) if mw else None))
    return out


def network_sites(decisions_path: Path, stations_path: Path, buses_path: Path, plants: list[Plant], area: str = "IESO",
                  plant_km: float = 3.0, ref_lat: float = 46.0) -> list[Site]:
    """The candidate sites: the network's yards inside the market (`GRID_KINDS`, N1's area assignment), with their kV
    levels and names. A site's names are its OSM name, spellings of it (`lexicon.site_aliases`), and the name of an
    OSM plant within `plant_km` whose nearest yard this is, or nearly (`SAME_COMPLEX_KM`)."""
    import pandas as pd

    d = pd.read_parquet(decisions_path, columns=["key", "kind", "name", "lon", "lat", "area"])
    d = d[(d.area == area) & d.kind.isin(GRID_KINDS)]
    st = pd.read_parquet(stations_path, columns=["key", "name", "kvs"]).set_index("key")
    buses = pd.read_parquet(buses_path, columns=["node", "kv"])
    kv_by = buses[buses.node.isin(set(d.key))].groupby("node").kv.apply(lambda s: tuple(sorted({float(v) for v in s})))
    lon = np.array([p.lon for p in plants]) if plants else np.zeros(0)
    lat = np.array([p.lat for p in plants]) if plants else np.zeros(0)
    cos = float(np.cos(np.radians(ref_lat)))
    # a plant's name goes to its nearest yard only, and to another yard only if that one is as near as makes no
    # difference (the same complex): a name handed to every yard within plant_km named separate stations the same
    nearest = np.full(len(plants), np.inf)
    for r in d.itertuples(index=False):
        if len(lon):
            nearest = np.minimum(nearest, np.hypot((lon - r.lon) * cos, lat - r.lat) * 111.0)
    out: list[Site] = []
    for r in d.itertuples(index=False):
        names: dict[str, str] = {}
        base = r.name if isinstance(r.name, str) and r.name.strip() else None
        if base is None and r.key in st.index and isinstance(st.loc[r.key, "name"], str):
            base = st.loc[r.key, "name"]
        for nm in ([base] if base else []):
            n = LEXICON.norm(nm)
            if n:
                names.setdefault(n, "osm")
            for a in site_aliases(nm):
                n2 = LEXICON.norm(a)
                if n2:
                    names.setdefault(n2, "osm")
        title = base or ""
        if len(lon):
            dist = np.hypot((lon - r.lon) * cos, lat - r.lat) * 111.0
            for j in np.flatnonzero((dist <= plant_km) & (dist <= nearest + SAME_COMPLEX_KM)):
                n = LEXICON.norm(plants[j].name)
                if n:
                    names.setdefault(n, "osm-plant")
                for a in site_aliases(plants[j].name):
                    n2 = LEXICON.norm(a)
                    if n2:
                        names.setdefault(n2, "osm-plant")
                for a in plant_tails(plants[j].name):
                    n2 = LEXICON.norm(a)
                    if n2:
                        names.setdefault(n2, TAIL_SOURCE)
                title = title or plants[j].name
        kvl = tuple(float(v) for v in kv_by.get(r.key, ()))
        out.append(Site(id=str(r.key), lon=float(r.lon), lat=float(r.lat), kvs=kvl, names=names, name=title,
                        graph_key=str(r.key)))
    return out


def network_graph(decisions_path: Path, buses_path: Path, branches_path: Path, area: str = "IESO"):
    """The rebuilt network's line graph inside the market, for the adjacency walk: buses are (site key, kV, kind) in
    bus order, a junction being any node that is not a yard; lines are by bus row, transformers left out."""
    import pandas as pd
    from chatlmp_markets.nodes.graph import SiteGraph

    d = pd.read_parquet(decisions_path, columns=["key", "kind", "area"])
    inside = d[d.area == area].set_index("key")["kind"]
    b = pd.read_parquet(buses_path, columns=["node", "kv"])
    keep = b.node.isin(set(inside.index)).to_numpy()
    new_index = np.cumsum(keep) - 1
    rows = [(str(n), float(k), "junction" if inside.get(n) == "junction" else "yard")
            for n, k in zip(b.node[keep], b.kv[keep])]
    br = pd.read_parquet(branches_path, columns=["f", "t", "kind", "km"])
    br = br[(br.kind == "line") & keep[br.f.to_numpy()] & keep[br.t.to_numpy()]]
    lines = [(int(new_index[f]), int(new_index[t]), float(km)) for f, t, km in zip(br.f, br.t, br.km)]
    return SiteGraph.from_tables(rows, lines)


__all__ = ["PriceFile", "GenStation", "Plant", "GRID_KINDS", "family_key", "price_files", "gen_stations", "intertie_locations",
           "osm_plants", "network_sites", "network_graph"]
