"""What a region build is told: the seed polygon, the voltage classes, the cut rules and the area-assignment table.

A `RegionConfig` is plain data, loadable from YAML (`load_config`), so a new region needs no code. A market client that
needs more passes `Hooks` (its own voltage evidence, additions from public records, reports), which is how a market
plug-in uses this builder without the core knowing any market. The cut rules are objects with a name: each way counts in
the report under the first rule that cuts it, and the rules run in the order given.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping, Protocol, Sequence

import numpy as np
import pandas as pd
import shapely
from pyproj import Transformer
from shapely.geometry import box, shape
from shapely.geometry.base import BaseGeometry

from .params import DEFAULT_CLASSES, Parameters, TypicalParameters

DC_NAME = re.compile(r"\bhvdc\b|high[- ]voltage direct", re.I)
CONVERTER_NAME = re.compile(r"dc tie|converter|hvdc|back.to.back|\bvft\b", re.I)
LABELS = {"outside_region": "outside the region", "converter_zone": "DC-tie zone, not a listed operator's way"}


@dataclass
class Extract:
    """The tables a build reads: `lines` (osm_id, type, line, voltage, frequency, circuits, cables, wires, operator, name,
    ref, location), `substations` (osm_id, name, voltage, substation, operator, ref) and `plants` (osm_id, name, source,
    output, operator), each with a `wkb` column of hex strings in the config's `crs`. `generators` is optional and read
    only by `case.to_case`."""
    lines: pd.DataFrame
    substations: pd.DataFrame
    plants: pd.DataFrame
    generators: pd.DataFrame | None = None


@dataclass
class WayView:
    """The candidate ways a cut rule decides on: at least `min_kv`, with their voltages settled."""
    ways: pd.DataFrame
    volts: pd.Series  # each way's voltages, in volts
    vmax: pd.Series  # its highest, in kV
    op: pd.Series  # operator tag, "" when untagged
    geom: np.ndarray
    xy: np.ndarray  # centroids, metres
    lon: np.ndarray
    lat: np.ndarray


@dataclass
class Cut:
    """A rule that removes ways: `mask(view)` is True for each way it cuts."""
    name: str
    mask: Callable[[WayView], np.ndarray]


def _regex(p) -> re.Pattern:
    return p if isinstance(p, re.Pattern) else re.compile(p, re.I)


def operator_cut(pattern, name: str = "operator") -> Cut:
    """Ways whose `operator` matches: another system's lines at the region's edge."""
    rx = _regex(pattern)
    return Cut(name, lambda v: v.op.str.contains(rx).to_numpy())


def voltage_cut(kvs: Sequence[float], name: str = "voltage") -> Cut:
    """Ways that carry one of these classes at all (a class the region has no buses at)."""
    wanted = tuple(kvs)
    return Cut(name, lambda v: (v.vmax.round().isin(list(wanted))
                                | v.volts.map(lambda x: any(round(k / 1000) in wanted for k in x))).to_numpy())


def outside_polygon_cut(polygon: BaseGeometry, name: str = "outside_region", min_share: float = 0.5) -> Cut:
    """Ways with less than `min_share` of their length inside `polygon` (metres, in the config's crs)."""
    shapely.prepare(polygon)

    def mask(v: WayView) -> np.ndarray:
        inside = shapely.within(v.geom, polygon)
        share = np.ones(len(v.geom))
        part = ~inside
        share[part] = shapely.length(shapely.intersection(v.geom[part], polygon)) / np.maximum(shapely.length(v.geom[part]), 1e-9)
        return share < min_share

    return Cut(name, mask)


def seam_cut(name: str, polygon: BaseGeometry, below_kv: float, keep_operators=None,
             keep: Callable[[WayView], np.ndarray] | None = None) -> Cut:
    """Ways below `below_kv` whose centroid lies outside `polygon` (metres), unless their operator matches
    `keep_operators` or `keep(view)` is True: the seam, where sub-transmission ways are mostly untagged."""
    rx = _regex(keep_operators) if keep_operators is not None else None
    shapely.prepare(polygon)

    def mask(v: WayView) -> np.ndarray:
        seam = ~shapely.contains_xy(polygon, v.xy[:, 0], v.xy[:, 1])
        kept = v.op.str.contains(rx).to_numpy() if rx is not None else np.zeros(len(v.ways), bool)
        extra = keep(v) if keep is not None else np.zeros(len(v.ways), bool)
        return seam & ~(v.vmax.to_numpy() >= below_kv) & ~kept & ~extra

    return Cut(name, mask)


def non_ac_mask(df: pd.DataFrame) -> np.ndarray:
    """Rows on anything but 60 Hz AC: a `frequency` tag with a value other than 60 (0 is DC, 25 a traction network), or
    a DC name. An untagged frequency counts as 60 Hz."""
    def off(tag) -> bool:
        if tag is None or (isinstance(tag, float) and np.isnan(tag)):
            return False
        vals = []
        for tok in str(tag).split(";"):
            try:
                vals.append(float(tok.strip()))
            except ValueError:
                continue
        return any(abs(x - 60.0) > 0.5 for x in vals)

    freq = df["frequency"].map(off).to_numpy(bool) if "frequency" in df else np.zeros(len(df), bool)
    named = df["name"].fillna("").str.contains(DC_NAME).to_numpy() if "name" in df else np.zeros(len(df), bool)
    return freq | named


def non_ac_cut(name: str = "non_60hz_or_dc") -> Cut:
    return Cut(name, lambda v: non_ac_mask(v.ways))


@dataclass
class AreaRow:
    """One row of the area table: `kind` is `osm_id` (`match`: the OSM id of a substation), `operator` (a regex on the
    station's operator tags) or `polygon` (`match`: lon/lat geometry, the station's centroid inside it)."""
    kind: str
    match: Any
    area: str


@dataclass
class AreaTable:
    """Which market area each station is in. Rows are read in order and the first that answers wins, so list the
    strongest evidence first (records, then operator tags, then polygons as a weak prior). The evidence itself belongs
    to the caller; this is only the mechanism."""
    rows: list[AreaRow] = field(default_factory=list)
    default: str | None = None

    def assign(self, stations: pd.DataFrame, crs) -> dict[str, str | None]:
        """Station key → area (the default when no row answers)."""
        to_ll = Transformer.from_crs(crs, 4326, always_xy=True)
        lon, lat = to_ll.transform(stations["x"].to_numpy(float), stations["y"].to_numpy(float))
        out: dict[str, str | None] = {}
        for i, (key, ids, ops) in enumerate(zip(stations["key"], stations["osm_ids"], stations["operators"])):
            out[key] = self.default
            for row in self.rows:
                if row.kind == "osm_id":
                    hit = int(row.match) in {int(x) for x in ids}
                elif row.kind == "operator":
                    hit = bool(_regex(row.match).search(ops or ""))
                elif row.kind == "polygon":
                    hit = bool(shapely.contains_xy(row.match, lon[i], lat[i]))
                else:
                    raise ValueError(f"area row kind {row.kind!r}: expected osm_id, operator or polygon")
                if hit:
                    out[key] = row.area
                    break
        return out


class BuildState:
    """What the hooks see and may change while the build runs (the frames in place, the report as it grows)."""

    def __init__(self, L: pd.DataFrame, lg: np.ndarray, S: pd.DataFrame, PL: pd.DataFrame, yards: np.ndarray, rep: dict):
        self.L, self.lg, self.S, self.PL, self.yards, self.rep = L, lg, S, PL, yards, rep
        self.ways_all: pd.DataFrame | None = None  # every way with its classes and whether a rule cut it
        self.stations: pd.DataFrame | None = None
        # voltage source prefix (in `voltage_src`) → its report: the core fills in each one's count after the cuts and
        # its circuit-km in the network
        self.voltage_reports: dict[str, dict] = {}


@dataclass
class Hooks:
    """Where a market client plugs in. Every hook is optional; without them the build is the generic one."""
    fill_voltages: Callable[[BuildState], None] | None = None  # voltages for untagged ways, before continuity
    yard_kvs: Callable[[], Mapping[int, frozenset]] | None = None  # OSM yard id → extra classes
    on_stations: Callable[[pd.DataFrame], None] | None = None  # the merged station table, to read or add columns
    after_collapse: Callable[[BuildState, pd.DataFrame], tuple[pd.DataFrame, dict]] | None = None
    # (edges with added*, added transformers); sets rep["additions"]
    compensate: Callable[[list, list, list, dict], dict] | None = None  # may set `comp`/`comp_site` on branch rows
    finish: Callable[[pd.DataFrame, pd.DataFrame, dict], None] | None = None  # buses, branches, report


@dataclass
class RegionConfig:
    name: str
    polygon: BaseGeometry | None = None  # the seed polygon, lon/lat
    crs: Any = None  # a metric CRS; None derives a local equal-area one from the polygon
    params: Parameters = field(default_factory=TypicalParameters)
    min_kv: float = 60.0
    cuts: list[Cut] | None = None  # None: `default_cuts`
    exclude_operators: str | None = None
    exclude_kv: tuple[float, ...] = ()
    seeds: list[tuple[float, float]] | None = None  # lon/lat of stations in the island; None: the largest component
    seed_m: float = 500.0
    areas: AreaTable | None = None
    region_buffer_m: float = 3000.0  # the region's margin for the far snap
    far_snap_within: BaseGeometry | None = None  # metres; None: the polygon plus `region_buffer_m`
    converter_name: re.Pattern = CONVERTER_NAME
    converter_keep_osm_ids: frozenset = frozenset()
    converter_zone_operators: re.Pattern | None = None
    labels: dict = field(default_factory=lambda: dict(LABELS))
    snap_m: float = 50.0
    cluster_m: float = 10.0
    free_snap_m: float = 1000.0
    plant_stub_m: float = 300.0
    converter_exclusion_m: float = 3000.0
    far_snap_m: float = 4000.0
    far_plant_m: float = 1000.0
    far_probe_m: float = 10000.0
    tap_snap_m: float = 300.0
    join_m: float = 300.0
    continuity_rounds: int = 6
    yard_touch_m: float = 150.0
    yard_near_m: float = 300.0
    yard_name_m: float = 600.0

    def __post_init__(self) -> None:
        if self.crs is None:
            if self.polygon is None:
                raise ValueError("a region needs a polygon or an explicit metric crs")
            self.crs = local_crs(self.polygon)

    def polygon_m(self) -> BaseGeometry:
        """The seed polygon in the config's metric CRS."""
        t = Transformer.from_crs(4326, self.crs, always_xy=True)
        return shapely.transform(self.polygon, lambda c: np.column_stack(t.transform(c[:, 0], c[:, 1])))

    def far_snap_area(self) -> BaseGeometry | None:
        if self.far_snap_within is not None:
            return self.far_snap_within
        if self.polygon is None:
            return None
        area = self.polygon_m().buffer(self.region_buffer_m)
        shapely.prepare(area)
        return area


def local_crs(polygon: BaseGeometry) -> str:
    """An Albers equal-area CRS fitted to the polygon's bounds: metres everywhere in it, whatever the region."""
    w, s, e, n = polygon.bounds
    h = n - s
    return (f"+proj=aea +lat_1={s + 0.25 * h:.4f} +lat_2={s + 0.75 * h:.4f} +lat_0={(s + n) / 2:.4f} "
            f"+lon_0={(w + e) / 2:.4f} +datum=WGS84 +units=m +no_defs")


def default_cuts(cfg: RegionConfig) -> list[Cut]:
    """Non-60 Hz and DC ways, the config's operators and classes, and ways mostly outside the polygon."""
    cuts = [non_ac_cut()]
    if cfg.exclude_operators:
        cuts.append(operator_cut(cfg.exclude_operators))
    if cfg.exclude_kv:
        cuts.append(voltage_cut(cfg.exclude_kv))
    if cfg.polygon is not None:
        cuts.append(outside_polygon_cut(cfg.polygon_m()))
    return cuts


def _polygon(spec: Mapping, base: Path) -> BaseGeometry:
    """`{bbox: [w, s, e, n]}`, `{wkt: ...}`, or `{geojson: path}` (relative to the config file; a Feature, a
    FeatureCollection, whose geometries are merged, or a bare geometry)."""
    if "bbox" in spec:
        return box(*spec["bbox"])
    if "wkt" in spec:
        return shapely.from_wkt(spec["wkt"])
    if "geojson" in spec:
        d = json.loads((base / spec["geojson"]).read_text())
        feats = d.get("features") if d.get("type") == "FeatureCollection" else [d]
        return shapely.union_all([shape(f.get("geometry", f)) for f in feats])
    raise ValueError("polygon: give bbox, wkt or geojson")


def load_config(path: str | Path) -> RegionConfig:
    """A region from a YAML file: `name`, `polygon`, and optionally `crs`, `kv_classes`, `min_kv`, `seeds`,
    `exclude_operators`, `exclude_kv`, `areas` (rows of `kind`, `match`, `area`; a polygon row's `match` is the
    `polygon` mapping above) and `area_default`."""
    import yaml

    path = Path(path)
    d = yaml.safe_load(path.read_text())
    unknown = set(d) - {"name", "polygon", "crs", "kv_classes", "min_kv", "seeds", "exclude_operators", "exclude_kv",
                        "areas", "area_default"}
    if unknown:
        raise ValueError(f"{path}: unknown keys {sorted(unknown)}")
    areas = None
    if d.get("areas") or d.get("area_default"):
        rows = [AreaRow(r["kind"], _polygon(r["match"], path.parent) if r["kind"] == "polygon" else r["match"], r["area"])
                for r in d.get("areas") or []]
        areas = AreaTable(rows, d.get("area_default"))
    return RegionConfig(
        name=d["name"], polygon=_polygon(d["polygon"], path.parent), crs=d.get("crs"),
        params=TypicalParameters(tuple(float(k) for k in d.get("kv_classes") or DEFAULT_CLASSES)),
        min_kv=float(d.get("min_kv", 60.0)), exclude_operators=d.get("exclude_operators"),
        exclude_kv=tuple(d.get("exclude_kv") or ()), seeds=[tuple(s) for s in d["seeds"]] if d.get("seeds") else None,
        areas=areas)


__all__ = ["RegionConfig", "Hooks", "BuildState", "Extract", "WayView", "Cut", "AreaRow", "AreaTable", "operator_cut",
           "voltage_cut", "outside_polygon_cut", "seam_cut", "non_ac_cut", "non_ac_mask", "default_cuts", "load_config",
           "local_crs"]
