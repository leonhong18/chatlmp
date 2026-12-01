"""The matcher's inputs, from PJM's public files and EIA-860: targets, the station graph, the anchors.

**Targets.** A target is an EMS station: every substation of the bus model, plus the contingency list's stations the
bus model does not price (they carry the station graph). Its id is the station code as PJM writes it, its zone the bus
model's transmission zone (none for a contingency-only or multi-zone station), its levels those of both files.

**The station graph.** `station_edges` from `data.contingencies` (single-line contingencies between two stations), plus
`extra_edges`, the shapes that simple reading leaves out: several lines at exactly two stations at one kV; one line with
a transformer, at exactly two stations at the line's kV (a line and its end transformer, a unit and its tie); and one
line at three or four stations at its kV (a tapped or three-terminal line), as a star from the station the line is named
at. Transformers are never edges.

**Anchors: EIA-860 as the holdout's reference.** The form's "RTO/ISO LMP Node Designation" ties a generator to a pnode:
a bare id, an id inside a longer string, or PJM's own `<station> <kV> KV <unit>` text (`designated`). A plant whose name
fits exactly one generating station is the weaker second class, and only when every plant whose name fits that station
is at one place (within `REF_KM` of each other): plants of one name at different places leave the station with no name
anchor, since which of them is at it is unknown (a peaker 19 km from the station's own plant of the same name would
otherwise be its reference; `anchors`' rows say "ambiguous"). The plant is located by the OSM plant carrying its EIA
code, else by EIA's coordinates. A `site` anchor names the nearest compatible site, by location alone (no name and no
graph evidence), which is what makes it a reference. A pnode sits at the grid station a plant's tie reaches, which can be
kilometres from the plant, so a site anchor is only written where the plant is at the station (`reference_ok`): within
`REF_KM`, the site carrying the station's top kV, the plant's grid voltage among the station's, and the site's zone not
contradicting the station's. Wind and solar plants are left out: their units are spread over a site, so the plant's
one coordinate says little about where the node is. These tests never look at what the matcher chose. Every station
anchored by a designation also gets a `locality` anchor (`LOCALITY_KM` around the plant), the corroborating class for a
name that agrees with where the form says the plant is. A plant-name anchor gets none: its plant was found by the
station's name, so a locality from it would count that name twice, as name and as locality. Anchor sources start
`eia860`, a blind source (`pipeline.CONFIG`), so a blind holdout hides them.

**What never feeds this.** Masked offer codes (never attributed to a unit or location) and any non-public model: `refuse` turns away a path that
names one, and `MASKED` is the matcher's own guard on the code shape.
"""
from __future__ import annotations

import math
import re
import sqlite3
import zipfile
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from chatlmp_markets.nodes.lexicon import code_key, code_side_names
from chatlmp_markets.nodes.matcher import Anchor, Site, Target
from scipy.spatial import cKDTree

from ..data import contingencies as ct
from ..data import xlsx
from ..data.common import AdapterError, Parsed
from . import lexicons as L

MASKED = (r"M\d{5,}",)  # the masked unit codes of `energy_market_offers`, as the synthetic fixtures write them
FORBIDDEN = ("energy_market_offers", "masked", "raw-case", "planning-case", "ferc715", "form715", ".raw", ".epc")
DISPERSED = ("WND", "SUN")  # EIA-860 energy sources of plants with units spread over a site
ANCHOR_KM = 5.0
REF_KM = 1.5
LOCALITY_KM = 15.0  # a designated plant's node is at its yard or a tie's length away
KV_REL = 0.15
MIN_LEVEL_KV = 60.0
KM = 111.0
A, B = "designation", "plant-name"


class ForbiddenSource(ValueError):
    """An input the matcher must never read: masked offers or a non-public model."""


def refuse(path: Path | str) -> Path:
    """The path, unless it names a source that must never feed the matcher."""
    low = str(path).lower()
    for bad in FORBIDDEN:
        if bad in low:
            raise ForbiddenSource(f"{Path(path).name}: {bad!r} sources never feed the matcher (masked offers and "
                                  "non-public models are never used)")
    return Path(path)


# ---- targets --------------------------------------------------------------------------------------------------------
@dataclass
class Station:
    code: str
    zones: set[str] = field(default_factory=set)
    kvs: set[float] = field(default_factory=set)
    pnodes: list[int] = field(default_factory=list)
    types: set[str] = field(default_factory=set)
    in_contingency: bool = False

    @property
    def zone(self) -> str | None:
        return next(iter(self.zones)) if len(self.zones) == 1 else None

    @property
    def top_kv(self) -> float:
        return max(self.kvs, default=math.nan)


def stations(bus: Parsed, contingency: Parsed) -> dict[str, Station]:
    """Every EMS station of the bus model and the contingency list."""
    out: dict[str, Station] = {}
    for b in bus.records:
        s = out.setdefault(b.substation, Station(b.substation))
        s.zones.add(b.zone)
        s.pnodes.append(b.pnode_id)
        s.types.add(b.type)
        if b.voltage_kv:
            s.kvs.add(float(b.voltage_kv))
    for c in contingency.records:
        for e in c.equipment:
            s = out.setdefault(e.station, Station(e.station))
            s.in_contingency = True
            if e.voltage_kv:
                s.kvs.add(float(e.voltage_kv))
    return out


def named_records(contingency: Parsed) -> list[L.NamedRecord]:
    """The active contingencies whose `Name` spells out a station or a line's two ends."""
    out = []
    for c in contingency.records:
        if not c.active:
            continue
        ends = L.line_ends(c.name)
        if len(ends) == 2 and ct.edge_reason(c) is None:
            ln = next(e for e in c.equipment if e.type == "LN")
            at = tuple(sorted({e.station for e in c.equipment if e.voltage_kv == ln.voltage_kv}))
            out.append(L.NamedRecord(f"contingency:{c.seq}", at, ends))
        elif not ends:
            one = L.station_name(c.name)
            if one:
                out.append(L.NamedRecord(f"contingency:{c.seq}", tuple(sorted(c.stations())), (one,)))
    return out


def targets(st: Mapping[str, Station], contingency: Parsed) -> tuple[list[Target], dict]:
    """The matcher's targets: each station's code-side names (the code, its variants by zone, the contingency list's
    long names through `code_side_names`) and its levels at or above `MIN_LEVEL_KV`."""
    zones = {c: s.zone for c, s in st.items()}
    rec, rep = L.filings(named_records(contingency), zones)
    names: dict[str, dict[str, str]] = {c: dict() for c in st}
    by_zone: dict[str | None, list[str]] = defaultdict(list)
    for c, s in st.items():
        by_zone[s.zone].append(c)
    for zone, codes in by_zone.items():
        lex = L.lexicon(zone)
        in_zone = set(codes)
        got = code_side_names(codes, lex, filings=[r for r in rec if r.from_code in in_zone or r.to_code in in_zone])
        for c, n in got.items():
            names[c].update(n)
        for c in codes:
            for v, how in L.code_variants(c, zone).items():
                names[c].setdefault(v, how)
    out = [Target(c, names=names[c], kvs=frozenset(k for k in s.kvs if k >= MIN_LEVEL_KV), zone=s.zone, owner=s.zone)
           for c, s in sorted(st.items())]
    return out, rep


# ---- the station graph ----------------------------------------------------------------------------------------------
Edge = tuple[str, str, float, None, str]
MAX_TAPPED = 4


def _one_line_shape(c: ct.Contingency) -> list[Edge]:
    lines = [e for e in c.equipment if e.type == "LN"]
    if len(lines) != 1 or lines[0].voltage_kv is None:
        return []
    ln, kv = lines[0], lines[0].voltage_kv
    at = sorted({e.station for e in c.equipment if e.voltage_kv == kv})
    src = f"pjm-contingency-list:{c.seq}"
    if ln.station not in at or len(at) < 2 or len(at) > MAX_TAPPED:
        return []
    if len(at) == 2:
        return [(at[0], at[1], kv, None, src)]
    return [(min(ln.station, o), max(ln.station, o), kv, None, src) for o in at if o != ln.station]


def extra_edges(contingency: Parsed) -> list[Edge]:
    """Branches from the contingency shapes `station_edges` leaves out (module docstring)."""
    out: list[Edge] = []
    for c in contingency.records:
        if not c.active:
            continue
        why = ct.edge_reason(c)
        if why in ("has_transformer", "not_two_stations_at_the_line_kv", "equipment_at_a_third_station"):
            out += _one_line_shape(c)
        elif why == "not_exactly_one_line":
            lines = [e for e in c.equipment if e.type == "LN"]
            kvs = {e.voltage_kv for e in lines}
            if not lines or len(kvs) != 1 or any(e.type == "XF" for e in c.equipment):
                continue
            kv = kvs.pop()
            at = sorted({e.station for e in c.equipment if e.voltage_kv == kv})
            if kv is not None and len(at) == 2 and len(c.stations()) == 2:
                out.append((at[0], at[1], kv, None, f"pjm-contingency-list:{c.seq}"))
    return out


def edges(contingency: Parsed) -> list[Edge]:
    return [*ct.station_edges(contingency), *extra_edges(contingency)]


# ---- EIA-860 --------------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Plant:
    code: int
    name: str
    lon: float
    lat: float
    state: str
    ba: str
    grid_kv: float | None
    nodes: tuple[tuple[str, float], ...]  # (node designation, MW) of its operable generators
    dispersed: bool = False  # mostly wind or solar: units spread over a site with no one location


def _header(rows, name: str, where: str) -> tuple[int, dict[str, int]]:
    for i, r in enumerate(rows[:8]):
        cells = [str(c).strip() for c in r]
        if name in cells:
            return i, {c: j for j, c in enumerate(cells) if c}
    raise AdapterError(where, f"no header with {name!r}")


def _float(v) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def read_eia860(path: Path | str) -> list[Plant]:
    """The plants of an `eia860*.zip` with their operable generators' node designations. Standard library only."""
    with zipfile.ZipFile(refuse(path)) as z:
        member = {n.split("_Y")[0].lower(): n for n in z.namelist()}
        plant = xlsx.read(z.read(next(v for k, v in member.items() if k.startswith("2___plant"))))[0]
        gens = next(s for s in xlsx.read(z.read(next(v for k, v in member.items() if k.startswith("3_1_generator"))))
                    if s.name.lower().startswith("operable"))
    h, c = _header(plant.rows, "Plant Code", "EIA-860 plant")
    hg, cg = _header(gens.rows, "Plant Code", "EIA-860 generator")
    nodes: dict[int, list[tuple[str, float]]] = defaultdict(list)
    total: dict[int, float] = defaultdict(float)
    spread: dict[int, float] = defaultdict(float)
    for r in gens.rows[hg + 1:]:
        code = _float(r[cg["Plant Code"]])
        if code is None:
            continue
        mw = _float(r[cg["Nameplate Capacity (MW)"]]) or 0.0
        total[int(code)] += mw
        if str(r[cg["Energy Source 1"]]).strip().upper() in DISPERSED:
            spread[int(code)] += mw
        node = str(r[cg["RTO/ISO LMP Node Designation"]]).strip()
        if node and node.lower() != "nan":
            nodes[int(code)].append((node, mw))
    out = []
    for r in plant.rows[h + 1:]:
        code, lon, lat = _float(r[c["Plant Code"]]), _float(r[c["Longitude"]]), _float(r[c["Latitude"]])
        if code is None or lon is None or lat is None:
            continue
        out.append(Plant(int(code), str(r[c["Plant Name"]]).strip(), lon, lat, str(r[c["State"]]).strip(),
                         str(r[c["Balancing Authority Code"]]).strip(), _float(r[c["Grid Voltage (kV)"]]),
                         tuple(nodes.get(int(code), ())), spread[int(code)] > 0.5 * total[int(code)] > 0))
    return out


def osm_plant_refs(gpkg: Path | str) -> dict[int, tuple[float, float]]:
    """EIA plant code → (lon, lat) of the OSM plant that carries it, from the GeoPackage, opened read-only."""
    import shapely

    con = sqlite3.connect(f"file:{refuse(gpkg)}?mode=ro&immutable=1", uri=True)
    rows = con.execute("SELECT ref_eia, geom FROM power_plant WHERE ref_eia IS NOT NULL").fetchall()
    con.close()
    out: dict[int, tuple[float, float]] = {}
    for ref, geom in rows:
        g = shapely.from_wkb(_gpkg_wkb(geom))
        c = shapely.centroid(g)
        for tok in re.split(r"[;, ]+", str(ref)):
            if tok.isdigit():
                out.setdefault(int(tok), (float(shapely.get_x(c)), float(shapely.get_y(c))))
    return out


def _gpkg_wkb(blob: bytes) -> bytes:
    """The WKB inside a GeoPackage geometry blob (a header, then an envelope sized by the flags)."""
    flags = blob[3]
    size = {0: 0, 1: 32, 2: 48, 3: 48, 4: 64}[(flags >> 1) & 7]
    return bytes(blob[8 + size:])


_EMS = re.compile(r"^(.+?)\s*\d+(?:\.\d+)?\s*KV", re.I)
_DIGITS = re.compile(r"\d{5,}")


def designated(node: str, pnodes: Mapping[int, str], by_key: Mapping[str, str]) -> tuple[str, str] | None:
    """The station an EIA-860 node designation names, and how: a bare pnode id, an id inside the string, or PJM's own
    `<station> <kV> KV <unit>` text; None when it is none of those (`PJM`, `N/A`, a free-form name)."""
    s = str(node).strip()
    if s.isdigit() and int(s) in pnodes:
        return pnodes[int(s)], "pnode id"
    for run in _DIGITS.findall(s):
        if run == str(int(run)) and int(run) in pnodes:  # `00102` is some other number written with zeros
            return pnodes[int(run)], "pnode id in text"
    m = _EMS.match(s)
    if m:
        code = by_key.get(code_key(m.group(1)))
        if code is not None:
            return code, "station text"
    return None


def reference_ok(st: Station, site: Site, km: float, grid_kv: float | None, site_zone: str | None, *, max_km: float = REF_KM,
                 rel: float = KV_REL) -> bool:
    """Whether a plant is at this station, so its site can be a holdout reference (module docstring). Never looks at the
    matcher's output."""
    if km > max_km:
        return False
    high = [k for k in st.kvs if k >= MIN_LEVEL_KV]
    if high and site.kvs and not any(abs(a - max(high)) <= rel * max(high) for a in site.kvs):
        return False
    if grid_kv is not None and grid_kv >= MIN_LEVEL_KV and high and not any(abs(grid_kv - k) <= rel * k for k in high):
        return False
    return not (site_zone and st.zone and site_zone != st.zone)


def anchors(st: Mapping[str, Station], plants: Iterable[Plant], sites: Sequence[Site], refs: Mapping[int, tuple[float, float]],
            pnodes: Mapping[int, str], site_zone: Mapping[object, str | None] | None = None,
            *, max_km: float = ANCHOR_KM) -> tuple[list[Anchor], list[dict]]:
    """EIA-860's plants as anchors: per station, the largest plant that names it by a designation, else by a plant name
    fitting it alone (module docstring). Returns the anchors and one row per anchored station (for the report)."""
    site_zone = site_zone or {}
    by_key = {code_key(c): c for c in st}
    generating = [c for c, s in st.items() if "GEN" in s.types]
    if sites:
        cos = math.cos(math.radians(float(np.median([s.lat for s in sites]))))
        lon = np.array([s.lon for s in sites])
        lat = np.array([s.lat for s in sites])
        tree = cKDTree(np.c_[lon * cos, lat])
    else:
        cos, lon, lat, tree = 1.0, np.zeros(0), np.zeros(0), None
    best: dict[str, tuple[int, float, Plant, str]] = {}  # station → (class rank, MW, plant, how)
    by_name: dict[str, list[Plant]] = defaultdict(list)  # station → the plants whose name fits it alone
    for p in plants:
        if p.ba != "PJM":
            continue
        got: dict[str, tuple[float, str]] = {}
        for node, mw in p.nodes:
            hit = designated(node, pnodes, by_key)
            if hit is not None:
                old = got.get(hit[0], (0.0, hit[1]))
                got[hit[0]] = (old[0] + max(mw, 0.1), old[1])
        if got:
            for code, (mw, how) in got.items():
                if code in st and (code not in best or (1, mw) > best[code][:2]):
                    best[code] = (1, mw, p, how)
            continue
        norm = L.SITE.norm(p.name)
        fit = [c for c in generating if norm and max(L.SITE.tier(v, norm) for v in L.code_variants(c, st[c].zone)) >= 2]
        if len(fit) == 1:
            by_name[fit[0]].append(p)
    rows: list[dict] = []
    for code, ps in sorted(by_name.items()):
        if code in best:  # a designation names the station: the name class is not needed
            continue
        apart = _apart([_where(p, refs)[:2] for p in ps])
        if apart > REF_KM:  # plants of one name at different places: which is at the station is unknown
            rows.append({"station": code, "plant": ";".join(str(p.code) for p in ps), "plant_name": "; ".join(p.name for p in ps),
                         "state": ";".join(sorted({p.state for p in ps})), "lon": math.nan, "lat": math.nan, "mw": math.nan,
                         "class": B, "how": f"plant name, ambiguous: {len(ps)} plants fit it by name, {apart:.1f} km apart",
                         "located_by": "", "site": "", "site_km": math.nan, "reference": False})
            continue
        p = max(ps, key=lambda q: sum(m for _, m in q.nodes))  # the first of the largest, as before
        best[code] = (0, sum(m for _, m in p.nodes), p, "plant name")
    out: list[Anchor] = []
    for code, (rank, mw, p, how) in sorted(best.items()):
        alon, alat, located = _where(p, refs)
        kind = A if rank else B
        row = f"plant:{p.code}"
        src = f"eia860 plant {p.code} {p.name}"
        out.append(Anchor(code, "position", lon=alon, lat=alat, confidence="high" if rank else "medium", source=src,
                          detail=f"{kind} ({how}), {located}, {mw:.0f} MW, grid {p.grid_kv if p.grid_kv is not None else 'unknown'} kV", row=row))
        if rank:  # a plant found by the station's name gives no locality: that would count the name twice
            out.append(Anchor(code, "locality", lon=alon, lat=alat, confidence="medium", source=src, radius_km=LOCALITY_KM,
                              detail=f"{kind}, within {LOCALITY_KM:g} km of the plant", row=row))
        rec = {"station": code, "plant": p.code, "plant_name": p.name, "state": p.state, "lon": alon, "lat": alat, "mw": mw, "class": kind,
               "how": how, "located_by": located, "site": "", "site_km": math.nan, "reference": False}
        rows.append(rec)
        if tree is None:
            continue
        high = [k for k in st[code].kvs if k >= MIN_LEVEL_KV]
        idx = tree.query_ball_point([alon * cos, alat], max_km / KM)
        ordered = sorted(idx, key=lambda j: float(_km(cos, alon, alat, lon[j:j + 1], lat[j:j + 1])[0]))
        hit = next((j for j in ordered if _compatible(sites[j].kvs, high)), None)
        if hit is None:
            continue
        s = sites[hit]
        km = float(_km(cos, alon, alat, lon[hit:hit + 1], lat[hit:hit + 1])[0])
        rec["site"], rec["site_km"] = s.id, km
        if not p.dispersed and reference_ok(st[code], s, km, p.grid_kv, site_zone.get(s.id)):
            rec["reference"] = True
            out.append(Anchor(code, "site", lon=alon, lat=alat, site=s.id, confidence="high" if rank else "medium", source=src,
                              detail=f"{kind}: {located}, {km:.2f} km, nearest compatible site", row=row))
    rows.sort(key=lambda r: r["station"])
    return out, rows


def _where(p: Plant, refs: Mapping[int, tuple[float, float]]) -> tuple[float, float, str]:
    """Where a plant is: the OSM plant carrying its EIA code, else EIA's own coordinates."""
    where = refs.get(p.code)
    return (where[0], where[1], "osm-plant") if where else (p.lon, p.lat, "eia860-coord")


def _apart(points: Sequence[tuple[float, float]]) -> float:
    """The largest distance between two of the points, in km (0 for one point)."""
    out = 0.0
    for i, (lon0, lat0) in enumerate(points):
        for lon1, lat1 in points[i + 1:]:
            cos = math.cos(math.radians((lat0 + lat1) / 2))
            out = max(out, math.hypot((lon1 - lon0) * cos, lat1 - lat0) * KM)
    return out


def _km(cos: float, lon0: float, lat0: float, lon: np.ndarray, lat: np.ndarray) -> np.ndarray:
    return np.hypot((lon - lon0) * cos, lat - lat0) * KM


def _compatible(site_kvs: Sequence[float], wanted: Sequence[float], rel: float = KV_REL) -> bool:
    if not site_kvs or not wanted:
        return True
    return any(abs(a - b) <= rel * b for a in site_kvs for b in wanted)


__all__ = ["A", "ANCHOR_KM", "B", "Edge", "FORBIDDEN", "ForbiddenSource", "KV_REL", "MASKED", "MIN_LEVEL_KV", "Plant", "REF_KM", "Station", "anchors",
           "designated", "edges", "extra_edges", "named_records", "osm_plant_refs", "read_eia860", "reference_ok", "refuse", "stations", "targets"]
