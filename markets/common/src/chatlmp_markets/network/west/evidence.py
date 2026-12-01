"""Where a Western station's balancing authority comes from: the published records and the operator table.

**Records** (each becomes `nodes.areas.AreaRecord`s):

- `eia860_records`: EIA-860 Schedule 2 plants give a balancing-authority code and coordinates. A plant within
  `PLANT_REACH_M` of a station puts that station in the plant's BA, when the plant's grid voltage does not contradict the
  station's voltages.
- `utility_records`: EIA-861 "Sales to Ultimate Customers" says which BA each utility sells in, per state. A station whose
  OSM `operator` is that utility, in a state where the utility has one BA, is in that BA.

**CAISO's own files: a local enrichment only.** CAISO's terms do not allow its files, or what is derived from them, to be
republished, so the public build never reads them. A user who downloaded them can pass them to `build.run(enrich=...)`
on their own machine (an enriched build is never published):

- `caiso_constraint_records`: a CAISO constraint ID names its FNM buses (bus number, name and kV at each end, as in the
  invented `99001_INVNTA _230_99002_INVNTB_230_BR_1 _1`), and CAISO's constraints are inside its own network.
- `caiso_pnode_records`: resource PNodes without a BAA prefix (invented examples: `INVNTA_7_UNIT`,
  `POD_INVNTB_2_XMPL1-APND`) are CAISO's own. The nodes with a BAA prefix are *not* used here, because the same physical
  point is priced under several BAAs (`<BAA>_<POINT>_<BAA>`, one per BAA): they name interfaces, and `transfer_pairs` reads
  them as such.

Every identifier in these docstrings and in this module's tests is invented in CAISO's format. The prefixes and suffixes
the code matches (`-APND`, `_UNIT`, `POD_`, `DGAP_`, `ELAP_`, ...) and the BAA codes are the naming scheme a reader needs
to read the user's own files; they are not taken from any one file.

Bus and station abbreviations are matched by `name_key` only when the abbreviation is the first letters of exactly one
California station name: never by similarity, because a wrong area is worse than none.

**Operator table** (`operator_areas`): OSM's `operator` tag to a BA, by regular expression, with a regional rule where one
operator spans several BAs (WAPA, PacifiCorp, Tri-State). It is the second tier, below records.

Generation-only BAs (`GENERATION_ONLY`) are dropped from the records: their code says who schedules a plant, not whose
wires it stands on. Everything here is public; no CEII or planning case feeds it.
"""
from __future__ import annotations

import io
import re
import zipfile
import xml.etree.ElementTree as ET
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.spatial import cKDTree

from ...nodes.areas import AreaRecord, in_rings, norm_operator

PLANT_REACH_M = 1500.0
KV_MATCH_TOL = 0.12
GENERATION_ONLY = frozenset({"AVRN", "DEAA", "GRID", "GRIF", "GRMA", "GWA", "HGMA", "SEPV", "WWA"})
# BAs whose EIA codes are read as another BA (CAISO calls LADWP's BA "LADWP" and EIA "LDWP")
ALIAS = {"LADWP": "LDWP", "TPU": "TPWR"}
SKIP_NODE = re.compile(r"PDRP|_LNODE|_GNODE|_APND$|^(?:DGAP|ELAP|INT|TH|FC|FRD|FRU|IRDR|IRUR|RUN|DC|SLAP|CLAP|NLAP)_", re.I)
BAA_PREFIX = re.compile(r"^(AVA|AVRN|AZPS|BANC|BCHA|BHBA|BPAT|CISO|EPE|GWA|IPCO|LADWP|NEVP|NWMT|PACE|PACW|PGE|PNM|PSEI|SCL|SRP|"
                        r"TEPC|TIDC|TPWR|WALC)_")
CONSTRAINT_BUS = re.compile(r"(\d{4,6})[_\- ]+([A-Z0-9 .]{2,10}?)\s*[_ ]+(\d+(?:\.\d+)?)(?=_|$)")
MIN_ABBREV = 5  # shorter abbreviations are not distinctive enough to name a station


# ------------------------------------------------------------------------------------------------------------- xlsx
_NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
       "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships"}


def read_xlsx(path: str | Path, header: int = 0, sheet: int = 0) -> pd.DataFrame:
    """One sheet of an .xlsx as a frame of strings, with the standard library only (`header`: the header's row index)."""
    with zipfile.ZipFile(path) as z:
        strings: list[str] = []
        if "xl/sharedStrings.xml" in z.namelist():
            for si in ET.fromstring(z.read("xl/sharedStrings.xml")).findall("m:si", _NS):
                strings.append("".join(t.text or "" for t in si.iter(f"{{{_NS['m']}}}t")))
        book = ET.fromstring(z.read("xl/workbook.xml"))
        rid = book.find("m:sheets", _NS)[sheet].get(f"{{{_NS['r']}}}id")
        rels = ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))
        target = next(r.get("Target") for r in rels if r.get("Id") == rid).lstrip("/")
        root = ET.fromstring(z.read(target if target.startswith("xl/") else f"xl/{target}"))
    table: list[dict[int, str | None]] = []
    for row in root.find("m:sheetData", _NS):
        cells: dict[int, str | None] = {}
        for c in row:
            col = 0
            for ch in re.match(r"[A-Z]+", c.get("r")).group():
                col = col * 26 + ord(ch) - 64
            v = c.find("m:v", _NS)
            if c.get("t") == "inlineStr":
                cells[col - 1] = "".join(t.text or "" for t in c.iter(f"{{{_NS['m']}}}t"))
            elif v is not None:
                cells[col - 1] = strings[int(v.text)] if c.get("t") == "s" else v.text
        table.append(cells)
    width = max((max(r) + 1 for r in table if r), default=0)
    head = [str(table[header].get(i) or f"col{i}").strip() for i in range(width)]
    return pd.DataFrame([[r.get(i) for i in range(width)] for r in table[header + 1:]], columns=head)


# ------------------------------------------------------------------------------------------------------- EIA readers
EIA860_PLANT = re.compile(r"2___Plant_Y\d{4}\.xlsx")
EIA861_SALES = re.compile(r"Sales_Ult_Cust_\d{4}\.xlsx")  # not Sales_Ult_Cust_CS_<year>.xlsx (customer-sited)


def xlsx_in(path: str | Path, member: re.Pattern) -> str | Path | io.BytesIO:
    """The workbook to read: `path` itself when it is an .xlsx, else the member of the zip `path` (EIA's annual download)
    whose file name matches `member` in full (the latest year if several do)."""
    if str(path).lower().endswith(".xlsx"):
        return path
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        if "xl/workbook.xml" in names:  # a workbook under another extension
            return path
        hits = sorted(n for n in names if member.fullmatch(n.rsplit("/", 1)[-1]))
        if not hits:
            raise ValueError(f"{path}: no member matches {member.pattern}")
        return io.BytesIO(z.read(hits[-1]))


def eia860_plants(path: str | Path) -> pd.DataFrame:
    """Schedule 2: plant, state, lon, lat, BA code, grid voltages. `path`: EIA-860's zip or its `2___Plant_Y<year>.xlsx`."""
    d = read_xlsx(xlsx_in(path, EIA860_PLANT), header=1)
    out = pd.DataFrame({
        "plant": pd.to_numeric(d["Plant Code"], errors="coerce"),
        "name": d["Plant Name"],
        "state": d["State"],
        "lat": pd.to_numeric(d["Latitude"], errors="coerce"),
        "lon": pd.to_numeric(d["Longitude"], errors="coerce"),
        "ba": d["Balancing Authority Code"].fillna("").str.strip(),
        "kv": [_kvs(*row) for row in zip(d["Grid Voltage (kV)"], d["Grid Voltage 2 (kV)"], d["Grid Voltage 3 (kV)"])],
    })
    return out.dropna(subset=["lat", "lon", "plant"]).reset_index(drop=True)


def _kvs(*vals) -> tuple[float, ...]:
    out = []
    for v in vals:
        try:
            x = float(v)
        except (TypeError, ValueError):
            continue
        if x >= 30:  # a generator-bus voltage says nothing about the station
            out.append(x)
    return tuple(out)


def eia861_utilities(path: str | Path) -> pd.DataFrame:
    """Sales to Ultimate Customers: utility, state, BA code (one row per utility, state and BA). `path`: EIA-861's zip or
    its `Sales_Ult_Cust_<year>.xlsx`."""
    d = read_xlsx(xlsx_in(path, EIA861_SALES), header=2)
    out = pd.DataFrame({"utility": d["Utility Name"].fillna(""), "state": d["State"].fillna(""),
                        "ba": d["BA Code"].fillna("").str.strip()})
    out = out[(out.utility != "") & (out.ba != "") & (out.ba.str.len() <= 5)]
    return out.drop_duplicates().reset_index(drop=True)


# Where each BA can physically be (lon min, lat min, lon max, lat max): a sanity bound, not a boundary. A code or tag placing
# a station outside its BA's bound is a tagging artifact (a pseudo-tied unit, a co-op named "... Valley Electric"), so it
# answers nothing and the station falls through to the next tier.
BA_EXTENT: dict[str, tuple[float, float, float, float]] = {
    "CISO": (-124.7, 32.4, -114.0, 42.1), "BANC": (-123.0, 37.0, -119.5, 42.1), "TIDC": (-121.5, 37.0, -120.0, 38.0),
    "LDWP": (-119.0, 33.4, -112.0, 40.0), "IID": (-116.6, 32.4, -114.4, 34.0), "AZPS": (-115.0, 31.0, -108.8, 37.2),
    "SRP": (-113.5, 31.5, -108.8, 36.6), "TEPC": (-113.0, 31.0, -108.9, 37.1), "WALC": (-118.0, 31.5, -108.0, 37.6),
    "NEVP": (-120.2, 35.0, -113.9, 42.1), "PACE": (-114.6, 37.0, -105.0, 45.1), "PACW": (-124.7, 41.0, -116.0, 47.5),
    "PGE": (-123.9, 44.6, -121.0, 45.9), "BPAT": (-125.0, 41.5, -110.0, 49.1), "PSEI": (-123.5, 46.8, -121.0, 49.1),
    "SCL": (-122.9, 47.4, -121.0, 49.1), "TPWR": (-123.5, 46.9, -121.7, 47.6), "AVA": (-120.0, 45.8, -114.0, 49.1),
    "CHPD": (-121.2, 46.5, -119.0, 48.5), "GCPD": (-121.2, 46.5, -119.0, 48.5), "DOPD": (-121.2, 46.5, -119.0, 48.5),
    "IPCO": (-118.5, 41.8, -110.5, 46.0), "NWMT": (-116.1, 44.4, -104.0, 49.1), "WACM": (-113.0, 35.0, -103.0, 45.1),
    "WAUW": (-116.0, 44.5, -104.0, 49.1), "PSCO": (-109.1, 36.9, -102.0, 41.1), "PNM": (-109.1, 31.7, -103.0, 37.1),
    "EPE": (-108.2, 31.0, -104.5, 33.5), "BHBA": (-105.5, 43.0, -102.5, 45.1), "AESO": (-120.1, 48.9, -109.9, 60.0),
    "BCHA": (-139.5, 48.2, -114.0, 60.0), "CEN": (-118.5, 29.5, -114.5, 32.75),
}


def in_extent(area: str | None, lon: float, lat: float) -> bool:
    """Whether this BA can be at this point: a BA with no bound (not a Western BA) cannot."""
    if not area or area not in BA_EXTENT:
        return False
    w, s, e, n = BA_EXTENT[area]
    return w <= lon <= e and s <= lat <= n


# hand-drawn, rough, for stations outside the United States that no record or operator tag places (`assign.weak_prior_rings`).
# Their edges toward the United States follow the border (49° N; the straight line from the Pacific to the Colorado River),
# so they also say which stations are not in a US state (`state_of_stations`).
WEAK_PRIOR_OUTLINES: dict[str, list[tuple[float, float]]] = {
    "AESO": [(-120.0, 60.0), (-109.99, 60.0), (-109.99, 49.0), (-114.06, 49.0), (-114.6, 49.6), (-115.5, 50.5),
             (-116.4, 51.2), (-117.7, 52.4), (-119.0, 53.3), (-120.0, 54.0), (-120.0, 60.0)],
    "BCHA": [(-139.5, 60.0), (-120.0, 60.0), (-120.0, 54.0), (-119.0, 53.3), (-117.7, 52.4), (-116.4, 51.2),
             (-115.5, 50.5), (-114.6, 49.6), (-114.06, 49.0), (-123.3, 49.0), (-125.0, 48.3), (-139.5, 56.0), (-139.5, 60.0)],
    "CEN": [(-117.13, 32.53), (-114.72, 32.72), (-114.75, 30.0), (-118.5, 30.0), (-117.13, 32.53)],
}


def outside_us(lon: np.ndarray, lat: np.ndarray) -> np.ndarray:
    """Per point: inside the outline of a Canadian or Mexican area (`WEAK_PRIOR_OUTLINES`)."""
    out = np.zeros(len(lon), bool)
    for ring in WEAK_PRIOR_OUTLINES.values():
        out |= in_rings(np.asarray(lon, float), np.asarray(lat, float), [np.asarray(ring, float)])
    return out


# ------------------------------------------------------------------------------------------------------ station frame
@dataclass(frozen=True)
class Stations:
    """The stations evidence is read against: `key`, `name`, `lon`, `lat`, `kvs` (classes, tuple) and `operators`."""

    frame: pd.DataFrame

    def __post_init__(self) -> None:
        missing = {"key", "name", "lon", "lat", "kvs", "operators"} - set(self.frame.columns)
        if missing:
            raise ValueError(f"stations frame is missing {sorted(missing)}")

    @property
    def xy(self) -> np.ndarray:
        return _metres(self.frame.lon.to_numpy(float), self.frame.lat.to_numpy(float))


def _metres(lon: np.ndarray, lat: np.ndarray) -> np.ndarray:
    """An equirectangular projection good to a percent or so over the plant-to-station distances used here."""
    return np.column_stack((np.radians(lon) * 6371000.0 * np.cos(np.radians(40.0)), np.radians(lat) * 6371000.0))


def _kv_agrees(plant_kvs: tuple[float, ...], station_kvs: Iterable[float]) -> bool:
    """False only when both sides name voltages and none are within the tolerance."""
    station_kvs = [k for k in station_kvs if k]
    if not plant_kvs or not station_kvs:
        return True
    return any(abs(p - s) / s <= KV_MATCH_TOL for p in plant_kvs for s in station_kvs)


def eia860_records(plants: pd.DataFrame, stations: Stations, reach_m: float = PLANT_REACH_M) -> list[AreaRecord]:
    """A plant's BA for its nearest station within reach (`PLANT_REACH_M`) whose voltages do not contradict the plant's
    grid voltage and where the BA can be (`BA_EXTENT`). Only that one station: a neighbour's yard a few hundred metres
    off is not the plant's."""
    p = plants[plants.ba.ne("") & ~plants.ba.isin(GENERATION_ONLY)].reset_index(drop=True)
    if not len(p) or not len(stations.frame):
        return []
    xy = stations.xy
    tree = cKDTree(xy)
    at = _metres(p.lon.to_numpy(float), p.lat.to_numpy(float))
    near = tree.query_ball_point(at, r=reach_m)
    f = stations.frame
    out: list[AreaRecord] = []
    for i, hits in enumerate(near):
        ba = ALIAS.get(p.ba.iat[i], p.ba.iat[i])
        for j in sorted(hits, key=lambda j: (float(np.hypot(*(xy[j] - at[i]))), j)):
            if _kv_agrees(p.kv.iat[i], f.kvs.iat[j]) and in_extent(ba, float(f.lon.iat[j]), float(f.lat.iat[j])):
                out.append(AreaRecord(f.key.iat[j], ba, "eia-860", f"plant {int(p.plant.iat[i])} {p.name.iat[i]}, "
                                      f"{np.hypot(*(xy[j] - at[i])):.0f} m"))
                break
    return out


_UTIL_NOISE = re.compile(r"\b(INC|CORP|CORPORATION|CO|COMPANY|LLC|LP|OF|THE|ELECTRIC|POWER|ENERGY)\b")


def _utility_key(name: str) -> str:
    return re.sub(r"\s+", " ", _UTIL_NOISE.sub(" ", norm_operator(name))).strip()


def utility_records(utilities: pd.DataFrame, stations: Stations, state_of: Mapping[str, str]) -> list[AreaRecord]:
    """Stations whose OSM operator is an EIA-861 utility with one BA in the station's state. A utility with several BAs
    in the state says nothing here: the operator table's regional rules take it up."""
    by: dict[tuple[str, str], set[str]] = {}
    for u, st, ba in zip(utilities.utility, utilities.state, utilities.ba):
        by.setdefault((_utility_key(u), st), set()).add(ALIAS.get(ba, ba))
    f = stations.frame
    out: list[AreaRecord] = []
    for key, ops, lon, lat in zip(f.key, f.operators, f.lon, f.lat):
        st = state_of.get(key)
        if not st or not ops:
            continue
        for op in re.split(r"\s*;\s*", ops):
            bas = by.get((_utility_key(op), st))
            if bas and len(bas) == 1 and not (bas & GENERATION_ONLY) and in_extent(next(iter(bas)), float(lon), float(lat)):
                out.append(AreaRecord(key, next(iter(bas)), "eia-861", f"{op} in {st}"))
    return out


def state_of_stations(plants: pd.DataFrame, stations: Stations) -> dict[str, str]:
    """Each US station's state, as that of its nearest EIA-860 plant (a station near a state line can read the
    neighbour's state). EIA-860 plants are all in the United States, so a station in Canada or Mexico (`outside_us`) has
    no state rather than the nearest plant's across the border."""
    if not len(plants) or not len(stations.frame):
        return {}
    f = stations.frame
    _, idx = cKDTree(_metres(plants.lon.to_numpy(float), plants.lat.to_numpy(float))).query(stations.xy)
    abroad = outside_us(f.lon.to_numpy(float), f.lat.to_numpy(float))
    return {k: s for k, s, out in zip(f.key, plants.state.to_numpy()[idx], abroad) if not out}


# ----------------------------------------------------------------------------------------- CAISO names against stations
def name_key(name: str) -> str:
    """Letters and digits only, upper case: how abbreviations and station names are compared."""
    return re.sub(r"[^A-Z0-9]", "", str(name).upper())


def _strip_generic(key: str) -> str:
    return re.sub(r"(SUBSTATION|SUBSTA|SWITCHYARD|SWITCHING|SWITCH|SWYD|SUB|STATION|SS)$", "", key)


def caiso_station_index(stations: Stations, state_of: Mapping[str, str]) -> tuple[dict[str, str], dict[str, int]]:
    """(station-name key → station) and (key prefix → how many stations start with it) over stations in California. The
    state comes from `state_of` because a box around California also covers western Nevada, where a substation can share
    its name with one of CAISO's nodes."""
    f = stations.frame
    box = f[f.name.notna() & f.key.map(lambda k: state_of.get(k) == "CA")]
    index: dict[str, str] = {}
    prefix: dict[str, int] = {}
    for key, nm in zip(box.key, box.name):
        k = _strip_generic(name_key(nm))
        if len(k) < MIN_ABBREV:
            continue
        index.setdefault(k, key)
        for i in range(MIN_ABBREV, len(k) + 1):
            prefix[k[:i]] = prefix.get(k[:i], 0) + 1
    return index, prefix


def _match_abbrev(abbrev: str, index: dict[str, str], prefix: dict[str, int]) -> str | None:
    """The one station whose name starts with this abbreviation, or None."""
    a = name_key(abbrev)
    if len(a) < MIN_ABBREV or prefix.get(a, 0) != 1:
        return None
    return next((v for k, v in index.items() if k.startswith(a)), None)


def constraint_buses(ids: Iterable[str]) -> dict[str, tuple[str, float]]:
    """{FNM bus number: (name, kV)} from CAISO constraint IDs: a bus dictionary for matching them to stations."""
    out: dict[str, tuple[str, float]] = {}
    for s in ids:
        for num, name, kv in CONSTRAINT_BUS.findall(str(s)):
            out.setdefault(num, (name.strip(), float(kv)))
    return out


def caiso_constraint_records(ids: Iterable[str], stations: Stations, state_of: Mapping[str, str]) -> list[AreaRecord]:
    """CISO records for the stations a constraint ID's buses name. CAISO also monitors its ties, whose far end is a
    neighbour's: a bus whose station's own OSM operator tag names another BA (`operator_area`) is that end, so it is not
    recorded and the station is left to its operator tier."""
    index, prefix = caiso_station_index(stations, state_of)
    f = stations.frame
    kvs = dict(zip(f.key, f.kvs))
    tags = {k: (ops, float(lon), float(lat)) for k, ops, lon, lat in zip(f.key, f.operators, f.lon, f.lat)}
    out: list[AreaRecord] = []
    for num, (name, kv) in constraint_buses(ids).items():
        st = _match_abbrev(name, index, prefix)
        if st is None or not _kv_agrees((kv,), kvs.get(st, ())):
            continue
        ops, lon, lat = tags[st]
        named = {operator_area(o, state_of.get(st), lat, lon) for o in str(ops or "").split(";") if o.strip()} - {None}
        if named - {"CISO"}:
            continue  # a tie's far end: the station's operator says whose it is
        out.append(AreaRecord(st, "CISO", "caiso-constraint", f"FNM bus {num} {name} {kv:g} kV"))
    return out


def caiso_resource_stations(nodes: Iterable[str]) -> set[str]:
    """The station abbreviations of CAISO's own resource PNodes (no BAA prefix; see the module docstring)."""
    out = set()
    for n in nodes:
        n = re.sub(r"-APND$", "", str(n))
        if SKIP_NODE.search(n) or BAA_PREFIX.match(n):
            continue
        n = n[4:] if n.startswith("POD_") else n
        m = re.match(r"([A-Z0-9]+)_\d_", n)
        if m:
            out.add(m.group(1))
    return out


def caiso_pnode_records(nodes: Iterable[str], stations: Stations, state_of: Mapping[str, str]) -> list[AreaRecord]:
    index, prefix = caiso_station_index(stations, state_of)
    out: list[AreaRecord] = []
    for abbrev in sorted(caiso_resource_stations(nodes)):
        st = _match_abbrev(abbrev, index, prefix)
        if st is not None:
            out.append(AreaRecord(st, "CISO", "caiso-pnode", abbrev))
    return out


def transfer_pairs(nodes: Iterable[str]) -> set[tuple[str, str]]:
    """BAA pairs that CAISO's public node names show as market interfaces: `<X>_<X>.<Y>-APND` names, and
    `<X>_<POINT>_<Y>-APND` names, where BAA `Y` owns a point that BAA `X` also prices. A pair here is a transfer path
    the WEIM defines, which need not be a direct wire."""
    out: set[tuple[str, str]] = set()
    known = {"AVA", "AVRN", "AZPS", "BANC", "BCHA", "BHBA", "BPAT", "CISO", "EPE", "GWA", "IPCO", "LADWP", "LDWP", "NEVP",
             "NWMT", "PACE", "PACW", "PGE", "PNM", "PSEI", "SCL", "SRP", "TEPC", "TIDC", "TPU", "TPWR", "WALC"}
    for n in nodes:
        n = re.sub(r"-APND$", "", str(n))
        m = BAA_PREFIX.match(n)
        if not m:
            continue
        rest = n[m.end():]
        dot = re.fullmatch(r"([A-Z]+)\.([A-Z]+)", rest)
        tail = re.search(r"_([A-Z]+)$", rest)
        for a, b in ([dot.groups()] if dot else []) + ([(m.group(1), tail.group(1))] if tail else []):
            a, b = ALIAS.get(a, a), ALIAS.get(b, b)
            if a != b and a in known and b in known:
                out.add((min(a, b), max(a, b)))
    return out


# ------------------------------------------------------------------------------------------------ the operator table
# (regex on the normalized operator, area, or a function of (state, lat, lon) → area or None)
def _wapa(st: str, lat: float, lon: float) -> str | None:
    if st == "CA":
        return "BANC" if lat > 36.5 else "WALC"
    if st in ("AZ", "NV"):
        return "WALC"
    if st == "MT":
        return "WAUW"
    return "WACM" if st in ("CO", "WY", "UT", "NM", "NE", "SD") else None


def _pacificorp(st: str, lat: float, lon: float) -> str | None:
    return "PACW" if st in ("OR", "WA", "CA") else "PACE" if st in ("UT", "WY", "ID") else None


def _colorado_west(st: str, lat: float, lon: float) -> str | None:
    return "WACM" if st in ("CO", "WY", "NE") else None


def _xcel(st: str, lat: float, lon: float) -> str | None:
    return "PSCO" if st in ("CO", "WY") else None  # Xcel's New Mexico and Texas system is SPS, in the East


def _basin(st: str, lat: float, lon: float) -> str | None:
    return "WAUW" if st == "MT" else "WACM" if st in ("WY", "CO", "NE", "SD") else None


OPERATOR_TABLE: tuple[tuple[str, object], ...] = (
    (r"PACIFIC GAS AND ELECTRIC|^PG AND E|^PGE$|^PG E$", "CISO"),
    (r"SOUTHERN CALIFORNIA EDISON|^SCE$", "CISO"),
    (r"SAN DIEGO GAS AND ELECTRIC|^SDGE$|SDG AND E", "CISO"),
    (r"^VALLEY ELECTRIC ASSOCIATION", "CISO"),
    (r"SILICON VALLEY POWER", "CISO"),
    (r"TRANS BAY CABLE", "CISO"),
    (r"LOS ANGELES DEPARTMENT OF WATER|LADWP", "LDWP"),
    (r"IMPERIAL IRRIGATION", "IID"),
    (r"SACRAMENTO MUNICIPAL|^SMUD$", "BANC"),
    (r"MODESTO IRRIGATION", "BANC"),
    (r"ROSEVILLE ELECTRIC", "BANC"),
    (r"REDDING ELECTRIC", "BANC"),
    (r"TURLOCK IRRIGATION", "TIDC"),
    (r"BONNEVILLE POWER", "BPAT"),
    (r"PORTLAND GENERAL", "PGE"),
    (r"PUGET SOUND ENERGY", "PSEI"),
    (r"SEATTLE CITY LIGHT", "SCL"),
    (r"TACOMA POWER|TACOMA PUBLIC UTILITIES", "TPWR"),
    (r"AVISTA", "AVA"),
    (r"GRANT COUNTY PUBLIC UTILITY|GRANT PUD|PUD NO 2 OF GRANT", "GCPD"),
    (r"CHELAN COUNTY PUBLIC UTILITY|CHELAN PUD", "CHPD"),
    (r"DOUGLAS COUNTY PUBLIC UTILITY|DOUGLAS PUD", "DOPD"),
    (r"IDAHO POWER", "IPCO"),
    (r"NORTHWESTERN ENERGY|NORTHWESTERN CORPORATION", "NWMT"),
    (r"NV ENERGY|NEVADA POWER|SIERRA PACIFIC POWER", "NEVP"),
    (r"ARIZONA PUBLIC SERVICE|^APS$", "AZPS"),
    (r"SALT RIVER PROJECT|^SRP$", "SRP"),
    (r"TUCSON ELECTRIC|UNISOURCE ENERGY", "TEPC"),
    (r"PUBLIC SERVICE COMPANY OF NEW MEXICO|^PNM$", "PNM"),
    (r"EL PASO ELECTRIC", "EPE"),
    (r"BLACK HILLS POWER|BLACK HILLS ENERGY", "BHBA"),
    (r"PLATTE RIVER POWER", "WACM"),
    (r"COLORADO SPRINGS UTILITIES", "WACM"),
    (r"DESERET POWER", "PACE"),
    (r"UTAH ASSOCIATED MUNICIPAL", "PACE"),
    (r"WESTERN AREA POWER|^WAPA$", _wapa),
    (r"PACIFICORP|PACIFIC POWER|ROCKY MOUNTAIN POWER", _pacificorp),
    (r"TRI STATE GENERATION|TRI STATE G", _colorado_west),
    (r"XCEL ENERGY|PUBLIC SERVICE COMPANY OF COLORADO", _xcel),
    (r"BASIN ELECTRIC", _basin),
    (r"BC HYDRO|BRITISH COLUMBIA HYDRO|FORTISBC", "BCHA"),
    (r"ALTALINK|ATCO ELECTRIC|EPCOR|ENMAX|TRANSALTA", "AESO"),
    (r"COMISI ?N FEDERAL DE ELECTRICIDAD|^CFE$", "CEN"),
    # consumer-owned utilities inside BPA's balancing area
    (r"CLARK PUBLIC UTILITIES|EUGENE WATER AND ELECTRIC|COWLITZ (COUNTY )?PUBLIC UTILITY|LEWIS COUNTY PUBLIC UTILITY|SPRINGFIELD UTILITY BOARD|"
     r"FLATHEAD ELECTRIC|MISSOULA ELECTRIC|MISSION VALLEY POWER|MASON (COUNTY )?PUBLIC UTILITY|TILLAMOOK PEOPLE|PORT ANGELES|CITY OF CENTRALIA|"
     r"SNOHOMISH", "BPAT"),
)
_COMPILED = [(re.compile(p), a) for p, a in OPERATOR_TABLE]


def operator_area(op: str, state: str | None, lat: float, lon: float) -> str | None:
    """The BA this operator tag names here, or None when it does not say or the BA cannot be here (`BA_EXTENT`)."""
    n = norm_operator(op)
    for rx, area in _COMPILED:
        if rx.search(n):
            ba = area(state or "", lat, lon) if callable(area) else area
            return ba if ba is None or in_extent(ba, float(lon), float(lat)) else None
    return None


__all__ = ["PLANT_REACH_M", "GENERATION_ONLY", "ALIAS", "Stations", "read_xlsx", "eia860_plants", "eia861_utilities",
           "eia860_records", "utility_records", "state_of_stations", "name_key", "constraint_buses",
           "caiso_constraint_records", "caiso_resource_stations", "caiso_pnode_records", "transfer_pairs",
           "operator_area", "OPERATOR_TABLE", "BA_EXTENT", "in_extent", "WEAK_PRIOR_OUTLINES", "outside_us"]
