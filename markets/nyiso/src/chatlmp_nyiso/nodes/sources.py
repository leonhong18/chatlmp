"""The public records the node match reads, each through one loader. Nothing here is fetched: every input is a file
already saved, named by the caller.

| Loader | Record | What it gives |
|---|---|---|
| `points` | P-19 generators and P-66 transmission nodes, through the package's adapters (`data.registry`) | the point list: PTID, name, subzone, zone, coordinates, active |
| `priced` | a P-2B day (`damlbmp_gen`) | which points the market priced that day |
| `gold_book` | Gold Book Tables III-2a and III-2b (the text of the public PDF) | PTID, station, town, county FIPS |
| `counties` | the Census county gazetteer | each New York county's point and radius |
| `eia860` | EIA-860 plant and generator tables | PTID (owner-reported), plant name, coordinates, grid kV |
| `osm_plants` | the OpenStreetMap power-plant layer, read-only | named plants and their EIA plant codes |

**Masked bid files never pass through here.** The bid products carry opaque codes that are not to be resolved;
`refuse_masked` rejects a path whose name looks like one or whose header (or a zip member's) has a masked ID column,
and `python -m chatlmp_nyiso.nodes` runs it on every input it is given before reading any, so a mistaken input stops the
run.
"""
from __future__ import annotations

import csv
import io
import re
import sqlite3
import zipfile
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from .. import data
from ..data.registry import BusRecord, GeneratorRecord
from . import names

MASKED_FILE = re.compile(r"(biddata|genbids|loadbids|tranbids|ucdata)", re.I)
# The bid files' masked columns (`Masked Gen ID`, `Masked Bidder ID`, `Masked Source ID`, `Masked Sink ID`, `Masked PSE`):
# a file carrying one is a masked bid file whatever its name.
MASKED_COLUMN = re.compile(r"\bmasked\s+(?:\w+\s+)?(?:id|pse)\b", re.I)
_HEAD_BYTES = 65536


class MaskedInputError(ValueError):
    """A masked bid file was named as an input to the node match."""


def _heads(path: Path) -> list[tuple[str, str]]:
    """(name, first lines) of a file, or of each member of a zip: what a header check reads. Nothing for a path that is
    not a readable file."""
    try:
        if zipfile.is_zipfile(path):
            with zipfile.ZipFile(path) as z:
                out = []
                for m in z.infolist():
                    if not m.is_dir():
                        with z.open(m) as f:
                            out.append((m.filename, f.read(_HEAD_BYTES).decode("utf-8", errors="replace")))
                return out
        with open(path, "rb") as f:
            return [(path.name, f.read(_HEAD_BYTES).decode("utf-8", errors="replace"))]
    except (OSError, zipfile.BadZipFile):
        return []


def refuse_masked(*paths: Path | str) -> None:
    """Refuse a masked bid file named as an input: by its name, or (a renamed copy, a zip member) by a masked column in
    its first lines."""
    for p in paths:
        p = Path(p)
        if MASKED_FILE.search(p.name):
            raise MaskedInputError(f"{p.name}: a masked bid file never feeds the node match")
        for name, head in _heads(p) if p.is_file() else ():
            line = next((x for x in head.splitlines()[:5] if MASKED_COLUMN.search(x)), None)
            if line is not None or MASKED_FILE.search(Path(name).name):
                raise MaskedInputError(f"{p.name}{'' if name == p.name else f' ({name})'}: a masked bid file (a masked "
                                       "ID column, or a bid file's name) never feeds the node match")


@dataclass(frozen=True, slots=True)
class Point:
    """One pricing point of the lists. `ptid` is NYISO's id; generators can repeat one (aggregated DERs)."""

    ptid: int
    name: str
    subzone: str
    zone: str
    lon: float | None
    lat: float | None
    active: bool
    source: str  # "generators" or "transmission-nodes"
    aggregation_ptid: int | None = None


def records(generators: Path, transmission: Path) -> list:
    """The adapters' records of the two lists, in file order (the registry's own rows)."""
    refuse_masked(generators, transmission)
    return [*data.parse("generators", generators).records, *data.parse("transmission-nodes", transmission).records]


def points(generators: Path, transmission: Path) -> list[Point]:
    """Every row of the two lists through the package's adapters, in file order."""
    refuse_masked(generators, transmission)
    out: list[Point] = []
    for r in data.parse("generators", generators).records:
        assert isinstance(r, GeneratorRecord)
        lat, lon = r.lat, r.lon
        out.append(Point(r.ptid, r.name, r.subzone, r.zone, lon if lat is not None else None,
                         lat if lon is not None else None, bool(r.active), "generators", r.aggregation_ptid))
    for r in data.parse("transmission-nodes", transmission).records:
        assert isinstance(r, BusRecord)
        out.append(Point(r.ptid, r.name, r.subzone, r.zone, None, None, True, "transmission-nodes"))
    return out


def priced(path: Path) -> set[str]:
    """The names a P-2B day priced (every interval names them all). By name, because a PTID is not unique across the
    lists (`data.registry`)."""
    refuse_masked(path)
    return {r.name for r in data.parse("dam-lbmp-gen", path).records}


@dataclass(frozen=True, slots=True)
class GoldBookRow:
    ptid: int
    station: str
    town: str
    county: str  # the state FIPS (36) and county code, `36013`
    zone: str
    mw: float | None


_GB_ROW = re.compile(r"^(?P<left>\S.*?)\s{2,}(?P<zone>[A-K])\s+(?P<ptid>\d{3,6})\s+(?P<town>\S.*?)\s+(?P<county>\d{3})\s+"
                     r"(?P<state>\d{2})\s+(?P<date>\d{4}-\d{2}-\d{2})\s+(?P<mw>[\d,.]+)")
_UNIT_WORD = re.compile(r"^(?:\d+[A-Z]?|[A-Z]?\d+|GT\d*|CC\d*|ST\d*|CT\d*|IC\d*|Unit|U\d+|[IVX]{1,3})$", re.I)


def _gb_station(left: str) -> str:
    parts = re.split(r"\s{2,}", left.strip())
    text = " ".join(parts[1:] if len(parts) >= 2 else parts)
    text = re.sub(r"\(.*?\)", " ", text)
    words = [w for w in re.split(r"[\s/]+", text) if w]
    while len(words) > 1 and _UNIT_WORD.match(words[-1]):
        words.pop()
    return " ".join(words)


def gold_book(path: Path) -> list[GoldBookRow]:
    """Tables III-2a and III-2b: the rows with a zone letter, a PTID, a town and county, an in-service date and a
    nameplate. Rows outside those tables do not have that shape. A New York row only (state FIPS 36)."""
    refuse_masked(path)
    out = []
    for line in Path(path).read_text(encoding="utf-8", errors="replace").splitlines():
        m = _GB_ROW.match(line)
        if m is None or m.group("state") != "36":
            continue
        mw = float(m.group("mw").replace(",", ""))
        out.append(GoldBookRow(int(m.group("ptid")), _gb_station(m.group("left")), m.group("town").strip(),
                               f"36{m.group('county')}", m.group("zone"), mw))
    return out


@dataclass(frozen=True, slots=True)
class County:
    geoid: str
    name: str
    lon: float
    lat: float
    radius_km: float  # an equal-area circle's radius, plus a margin for its shape


def counties(zip_path: Path, state: str = "NY", margin_km: float = 8.0) -> dict[str, County]:
    """The Census gazetteer's counties of one state, by GEOID (`36013`)."""
    import math

    out = {}
    with zipfile.ZipFile(zip_path) as z:
        name = next(n for n in z.namelist() if n.lower().endswith(".txt"))
        with z.open(name) as f:
            rows = csv.DictReader(io.TextIOWrapper(f, encoding="utf-8"), delimiter="\t")
            for r in rows:
                r = {k.strip(): v.strip() for k, v in r.items()}
                if r.get("USPS") != state:
                    continue
                area = float(r["ALAND"]) / 1e6
                out[r["GEOID"]] = County(r["GEOID"], r["NAME"], float(r["INTPTLONG"]), float(r["INTPTLAT"]),
                                         math.sqrt(area / math.pi) * 1.25 + margin_km)
    return out


@dataclass(frozen=True, slots=True)
class EiaPlant:
    """An EIA-860 plant in New York. `ptids`: the PTIDs its generators report (a plant can report several; empty when
    none does); `grid_kv` the interconnection voltage (None when not reported or below transmission)."""

    plant: int
    name: str
    county: str
    lon: float
    lat: float
    grid_kv: float | None
    ptids: frozenset[int]


_DIGITS = re.compile(r"(?<!\d)(\d{3,6})(?!\d)")


def eia860(zip_path: Path, known_ptids: set[int], names_to_ptid: dict[str, int] | None = None) -> list[EiaPlant]:
    """EIA-860 (the plant and generator tables): every New York plant with coordinates. `ptids` are its generators'
    `RTO/ISO LMP Node Designation` where that is, as written, a number that is one of `known_ptids` (`PTID 90001`,
    `nyiso ptid 90002`, `90003`: invented examples), or exactly a listed generator or node name (`names_to_ptid`, upper case)."""
    import pandas as pd

    refuse_masked(zip_path)
    names_to_ptid = names_to_ptid or {}
    with zipfile.ZipFile(zip_path) as z:
        plants = pd.read_excel(io.BytesIO(z.read(next(n for n in z.namelist() if n.startswith("2___Plant")))), header=1,
                               engine="calamine", usecols=["Plant Code", "Plant Name", "State", "County", "Latitude", "Longitude",
                                                           "Grid Voltage (kV)"])
        gens = pd.read_excel(io.BytesIO(z.read(next(n for n in z.namelist() if n.startswith("3_1_Generator")))),
                             sheet_name="Operable", header=1, engine="calamine",
                             usecols=["Plant Code", "State", "RTO/ISO LMP Node Designation"])
    plants = plants[plants["State"] == "NY"]
    gens = gens[gens["State"] == "NY"]
    by_plant: dict[int, set[int]] = defaultdict(set)
    for code, des in zip(gens["Plant Code"], gens["RTO/ISO LMP Node Designation"]):
        if pd.isna(des) or pd.isna(code):
            continue
        d = str(des).strip()
        hit = names_to_ptid.get(d.upper())
        if hit is not None:
            by_plant[int(code)].add(hit)
            continue
        for m in _DIGITS.finditer(d):
            v = int(m.group(1))
            if v in known_ptids:
                by_plant[int(code)].add(v)
                break
    out = []
    cols = list(plants.columns)
    kv_col = cols.index("Grid Voltage (kV)")
    for row in plants.itertuples(index=False, name=None):
        code, name, county = row[cols.index("Plant Code")], row[cols.index("Plant Name")], row[cols.index("County")]
        lat, lon = pd.to_numeric(row[cols.index("Latitude")], errors="coerce"), pd.to_numeric(row[cols.index("Longitude")], errors="coerce")
        kv = pd.to_numeric(row[kv_col], errors="coerce")
        if pd.isna(lat) or pd.isna(lon) or pd.isna(code):
            continue
        out.append(EiaPlant(int(code), str(name), str(county) if not pd.isna(county) else "", float(lon), float(lat),
                            None if pd.isna(kv) or kv < 60 else float(kv), frozenset(by_plant.get(int(code), ()))))
    return out


def _wkb(g: bytes) -> bytes:
    """The WKB inside a GeoPackage blob (its header is 8 bytes and an optional envelope)."""
    envelope = {0: 0, 1: 32, 2: 48, 3: 48, 4: 64}[(g[3] >> 1) & 7]
    return bytes(g[8 + envelope:])


@dataclass(frozen=True, slots=True)
class OsmPlant:
    name: str | None
    lon: float
    lat: float
    eia: tuple[int, ...]


def osm_plants(gpkg: Path, bbox: tuple[float, float, float, float]) -> list[OsmPlant]:
    """OpenStreetMap power plants in `bbox` (lon0, lat0, lon1, lat1): name, centroid and any EIA plant codes in their
    `ref:eia` tag. The GeoPackage is opened read-only."""
    import shapely

    con = sqlite3.connect(f"file:{Path(gpkg)}?mode=ro&immutable=1", uri=True)
    rows = con.execute("SELECT name, ref_eia, geom FROM power_plant").fetchall()
    con.close()
    points_ = shapely.centroid(shapely.from_wkb([_wkb(r[2]) for r in rows]))
    out = []
    for (name, ref, _), p in zip(rows, points_):
        lon, lat = float(shapely.get_x(p)), float(shapely.get_y(p))
        if not (bbox[0] <= lon <= bbox[2] and bbox[1] <= lat <= bbox[3]):
            continue
        codes = tuple(int(t) for t in re.split(r"[;, ]+", str(ref)) if t.isdigit()) if ref else ()
        out.append(OsmPlant(name, lon, lat, codes))
    return out


__all__ = ["County", "EiaPlant", "GoldBookRow", "MaskedInputError", "OsmPlant", "Point", "counties", "eia860", "gold_book",
           "osm_plants", "points", "priced", "records", "refuse_masked", "names"]
