"""`python -m chatlmp_markets.release {fetch,build,pack,status}`: the release functions before a plug-in registers
`chatlmp markets fetch|build`.

    python -m chatlmp_markets.release status
    python -m chatlmp_markets.release fetch pjm [--url URL --sha256 HEX]
    python -m chatlmp_markets.release build caiso --source power.gpkg --inputs west.yaml [--osm-extract 2026-10-08]
    python -m chatlmp_markets.release pack --build east=OUT_EAST --build west=OUT_WEST --out DIST [--release 2026.12.01]
        [--osm-extract 2026-10-08] [--verification ercot=FILE] [--no-committed-verification]
        [--vintage noaa-tiger=2025] [--published eia-860=YYYY-MM-DD (or YYYY-MM, or YYYY)]

`pack --build DIR` (no `KIND=`) takes a folder holding `east/`, `west/` and `ercot/` build folders. Each market asset
gets the market's committed `verification.json` when it measured the builds packed (`--no-committed-verification`
leaves them out; `--verification` gives another). A release credits EIA with the publication date EIA asks for, so
`pack` refuses an EIA source without its `--published` date. Each command first loads the installed plug-ins, as
`chatlmp` does (`CHATLMP_PLUGINS=` empty loads none), so a package that ships its own asset (ERCOT's) has registered its
builder, its sources and its pin. Each command prints its result as JSON; a refusal prints the reason and what to do,
and exits non-zero.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path

from . import LAYOUT, ReleaseError, build, fetch, pack, status
from .builder import BUILDS, parse_inputs

EXIT = {"invalid": 2, "unknown": 3, "missing": 3, "unreleased": 4, "download": 4, "checksum": 4, "unsafe": 4,
        "enriched": 8}


def _builds(items: list[str]) -> dict[str, Path]:
    out: dict[str, Path] = {}
    for item in items:
        kind, sep, path = item.partition("=")
        if sep and kind in BUILDS:
            out[kind] = Path(path).expanduser()
        elif not sep:
            base = Path(item).expanduser()
            out.update({b: base / b for b in sorted(BUILDS) if (base / b).is_dir()})
        else:
            raise ReleaseError(f"--build {item}: KIND must be one of {', '.join(sorted(BUILDS))}", "invalid")
    return out


def _verifications(items: list[str]) -> dict[str, Path]:
    out: dict[str, Path] = {}
    for item in items:
        asset, sep, path = item.partition("=")
        if not sep or asset not in LAYOUT or not path:
            raise ReleaseError(f"--verification {item}: give ASSET=FILE with ASSET one of {', '.join(LAYOUT)}", "invalid")
        out[asset] = Path(path).expanduser()
    return out


def _pairs(flag: str, items: list[str]) -> dict[str, str]:
    """`--vintage` / `--published` items: SOURCE=VALUE, SOURCE a source id the packed builds read."""
    out: dict[str, str] = {}
    for item in items:
        sid, sep, value = item.partition("=")
        if not sep or not sid or not value:
            raise ReleaseError(f"--{flag} {item}: give SOURCE=VALUE (a source id from asset.json's sources)", "invalid")
        out[sid] = value
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m chatlmp_markets.release", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status", help="every asset: released or not, unpacked here or not")
    f = sub.add_parser("fetch", help="download an asset, check its sha256 and unpack it")
    f.add_argument("asset", help=f"one of {', '.join(LAYOUT)}")
    f.add_argument("--url", help="download from this URL (http, https or file) instead of the pinned one")
    f.add_argument("--sha256", help="check against this sha256 instead of the pinned one")
    f.add_argument("--timeout", type=float, default=60, help="seconds to wait for the server")
    b = sub.add_parser("build", help="build an asset from your own OpenStreetMap file and unpack it")
    b.add_argument("asset", help=f"one of {', '.join(LAYOUT)}")
    b.add_argument("--source", required=True, help="your OpenStreetMap GeoPackage (the file the builders read)")
    b.add_argument("--inputs", action="append", default=[], help="the builders' inputs YAML, or BUILD=YAML per build "
                                                                 "(repeatable)")
    b.add_argument("--release", help="the label written into asset.json (default: local-<date>)")
    b.add_argument("--osm-extract", help="the OpenStreetMap extract's date (YYYY-MM-DD), recorded in asset.json and the "
                                         "cases' terms when the build does not record it")
    p = sub.add_parser("pack", help="write release assets and pins.json from build folders")
    p.add_argument("--build", action="append", required=True, help="KIND=DIR (east, west, ercot), or a DIR holding "
                                                                   "those folders (repeatable)")
    p.add_argument("--out", required=True, type=Path, help="where the assets and pins.json go")
    p.add_argument("--release", default=dt.datetime.now(dt.timezone.utc).strftime("%Y.%m.%d"),
                   help="the release label (default: today, YYYY.MM.DD)")
    p.add_argument("--asset", action="append", help="pack only this asset (repeatable; default: every asset)")
    p.add_argument("--osm-extract", help="the OpenStreetMap extract's date, written into asset.json when a build's "
                                         "report does not record the date")
    p.add_argument("--verification", action="append", default=[], help="ASSET=FILE: a publishable verification.json "
                                                                        "to pack at that asset's top, measured on the "
                                                                        "builds packed (repeatable)")
    p.add_argument("--no-committed-verification", action="store_true",
                   help="pack no market's committed verification.json (by default each is packed when it measured "
                        "the builds packed)")
    p.add_argument("--vintage", action="append", default=[], help="SOURCE=VALUE: a source's vintage where the build's "
                                                                  "report cannot give it, e.g. noaa-tiger=2025")
    p.add_argument("--published", action="append", default=[], help="SOURCE=YYYY-MM-DD: the date a source published "
                                                                    "the data read (EIA asks its credit to give it), "
                                                                    "or YYYY-MM or YYYY when only the month or the year "
                                                                    "is on record, e.g. eia-860=<date> (repeatable)")
    a = ap.parse_args(argv)
    from chatlmp import plugins

    try:
        plugins.loaded()  # a package's registered asset (its builder, sources and pin): ERCOT's, for one
    except plugins.PluginError as e:
        print(f"error: {e.message}", file=sys.stderr)
        print(f"fix: {e.fix}", file=sys.stderr)
        return 1
    try:
        if a.cmd == "status":
            result = status()
        elif a.cmd == "fetch":
            result = fetch(a.asset, url=a.url, sha256=a.sha256, timeout=a.timeout)
        elif a.cmd == "build":
            result = build(a.asset, source=a.source, inputs=parse_inputs(a.inputs), release=a.release,
                           osm_extract=a.osm_extract, log=lambda *s, **k: print(*s, file=sys.stderr, flush=True))
        else:
            result = pack(_builds(a.build), a.out, release=a.release, assets=a.asset, osm_extract=a.osm_extract,
                          verification=_verifications(a.verification), committed=not a.no_committed_verification,
                          vintages=_pairs("vintage", a.vintage), published=_pairs("published", a.published),
                          dated=True)
    except ReleaseError as e:
        print(f"error: {e}", file=sys.stderr)
        if e.fix:
            print(f"fix: {e.fix}", file=sys.stderr)
        return EXIT.get(e.kind, 1)
    print(json.dumps(result, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
