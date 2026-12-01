"""What public records say about where a CAISO station is, and which stations are connected. Everything here runs on your
own files (OASIS downloads, EIA-860); the examples are invented ids in CAISO's forms.

**Constraint IDs: the bus dictionary and the station graph.** A `PRC_NOMOGRAM` branch constraint names its two FNM buses with
number, name and kV (`90750_OSPREY _230_90797_WILLOWBK_230_BR_1 _1`; `92020- 93497 CYPRES-MAPLEF_69_BR_1_1`); a contingency
names a station pair and a kV (`PG1 OAKBNS-PINEFL 230`). `graph_edges` turns both into station edges, and outage text
(`Osprey-Willowbank 1 500 kV Line`) adds more through `resolve`. `bus_names` gives every bus name and kV for a station.

**EIA-860's node designation.** Generator owners report their CAISO pricing node in Schedule 3.1 (`RTO/ISO LMP Node Designation`,
and the location designation next to it). `designations` joins each one to the node list, compared on letters and digits only
because owners type them freely, and to the plant's coordinates and grid voltages from Schedule 2. `reference_positions`
keeps stations with one location. This field is the strongest source of truth for the reference set, and it is the source of
the kV digit table (`kv_digit_table`).

**EIA-860's plant names.** The designation covers few stations, mostly unnamed in OSM, so few can be recovered by name
and the blind holdout would measure little. `plant_name_links` adds the stations whose token is the start of exactly one
plant's name at one place in the West (`ALMEND` to `Almendra`). A name link is a weaker reference than an owner's designation;
the report keeps the two apart.

**Prices as a locality.** The marginal loss component varies with the distance to the load centres, and congestion components
separate the two sides of a binding constraint, so a station's published daily profile (MCL and MCC by hour) says roughly
where it is. `price_locality` finds the stations with the closest profiles among those with an owner's designation
(`locality_references`: a plant-name link is its own station's reference only, too weak to place another) and takes
their median position, with a radius from how far apart they are. It never reads a position from the station itself, and it
ignores references within `SELF_KM` of the station's own reference, so the evidence stays independent of the truth.

**Anchors made here** (`eia_anchors`, `price_locality`): `site` where the linked plant is within `SITE_KM` of one slice site with a compatible
voltage, else `position`; `locality` from prices (source `prices`, kept in the blind holdout). The EIA-860 ones carry a source
starting with `eia860`, which the blind holdout hides (`config.CONFIG`).

Nothing here reads masked offer codes (never attributed to a unit or a location) or a non-public model.
"""
from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field

import numpy as np
import pandas as pd
from chatlmp_markets.nodes.lexicon import code_key, kv_match
from chatlmp_markets.nodes.matcher import Anchor, Site

from . import names as NM
from .config import EIA860_SOURCE, LEXICON, PRICE_SOURCE

NAMED_SITE_KM = 3.0  # a plant's site anchor: the matching-named site within this distance of the plant
SPREAD_KM = 2.0  # plants designating one station further apart than this are not one location
KV_TOL = 0.12
PRICE_K = 3  # neighbours in the price profile
SELF_KM = 3.0  # a reference this close to a station's own reference is not used for it
RADIUS_MIN, RADIUS_MAX = 25.0, 120.0
_BUS = re.compile(r"(\d{4,6})[_\- ]+([A-Z0-9 .]{2,10}?)\s*[_ ]+(\d+(?:\.\d+)?)(?=_|$)")
_RANGE = re.compile(r"^(\d{3,6})-\s*(\d{3,6})\s+([A-Z0-9 .]+?)-([A-Z0-9 .]+?)_(\d+(?:\.\d+)?)_")
_CAUSE = re.compile(r"^\S+\s+(.+?)\s+(\d{2,3})(?:_\w+)?$")
_OMS = re.compile(r"OMS \d+:\s*(?P<a>[^-]+?)-(?P<b>.+?)\s+(?:\d+\s+)?(?P<kv>\d{2,3})\s*kV", re.I)
_KM = 111.0


@dataclass(frozen=True)
class Edge:
    """One published element between two market stations, as the record names them."""

    a: str
    b: str
    kv: float
    source: str


def bus_names(ids: Iterable[str]) -> dict[str, tuple[str, float]]:
    """{FNM bus number: (name, kV)} from constraint ids."""
    out: dict[str, tuple[str, float]] = {}
    for s in ids:
        for num, name, kv in _BUS.findall(str(s)):
            out.setdefault(num, (name.strip(), float(kv)))
    return out


def _constraint_edge(cid: str) -> Edge | None:
    found = _BUS.findall(cid)
    if len(found) >= 2:
        (_, a, ka), (_, b, kb) = found[0], found[1]
        return Edge(a.strip(), b.strip(), float(ka), f"constraint {cid}") if float(ka) == float(kb) else None
    m = _RANGE.match(cid)
    return Edge(m.group(3).strip(), m.group(4).strip(), float(m.group(5)), f"constraint {cid}") if m else None


def _cause_edges(cause: str) -> list[Edge]:
    m = _CAUSE.match(cause.strip())
    if not m or cause.strip().lower().startswith("base"):
        return []
    parts = [p.strip() for p in m.group(1).split("-") if p.strip()]
    return [Edge(a, b, float(m.group(2)), f"contingency {cause.strip()}") for a, b in zip(parts, parts[1:])]


def _outage_edges(note: str) -> list[Edge]:
    m = _OMS.search(note)
    return [Edge(m.group("a").strip(), m.group("b").strip(), float(m.group("kv")), f"outage {m.group(0)[:80]}")] if m else []


def resolve(name: str, keys: Mapping[str, str]) -> str | None:
    """The target whose normalised name is this one, or a unique longer target that starts with it."""
    k = code_key(LEXICON._upper(name))
    if k in keys:
        return keys[k]
    hits = {v for c, v in keys.items() if len(k) >= 5 and c.startswith(k)}
    return hits.pop() if len(hits) == 1 else None


def graph_edges(constraint_ids: Iterable[str], causes: Iterable[str], notes: Iterable[str], targets: Iterable[str]) -> list[tuple]:
    """Station-graph rows (a, b, kV, None, source) for the elements both of whose ends are targets."""
    keys = {code_key(t): t for t in targets}
    rows: dict[tuple, str] = {}
    for e in [*filter(None, (_constraint_edge(str(c)) for c in constraint_ids)),
              *(x for c in causes for x in _cause_edges(str(c))), *(x for n in notes for x in _outage_edges(str(n)))]:
        a, b = resolve(e.a, keys), resolve(e.b, keys)
        if a and b and a != b:
            rows.setdefault((min(a, b), max(a, b), e.kv), e.source)
    return [(a, b, kv, None, src) for (a, b, kv), src in sorted(rows.items())]


def station_kvs(constraint_ids: Iterable[str], targets: Iterable[str]) -> dict[str, set[float]]:
    """kV levels the constraint ids give for a station (by the bus's name)."""
    keys = {code_key(t): t for t in targets}
    out: dict[str, set[float]] = defaultdict(set)
    for name, kv in bus_names(constraint_ids).values():
        t = resolve(name, keys)
        if t:
            out[t].add(kv)
    return dict(out)


# ---- EIA-860 ------------------------------------------------------------------------------------------------------
DESIGNATION = ("RTO/ISO LMP Node Designation", "RTO/ISO Location Designation for Reporting Wholesale Sales Data to FERC")
_NODE_KEY = re.compile(r"[^A-Z0-9]")


def node_key(s: str) -> str:
    return _NODE_KEY.sub("", NM.base_id(str(s).strip().upper()))


def designations(generators: pd.DataFrame, plants: pd.DataFrame, nodes: Iterable[str]) -> pd.DataFrame:
    """One row per (node, plant, generator) an owner's designation names: `node`, `plant`, `plant_name`, `lon`, `lat`, `kv`
    (Schedule 2's grid voltages), `ba`, `mw`, `technology`, `generator`, `designation` (as typed). A designation that names no
    node of the day, or several after normalising, is left out."""
    index: dict[str, list[str]] = defaultdict(list)
    for n in nodes:
        index[node_key(n)].append(n)
    rows = []
    for _, g in generators.iterrows():
        typed = {str(g.get(c) or "").strip() for c in DESIGNATION} - {""}
        for d in typed:
            hit = index.get(node_key(d), [])
            if len(hit) != 1:
                continue
            rows.append({"node": hit[0], "plant": g["Plant Code"], "generator": g.get("Generator ID", ""), "plant_name": g.get("Plant Name", ""),
                         "designation": d, "mw": pd.to_numeric(g.get("Nameplate Capacity (MW)"), errors="coerce"),
                         "technology": g.get("Technology", "")})
    d = pd.DataFrame(rows, columns=["node", "plant", "generator", "plant_name", "designation", "mw", "technology"]).drop_duplicates()
    if d.empty:
        return d.assign(lon=[], lat=[], kv=[], ba=[], station=[], link=[])
    d["plant"] = pd.to_numeric(d["plant"], errors="coerce")
    d = d.dropna(subset=["plant"]).astype({"plant": int})
    p = plants[["plant", "lon", "lat", "kv", "ba"]]
    d = d.merge(p, on="plant", how="inner")
    return d.assign(station=[NM.parse(n).station for n in d.node], link="designation")


def kv_digit_table(desig: pd.DataFrame) -> pd.DataFrame:
    """Digit → how many generator plant rows report which grid voltage, measured on your own files (`names.digit_map` turns it
    into a digit table; the package ships none). A plant reporting several levels counts in each."""
    rows = []
    for node, kv in zip(desig.get("node", []), desig.get("kv", [])):
        p = NM.parse(node)
        if p.code and kv:
            for k in set(kv):
                rows.append((p.code, float(k)))
    if not rows:
        return pd.DataFrame(columns=["digit", "kv", "rows"])
    t = pd.DataFrame(rows, columns=["digit", "kv"])
    return t.groupby(["digit", "kv"]).size().reset_index(name="rows").sort_values(["digit", "rows"], ascending=[True, False])


def reference_positions(links: pd.DataFrame) -> dict[str, dict]:
    """Station → {lon, lat, plants, names, kv, link} where its links put it in one location (no two plants further apart than
    `SPREAD_KM`). A station with a designation rests on those rows alone, not on a name link; a station whose plants are spread
    (a hydro group, an aggregate of cogens) has no position. `link` is `designation` or `name`."""
    if links.empty:
        return {}
    f = links.assign(station=links["station"]).dropna(subset=["station"])
    out = {}
    for st, g in f.groupby("station"):
        link = "designation" if (g["link"] == "designation").any() else "name"
        g = g[g["link"] == link]
        lon, lat = g.lon.to_numpy(float), g.lat.to_numpy(float)
        if not len(lon) or _spread(lon, lat) > SPREAD_KM:
            continue
        out[st] = {"lon": float(np.median(lon)), "lat": float(np.median(lat)), "plants": sorted({int(x) for x in g.plant}),
                   "names": sorted({str(x) for x in g.plant_name}), "kv": sorted({float(k) for v in g.kv for k in v}), "link": link}
    return out


# Plant names: a station token that names exactly one EIA-860 plant (`plant_name_links`).
GENERIC_PLANT_WORDS = frozenset({"ENERGY", "SOLAR", "WIND", "FARM", "PROJECT", "POWER", "PLANT", "HYDRO", "HYDROELECTRIC", "LLC", "INC", "LP", "COGEN",
                                 "COGENERATION", "GENERATING", "GENERATION", "STATION", "FACILITY", "CENTER", "BATTERY", "STORAGE", "CO", "COMPANY", "THE",
                                 "OF", "AND", "UNIT", "PV", "BESS", "FARMS", "GEOTHERMAL", "RENEWABLE", "RENEWABLES", "HOLDINGS", "ELECTRIC"})
MIN_STATION = 5


def plant_variants(name: str) -> list[str]:
    """Compare forms of a plant's name: all its words but the generic ones, then each run of its leading words. A word
    or run inside the name is no key: through an inner word a token would link to a plant named after a street."""
    words = [w for w in re.findall(r"[A-Z0-9]+", str(name).upper()) if w not in GENERIC_PLANT_WORDS and not w.isdigit()]
    out = ["".join(words)] if words else []
    out.extend("".join(words[:j]) for j in range(1, len(words) + 1))
    return list(dict.fromkeys(v for v in out if len(v) >= MIN_STATION))


def name_keys(station: str) -> list[str]:
    """The keys a station's name links by, in a fixed order: its exact code key first, then its other code names sorted
    (a set's order would follow the process's string-hash seed, and the first key that links wins)."""
    first = code_key(station)
    return [first, *sorted(set(LEXICON.code_names(station)) - {first})]


def locality_references(refs: Mapping[str, dict]) -> dict[str, dict]:
    """The references other stations' price localities are built from: designations only. A plant-name link stays its
    own station's reference but is too weak to place another's (a name link lands near its own locality far less often
    than a designation does)."""
    return {k: v for k, v in refs.items() if v.get("link") == "designation"}


def plant_name_links(plants: pd.DataFrame, stations: Iterable[str], zones: Mapping[str, str | None], skip: Iterable[str] = ()) -> pd.DataFrame:
    """Rows linking a station token to the EIA-860 plant its token names (columns as `designations`, `link` = `name`): the token is at least `MIN_STATION` long,
    is a prefix or an exact form of the plant's name (`plant_variants`) and of no plant elsewhere (`SPREAD_KM`). Outside CAISO's energy price the token's BAA must
    be the plant's. This is a name-only link, so the reference it makes is weaker than a designation and the report says so."""
    west = {"CA", "OR", "WA", "NV", "AZ", "UT", "ID", "NM", "WY", "MT", "CO"}
    p = plants[plants.state.isin(west)]
    forms: dict[str, list[int]] = defaultdict(list)
    for i, nm in enumerate(p["name"]):
        for v in plant_variants(nm):
            forms[v].append(i)
    rows = []
    done = set(skip)
    for st in stations:
        if st in done:
            continue
        for key in name_keys(st):
            if len(key) < MIN_STATION:
                continue
            hits = {i for v, idx in forms.items() if LEXICON.tier(key, v) >= 2 for i in idx}
            if not hits:
                continue
            g = p.iloc[sorted(hits)]
            zone = zones.get(st)
            if zone == "CISO":  # the CISO energy price also covers WEIM-only BAAs, but a name link has to be conservative
                g = g[g.state == "CA"]
            elif zone:
                g = g[g.ba == zone]
            lon, lat = g.lon.to_numpy(float), g.lat.to_numpy(float)
            if not len(lon) or _spread(lon, lat) > SPREAD_KM:
                continue
            for _, r in g.iterrows():
                rows.append({"station": st, "plant": int(r.plant), "plant_name": r["name"], "lon": r.lon, "lat": r.lat, "kv": r.kv, "ba": r.ba, "link": "name"})
            break
    return pd.DataFrame(rows, columns=["station", "plant", "plant_name", "lon", "lat", "kv", "ba", "link"])


def _spread(lon: np.ndarray, lat: np.ndarray) -> float:
    cos = np.cos(np.radians(float(np.mean(lat))))
    x, y = lon * cos * _KM, lat * _KM
    return float(max(x.max() - x.min(), y.max() - y.min()))


def eia_names(links: pd.DataFrame) -> dict[str, dict[str, str]]:
    """Station → {normalised plant name: `eia860 <plant>`}: extra code-side names, hidden in the blind holdout."""
    out: dict[str, dict[str, str]] = defaultdict(dict)
    if links.empty:
        return {}
    for st, name in zip(links.station, links.plant_name):
        n = LEXICON.norm(str(name))
        if st and len(n) >= 4:
            out[st].setdefault(n, f"{EIA860_SOURCE} {name}")
    return dict(out)


# ---- prices -------------------------------------------------------------------------------------------------------
@dataclass
class Profiles:
    """Stations × hours of published loss and congestion components, stations whose every value is 0 left out."""

    station: list[str]
    x: np.ndarray


def profiles(frame: pd.DataFrame) -> Profiles:
    """`frame`: one row per node and interval with `node`, `interval_end`, `loss`, `congestion` (the MCL and MCC of `data.lmp`).
    Stations are the mean over their nodes; a node with no station is dropped."""
    f = frame.assign(station=[NM.parse(n).station for n in frame.node]).dropna(subset=["station"])
    g = f.groupby(["station", "interval_end"])[["loss", "congestion"]].mean().unstack("interval_end").fillna(0.0)
    keep = (g.abs().sum(axis=1) > 0).to_numpy()
    return Profiles(list(g.index[keep]), g.to_numpy(dtype=float)[keep])


def price_locality(p: Profiles, refs: Mapping[str, dict], k: int = PRICE_K) -> list[Anchor]:
    """A `locality` anchor per station with a profile: the median position of its `k` closest references (module docstring)."""
    idx = {s: i for i, s in enumerate(p.station)}
    usable = [s for s in refs if s in idx]
    if len(usable) <= k:
        return []
    X = p.x[[idx[s] for s in usable]]
    lon = np.array([refs[s]["lon"] for s in usable], float)
    lat = np.array([refs[s]["lat"] for s in usable], float)
    cos = np.cos(np.radians(float(np.mean(lat))))
    out: list[Anchor] = []
    for s, row in zip(p.station, p.x):
        d = np.sqrt(((X - row) ** 2).sum(axis=1))
        own = refs.get(s)
        if own is not None:
            near = np.hypot((lon - own["lon"]) * cos, lat - own["lat"]) * _KM <= SELF_KM
            d = np.where(near, np.inf, d)
        order = np.argsort(d, kind="stable")[:k]
        if not np.isfinite(d[order]).all():
            continue
        mlon, mlat = float(np.median(lon[order])), float(np.median(lat[order]))
        spread = float(np.mean(np.hypot((lon[order] - mlon) * cos, lat[order] - mlat) * _KM))
        radius = float(np.clip(1.5 * spread + 15.0, RADIUS_MIN, RADIUS_MAX))
        out.append(Anchor(s, "locality", lon=mlon, lat=mlat, confidence="medium", radius_km=radius, source=PRICE_SOURCE,
                          detail=f"closest profiles {', '.join(usable[i] for i in order)}", row=f"prices {s}"))
    return out


# ---- anchors ------------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class AnchorSet:
    anchors: list[Anchor] = field(default_factory=list)
    report: dict = field(default_factory=dict)


def eia_anchors(refs: Mapping[str, dict], sites: Sequence[Site]) -> AnchorSet:
    """A `site` anchor needs the plant's position and a name to agree: a site within `NAMED_SITE_KM` of the plant whose OSM name
    is the station's or the plant's (prefix or exact), no voltage contradiction, and no second such site. A plant is often not
    at its station, so position alone would make the nearest yard the "truth"; those stations get a `position` anchor."""
    if not sites:
        return AnchorSet()
    cos = np.cos(np.radians(float(np.median([s.lat for s in sites]))))
    lon = np.array([s.lon for s in sites], float)
    lat = np.array([s.lat for s in sites], float)
    anchors, counts = [], defaultdict(int)
    for t, r in refs.items():
        d = np.hypot((lon - r["lon"]) * cos, lat - r["lat"]) * _KM
        forms = {*LEXICON.code_names(t), *(LEXICON.norm(n) for n in r["names"]), *(v for n in r["names"] for v in plant_variants(n))}
        forms = {f for f in forms if len(f) >= MIN_STATION}
        near = [j for j in np.where(d <= NAMED_SITE_KM)[0] if _kv_ok(r["kv"], sites[j].kvs) and any(LEXICON.tier(f, n) >= 2 for f in forms for n in sites[j].names)]
        detail = f"plants {r['plants']} {'; '.join(r['names'])[:120]} ({r['link']})"
        if len(near) == 1:
            j = int(near[0])
            anchors.append(Anchor(t, "site", lon=r["lon"], lat=r["lat"], site=sites[j].id, source=f"{EIA860_SOURCE} {r['link']}", detail=detail, row=f"eia {t}"))
            counts[f"site_{r['link']}"] += 1
        else:
            anchors.append(Anchor(t, "position", lon=r["lon"], lat=r["lat"], source=f"{EIA860_SOURCE} position", detail=detail, row=f"eia {t}"))
            counts["position_no_named_site" if not near else "position_two_named_sites"] += 1
    return AnchorSet(anchors, dict(counts))


def _kv_ok(kvs: Iterable[float], site_kvs: Iterable[float]) -> bool:
    kvs, site_kvs = [k for k in kvs if k], [k for k in site_kvs if k]
    return not kvs or not site_kvs or any(kv_match(k, s, KV_TOL) for k in kvs for s in site_kvs)


__all__ = ["Edge", "bus_names", "graph_edges", "station_kvs", "resolve", "designations", "kv_digit_table", "reference_positions", "plant_name_links", "plant_variants",
           "eia_names", "Profiles", "profiles", "price_locality", "AnchorSet", "eia_anchors", "node_key", "DESIGNATION"]
