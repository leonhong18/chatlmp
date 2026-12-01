"""What the release holds and where it lands: the assets, their pins, the sources' terms and the unpacked folders.

Standard library and `chatlmp.config` only, so a market package can call `case_dir` at import time cheaply.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Callable, NamedTuple

FORMAT = 1
LICENCE = "ODbL-1.0"
# The project's own public address, for the tables it publishes (its markets package's `network/regions` and
# `network/*.py`, and the core's `chatlmp.model.typical`). Release assets keep their own URLs in the pins.
PROJECT_URL = "https://github.com/leonhong18/chatlmp"
ODBL_URL = "https://opendatacommons.org/licenses/odbl/1-0/"
PIN_KEYS = ("file", "url", "sha256", "bytes")
NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
SHA256 = re.compile(r"^[0-9a-f]{64}$")
RELEASE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def command(words: str) -> str:
    """A command line as the user types it (`chatlmp markets build ...`), under the product's command name."""
    from chatlmp import brand

    return f"{brand.COMMAND} {words}"


class ReleaseError(Exception):
    """A refusal with its reason. `kind`: unknown, unreleased, download, checksum, unsafe, enriched, invalid or missing;
    `fix` says what to do about it."""

    def __init__(self, message: str, kind: str, fix: str | None = None):
        super().__init__(message)
        self.kind, self.fix = kind, fix


class Part(NamedTuple):
    """One case of an asset: the build that makes it (`east`, `west` or a registered builder's name), the folder inside
    that build (None: the builder's own, `core` by default), the case id and its folder under the asset's `cases/`."""

    build: str
    path: str | None
    case: str
    folder: str


def _slice(build: str, name: str) -> Part:
    return Part(build, f"slices/{name}", f"{name}-osm", name)


def _market(build: str, name: str) -> tuple[Part, ...]:
    """A market's two cases: `<name>-osm`, the DC slice (the market in full, its ring physical, the rest reduced to DC
    equivalents), and `<name>-ac-osm` (the market in full, physical branches only, its ties fixed; AC does not converge
    on it yet at the placeholder injections)."""
    return _slice(build, name), _slice(build, f"{name}-ac")


LAYOUT: dict[str, tuple[Part, ...]] = {
    "pjm": _market("east", "pjm"),
    "miso": _market("east", "miso"),
    "spp": _market("east", "spp") + _market("west", "spp-west"),
    "nyiso": _market("east", "nyiso"),
    "caiso": _market("west", "caiso"),
    "ieso": _market("east", "ieso"),
    "east": (Part("east", "core", "east-osm", "east"),),
    "west": (Part("west", "core", "west-osm", "west"),),
    "ercot": (Part("ercot", None, "ercot-osm", "ercot"),),
}
ASSETS: tuple[str, ...] = tuple(LAYOUT)
CORES = ("east", "west")  # the two interconnection builds, each also the asset that holds its core
DISPLAY = {"pjm": "PJM", "miso": "MISO", "spp": "SPP", "nyiso": "NYISO", "caiso": "CAISO", "ieso": "IESO",
           "ercot": "ERCOT", "east": "the Eastern Interconnection", "west": "the Western Interconnection"}

# What `markets build <asset>` takes beyond the asset's name: the East and West builds a GeoPackage and their inputs
# YAML; a registered builder says its own (`register_builder(usage=...)`), with ERCOT's as the default for its asset.
GPKG_ARG = "--source <OpenStreetMap power GeoPackage>"
DEFAULT_USAGE = {"ercot": "--source <OpenStreetMap .osm.pbf or power GeoPackage> [--inputs <texas.wkb, the Census Texas "
                          "outline>]"}


def build_command(asset: str) -> str:
    """The `markets build` command line for `asset`, with the arguments its builds take: one inputs YAML for an asset of
    one East or West build, `--inputs east=... --inputs west=...` for SPP's (both builds), and a registered builder's own
    usage (ERCOT's: an .osm.pbf or a GeoPackage and, optionally, the Texas outline only)."""
    builds = list(dict.fromkeys(p.build for p in LAYOUT.get(asset, ())))
    if builds and all(b in CORES and b not in _BUILDERS for b in builds):
        if len(builds) == 1:
            args = f"{GPKG_ARG} --inputs <{builds[0]} inputs.yaml>"
        else:
            args = GPKG_ARG + "".join(f" --inputs {b}=<{b} inputs.yaml>" for b in builds)
    else:
        b = builds[0] if len(builds) == 1 else asset
        args = (_USAGE.get(b) or DEFAULT_USAGE.get(b)
                or "--source <your OpenStreetMap file> (the package that ships the asset names its inputs)")
    return command(f"markets build {asset} {args}")

# Every source a released asset may name. `use` says what it decides in the asset; the packer adds `vintage` from the
# build's report (the data year) and, where the packing gives it, `published` (the publication date EIA asks a credit
# to include). A source a build only checks itself against (nothing from it is in the asset) is listed apart, under
# `checked_with`.
_TABLES_CREDIT = ("Chat LMP contributors (approximate and unverified; docs/osm-region.md names the strings and positions "
                  "in them written against OpenStreetMap)")
SOURCE_INFO: dict[str, dict] = {
    "osm": {"name": "OpenStreetMap, as a Geofabrik extract processed into power layers with Open Infrastructure Map's "
                    "imposm mapping and SQL (BSD-3-Clause)", "licence": "ODbL-1.0",
            "attribution": "© OpenStreetMap contributors", "url": "https://www.openstreetmap.org/copyright",
            "use": "the buses, lines, transformers and stations, and OpenStreetMap's power plants placed as the "
                   "generators; station and line names are OpenStreetMap's `name` tags"},
    "noaa-tiger": {"name": "NOAA U.S. Maritime Limits and Boundaries and U.S. Census Bureau TIGER/Line (land in the "
                           "United States), through the GeoPackage's country attribute", "licence": "public-domain",
                   "attribution": "NOAA Office of Coast Survey; U.S. Census Bureau",
                   "url": "https://www.census.gov/geographies/mapping-files/time-series/geo/tiger-line-file.html",
                   "use": "which stations are in the United States, so the US area labels stop at the border (labels "
                          "only); for land outside the United States the GeoPackage's country comes from "
                          "OpenStreetMap's boundary relations (ODbL, credited in the OpenStreetMap row)"},
    "eia-860": {"name": "Form EIA-860, Annual Electric Generator Report", "licence": "public-domain",
                "attribution": "Source: U.S. Energy Information Administration, Form EIA-860",
                "url": "https://www.eia.gov/electricity/data/eia860/",
                "use": "the balancing area of stations near its plants (area labels only: no EIA generator, capacity "
                       "or other value is in the case)"},
    "eia-861": {"name": "Form EIA-861, Annual Electric Power Industry Report", "licence": "public-domain",
                "attribution": "Source: U.S. Energy Information Administration, Form EIA-861",
                "url": "https://www.eia.gov/electricity/data/eia861/",
                "use": "the market footprints (its service territories by county) and the balancing area of utilities' "
                       "stations (area labels only)"},
    "census-gazetteer": {"name": "Census Bureau Gazetteer Files (counties)", "licence": "public-domain",
                         "attribution": "Source: U.S. Census Bureau, Gazetteer Files",
                         "url": "https://www.census.gov/geographies/reference-files/time-series/geo/gazetteer-files.html",
                         "use": "county locations, which place EIA-861's territories for the footprints (labels only)"},
    "chatlmp-tables-east": {"name": "Chat LMP's own tables read by the East build: the region and ERCOT outlines "
                                    "(`network/regions/east.yaml`, `ercot.yaml`), Ontario's outline and the border "
                                    "masks (`network/regions/footprints.yaml`), the operator table "
                                    "(`network/regions/operator_rules.csv`), the DC-tie list (`network/east.py`) and "
                                    "the typical line and transformer parameters by voltage class",
                            "licence": "Apache-2.0", "attribution": _TABLES_CREDIT, "url": PROJECT_URL,
                            "use": "area labels (outlines, operator table), the DC elements, and every line's and "
                                   "transformer's resistance, reactance, charging and rating"},
    "chatlmp-tables-west": {"name": "Chat LMP's own tables read by the West build: the Western outline and DC-link list "
                                    "(`network/west/region.py`), the West's operator table and area boxes "
                                    "(`network/west/evidence.py`), the border masks (`network/regions/footprints.yaml`) "
                                    "and the typical line and transformer parameters by voltage class",
                            "licence": "Apache-2.0", "attribution": _TABLES_CREDIT, "url": PROJECT_URL,
                            "use": "area labels (outline, operator table), the DC elements, and every line's and "
                                   "transformer's resistance, reactance, charging and rating"},
    "eia-930": {"name": "Form EIA-930, Hourly Electric Grid Monitor (interchange)", "licence": "public-domain",
                "attribution": "Source: U.S. Energy Information Administration, Form EIA-930",
                "url": "https://www.eia.gov/electricity/gridmonitor/",
                "use": "checks the build's ties against the published interchange pairs; nothing from it is in the "
                       "asset"},
}
SOURCE_KEYS = ("id", "name", "licence", "attribution", "url")
SOURCE_EXTRA = ("use", "vintage", "published")  # the optional keys of a source entry
# Which source each built-in build reads (in the asset), and what it only checks against; `vintage` comes from the
# build report's `inputs` under this key (the OpenStreetMap extract's from its date).
BUILD_SOURCES: dict[str, tuple[str, ...]] = {
    "east": ("osm", "noaa-tiger", "eia-860", "eia-861", "census-gazetteer", "chatlmp-tables-east"),
    "west": ("osm", "eia-860", "eia-861", "census-gazetteer", "chatlmp-tables-west"),
}
# What one build adds to a source's `use` (an asset holding both builds' cases lists both)
BUILD_USE: dict[tuple[str, str], str] = {
    ("east", "osm"): "in the East build, OpenStreetMap's boundary relations also give the country of stations outside "
                     "the United States",
    ("west", "osm"): "the West build writes \"DC\" for \"HVDC\" in converter stations' names",
}
BUILD_CHECKS: dict[str, tuple[str, ...]] = {"east": ("eia-930",), "west": ("eia-930",)}
INPUT_OF = {"eia-860": "eia860", "eia-861": "eia861", "census-gazetteer": "census_counties", "eia-930": "eia930"}
# Built-in builds whose cases hold OpenStreetMap plants and a placeholder load (the notice says so)
PLACEHOLDER_BUILDS = frozenset({"east", "west"})
NON_US = frozenset({"ieso"})  # markets outside the United States: EIA and Census label only the US stations around them
SOURCES: tuple[dict, ...] = tuple({"id": k, **v} for k, v in SOURCE_INFO.items())  # every known source, for listing
# What the packer copies from each case folder of a build, when present (and nothing else)
PACKED_CASE_FILES = ("case.npz", "case.json", "report.json", "ATTRIBUTION.txt")
VERIFICATION = "verification.json"  # a market asset's packed verification, at its top
NETWORK_CHECKS = "network-checks"  # an East or West asset's folder of the build's N1-N4 checks, `<market>.json` each


_DIGITS = re.compile(r"\d+")
_YEAR = re.compile(r"(19[89]\d|20\d\d)")


def vintage(name: str) -> str | None:
    """The data year in a file name, as EIA and the Census Bureau write it (`eia8602025.zip`, `f8612025.zip`,
    `2024_Gaz_counties_national.zip`, `EIA930_INTERCHANGE_2026_Jan_Jun.csv` → "2025", "2025", "2024", "2026"): in
    each run of four or more digits, its last four digits when they are a year (else its first four), and None unless
    exactly one year is found."""
    base = str(name).replace("\\", "/").rsplit("/", 1)[-1]
    years = set()
    for run in _DIGITS.findall(base):
        if len(run) < 4:
            continue
        for cand in (run[-4:], run[:4]):
            if _YEAR.fullmatch(cand):
                years.add(cand)
                break
    return next(iter(years)) if len(years) == 1 else None


def check_sources(sources, *, where: str) -> list[dict]:
    """A builder's declared sources, checked: a list of mappings, each with `id`, `name`, `licence`, `attribution` and
    `url` (and optionally `use`, `vintage` and `published`), all strings."""
    if not isinstance(sources, (list, tuple)) or not sources:
        raise ReleaseError(f"{where}: sources must be a non-empty list", "invalid")
    out = []
    for s in sources:
        if not isinstance(s, dict) or any(not isinstance(s.get(k), str) or not s.get(k) for k in SOURCE_KEYS):
            raise ReleaseError(f"{where}: each source needs {', '.join(SOURCE_KEYS)} as text", "invalid")
        extra = set(s) - set(SOURCE_KEYS) - set(SOURCE_EXTRA)
        if extra:
            raise ReleaseError(f"{where}: unknown source keys {sorted(extra)}", "invalid")
        out.append(dict(s))
    return out


def notice(asset: str) -> str:
    """The one-paragraph disclaimer an asset carries (`asset.json` `notice`), which a market package also shows with its
    cases. For the assets the East and West builds make it says what their cases hold: OpenStreetMap's network and
    plants with a placeholder load, EIA and Census data deciding area labels only."""
    who = DISPLAY.get(asset, asset)
    builds = {p.build for p in LAYOUT.get(asset, ())}
    if builds and builds <= PLACEHOLDER_BUILDS:
        where = "each station on the US side" if asset in NON_US else "each station"  # EIA's data stop at the border
        what = ("from OpenStreetMap (ODbL): its lines, stations and power plants, with a placeholder load; EIA and "
                f"Census data decide only which area {where} is in")
    else:
        what = "from public data (its sources are listed in the asset's ATTRIBUTION.md)"
    if asset in ("east", "west"):
        return (f"Approximate public reconstruction of {who}'s transmission network {what}. Not any operator's model "
                "and not endorsed by any; not for operational, planning, investment or trading decisions.")
    return (f"Approximate public reconstruction of the {who} transmission network {what}. Not {who}'s model and not "
            f"endorsed by {who}; not for operational, planning, investment or trading decisions.")


# ---- where things land -----------------------------------------------------------------------------------------------
def data_root() -> Path:
    """`$CHATLMP_DATA/markets`: the core's data directory, read when called, so a test's sandbox applies."""
    from chatlmp import config

    return Path(config.DATA) / "markets"


def check_name(name: str) -> str:
    if not isinstance(name, str) or not NAME.match(name):
        raise ReleaseError(f"{name!r} is not an asset name (lower-case letters, digits and '-')", "invalid",
                           f"the assets: {', '.join(ASSETS)}")
    return name


def asset_dir(name: str) -> Path:
    """Where the asset `name` is unpacked: `data_root()/<name>` (it may not exist)."""
    return data_root() / check_name(name)


def asset_info(name: str) -> dict | None:
    """The unpacked asset's parsed `asset.json`, or None when it is neither fetched nor built (or unreadable)."""
    try:
        doc = json.loads((asset_dir(name) / "asset.json").read_text())
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) else None


def _inside(root: Path, rel: str) -> Path | None:
    """`root/rel` when it stays inside `root`, else None (an asset.json never points outside its folder)."""
    if not isinstance(rel, str) or not rel or rel.startswith(("/", "\\")):
        return None
    p = (root / rel).resolve()
    base = root.resolve()
    return p if p == base or base in p.parents else None


def network_checks_file(market: str) -> Path | None:
    """The N1-N4 network checks for `market` that an unpacked East or West asset carries
    (`<data>/markets/<build>/network-checks/<market>.json`, the build that holds the market's first case: `east` for
    PJM, MISO, SPP, NYISO and IESO, `west` for CAISO), or None when that asset is not in place or holds none."""
    parts = LAYOUT.get(market)
    if not parts or market in CORES or parts[0].build not in CORES:
        return None
    p = data_root() / parts[0].build / NETWORK_CHECKS / f"{market}.json"
    return p if p.is_file() else None


def case_dir(case_id: str) -> Path | None:
    """The folder of the case `case_id` in an unpacked asset (the one the layout names first, then any other that
    lists it), or None when no fetched or built asset holds it."""
    root = data_root()
    preferred = [a for a, parts in LAYOUT.items() if any(p.case == case_id for p in parts)]
    try:
        others = sorted(p.name for p in root.iterdir() if p.is_dir() and NAME.match(p.name))
    except OSError:
        return None
    for name in dict.fromkeys([*preferred, *others]):
        cases = (asset_info(name) or {}).get("cases")
        rel = cases.get(case_id) if isinstance(cases, dict) else None
        if rel is None:
            continue
        d = _inside(root / name, rel)
        if d is not None and d.is_dir():
            return d
    return None


# ---- pins ------------------------------------------------------------------------------------------------------------
_REGISTERED: dict[str, dict] = {}
_BUILDERS: dict[str, tuple[Callable[..., Any], str]] = {}
_BUILDER_SOURCES: dict[str, list[dict]] = {}
_USAGE: dict[str, str] = {}


def shipped() -> dict:
    """The package's own `assets.json`, as written."""
    return json.loads(Path(__file__).with_name("assets.json").read_text())


def _pin(pin: dict, *, where: str) -> dict:
    if not isinstance(pin, dict):
        raise ReleaseError(f"{where}: a pin is a mapping of {', '.join(PIN_KEYS)}", "invalid")
    extra = set(pin) - set(PIN_KEYS)
    if extra:
        raise ReleaseError(f"{where}: unknown pin keys {sorted(extra)}", "invalid", f"a pin has {', '.join(PIN_KEYS)}")
    sha = pin.get("sha256")
    if sha is not None and not (isinstance(sha, str) and SHA256.match(sha)):
        raise ReleaseError(f"{where}: sha256 must be 64 lower-case hex digits", "invalid")
    size = pin.get("bytes")
    if size is not None and (not isinstance(size, int) or isinstance(size, bool) or size <= 0):
        raise ReleaseError(f"{where}: bytes must be a positive integer", "invalid")
    return {k: pin.get(k) for k in PIN_KEYS}


def register_asset(name: str, pin: dict) -> None:
    """Add or replace the pin of asset `name` (`file`, `url`, `sha256`, `bytes`): a package that ships its own asset
    (ERCOT's, say) calls this from its plug-in module. A registered pin wins over `assets.json`'s, key by key."""
    _REGISTERED[check_name(name)] = {k: v for k, v in _pin(pin, where=f"register_asset({name!r})").items() if k in pin}


def register_builder(name: str, fn: Callable[..., Any], *, path: str = "core", sources=None,
                     usage: str | None = None) -> None:
    """Register the builder of asset `name`: `fn(*, source: Path, inputs, out: Path, log)` writes a build folder at
    `out` holding `<path>/case.npz` and `case.json`, and a `report.json` whose `"enriched"` list is empty. `sources`
    lists what the build reads, each `{"id", "name", "licence", "attribution", "url"}` (and optionally `use`, `vintage`
    and `published`); the build's `report.json` may list them instead, under `"sources"`. The packer refuses an asset
    whose build names no sources, so no credit a source requires is left out. `usage` is what `markets build <name>`
    takes after the name (`--source <...> [--inputs <...>]`), which the refusals and hints quote (`build_command`)."""
    if not callable(fn):
        raise ReleaseError(f"register_builder({name!r}): the builder is not callable", "invalid")
    if usage is not None and (not isinstance(usage, str) or not usage.strip()):
        raise ReleaseError(f"register_builder({name!r}): usage must be text", "invalid")
    checked = check_sources(sources, where=f"register_builder({name!r})") if sources is not None else None
    _BUILDERS[check_name(name)] = (fn, path)
    if checked is not None:
        _BUILDER_SOURCES[name] = checked
    else:
        _BUILDER_SOURCES.pop(name, None)
    if usage is not None:
        _USAGE[name] = usage.strip()
    else:
        _USAGE.pop(name, None)


def builder_sources(name: str) -> list[dict] | None:
    """The sources a registered builder declared, or None."""
    s = _BUILDER_SOURCES.get(name)
    return [dict(x) for x in s] if s else None


def builder(name: str) -> tuple[Callable[..., Any], str] | None:
    return _BUILDERS.get(name)


def builder_path(build: str) -> str:
    """The case folder inside a registered builder's output (`core` when none is registered)."""
    b = _BUILDERS.get(build)
    return b[1] if b else "core"


def pins() -> dict[str, dict]:
    """Every asset's pin, `{name: {"file", "url", "sha256", "bytes"}}`: `assets.json` with the `register_asset` entries
    merged over it. `url` is the pin's own, else `base_url` joined with `file`, else None."""
    doc = shipped()
    base = doc.get("base_url")
    out: dict[str, dict] = {}
    for name in dict.fromkeys([*doc.get("assets", {}), *_REGISTERED]):
        pin = {**_pin(doc.get("assets", {}).get(name, {}), where=f"assets.json {name}"), **_REGISTERED.get(name, {})}
        if not pin.get("url") and base and pin.get("file"):
            pin["url"] = base.rstrip("/") + "/" + pin["file"]
        out[name] = pin
    return out


def release_label() -> str | None:
    """The release `assets.json` pins (None before the first)."""
    return shipped().get("release")


def status() -> list[dict]:
    """One row per asset: whether it is released (pinned by sha256) and whether it is unpacked here, and from which
    release."""
    rows = []
    for name, pin in pins().items():
        info = asset_info(name) or {}
        rows.append({"asset": name, "released": pin.get("sha256") is not None, "file": pin.get("file"),
                     "installed": bool(info), "release": info.get("release"), "built": info.get("built"),
                     "dir": str(asset_dir(name)) if info else None, "cases": info.get("cases", {})})
    return rows
