"""Build an asset locally from the user's own OpenStreetMap file, pack it as a release would, and unpack it in place.

The East and West builds are the network package's (`east_build.run`, `west.build.build`); any other build is the
one its package registered (`register_builder`). Every build here runs with no enrichment: what lands in
`data_root()/<name>` is exactly what a release asset of the same inputs would hold.
"""
from __future__ import annotations

import dataclasses
import datetime as dt
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Callable

from .layout import LAYOUT, ReleaseError, build_command, builder, check_name, data_root
from .packer import FULL_DATE, pack
from .unpack import install

PathLike = str | Path
BUILDS = frozenset(p.build for parts in LAYOUT.values() for p in parts)  # east, west, ercot


def parse_inputs(items: list[str] | None) -> Any:
    """The command line's `--inputs`: one FILE for every build, or BUILD=FILE items (`east=a.yaml west=b.yaml`)."""
    items = [i for i in items or [] if i]
    if not items:
        return None
    pairs = [i.split("=", 1) for i in items]
    if len(items) == 1 and (len(pairs[0]) == 1 or pairs[0][0] not in BUILDS):
        return items[0]
    bad = [i for i, p in zip(items, pairs) if len(p) != 2 or p[0] not in BUILDS]
    if bad:
        raise ReleaseError(f"--inputs {' '.join(bad)}: give one FILE, or BUILD=FILE with BUILD one of "
                           f"{', '.join(sorted(BUILDS))}", "invalid")
    return {k: v for k, v in pairs}


def _per_build(inputs: Any) -> bool:
    """Whether `inputs` is `{build: file}` per build (as `parse_inputs` gives BUILD=FILE items), not one inputs object."""
    return isinstance(inputs, Mapping) and bool(inputs) and set(inputs) <= BUILDS


def check_inputs_for(name: str, inputs: Any) -> None:
    """Refuses per-build inputs (`{build: file}`) naming a build that asset `name` does not run: it would be ignored, and
    the build would go on without the file meant for it."""
    if not _per_build(inputs):
        return
    own = list(dict.fromkeys(p.build for p in LAYOUT[name]))
    wrong = [b for b in inputs if b not in own]
    if wrong:
        raise ReleaseError(f"--inputs {', '.join(f'{b}=...' for b in wrong)}: the {name} asset runs the "
                           f"{' and '.join(own)} build{'s' if len(own) > 1 else ''} only, so it would never be read",
                           "invalid", f"`{build_command(name)}`")


def _inputs_for(inputs: Any, build: str) -> Any:
    """`inputs` as one build reads it: a file or a loaded object for every build, or `{build: file}` per build."""
    if _per_build(inputs):
        return inputs.get(build)
    return inputs


def _with_source(loaded: Any, source: Path) -> Any:
    """The loaded inputs with `gpkg` set to the user's file."""
    if dataclasses.is_dataclass(loaded) and not isinstance(loaded, type):
        return dataclasses.replace(loaded, gpkg=str(source))
    if isinstance(loaded, Mapping):
        return {**loaded, "gpkg": str(source)}
    raise ReleaseError(f"inputs of type {type(loaded).__name__}: expected a file, a mapping or the builder's inputs",
                       "invalid")


def _east(inputs: Any, source: Path, out: Path, log: Callable) -> None:
    from chatlmp_markets.network import east_build as E

    loaded = E.load_inputs(inputs) if isinstance(inputs, (str, Path)) else inputs
    E.run(_with_source(loaded, source), out, enrich=None, log=log)


def _west(inputs: Any, source: Path, out: Path, log: Callable) -> None:
    # the module, not the package's re-exported `build` function of the same name
    from chatlmp_markets.network.west.build import build as west_build, load_inputs

    loaded = load_inputs(inputs) if isinstance(inputs, (str, Path)) else inputs
    west_build(_with_source(loaded, source), out, enrich=None, log=log)


BUILTIN = {"east": _east, "west": _west}
# What the East and West builds read from the GeoPackage beyond the core's reader: the layers, and the two columns only
# the GeoPackage's processing writes (OpenStreetMap's ref:EIA tag on plants as `ref_eia`; the country of each station)
GPKG_LAYERS = ("power_line", "power_substation_polygon", "power_substation_point", "power_plant")
GPKG_COLUMNS = {"power_plant": ("ref_eia",), "power_substation_polygon": ("country",), "power_substation_point": ("country",)}
NO_PBF = ("the East and West builds read a GeoPackage of OpenStreetMap's power layers made by Open Infrastructure Map's "
          "imposm mapping and SQL from a Geofabrik extract; that processing is not part of this repository, so a "
          "release asset cannot yet be built from a public .osm.pbf with this repository alone")


def check_geopackage(src: Path, *, columns: bool = True) -> None:
    """Refuses a `--source` the East and West builds cannot read, saying why: not a GeoPackage, or one without the
    layers they need (`GPKG_LAYERS`) or, with `columns` (the East build), the columns (`GPKG_COLUMNS`)."""
    import sqlite3

    if src.suffix.lower() != ".gpkg":
        raise ReleaseError(f"--source {src.name}: not a GeoPackage (.gpkg)", "invalid", NO_PBF)
    try:
        con = sqlite3.connect(f"file:{src}?mode=ro&immutable=1", uri=True)
        try:
            have = {t: {r[1] for r in con.execute(f'PRAGMA table_info("{t}")')} for t in GPKG_LAYERS}
        finally:
            con.close()
    except sqlite3.Error as e:
        raise ReleaseError(f"--source {src.name}: cannot be read as a GeoPackage: {e}", "invalid", NO_PBF) from None
    missing = [t for t in GPKG_LAYERS if not have[t]]
    if columns:
        missing += [f"{t}.{c}" for t, cols in GPKG_COLUMNS.items() for c in cols if have[t] and c not in have[t]]
    if missing:
        raise ReleaseError(f"--source {src.name}: the GeoPackage lacks {', '.join(missing)}", "invalid", NO_PBF)


def build(name: str, *, source: PathLike, inputs: Any = None, enrich: Any = None, release: str | None = None,
          osm_extract: str | None = None, log: Callable = print) -> dict:
    """Build asset `name` from `source` (the OpenStreetMap GeoPackage the builders read) and `inputs` (the builders'
    inputs file, or `{"east": FILE, "west": FILE}`, only for builds the asset runs), under
    `data_root()/.build-<name>/`; pack it (refused unless the build says it was not enriched) and unpack it into
    `data_root()/<name>`. `osm_extract` is the OpenStreetMap extract's date (YYYY-MM-DD), recorded in `asset.json` and
    each case's terms when the build's report does not give one. `enrich` is refused: an enriched build is a local
    one, run with the network builder itself, never installed as a release asset."""
    check_name(name)
    if enrich is not None:
        raise ReleaseError("an enriched build is never packed or installed as a release asset", "enriched",
                           "run the network builder itself (`python -m chatlmp_markets.network.west build --enrich` "
                           "or the East build) for a local enriched build")
    if name not in LAYOUT:
        raise ReleaseError(f"no asset {name!r} to build", "unknown", f"the assets: {', '.join(LAYOUT)}")
    if osm_extract is not None and not FULL_DATE.match(str(osm_extract)):
        raise ReleaseError(f"--osm-extract {osm_extract}: the extract's date is YYYY-MM-DD", "invalid")
    check_inputs_for(name, inputs)
    src = Path(source).expanduser()
    if not src.is_file():
        raise ReleaseError(f"--source {source}: no such file", "missing",
                           "the OpenStreetMap GeoPackage the builders read (docs/markets/data.md)")
    builtin = {p.build for p in LAYOUT[name] if p.build in BUILTIN and builder(p.build) is None}
    if builtin:
        check_geopackage(src, columns="east" in builtin)
    work = data_root() / f".build-{name}"
    builds: dict[str, Path] = {}
    for b in dict.fromkeys(p.build for p in LAYOUT[name]):
        out = work / b
        out.mkdir(parents=True, exist_ok=True)
        inp = _inputs_for(inputs, b)
        registered = builder(b)
        if registered is not None:
            registered[0](source=src, inputs=inp, out=out, log=log)
        elif b in BUILTIN:
            if inp is None:
                raise ReleaseError(f"the {b} build needs --inputs (a YAML naming its public inputs)", "invalid",
                                   f"`{build_command(name)}` (docs/markets/data.md, \"Building it yourself\")")
            BUILTIN[b](inp, src, out, log)
        else:
            raise ReleaseError(f"no builder for {b!r}: its package registers one when it loads", "unknown",
                               f"install the package that ships the {b} asset")
        builds[b] = out
    label = release or f"local-{dt.datetime.now(dt.timezone.utc).date().isoformat()}"
    rel = work / "release"
    pins = pack(builds, rel, release=label, assets=[name], osm_extract=osm_extract)
    if name not in pins["assets"]:
        raise ReleaseError(f"asset {name!r} was not packed: {pins['skipped'].get(name)}", "missing")
    archive = rel / pins["assets"][name]["file"]
    try:
        final = install(archive, name)
    finally:
        archive.unlink(missing_ok=True)
    return {"asset": name, "dir": str(final), "release": label, "build_dir": str(work),
            "sha256": pins["assets"][name]["sha256"], "bytes": pins["assets"][name]["bytes"],
            "cases": {p.case: str(final / "cases" / p.folder) for p in LAYOUT[name]},
            "osm_extract": (json.loads((final / "asset.json").read_text()).get("osm_extract")),
            "verification": pins.get("verification", {}).get(name, "none committed for this asset")}
