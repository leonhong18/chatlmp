"""The Eastern Interconnection core: one network of the five markets and their neighbours.

Built with the core's OpenStreetMap region builder (`chatlmp.osm_region`) from the configuration in `regions/east.yaml`.
What is particular to this region is here:

- **ERCOT is out**: every OSM way with more than half its length inside ERCOT's footprint is cut (`ercot_cut`), so
  ERCOT's network cannot join through OSM's mapped-but-not-synchronous links; then the island is the largest
  component. The footprint (`regions/ercot.yaml`) is hand-drawn from general geography through the two ERCOT-SPP DC
  ties, approximate; no ERCOT file feeds the build.
- **The Western Interconnection is out**: the region's western edge runs through the DC ties, and way ends never
  far-snap outside the polygon.
- **Asynchronous ties and interior HVDC** (`DC_TIES`): DC, and the converters beside AC yards that would otherwise
  bridge two systems, are never traced through. A DC tie is a fixed injection in the slices; an HVDC line inside the
  interconnection is a controllable element the market packages add.

Everything here is configuration or wiring; the evidence and the outputs a build writes stay outside the repository.
A few strings here were written against what OpenStreetMap maps, and docs/osm-region.md names each such place: the
converter-station names in `KEEP_CONVERTERS`, the positions of the DC ties in `OSM_POSITIONED`, and the patterns in
`regions/operator_rules.csv` that match operator tags as OpenStreetMap spells them.
"""
from __future__ import annotations

import json
import re
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from importlib.resources import files
from pathlib import Path

import numpy as np
import pandas as pd
import shapely
from pyproj import Transformer

from .._atomic import write_atomic

from chatlmp.osm_region import Cut, Extract, Net, RegionConfig, WayView, build_network, extract, load_config, open_source
from chatlmp.osm_region import default_cuts as _default_cuts

REGION_YAML = "regions/east.yaml"
ERCOT_YAML = "regions/ercot.yaml"

# The converter stations whose AC side belongs to this interconnection only (an HVDC line wholly inside it, or a tie whose
# far side is outside the region polygon): they are kept as stations, so the AC lines reach them. Ties with an AC yard on
# each side inside the polygon (Stegall, Sidney, Rapid City, Lamar, Blackwater, Eddy, the two ERCOT ties) are left out
# of this list: the builder keeps their yards out of the trace so neither side reaches the other.
KEEP_CONVERTERS = re.compile(
    r"underwood substation|dickinson station|arrowhead substation|mackinac hvdc|dorsey converter|riel converter|"
    r"radisson converter|henday converter|keewatinohk|eel river|madawaska|sandy pond|highgate|monroe converter|"
    r"lewiston hvdc|halvarsson|duffy avenue|sayreville converter|hvdc b2b station hudson|vft station|astoria converter|"
    r"maritime link|woodbine", re.I)


@dataclass(frozen=True)
class DcTie:
    """An element that is not an AC branch of the core. `kind`: `async-tie` (a boundary with another interconnection),
    `hvdc` (a line inside the interconnection), `vft` (a variable frequency transformer between two markets)."""

    name: str
    kind: str
    lon: float
    lat: float
    mw: float  # nominal
    between: str  # the two sides
    ac_kv: float | None = None  # the AC voltage of the EI-side terminal
    note: str = ""


# The DC elements by name, with a nominal rating each: not a current limit or status (no operator's operations page or
# data file is read; outages and derates are left out). `RATING_SOURCE` says where each figure is stated: `puct` (a Public
# Utility Commission of Texas filing, docket 45624, describing AEP's two ERCOT-SPP ties), `wapa-faq` (the Western Area
# Power Administration's transmission FAQ, a U.S. Government page, as archived at
# https://webarchive.library.unt.edu/eot2008/20090114200239/http://www.wapa.gov/about/faqtrans.htm); any tie it does not
# name is `unverified` (a commonly published nominal figure that this project has not checked against a document).
#
# Positions only locate the element's terminal on this interconnection's side: each finds the nearest station bus of
# the core (`slices.dc_ties_for_slice`, within 5 km). A tie in `OSM_POSITIONED` sits at the position, rounded to 0.01°,
# of the OpenStreetMap station its terminal is matched to (docs/osm-region.md names this use of OpenStreetMap); any other
# is a rough position, rounded to 0.1°, that matches no station of the core.
#
# The two ERCOT ties (Welsh and Oklaunion) sit on the edge of the drawn ERCOT footprint (`regions/ercot.yaml`): their SPP
# side stays in the core.
DC_TIES: tuple[DcTie, ...] = (
    DcTie("Welsh (East tie)", "async-tie", -94.84, 33.06, 600.0, "SPP/ERCOT", 345.0, "AEP East DC tie"),
    DcTie("Oklaunion (North tie)", "async-tie", -99.18, 34.08, 220.0, "SPP/ERCOT", 345.0),
    DcTie("Eddy County", "async-tie", -104.24, 32.81, 200.0, "SPP/WECC", 230.0),
    DcTie("Blackwater", "async-tie", -103.17, 34.30, 200.0, "SPP/WECC", 345.0),
    DcTie("Lamar", "async-tie", -100.97, 37.93, 210.0, "SPP/WECC", 345.0, "located at Holcomb, the eastern AC terminal: the Lamar yard is west of the region edge"),
    DcTie("Sidney (Virginia Smith)", "async-tie", -103.0, 41.2, 200.0, "SPP/WECC", 230.0),
    DcTie("Stegall (David A. Hamil)", "async-tie", -103.94, 41.82, 110.0, "SPP/WECC", 230.0),
    DcTie("Rapid City", "async-tie", -103.2, 44.1, 200.0, "SPP/WECC", 230.0),
    DcTie("Miles City", "async-tie", -105.8, 46.4, 200.0, "SPP/WECC", 230.0),
    DcTie("McNeill", "async-tie", -110.0, 50.6, 150.0, "SPC/AESO", 230.0, "Saskatchewan to Alberta"),
    DcTie("Chateauguay", "async-tie", -74.84, 44.92, 2000.0, "NYISO/HQ", 765.0, "located at Massena, the New York AC terminal of the Massena-Chateauguay back-to-back"),
    DcTie("Phase II (Sandy Pond)", "async-tie", -71.4, 42.5, 2000.0, "ISONE/HQ", 345.0, "HVDC Radisson to Sandy Pond"),
    DcTie("Highgate", "async-tie", -73.1, 44.9, 225.0, "ISONE/HQ", 115.0),
    DcTie("Madawaska", "async-tie", -68.3, 47.4, 435.0, "NBSO/HQ", 345.0),
    DcTie("Eel River", "async-tie", -66.3, 48.0, 350.0, "NBSO/HQ", 230.0),
    DcTie("Outaouais", "async-tie", -74.7, 45.5, 1250.0, "IESO/HQ", 230.0, "Quebec side of the 230 kV interconnection at Hawthorne"),
    DcTie("CHPE (Astoria)", "async-tie", -73.91, 40.79, 1250.0, "NYISO/HQ", 345.0, "Champlain Hudson Power Express"),
    DcTie("Neptune (Sayreville-Duffy Ave)", "hvdc", -74.0, 40.0, 660.0, "PJM/NYISO", 230.0),
    DcTie("Hudson (Bergen)", "hvdc", -74.0, 40.8, 673.0, "PJM/NYISO", 230.0, "HVDC back-to-back to NYC"),
    DcTie("Linden VFT", "vft", -74.20, 40.62, 330.0, "PJM/NYISO", 230.0, "variable-frequency transformer (synchronous AC either side, controllable)"),
    DcTie("Cross Sound (Halvarsson-Shoreham)", "hvdc", -72.9, 41.2, 330.0, "ISONE/NYISO", 345.0),
    DcTie("Square Butte", "hvdc", -92.1, 46.7, 550.0, "MISO", 230.0, "Center ND to Arrowhead MN"),
    DcTie("CU", "hvdc", -94.5, 45.5, 1000.0, "MISO", 345.0, "Coal Creek to Dickinson MN"),
    DcTie("Nelson River", "hvdc", -97.3, 50.0, 3800.0, "MHEB", 230.0, "Manitoba's internal HVDC"),
    DcTie("Mackinac", "hvdc", -84.74, 45.86, 200.0, "MISO", 138.0, "ATC back-to-back in the Straits"),
    DcTie("Maritime Link", "hvdc", -60.4, 46.1, 500.0, "NSPI/Newfoundland", 230.0),
)
RATING_SOURCE: dict[str, str] = {"Welsh (East tie)": "puct", "Oklaunion (North tie)": "puct",
                                 "Sidney (Virginia Smith)": "wapa-faq", "Stegall (David A. Hamil)": "wapa-faq",
                                 "Rapid City": "wapa-faq", "Miles City": "wapa-faq"}
OSM_POSITIONED = frozenset({"Welsh (East tie)", "Oklaunion (North tie)", "Eddy County", "Blackwater", "Lamar",
                            "Stegall (David A. Hamil)", "Chateauguay", "CHPE (Astoria)", "Linden VFT", "Mackinac"})


def rating_source(name: str) -> str:
    """Where a DC element's nominal rating is stated (see `DC_TIES`): `puct`, `wapa-faq` or `unverified`."""
    return RATING_SOURCE.get(name, "unverified")


def region() -> RegionConfig:
    """The region's configuration from the package's `regions/east.yaml`."""
    return load_config(Path(str(files("chatlmp_markets.network").joinpath(REGION_YAML))))


def ercot_polygon():
    """ERCOT's footprint from the package's `regions/ercot.yaml`: a hand-drawn lon/lat polygon, approximate."""
    import yaml

    d = yaml.safe_load(Path(str(files("chatlmp_markets.network").joinpath(ERCOT_YAML))).read_text())
    poly = shapely.from_wkt(d["polygon"]["wkt"])
    if poly.geom_type != "Polygon" or not poly.is_valid or poly.is_empty:
        raise ValueError(f"{ERCOT_YAML}: the ERCOT footprint must be one valid polygon")
    return poly


def ercot_cut(polygon, crs, *, name: str = "ercot_region", min_share: float = 0.5) -> Cut:
    """Cuts every way with more than `min_share` of its length inside `polygon` (lon/lat; ERCOT's footprint, see
    `ercot_polygon`). `crs` is the region config's metric CRS, the one the ways' geometry is in. ERCOT's ways would
    otherwise reach the interconnection through OSM's mapped AC paths that are not electrically closed; a way that only
    touches the footprint, an SPP line ending at a DC tie on its edge, stays."""
    t = Transformer.from_crs(4326, crs, always_xy=True)
    poly = shapely.transform(polygon, lambda c: np.column_stack(t.transform(c[:, 0], c[:, 1])))
    shapely.prepare(poly)

    def mask(v: WayView) -> np.ndarray:
        g = np.asarray(v.geom, dtype=object)
        inside = shapely.within(g, poly)
        share = inside.astype(float)
        part = ~inside & shapely.intersects(g, poly)
        if part.any():
            share[part] = shapely.length(shapely.intersection(g[part], poly)) / np.maximum(shapely.length(g[part]), 1e-9)
        return share > min_share

    return Cut(name, mask)


def converter_keep_ids(substations: pd.DataFrame, extra: Iterable[int] = ()) -> frozenset[int]:
    """The converter stations to keep as stations: named by `KEEP_CONVERTERS` (and any `extra` OSM ids), see that constant."""
    named = substations["name"].fillna("").str.contains(KEEP_CONVERTERS)
    return frozenset(int(i) for i in substations.loc[named, "osm_id"]) | frozenset(int(i) for i in extra)


def build_core(source: str | Path, out: str | Path, *, keep_extra: Iterable[int] = (), refresh: bool = False,
               log=print) -> tuple[Net, Extract, RegionConfig]:
    """The Eastern Interconnection core from an OSM source (GeoPackage or extract), with `extract/` kept under `out`.
    ERCOT is cut by its drawn footprint (`ercot_cut`); the build report's `cut` says how many ways that removed."""
    cfg = region()
    ext = extract(open_source(source), cfg, out=Path(out), refresh=refresh, log=log)
    cfg.converter_keep_osm_ids = converter_keep_ids(ext.substations, keep_extra)
    cfg.cuts = _default_cuts(cfg) + [ercot_cut(ercot_polygon(), cfg.crs)]
    log(f"converter stations kept: {len(cfg.converter_keep_osm_ids)}")
    net = build_network(ext, cfg, log=log)
    log(f"ERCOT region cut: {int((net.report.get('cut') or {}).get('ercot_region', 0))} ways")
    return net, ext, cfg


def dc_ties_frame() -> pd.DataFrame:
    return pd.DataFrame([asdict(t) for t in DC_TIES])


def write_core(net: Net, out: str | Path) -> None:
    """`buses.parquet`, `branches.parquet` (no `path` column: the geometry stays in `branch_paths.parquet`), `stations.parquet`,
    `converters.parquet`, and `build_report.json`."""
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    write_atomic(out / "buses.parquet", lambda t: net.buses.to_parquet(t, index=False))
    br = net.branches.copy()
    write_atomic(out / "branch_paths.parquet", lambda t: br[["path"]].assign(row=range(len(br))).to_parquet(t, index=False))
    write_atomic(out / "branches.parquet", lambda t: br.drop(columns=["path"]).to_parquet(t, index=False))
    st = net.stations.drop(columns=["geom"]).copy()
    for c in ("osm_ids", "kvs"):
        st[c] = st[c].map(list)
    write_atomic(out / "stations.parquet", lambda t: st.to_parquet(t, index=False))
    write_atomic(out / "converters.parquet", lambda t: net.converters.to_parquet(t, index=False))
    write_atomic(out / "build_report.json", lambda t: t.write_text(json.dumps(net.report, indent=1, default=str)))


# ---- area assignment --------------------------------------------------------------------------------------------------
# Named traps: `curated` rows that stand above every other tier. Dumont-Wilton Center 765 kV is PJM at both ends though
# the line crosses NIPSCO's territory, so a geographic or operator-based answer gives a wrong tie. Written from general
# knowledge of PJM's 765 kV system (a person's decision, not a record); the names match OpenStreetMap's station names.
CURATED = (
    (re.compile(r"\bdumont\b", re.I), 765.0, "PJM", "AEP", "PJM's 765 kV Dumont (PJM at both ends of Dumont-Wilton Center)"),
    (re.compile(r"\bwilton center\b", re.I), 765.0, "PJM", "COMED", "PJM's 765 kV Wilton Center (PJM at both ends of Dumont-Wilton Center)"),
)


def polygon_of(path: str | Path):
    """A polygon (lon/lat shapely geometry, repaired) from a GeoJSON file."""
    import shapely
    from shapely.geometry import shape

    d = json.loads(Path(path).read_text())
    feats = d.get("features") if d.get("type") == "FeatureCollection" else [d]
    geoms = [shapely.make_valid(shape(f.get("geometry", f))) for f in feats]
    return shapely.union_all([g for g in geoms if not g.is_empty])


def curated_evidence(stations: pd.DataFrame) -> list:
    from .assign import Evidence

    out = []
    names = stations["name"].fillna("")
    for rx, kv, area, sub, note in CURATED:
        hits = stations[names.str.contains(rx) & stations["kv"].map(lambda k: any(abs(x - kv) <= 5 for x in k))]
        for key in hits["key"]:
            out.append(Evidence(str(key), area, "curated-trap", "curated", sub=sub, detail=note))
    return out


__all__ = ["CURATED", "DC_TIES", "DcTie", "ERCOT_YAML", "KEEP_CONVERTERS", "REGION_YAML", "build_core", "converter_keep_ids", "dc_ties_frame",
           "ercot_cut", "curated_evidence", "ercot_polygon", "polygon_of", "region", "write_core"]
