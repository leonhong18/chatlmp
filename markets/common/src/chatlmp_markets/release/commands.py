"""`markets fetch` and `markets build` as core ops, registered when the core imports this module (a plug-in lists it
in `Plugin.commands`). Both write under `$CHATLMP_DATA/markets` (`side_effects`), and neither is an MCP tool: one
reaches the internet, the other runs for hours. The work is `chatlmp_markets.release`'s, loaded when an op runs.
"""
from __future__ import annotations

import time
from pathlib import Path

from pydantic import Field

from chatlmp.agent.errors import AgentError
from chatlmp.agent.ops import Input, Op, Output, register

GROUP = "markets"
ASSET_HELP = "the asset: pjm, miso, spp, nyiso, caiso, ieso, east, west or ercot (`python -m chatlmp_markets.release status`)"
CODES = {"unknown": "not_found", "missing": "not_found", "unreleased": "unavailable", "download": "unavailable",
         "checksum": "unavailable", "unsafe": "unavailable", "enriched": "refused", "invalid": "invalid_input"}


def _agent_error(e) -> AgentError:
    return AgentError(CODES.get(e.kind, "internal"), str(e), e.fix)


class FetchIn(Input):
    id: str = Field(min_length=1, max_length=64, pattern=r"^[a-z0-9][a-z0-9-]*$", description=ASSET_HELP)
    url: str | None = Field(None, max_length=2048, description="download from this URL (http, https or file) instead "
                                                               "of the pinned one")
    sha256: str | None = Field(None, pattern=r"^[0-9a-fA-F]{64}$", description="the archive's sha256, checked instead of "
                                                                               "the pinned one (with --url)")
    timeout: float = Field(60, gt=0, le=3600, description="seconds to wait for the server")


class FetchOut(Output):
    asset: str
    dir: str = Field(description="where the asset is unpacked: $CHATLMP_DATA/markets/<asset>")
    url: str
    sha256: str = Field(description="the checked sha256 of the archive")
    bytes: int
    release: str | None
    cases: dict = Field(description="case id → its folder inside the asset")
    notice: str | None = Field(None, description="the asset's disclaimer")
    attribution: str | None = Field(None, description="the asset's ATTRIBUTION.md: the ODbL terms and every source's "
                                                      "credit")
    next: list[str]


def run_fetch(inp: FetchIn, ctx) -> dict:
    from . import ReleaseError, fetch

    try:
        r = fetch(inp.id, url=inp.url, sha256=inp.sha256, timeout=inp.timeout)
    except ReleaseError as e:
        raise _agent_error(e) from None
    return {**r, "next": _next(r["cases"])}


class BuildIn(Input):
    id: str = Field(min_length=1, max_length=64, pattern=r"^[a-z0-9][a-z0-9-]*$", description=ASSET_HELP)
    source: str = Field(min_length=1, max_length=4096, description="your OpenStreetMap file: a GeoPackage of its power "
                                                                   "layers for the East and West builds "
                                                                   "(docs/markets/data.md); ERCOT's build also takes "
                                                                   "an .osm.pbf")
    inputs: list[str] = Field(default_factory=list, description="the builders' public inputs: one YAML for every build, "
                                                               "or BUILD=YAML per build the asset runs (spp: "
                                                               "east=... and west=...); ERCOT's takes only the Census "
                                                               "Texas outline (texas.wkb), or nothing")
    release: str | None = Field(None, max_length=64, description="the label written into asset.json (default: "
                                                                 "local-<date>)")
    osm_extract: str | None = Field(None, pattern=r"^\d{4}-\d{2}-\d{2}$",
                                    description="the OpenStreetMap extract's date (YYYY-MM-DD), recorded in asset.json "
                                                "and each case's terms when the build does not record one")


class BuildOut(Output):
    asset: str
    dir: str = Field(description="where the asset is unpacked: $CHATLMP_DATA/markets/<asset>")
    release: str
    build_dir: str = Field(description="the build folders, kept for a rebuild (safe to delete)")
    sha256: str
    bytes: int
    cases: dict = Field(description="case id → its folder")
    osm_extract: str | None = Field(None, description="the OpenStreetMap extract's date recorded in the asset (null: "
                                                      "not recorded; pass --osm-extract)")
    verification: str | None = Field(None, description="whether the market's committed verification was packed with "
                                                       "the asset (only when it measured this very build), or why not")
    next: list[str]


def run_build(inp: BuildIn, ctx) -> dict:
    from . import ReleaseError, build
    from .builder import parse_inputs

    try:
        r = build(inp.id, source=inp.source, inputs=parse_inputs(inp.inputs), release=inp.release,
                  osm_extract=inp.osm_extract, log=_progress)
    except ReleaseError as e:
        raise _agent_error(e) from None
    return {**r, "next": _next(r["cases"])}


def _progress(*args, **kw) -> None:
    """The builders' progress lines go to stderr, so the result on stdout stays one JSON document."""
    import sys

    kw.pop("flush", None)
    print(*args, file=sys.stderr, flush=True, **kw)


def _fetch_extra(inp: FetchIn) -> dict:
    """What a fetch depends on beyond its inputs: the folder it unpacks into, the pin it checks against, and the clock
    (every request is its own run: it writes the asset folder, so a stored answer is never the answer)."""
    from .layout import data_root, pins

    try:
        pin = pins().get(inp.id)
    except Exception as e:  # noqa: BLE001 - a broken pin table is the fetch's own refusal, not the hash's
        pin = f"unreadable: {type(e).__name__}"
    return {"root": str(data_root()), "pin": pin, "at": time.time_ns()}


def _build_extra(inp: BuildIn) -> dict:
    """What a build depends on beyond its inputs: the source file and the builders' inputs as they are now, the folder
    it unpacks into, and the clock (every request is its own run, as a fetch)."""
    from .layout import data_root

    return {"root": str(data_root()), "source": _stamp(inp.source),
            "inputs": [_stamp(i.split("=", 1)[-1]) for i in inp.inputs], "at": time.time_ns()}


def _stamp(path) -> list | None:
    """A file's [size, mtime_ns], or None when it is not a readable file."""
    try:
        st = Path(path).expanduser().stat()
    except (OSError, TypeError, ValueError):
        return None
    return [st.st_size, st.st_mtime_ns]


def _next(cases: dict) -> list[str]:
    """What to run next: `doctor`, and a solve on the first case a market package registers. The two cores' cases
    (`east-osm`, `west-osm`) are registered by no package, so they get no solve hint."""
    from chatlmp import brand

    out = [f"{brand.COMMAND} doctor  (the market packages list their cases once the asset is in place)"]
    first = next((c for c in cases if c not in CORE_CASES), None)
    if first:
        out.append(f"{brand.COMMAND} dc --case {first}")
    return out


CORE_CASES = frozenset({"east-osm", "west-osm"})  # the interconnection cores: inputs to a build, not opened as cases

register(Op("markets.fetch", "Download a market network asset (ODbL data built from OpenStreetMap; its sources and "
            "terms are in the asset's ATTRIBUTION.md, unpacked beside it by `chatlmp markets fetch <asset>`) from the "
            "release the markets package pins, check its sha256 and size against the pin, and unpack it into "
            "$CHATLMP_DATA/markets/<asset>; a tampered asset, or one with no pin, is refused (build it instead). It "
            "reaches the internet",
            FetchIn, run_fetch,
            output=FetchOut, group=GROUP, mcp=False, side_effects=True, per_request=True, hash_extra=_fetch_extra,
            examples=["chatlmp markets fetch pjm  # the pinned release's asset: PJM's two cases",
                      "chatlmp markets fetch pjm --url <mirror-url> --sha256 <sha256>  # a mirror's copy (an http, "
                      "https or file URL, so a copy on your own disk works), checked against the checksum the "
                      "release's pins.json gives"],
            next=["chatlmp markets build <asset> --source <your OpenStreetMap file> ...  (instead of a fetch: a case "
                  "that is not in place gives the asset's own build command)",
                  "chatlmp doctor"]))
register(Op("markets.build", "Build a market network asset from your own OpenStreetMap file and the public inputs "
            "(EIA, Census), pack it as a release would (never enriched with ISO files) and unpack it into "
            "$CHATLMP_DATA/markets/<asset>. The East and West builds read a GeoPackage of OpenStreetMap's power layers "
            "(one made by Open Infrastructure Map's processing; its layers and columns are in docs/markets/data.md) "
            "and an inputs YAML each: `chatlmp markets build pjm --source power.gpkg --inputs east.yaml`, and for SPP, "
            "which runs both, `--inputs east=east.yaml --inputs west=west.yaml`. ERCOT's build takes an .osm.pbf or a "
            "GeoPackage and, as --inputs, only the Census Texas outline (docs/markets/ercot.md). The East build needs "
            "about 8 GB of memory", BuildIn, run_build,
            output=BuildOut, group=GROUP, mcp=False, side_effects=True, per_request=True, hash_extra=_build_extra,
            examples=["chatlmp markets build caiso --source power.gpkg --inputs west.yaml --osm-extract 2026-10-08",
                      "chatlmp markets build spp --source power.gpkg --inputs east=east.yaml --inputs west=west.yaml",
                      "chatlmp markets build ercot --source texas.osm.pbf"],
            next=["chatlmp doctor", "chatlmp markets fetch <asset>  (the released asset instead)"]))
