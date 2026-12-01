"""What is known about each Eastern Interconnection station: the `assign.Evidence` rows.

Every collector reads one published source and answers only for stations it can tie to by name, coordinates or the OSM
plant reference. It is deliberately simple and precise: a station that cannot be tied to a record gets no row and is left
to the lower tiers. The collectors take data frames, so tests use synthetic ones; `load_*` read the real files.

Public sources, which the published build reads (`east_build`):

- EIA-860 plants: the balancing-authority code of a generating plant, tied to a station through the OSM plant's
  `ref:eia` tag (`eia860-ref`) or by distance (`eia860-near`).
- EIA-861: utility → balancing authority by state, for the operator table (`load_operator_rules`).
- OSM `operator` tags on stations and on the lines reaching them, through the operator table.

ISO files a user downloaded, read only by the local enrichment (`enrich`, never a published build):

- PJM's contingency list and bus model: station names with zones (`pjm-contingency`).
- SPP's registry: `NODE_AREA` and its generator file (`spp-node-area`, `spp-generator`), and the area codes of the
  published flowgates (`flowgate-owner`).
- NYISO's generator file (coordinates, zones) and transmission nodes (`nyiso-generator`, `nyiso-node`).

No market data lives here; the files stay where they were saved and the tables go to the output folder. The column
names, element names and layouts the `load_*` readers of ISO files expect are the files' formats as a user downloads
them, written here only so those files can be read; no value from any of them is in this package, and the codes in
SPP's files are mapped by the user (`enrich.load_spp_codes`), not here.
"""
from __future__ import annotations

import csv
import io
import re
import zipfile
import xml.etree.ElementTree as ET
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd
import shapely
from pyproj import Transformer
from scipy.spatial import cKDTree

from .assign import Evidence

# EIA balancing-authority code → area. Everything not listed is outside the interconnection (ERCOT, the West). Duke's
# two Progress BAs are one area here.
EIA_AREA = {
    "PJM": "PJM", "MISO": "MISO", "SWPP": "SPP", "NYIS": "NYISO", "ISNE": "ISONE", "TVA": "TVA", "SOCO": "SOCO", "AECI": "AECI",
    "SPA": "SPA", "SIKE": "SIKE", "LGEE": "LGEE", "DUK": "DUK", "CPLE": "CPLE", "CPLW": "CPLE", "SCEG": "SCEG", "SC": "SC",
    "AEC": "AEC", "SEPA": "SOCO", "YAD": "DUK", "FPL": "FRCC", "FPC": "FRCC", "TEC": "FRCC", "JEA": "FRCC", "SEC": "FRCC",
    "TAL": "FRCC", "GVL": "FRCC", "HST": "FRCC", "NSB": "FRCC", "FMPP": "FRCC", "GCPD": None,
}

# The area codes in SPP's files (its registry, generator file and flowgates) are not shipped here: they are SPP's
# vocabulary, so the user who has the files supplies the map from each code to an area (`enrich.load_spp_codes`), and
# `collect_named` takes it as `area_codes`.

PJM_ZONES = ("AECO", "AEP", "APS", "ATSI", "BGE", "COMED", "DAY", "DEOK", "DOM", "DPL", "DUQ", "EKPC", "JCPL", "METED", "OVEC", "PECO",
             "PENELEC", "PEPCO", "PPL", "PSEG", "RECO")


def _norm_name(s) -> str:
    return re.sub(r"[^A-Z]", "", str(s).upper()) if s is not None and not (isinstance(s, float) and np.isnan(s)) else ""


STOP = re.compile(r"\b(SUBSTATION|SUBSTA|SUBST|SUB|SWITCHING|SWITCHYARD|SWITCH|SWYD|STATION|STA|TRANSMISSION|TAP|GENERATING|PLANT|POWER|ENERGY|ELECTRIC)\b")


def station_tokens(name) -> set[str]:
    """Normalized forms an OSM station name may be matched by: its letters (the name without punctuation), with the
    substation words removed, and the 8-letter EMS-style truncation."""
    if not isinstance(name, str) or not name.strip():
        return set()
    up = re.sub(r"\(.*?\)|\d+(\.\d+)?\s*(/\s*\d+\s*)?K?V\b", " ", name.upper()).replace("&", " AND ")
    base = re.sub(r"[^A-Z ]", " ", STOP.sub(" ", up))
    full = re.sub(r"\s+", "", base)
    out = set()
    if len(full) >= 4:
        out.add(full)
        out.add(full[:8])
    return out


def station_frame(stations: pd.DataFrame, buses: pd.DataFrame) -> pd.DataFrame:
    """One row per network node (stations and junctions) with lon/lat, kV levels, kind, name, operators (`Net.stations`)."""
    g = buses.groupby("node")
    f = pd.DataFrame({"lon": g.lon.first(), "lat": g.lat.first(), "kv": g.kv.apply(lambda s: sorted({float(x) for x in s}, reverse=True)),
                      "kind": g.kind.first(), "busname": g.name.first()}).reset_index().rename(columns={"node": "key"})
    st = stations.set_index("key")
    f["name"] = [st.at[k, "name"] if k in st.index and st.at[k, "name"] else None for k in f["key"]]
    f["operators"] = [st.at[k, "operators"] if k in st.index else "" for k in f["key"]]
    f["osm_ids"] = [st.at[k, "osm_ids"] if k in st.index else [] for k in f["key"]]
    f["tokens"] = [station_tokens(n) for n in f["name"]]
    return f


def line_operators(branches: pd.DataFrame, buses: pd.DataFrame, lines: pd.DataFrame) -> dict[str, dict[str, float]]:
    """Node → {operator tag: km of lines reaching it}. `lines` is the extract's frame (`osm_id`, `operator`)."""
    op = dict(zip(lines["osm_id"].astype(int), lines["operator"]))
    node = buses["node"].to_numpy(object)
    out: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    lines_only = branches[branches["kind"] == "line"]
    for f, t, km, ways in zip(lines_only["f"], lines_only["t"], lines_only["km"], lines_only["ways"]):
        for w in str(ways).split(";"):
            if not w:
                continue
            o = op.get(int(w))
            if isinstance(o, str) and o.strip():
                for k in (node[int(f)], node[int(t)]):
                    out[k][o.strip()] += float(km)
    return {k: dict(v) for k, v in out.items()}


# ---- geography ------------------------------------------------------------------------------------------------------
STATE_OF_COUNTRY = {"CA": "CAN"}


def load_counties(gaz_zip: Path) -> pd.DataFrame:
    """Census gazetteer county centroids: state, lon, lat."""
    with zipfile.ZipFile(gaz_zip) as z:
        name = next(n for n in z.namelist() if n.endswith(".txt"))
        df = pd.read_csv(io.BytesIO(z.read(name)), sep="\t", dtype=str)
    df.columns = [c.strip() for c in df.columns]
    return pd.DataFrame({"state": df["USPS"].str.strip(), "lon": pd.to_numeric(df["INTPTLONG"]), "lat": pd.to_numeric(df["INTPTLAT"])})


def state_of(lon: np.ndarray, lat: np.ndarray, counties: pd.DataFrame, max_km: float = 150.0, canada: np.ndarray | None = None) -> np.ndarray:
    """A station's US state by nearest county centroid; "" for a Canadian station (`canada`, a boolean array) or beyond
    `max_km` (a far-offshore yard)."""
    c = np.cos(np.radians(lat.mean()))
    tree = cKDTree(np.c_[counties["lon"].to_numpy() * c, counties["lat"].to_numpy()])
    d, i = tree.query(np.c_[lon * c, lat], k=1)
    st = counties["state"].to_numpy(object)[i].copy()
    st[d * 111.0 > max_km] = ""
    if canada is not None:
        st[np.asarray(canada, bool)] = ""
    return st


def country_mask(lon: np.ndarray, lat: np.ndarray, ref: pd.DataFrame, target: str = "Canada") -> np.ndarray:
    """True for points whose nearest reference station (`ref`: `lon`, `lat`, `country`, the OSM substations with the
    GeoPackage's country label) is in `target`."""
    if not len(ref):
        return np.zeros(len(lon), bool)
    c = np.cos(np.radians(float(np.mean(lat))))
    _, i = cKDTree(np.c_[ref["lon"].to_numpy() * c, ref["lat"].to_numpy()]).query(np.c_[lon * c, lat], k=1)
    return ref["country"].to_numpy(object)[i] == target


# Nova Scotia, coarsely (lon, lat): the land border across the Chignecto isthmus, the middle of the Northumberland
# Strait, round Cape Breton and down the Atlantic shore at sea, then back up the middle of the Bay of Fundy and of
# Chignecto Bay. The Bay of Fundy is the line that matters: Saint John and Point Lepreau are New Brunswick's, south of
# any single latitude that would keep Digby and Amherst in Nova Scotia.
_NOVA_SCOTIA = shapely.Polygon([
    (-64.33, 45.79), (-63.95, 46.03), (-63.0, 45.83), (-62.3, 45.80), (-61.6, 46.05), (-61.4, 46.7), (-60.9, 47.15),
    (-60.2, 47.15), (-59.5, 46.2), (-59.8, 45.6), (-61.0, 44.9), (-63.5, 44.2), (-65.6, 43.2), (-66.4, 43.6),
    (-66.55, 44.3), (-65.85, 44.95), (-65.1, 45.25), (-64.95, 45.48), (-64.62, 45.66)])


def province_of(lon: float, lat: float, ontario=None) -> str:
    """A Canadian station's province, roughly, from its coordinates: Ontario by its polygon (`ontario`, required), then
    Saskatchewan, Manitoba and the Maritimes by longitude, which is safe only outside Ontario (north-western Ontario lies
    west of Manitoba's rule line). In the Maritimes, Nova Scotia is a coarse outline (`_NOVA_SCOTIA`) and New Brunswick
    the rest west of 63.8° W. A station outside Ontario that no rule places (Quebec) has no province: "". Without the
    polygon it refuses: the longitude rules alone read Kenora as Manitoba and Montreal as Ontario."""
    if ontario is None:
        raise ValueError("province_of needs the Ontario polygon (the IESO footprint): without it the longitude rules read "
                         "north-western Ontario as Manitoba and Quebec as Ontario")
    if shapely.contains_xy(ontario, lon, lat):
        return "ON"
    if lon <= -102.0 and lat >= 49.0:
        return "SK"
    if lon <= -88.8 and lat >= 48.9:
        return "MB"
    if shapely.contains_xy(_NOVA_SCOTIA, lon, lat):
        return "NS"
    if lon >= -68.5 and lat >= 44.6:
        return "NB" if lon <= -63.8 else "NS"
    return ""


# ---- EIA ------------------------------------------------------------------------------------------------------------
def load_eia860(zip_path: Path) -> pd.DataFrame:
    """EIA-860 plants joined with their generators: `plant`, `name`, `lat`, `lon`, `ba`, `owner`, `grid_kv`, `mw`, `state`,
    `nodes` (distinct non-empty RTO/ISO LMP node designations)."""
    with zipfile.ZipFile(zip_path) as z:
        plant = pd.read_excel(io.BytesIO(z.read(next(n for n in z.namelist() if n.startswith("2___Plant")))), header=1,
                              usecols=["Plant Code", "Plant Name", "State", "Latitude", "Longitude", "Balancing Authority Code",
                                       "Transmission or Distribution System Owner", "Grid Voltage (kV)"])
        gen = pd.read_excel(io.BytesIO(z.read(next(n for n in z.namelist() if n.startswith("3_1_Generator")))), sheet_name="Operable",
                            header=1, usecols=["Plant Code", "Nameplate Capacity (MW)", "RTO/ISO LMP Node Designation"])
    gen["Nameplate Capacity (MW)"] = pd.to_numeric(gen["Nameplate Capacity (MW)"], errors="coerce")
    per = gen.groupby("Plant Code").agg(mw=("Nameplate Capacity (MW)", "sum"),
                                        nodes=("RTO/ISO LMP Node Designation",
                                               lambda s: sorted({str(v).strip() for v in s.dropna() if str(v).strip() not in ("", "nan")})))
    df = plant.merge(per, left_on="Plant Code", right_index=True, how="inner")
    df = df.rename(columns={"Plant Code": "plant", "Plant Name": "name", "State": "state", "Latitude": "lat", "Longitude": "lon",
                            "Balancing Authority Code": "ba", "Transmission or Distribution System Owner": "owner",
                            "Grid Voltage (kV)": "grid_kv"})
    df["lat"] = pd.to_numeric(df["lat"], errors="coerce")
    df["lon"] = pd.to_numeric(df["lon"], errors="coerce")
    df["grid_kv"] = pd.to_numeric(df["grid_kv"], errors="coerce")
    return df[df["lat"].notna() & df["lon"].notna()].reset_index(drop=True)


def load_eia861(zip_path: Path) -> pd.DataFrame:
    """EIA-861 sales by utility and state with the balancing authority: `utility`, `name`, `state`, `ba`. A utility and
    state pair can carry several BAs (a co-op across a seam); the frame keeps every distinct one."""
    with zipfile.ZipFile(zip_path) as z:
        name = next(n for n in z.namelist() if n.startswith("Sales_Ult_Cust_") and "CS" not in n)
        df = pd.read_excel(io.BytesIO(z.read(name)), sheet_name=0, header=2, usecols=["Utility Number", "Utility Name", "State", "BA Code"])
    df = df.rename(columns={"Utility Number": "utility", "Utility Name": "name", "State": "state", "BA Code": "ba"})
    df = df[df["utility"].notna() & df["ba"].notna()]
    df["utility"] = df["utility"].astype(int)
    return df.drop_duplicates().reset_index(drop=True)


def collect_eia860(stations: pd.DataFrame, plants: pd.DataFrame, osm_plants: pd.DataFrame | None, *,
                   near_m: float = 3000.0, min_mw: float = 10.0, crs="EPSG:5070") -> list[Evidence]:
    """A station near a plant that names its balancing authority. `osm_plants` carries `ref_eia`, `lon`, `lat`: the OSM
    plant with the EIA code gives a precise location (`eia860-ref`); the plant's own coordinates are used otherwise
    (`eia860-near`). A station within `near_m` of the located plant answers, the nearest with a level at or above the
    plant's grid voltage. Plants below `min_mw` are skipped: they connect to distribution.

    EIA-860 is one record of a station, as every other record in the tier is: the plants at one station share one vote,
    each weighted by its share of their MW, so MW ranks plants within EIA-860 and never outvotes another record."""
    t = Transformer.from_crs(4326, crs, always_xy=True)
    sx, sy = t.transform(stations["lon"].to_numpy(float), stations["lat"].to_numpy(float))
    tree = cKDTree(np.c_[sx, sy])
    keys = stations["key"].to_numpy(object)
    kv = stations["kv"].tolist()
    refs = {}
    if osm_plants is not None and len(osm_plants):
        for r, lon, lat in zip(osm_plants["ref_eia"], osm_plants["lon"], osm_plants["lat"]):
            for tok in re.split(r"[;, ]+", str(r)):
                if tok.isdigit():
                    refs.setdefault(int(tok), (float(lon), float(lat)))
    found: list[tuple[str, str, str, float, str]] = []
    for p in plants.itertuples():
        area = EIA_AREA.get(str(p.ba).strip())
        if area is None or not p.mw or p.mw < min_mw:
            continue
        lon, lat, src = p.lon, p.lat, "eia860-near"
        if int(p.plant) in refs:
            lon, lat = refs[int(p.plant)]
            src = "eia860-ref"
        x, y = t.transform(lon, lat)
        grid = float(p.grid_kv) if p.grid_kv and not np.isnan(p.grid_kv) else 0.0
        idx = tree.query_ball_point([x, y], near_m)
        if not idx:
            continue
        idx = sorted(idx, key=lambda j: (sx[j] - x) ** 2 + (sy[j] - y) ** 2)
        hit = next((j for j in idx if grid <= 0 or (kv[j] and kv[j][0] >= grid * 0.8)), None)
        if hit is None:
            continue
        node = "; LMP node " + str(p.nodes[0]) if isinstance(p.nodes, list) and p.nodes else ""
        found.append((str(keys[hit]), area, src, float(p.mw), f"EIA-860 plant {int(p.plant)} {p.name}: BA {p.ba}, {p.mw:.0f} MW{node}"))
    total: dict[str, float] = defaultdict(float)
    count: dict[str, int] = defaultdict(int)
    for key, _, _, mw, _ in found:
        total[key] += mw
        count[key] += 1
    out: list[Evidence] = []
    for key, area, src, mw, detail in found:
        share = mw / total[key]
        if count[key] > 1:
            detail += f"; {share:.0%} of the EIA-860 MW at this station"
        out.append(Evidence(key, area, src, "record", weight=share, detail=detail))
    return out


# ---- PJM ------------------------------------------------------------------------------------------------------------
def load_pjm_bus_model(xlsx: Path) -> pd.DataFrame:
    """PJM's bus model: `station`, `zone`, `kv`."""
    df = pd.read_excel(xlsx, header=2, usecols=["Transmission Zone", "Substation", "Voltage"])
    df.columns = ["zone", "station", "voltage"]
    df["kv"] = pd.to_numeric(df["voltage"].astype(str).str.extract(r"([0-9.]+)", expand=False), errors="coerce")
    return df[["station", "zone", "kv"]].dropna(subset=["station"])


def load_pjm_contingency_stations(xml_path: Path) -> pd.DataFrame:
    """Stations named in the contingency list with the voltages they appear at: `station`, `kv`."""
    root = ET.parse(xml_path).getroot()
    rows = set()
    for e in root.iter("ContingencyEquipment"):
        st = e.get("b1")
        m = re.search(r"([0-9.]+)\s*KV", e.get("b2") or "", re.I)
        if st and m:
            rows.add((st, float(m.group(1))))
    return pd.DataFrame(sorted(rows), columns=["station", "kv"])


def _pjm_token(name: str) -> str:
    return re.sub(r"[^A-Z]", "", str(name).upper())[:8]


def collect_pjm(stations: pd.DataFrame, bus_model: pd.DataFrame, contingency: pd.DataFrame, polygon) -> list[Evidence]:
    """A PJM-named station inside PJM's polygon: the name's first letters match the station's name, its voltage matches,
    and the zone comes from the bus model. Only unambiguous matches answer: a PJM name matching several OSM stations of
    that voltage is skipped. A station outside the polygon is not matched, however near: a neighbour's station of the
    same name is the likelier one there, and the station is left to the lower tiers."""
    zones: dict[str, set[str]] = defaultdict(set)
    kvs: dict[str, set[float]] = defaultdict(set)
    for r in bus_model.itertuples():
        token = _pjm_token(r.station)
        if token:
            zones[token].add(r.zone)
            if r.kv:
                kvs[token].add(float(r.kv))
    for r in contingency.itertuples():
        token = _pjm_token(r.station)
        if token in zones and r.kv:
            kvs[token].add(float(r.kv))
    inside = shapely.contains_xy(polygon, stations["lon"].to_numpy(float), stations["lat"].to_numpy(float))
    index: dict[str, list[int]] = defaultdict(list)
    for i, toks in enumerate(stations["tokens"]):
        if inside[i]:
            for t in toks:
                index[t[:8]].append(i)
    keys = stations["key"].to_numpy(object)
    kv = stations["kv"].tolist()
    out = []
    for token, zs in zones.items():
        if len(token) < 5:
            continue
        cand = {i for i in index.get(token, ()) if not kvs[token] or any(abs(a - b) <= 5 for a in kv[i] for b in kvs[token])}
        if len(cand) != 1:
            continue
        zone = sorted(zs)[0] if len(zs) == 1 else None
        out.append(Evidence(str(keys[next(iter(cand))]), "PJM", "pjm-contingency", "record", sub=zone,
                            detail=f"PJM bus model / contingency list station {token}"))
    return out


# ---- SPP ------------------------------------------------------------------------------------------------------------
def load_spp_registry(csv_path: Path) -> pd.DataFrame:
    """The registry's station tokens: `area` (NODE_AREA), `token` (the EMS station embedded in the eNode name)."""
    df = pd.read_csv(csv_path, usecols=["ENODE", "NODE_AREA"], dtype=str).drop_duplicates()
    return pd.DataFrame({"area": df["NODE_AREA"], "token": df["ENODE"].map(_spp_station_token)}).dropna().drop_duplicates()


SPP_SPLIT = re.compile(r"^([A-Z0-9#_-]+?)(?:UN|LD|GN)")


def _spp_station_token(enode) -> str | None:
    if not isinstance(enode, str) or not enode:
        return None
    m = SPP_SPLIT.match(enode.upper())
    st = m.group(1) if m else enode.upper()
    return re.sub(r"[^A-Z]", "", st)[:8] or None


def load_spp_generators(xlsx: Path) -> pd.DataFrame:
    """SPP's generator file: `area` (its EMS_AREA column: a code the user's `spp_codes` map names), `token` (EMS
    station), `kv`."""
    df = pd.read_excel(xlsx, usecols=["EMS_AREA", "EMS_STATION", "EMS_KV"])
    df.columns = ["area", "station", "kv"]
    df["token"] = df["station"].map(lambda s: re.sub(r"[^A-Z]", "", str(s).upper())[:8] or None)
    df["kv"] = pd.to_numeric(df["kv"], errors="coerce")
    return df[["area", "token", "kv"]].dropna(subset=["token"]).drop_duplicates()


def load_flowgates(csv_paths: Iterable[Path]) -> pd.DataFrame:
    """Published flowgate elements: `area` (EMS area code), `name`, `kv`, one row per end of each monitored element."""
    rows = []
    for p in csv_paths:
        df = pd.read_csv(p, dtype=str)
        for a, n in (("From Area", "From_Name"), ("To Area", "To_Name")):
            if a in df and n in df:
                rows.append(pd.DataFrame({"area": df[a], "name": df[n], "kv": pd.to_numeric(df.get("Voltage"), errors="coerce")}))
    if not rows:
        return pd.DataFrame(columns=["area", "name", "kv"])
    return pd.concat(rows, ignore_index=True).dropna(subset=["area", "name"]).drop_duplicates()


# The states a named record from each neighbour may land in, where no market polygon constrains it (name matches alone
# would otherwise reach across the continent: a station name in Manitoba can match a southern station of the same name).
AREA_STATES = {"TVA": {"TN", "AL", "MS", "KY", "GA", "NC", "VA"}, "SOCO": {"GA", "AL", "MS", "FL"}, "LGEE": {"KY"}, "SIKE": {"MO"},
               "MHEB": {"MB"}, "SPC": {"SK"}}


def collect_named(stations: pd.DataFrame, rows: pd.DataFrame, source: str, polygon_of_area: Mapping[str, object],
                  buffer_deg: float = 0.0, states: Mapping[str, str] | None = None, *,
                  area_codes: Mapping[str, tuple[str, str | None]]) -> list[Evidence]:
    """Named records with an area code: tie a record to the OSM station whose name matches (`token`, 8 letters), only
    inside that area's market polygon (buffered by `buffer_deg`, none by default: a buffer admits a neighbour's station
    of the same name) or the area's states (`AREA_STATES`, read from `states`, station key → state code), and only when
    the match is unambiguous. `rows` has `area` (a code), `token`, optional `kv`, and optional `sub`; `area_codes` maps
    each code to (area, sub-area), as the user who has the files supplies it (`enrich.load_spp_codes`): a code it does
    not name is skipped. Areas with neither a polygon nor a state set are not matched: a name alone is no evidence of
    where a station is."""
    states = states or {}
    lon = stations["lon"].to_numpy(float)
    lat = stations["lat"].to_numpy(float)
    keys = stations["key"].to_numpy(object)
    kv = stations["kv"].tolist()
    token_of = [list(t) for t in stations["tokens"]]
    idx: dict[str, list[int]] = defaultdict(list)
    for i, toks in enumerate(token_of):
        for t in toks:
            idx[t[:8]].append(i)
    inside_cache: dict[str, np.ndarray] = {}
    out = []
    has_kv = "kv" in rows.columns
    for r in rows.itertuples():
        code = str(r.area)
        area_sub = area_codes.get(code)
        if area_sub is None:
            continue
        area, sub = area_sub
        token = r.token if isinstance(r.token, str) else None
        if not token or len(token) < 5:
            continue
        pool = idx.get(token, [])
        if not pool:
            continue
        poly = polygon_of_area.get(area)
        allowed = AREA_STATES.get(area)
        if poly is not None:
            if area not in inside_cache:
                inside_cache[area] = shapely.contains_xy(poly.buffer(buffer_deg) if buffer_deg else poly, lon, lat)
            pool = [i for i in pool if inside_cache[area][i]]
        elif allowed is not None:
            pool = [i for i in pool if states.get(keys[i], "") in allowed]
        else:
            continue
        if has_kv and getattr(r, "kv", None) and not np.isnan(r.kv):
            pool = [i for i in pool if any(abs(a - float(r.kv)) <= 5 for a in kv[i])]
        pool = list(dict.fromkeys(pool))
        if len(pool) != 1:
            continue
        out.append(Evidence(str(keys[pool[0]]), area, source, "record", sub=sub, detail=f"{code} {token}" + (f" {r.kv:g} kV" if has_kv and getattr(r, "kv", None) and not np.isnan(r.kv) else "")))
    return out


def flowgate_rows(flowgates: pd.DataFrame) -> pd.DataFrame:
    out = flowgates.copy()
    out["token"] = out["name"].map(lambda s: re.sub(r"[^A-Z]", "", str(s).upper())[:8] or None)
    return out[["area", "token", "kv"]].dropna(subset=["token"]).drop_duplicates()


# ---- NYISO ----------------------------------------------------------------------------------------------------------
NYISO_STATES = frozenset({"NY"})  # NYISO's footprint is New York State


def collect_nyiso(stations: pd.DataFrame, generators: pd.DataFrame, nodes: pd.DataFrame | None = None, *, near_m: float = 3000.0,
                  crs="EPSG:5070", polygon=None, states: Mapping[str, str] | None = None) -> list[Evidence]:
    """NYISO's generator file (lon, lat, zone) to the nearest New York station within `near_m`; transmission nodes
    (`STATION_kV_element`) by name inside the polygon when given. A generator by the border is nearer a neighbour's
    station as often as not (the St. Lawrence, the Hudson Valley), so it snaps only to a station in New York: by `states`
    (station key → state code, `NYISO_STATES`) when given, else inside `polygon`; with neither it refuses."""
    if states is None and polygon is None:
        raise ValueError("collect_nyiso needs the stations' states or NYISO's polygon: without them a generator by the "
                         "border snaps to a neighbour's station")
    lon_s, lat_s = stations["lon"].to_numpy(float), stations["lat"].to_numpy(float)
    in_ny = (np.array([states.get(k, "") in NYISO_STATES for k in stations["key"]], bool) if states is not None
             else np.asarray(shapely.contains_xy(polygon, lon_s, lat_s), bool))
    t = Transformer.from_crs(4326, crs, always_xy=True)
    sx, sy = t.transform(lon_s, lat_s)
    cand = np.flatnonzero(in_ny)
    tree = cKDTree(np.c_[sx[cand], sy[cand]]) if len(cand) else None
    keys = stations["key"].to_numpy(object)
    out = []
    g = generators[generators["Latitude"].notna() & generators["Longitude"].notna()]
    if "Active" in g:
        g = g[g["Active"].astype(str).str.upper().str.startswith("Y")]
    for r in g.itertuples():
        if tree is None:
            break
        x, y = t.transform(float(r.Longitude), float(r.Latitude))
        d, i = tree.query([x, y], k=1)
        if d <= near_m:
            out.append(Evidence(str(keys[int(cand[int(i)])]), "NYISO", "nyiso-generator", "record", sub=str(r.Zone),
                                detail=f"NYISO generator {r._1} zone {r.Zone}, {d:.0f} m"))
    if nodes is not None and len(nodes):
        inside = shapely.contains_xy(polygon, stations["lon"].to_numpy(float), stations["lat"].to_numpy(float)) if polygon is not None else np.ones(len(stations), bool)
        idx: dict[str, list[int]] = defaultdict(list)
        for i, toks in enumerate(stations["tokens"]):
            if inside[i]:
                for t2 in toks:
                    idx[t2[:8]].append(i)
        for r in nodes.itertuples():
            name = str(r._1)
            m = re.match(r"([A-Z0-9#_ -]+?)_(\d+)KV", name, re.I)
            if not m:
                continue
            token = re.sub(r"[^A-Z]", "", m.group(1).upper())[:8]
            kv = float(m.group(2))
            pool = [i for i in idx.get(token, ()) if any(abs(a - kv) <= 5 for a in stations["kv"].iat[i])]
            if len(token) < 5 or len(set(pool)) != 1:
                continue
            out.append(Evidence(str(keys[pool[0]]), "NYISO", "nyiso-node", "record", sub=str(r.Zone),
                                detail=f"NYISO node {name}, zone {r.Zone}"))
    return out


# ---- operator table -------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class OperatorRule:
    pattern: re.Pattern
    states: frozenset[str]  # empty: any state
    area: str
    sub: str | None
    source: str
    note: str


def load_operator_rules(path: Path) -> list[OperatorRule]:
    """The operator table: `pattern`, `states`, `area`, `sub`, `source`, `note`, read in order; the first match wins.
    Lines starting with `#` are comments (the packaged table, `regions/operator_rules.csv`, opens with one)."""
    rules = []
    with open(path, newline="") as f:
        for r in csv.DictReader(line for line in f if not line.lstrip().startswith("#")):
            if not r.get("pattern") or r["pattern"].startswith("#"):
                continue
            states = frozenset(s.strip() for s in re.split(r"[;, ]+", r.get("states") or "") if s.strip())
            rules.append(OperatorRule(re.compile(r["pattern"], re.I), states, r["area"].strip(), (r.get("sub") or "").strip() or None,
                                      (r.get("source") or "").strip(), (r.get("note") or "").strip()))
    return rules


def match_operator(text: str, state: str, rules: Iterable[OperatorRule]) -> OperatorRule | None:
    for r in rules:
        if (not r.states or state in r.states) and r.pattern.search(text):
            return r
    return None


def collect_operators(stations: pd.DataFrame, line_ops: Mapping[str, Mapping[str, float]], rules: list[OperatorRule], states: Mapping[str, str],
                      eia861: pd.DataFrame | None = None) -> list[Evidence]:
    """OSM `operator` tags, on the station and on the lines reaching it, through the table (`load_operator_rules`), then
    through EIA-861: an operator whose name is exactly an EIA-861 utility name in that state, with one balancing
    authority there. A station's own tag outweighs the tags of the lines reaching it."""
    eia: dict[tuple[str, str], set[str]] = defaultdict(set)
    if eia861 is not None:
        for name, st, ba in zip(eia861["name"], eia861["state"], eia861["ba"]):
            eia[(_norm_name(name), str(st))].add(str(ba).strip())
    out = []
    for key, ops in zip(stations["key"], stations["operators"]):
        st = states.get(key, "")
        tags = [(o.strip(), "osm-station-operator", 500.0) for o in str(ops or "").split(";") if o.strip()]  # a station tag outweighs its lines' tags
        tags += [(o, "osm-line-operator", min(float(km), 30.0)) for o, km in line_ops.get(key, {}).items() if float(km) > 0]  # no length, no vote
        for op, source, weight in tags:
            r = match_operator(op, st, rules)
            if r is not None:
                area, sub = r.area, r.sub
                detail = f"operator '{op}' → {r.area}" + (f" ({r.note})" if r.note else "")
            else:
                bas = eia.get((_norm_name(op), st), set())
                mapped = {EIA_AREA.get(b) for b in bas} - {None}
                if len(mapped) != 1:
                    continue
                area, sub = next(iter(mapped)), None
                detail = f"operator '{op}' = EIA-861 utility in {st}, BA {sorted(bas)[0]}"
            out.append(Evidence(str(key), area, source, "operator", weight=weight, sub=sub, detail=detail))
    return out


__all__ = ["AREA_STATES", "EIA_AREA", "NYISO_STATES", "PJM_ZONES", "OperatorRule", "collect_eia860", "collect_named", "collect_nyiso", "collect_operators",
           "collect_pjm", "flowgate_rows", "line_operators", "load_counties", "load_eia860", "load_eia861", "load_flowgates",
           "load_operator_rules", "load_pjm_bus_model", "load_pjm_contingency_stations", "load_spp_generators", "load_spp_registry",
           "match_operator", "province_of", "state_of", "station_frame", "station_tokens"]
