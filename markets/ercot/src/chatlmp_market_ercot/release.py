"""The ERCOT asset of the markets' data release (`chatlmp_markets.release`, asset `ercot`, case `ercot-osm`).

`release_build(source=, inputs=, out=, log=)` is the builder `chatlmp markets build ercot` calls: it reads ERCOT's box
from the user's OpenStreetMap file (`source`, a `.osm.pbf` or a `.gpkg` with the power layers, through the core's
`osm_region.source`) into `out/extract/`, builds the case into `out/core/` (`build.build`), and writes
`out/report.json` with `"enriched": []`: nothing ISO-derived goes into it (no ERCOT file is read).

`inputs` is the Census Texas outline only (`texas.wkb`, WKB in EPSG:3083 metres, made by `python -m
chatlmp_market_ercot outline`): a path, or `{"texas": path}`; without one, the outline in this package's extract folder
(`paths.EXTRACT`, outside the asset's folder) is used. Anything else, a YAML of another market's inputs for instance,
is refused by name. The EIA, Census and optional PUDL inputs come from `$CHATLMP_DATA` (`paths`).

`sources()` lists what the build reads, each with its licence and the credit it asks for; `register` passes them to
the shared release (`register_builder(sources=...)`), whose packer writes them into the asset's `asset.json` and
`ATTRIBUTION.md` and refuses a build that names none. `INPUT_SOURCE` maps each input the build reads to its source.
"""
from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

from . import paths
from .build import DEFAULT_HOUR, build

BBOX = (-107.0, 25.5, -93.0, 36.6)  # lon/lat: Texas and its seams (the island trace decides what is ERCOT)
CASE_PATH = "core"
OUTLINE_FIX = ("ERCOT's --inputs is the Census Texas outline (texas.wkb): make it with `python -m chatlmp_market_ercot "
               "outline <cb_2025_us_state_500k.zip>`, or leave --inputs out to use the one in "
               "$CHATLMP_DATA/market-ercot/extract; the EIA and Census files come from $CHATLMP_DATA "
               "(docs/markets/ercot.md)")

# Each input the build reads (`paths.URLS`' keys, the OpenStreetMap extract, and the series-capacitor table
# `network.SERIES_CAP_SITES` restates) → the id of its source in `sources()`
INPUT_SOURCE = {"extract": "osm", "eia860": "eia-860", "eia861": "eia-861", "eia930": "eia-930",
                "gazetteer": "census-gazetteer", "population": "census-population", "census_states": "census-boundary",
                "pudl": "pudl-ferc1", "series_cap_sites": "ercot-pgrr120", "series_cap_count": "ercot-nprr1280"}
PUDL_CREDIT = ("FERC Form 1 data via Catalyst Cooperative's Public Utility Data Liberation project (PUDL), CC-BY-4.0 "
               "(https://creativecommons.org/licenses/by/4.0/)")
ERCOT_TERMS = "ERCOT Terms of Use (facts restated; no ERCOT file is read)"


def _year(name: str) -> str | None:
    """The data year in a download's file name (`eia8602025.zip`, `2024_Gaz_counties_national.zip`), or None."""
    found = re.findall(r"(?:19|20)\d\d", name)
    return found[-1] if found else None


def _pudl_vintage(p: Path) -> str | None:
    """The Form 1 report years PUDL's table holds ("report years 1994-2025"), from the parquet file's own column
    statistics (its name carries no year), or None when the file is not there or says nothing."""
    if not p.is_file():
        return None
    try:
        import pyarrow.parquet as pq

        f = pq.ParquetFile(p)
        i = f.schema_arrow.get_field_index("report_year")
        stats = [f.metadata.row_group(g).column(i).statistics for g in range(f.metadata.num_row_groups)]
        lo = min(int(s.min) for s in stats)
        hi = max(int(s.max) for s in stats)
    except Exception:  # noqa: BLE001: no such column, no statistics, an unreadable file: no vintage
        return None
    return f"report years {lo}-{hi}" if lo != hi else f"report year {hi}"


def sources(hour: str = DEFAULT_HOUR) -> list[dict]:
    """What the ERCOT build reads into its case, as the shared release's source entries (`id`, `name`, `licence`,
    `attribution`, `url`, `use`, and `vintage` where the file name or `hour` gives it). The optional inputs (the Census
    population estimates, PUDL's Form 1 table) are listed whether or not a build found them, so no credit they ask
    for is ever left out."""
    def vintage(p: Path) -> dict:
        y = _year(p.name)
        return {"vintage": y} if y else {}

    eia = "Source: U.S. Energy Information Administration, Form EIA-"
    return [
        {"id": "osm", "name": "OpenStreetMap (your own .osm.pbf, or a GeoPackage of its power layers, cut to ERCOT's box)",
         "licence": "ODbL-1.0", "attribution": "© OpenStreetMap contributors",
         "url": "https://www.openstreetmap.org/copyright",
         "use": "the buses, lines, transformers and stations, the DC-tie converters and the series capacitors' banks "
                "per site; station and line names are OpenStreetMap's tags as mapped"},
        {"id": "eia-860", "name": "Form EIA-860, Annual Electric Generator Report", "licence": "public-domain",
         "attribution": eia + "860", "url": "https://www.eia.gov/electricity/data/eia860/",
         "use": "the generators: each unit's fuel, nameplate and status, placed at the nearest station",
         **vintage(paths.EIA860)},
        {"id": "eia-861", "name": "Form EIA-861, Annual Electric Power Industry Report", "licence": "public-domain",
         "attribution": eia + "861", "url": "https://www.eia.gov/electricity/data/eia861/",
         "use": "ERCOT's footprint (its utilities' service territories by county) and the load weights (their retail "
                "sales)", **vintage(paths.EIA861)},
        {"id": "eia-930", "name": "Form EIA-930, Hourly Electric Grid Monitor (balance and interchange)",
         "licence": "public-domain", "attribution": eia + "930", "url": "https://www.eia.gov/electricity/gridmonitor/",
         "use": "the hour's demand, wind and solar, and the DC-tie schedules (interchange)",
         **({"vintage": _year(hour)} if _year(hour) else {})},
        {"id": "census-gazetteer", "name": "Census Bureau Gazetteer Files (counties)", "licence": "public-domain",
         "attribution": "Source: U.S. Census Bureau, Gazetteer Files",
         "url": "https://www.census.gov/geographies/reference-files/time-series/geo/gazetteer-files.html",
         "use": "county internal points, which place EIA-861's territories and ERCOT's county load cells",
         **vintage(paths.GAZETTEER)},
        {"id": "census-population", "name": "Census Bureau county population estimates", "licence": "public-domain",
         "attribution": "Source: U.S. Census Bureau, county population estimates",
         "url": "https://www.census.gov/programs-surveys/popest.html",
         "use": "each utility's sales spread over its counties by population, which draws ERCOT's footprint and its "
                "county loads, when the file is present (by OpenStreetMap substations otherwise; the published "
                "figures were measured with it)", **vintage(paths.POPULATION)},
        {"id": "census-boundary", "name": "Census Bureau cartographic boundary files, states at 1:500,000",
         "licence": "public-domain", "attribution": "Source: U.S. Census Bureau, cartographic boundary files",
         "url": "https://www.census.gov/geographies/mapping-files/time-series/geo/cartographic-boundary.html",
         "use": "the Texas outline, which bounds ERCOT's footprint and, with it, where the network stops",
         **vintage(paths.CENSUS_STATES)},
        {"id": "pudl-ferc1", "name": "FERC Form 1 transmission-line statistics (schedule 422), via Catalyst "
                                     "Cooperative's PUDL", "licence": "CC-BY-4.0", "attribution": PUDL_CREDIT,
         "url": "https://catalyst.coop/pudl/",
         "use": "line ratings by owner and voltage class, each owner's latest report year (2020 or later), when the "
                "file is present (typical ratings by voltage class otherwise; the published figures were measured "
                "with it)", **({"vintage": v} if (v := _pudl_vintage(paths.PUDL)) else {})},
        {"id": "ercot-pgrr120", "name": "ERCOT Planning Guide Revision Request 120 (PGRR120)", "licence": ERCOT_TERMS,
         "attribution": "Source: ERCOT, PGRR120", "url": "https://www.ercot.com/mktrules/issues/PGRR120",
         "use": "the 11 sites of the series capacitors on the 345 kV network, restated in this package's own table"},
        {"id": "ercot-nprr1280", "name": "ERCOT Nodal Protocol Revision Request 1280 (NPRR1280)",
         "licence": ERCOT_TERMS, "attribution": "Source: ERCOT, NPRR1280",
         "url": "https://www.ercot.com/mktrules/issues/NPRR1280",
         "use": "the number of series capacitors on the 345 kV network (18), which the banks per site sum to"},
    ]


def _refuse(message: str, kind: str, fix: str):
    try:
        from chatlmp_markets.release import ReleaseError
    except ImportError:
        return ValueError(f"{message} ({fix})")
    return ReleaseError(message, kind, fix)


def _texas(inputs) -> Path:
    """The outline file `inputs` names, checked to be a WKB polygon; refused otherwise."""
    import shapely

    if isinstance(inputs, dict):
        extra = sorted(set(inputs) - {"texas"})
        if extra:
            raise _refuse(f"ERCOT's inputs take only 'texas' (the outline); got {', '.join(extra)}", "invalid",
                          OUTLINE_FIX)
        inputs = inputs.get("texas")
    p = Path(inputs).expanduser() if inputs else paths.EXTRACT / "texas.wkb"
    if not p.is_file():
        raise _refuse(f"the Texas outline is missing ({p.name})", "missing", OUTLINE_FIX)
    try:
        g = shapely.from_wkb(p.read_bytes())
    except Exception:  # noqa: BLE001: a YAML, a shapefile, anything not WKB
        g = None
    if g is None or g.geom_type not in ("Polygon", "MultiPolygon") or g.area < 1e11:
        raise _refuse(f"{p.name} is not the Texas outline (a WKB polygon in EPSG:3083 metres)", "invalid", OUTLINE_FIX)
    return p


def extract(source, root: Path, log=print) -> str:
    """Cut ERCOT's box from the user's OpenStreetMap file into `root/extract/` (lines, substations, plants, generators
    as parquet), replacing what is there; returns the source's description."""
    from shapely.geometry import box

    from chatlmp.osm_region import source as SRC
    from chatlmp.osm_region.region import RegionConfig

    try:
        src = SRC.open_source(source)
    except (ValueError, FileNotFoundError) as e:
        raise _refuse(f"--source {Path(source).name}: {e}", "invalid", "an OpenStreetMap file: a .osm.pbf covering "
                      "the box -107,25.5,-93,36.6 (lon/lat), or a .gpkg with the power layers (docs/markets/ercot.md)")
    SRC.extract(src, RegionConfig(name="ercot", polygon=box(*BBOX), crs=3083), out=Path(root), refresh=True, log=log)
    return src.describe()


def release_build(*, source, inputs=None, out, log=print, hour: str = DEFAULT_HOUR) -> dict:
    out = Path(out)
    texas = _texas(inputs)
    need = paths.check_downloads()  # the extract is cut here and the outline was checked above
    if need:
        raise _refuse("public ERCOT inputs missing: " + "; ".join(need), "missing",
                      "download each into $CHATLMP_DATA as listed (`python -m chatlmp_market_ercot inputs`)")
    described = extract(source, out, log=log)
    shutil.copyfile(texas, out / "extract" / "texas.wkb")
    rep = build(out=out / CASE_PATH, extract=out / "extract", hour=hour, log=log)
    report = {"enriched": [], "case": "ercot-osm", "built": rep["built"], "osm_extract": described,
              "hour": f"{rep['hour']['date']} HE{rep['hour']['hour_ending']}"}
    (out / "report.json").write_text(json.dumps(report, indent=1))
    return report


def register() -> bool:
    """Register the builder, with the sources it reads (`sources()`), with the shared data release when that layer is
    installed; False when it is not."""
    try:
        from chatlmp_markets import release
    except ImportError:
        return False
    release.register_builder("ercot", release_build, path=CASE_PATH, sources=sources())
    return True


__all__ = ["release_build", "register", "extract", "sources", "BBOX", "INPUT_SOURCE"]
