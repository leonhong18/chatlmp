"""Where the public ERCOT case reads its inputs and writes its build, under the data directory (`$CHATLMP_DATA`).

Every input is a public file the user downloads (EIA, Census, PUDL) or the OpenStreetMap extract the build cuts from
the user's own OpenStreetMap file; nothing here is fetched automatically. This package's own folder
(`$CHATLMP_DATA/market-ercot`: the local build, and the extract with the Texas outline) lies outside
`$CHATLMP_DATA/markets/ercot`, the folder the data release's ERCOT asset replaces when it is installed, so installing or
building that asset never deletes them. `CHATLMP_MARKET_ERCOT_DIR` moves this package's folder.
"""
from __future__ import annotations

import os
from pathlib import Path

from chatlmp.config import DATA, env_path

OUT = env_path("CHATLMP_MARKET_ERCOT_DIR") or DATA / "market-ercot"
EXTRACT = OUT / "extract"
CENSUS_STATES = DATA / "census" / "cb_2025_us_state_500k.zip"  # the source of the Texas outline (`outline.py`)
EIA860 = DATA / "eia860" / "eia8602025.zip"
EIA861 = DATA / "eia861" / "f8612025.zip"
EIA930 = DATA / "eia930"
GAZETTEER = DATA / "census" / "2024_Gaz_counties_national.zip"
POPULATION = DATA / "census" / "co-est2024-alldata.csv"  # Census county population estimates (`OPTIONAL`)
PUDL = DATA / "pudl" / "out_ferc1__yearly_transmission_lines_sched422.parquet"  # Form 1 class ratings (`OPTIONAL`)
CACHE = DATA / "cache" / "markets-ercot"  # the parsed EIA-860 table (`chatlmp_markets.fleet.eia860.read_units`)
EXTRACT_FILES = ("lines.parquet", "substations.parquet", "plants.parquet", "texas.wkb")
URLS = {
    "eia860": "https://www.eia.gov/electricity/data/eia860/xls/eia8602025.zip",
    "eia861": "https://www.eia.gov/electricity/data/eia-861/zip/f8612025.zip",
    "eia930": "https://www.eia.gov/electricity/gridmonitor/ (Download Data: the six-month files)",
    "gazetteer": "https://www2.census.gov/geo/docs/maps-data/data/gazetteer/2024_Gazetteer/2024_Gaz_counties_national.zip",
    "pudl": "https://s3.us-west-2.amazonaws.com/pudl.catalyst.coop/stable/out_ferc1__yearly_transmission_lines_sched422.parquet",
    "population": "https://www2.census.gov/programs-surveys/popest/datasets/2020-2024/counties/totals/co-est2024-alldata.csv",
    "census_states": "census.gov's cartographic boundary files, 2025, states at 1:500,000 (cb_2025_us_state_500k.zip)",
}
# The two inputs a build runs without, and what changes without each: the published figures and the "matched" label
# were measured with both (docs/markets/ercot.md)
OPTIONAL = {
    "population": (POPULATION, "without it each utility's EIA-861 sales are spread over its counties by their "
                               "OpenStreetMap substations instead of their population, which moves ERCOT's footprint "
                               "and the load in each county. The published figures and the 'matched' label were "
                               "measured with it: without it the same build's footprint takes in more counties, "
                               "OpenStreetMap 115 kV lines that are not ERCOT's fall inside it, N1 fails and the case "
                               "is not matched"),
    "pudl": (PUDL, "without it every line keeps the typical rating of its voltage class instead of its owner's FERC "
                   "Form 1 rating. The published figures were measured with it: without it the measured build stays "
                   "matched, but its DC power flow, AC compensation and DC-OPF figures (S1, S2, S3) change"),
}


def check(extract: Path) -> list[str]:
    """What is missing for a build, each with where it goes and how to make or get it."""
    out = []
    osm = [f for f in EXTRACT_FILES[:3] if not (extract / f).is_file()]
    if osm:
        out.append(f"{extract}/{{{','.join(osm)}}} (cut them from your OpenStreetMap file: `python -m "
                   "chatlmp_market_ercot build --source <file.osm.pbf or .gpkg>`)")
    if not (extract / "texas.wkb").is_file():
        out.append(f"{extract / 'texas.wkb'} (the Census Texas outline: `python -m chatlmp_market_ercot outline "
                   f"<cb_2025_us_state_500k.zip>`, from {URLS['census_states']})")
    return out + check_downloads()


def check_downloads() -> list[str]:
    """The EIA and Census files missing under the data directory, each with where it goes and where to get it."""
    out = []
    for name, p in (("eia860", EIA860), ("eia861", EIA861), ("gazetteer", GAZETTEER)):
        if not p.is_file():
            out.append(f"{p} (download {URLS[name]})")
    for kind in ("BALANCE", "INTERCHANGE"):
        if not EIA930.is_dir() or not any(EIA930.glob(f"EIA930_{kind}_*.csv")):
            out.append(f"{EIA930}/EIA930_{kind}_<year>_<half>.csv (EIA-930's six-month {kind} file for the hour's "
                       f"half-year: download it from {URLS['eia930']})")
    return out


def check_optional() -> list[dict]:
    """The optional inputs (`OPTIONAL`), each with where it goes, whether it is there, where to get it and what changes
    without it."""
    return [{"file": str(p), "present": p.is_file(), "get": URLS[name], "without": why}
            for name, (p, why) in OPTIONAL.items()]


def describe_extract(extract: Path) -> dict:
    """The extract's files by content (row counts of the OpenStreetMap tables, sha256 of the outline), never by byte size
    or absolute path: the same content describes the same way in every build, so the case's fingerprint is
    reproducible, and build reports travel with the release."""
    import hashlib

    out: dict = {"name": os.path.basename(os.path.normpath(extract))}
    for f in EXTRACT_FILES:
        p = extract / f
        if not p.is_file():
            continue
        if p.suffix == ".parquet":
            import pyarrow.parquet as pq

            out[f] = {"rows": int(pq.ParquetFile(p).metadata.num_rows)}
        else:
            out[f] = {"sha256": hashlib.sha256(p.read_bytes()).hexdigest()}
    return out


__all__ = ["OUT", "EXTRACT", "EIA860", "EIA861", "EIA930", "GAZETTEER", "CENSUS_STATES", "check", "check_optional",
           "OPTIONAL", "URLS"]
