"""`python -m chatlmp_market_ercot inputs|outline|build|verify`: list the inputs, make the Texas outline, build the
public ERCOT case, measure it. A failure prints one JSON error with what to do about it, never a traceback."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def _error(code: str, message: str, fix: str) -> int:
    print(json.dumps({"error": {"code": code, "message": message, "fix": fix}}, indent=1))
    return 2 if code == "invalid" else 4 if code == "missing" else 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m chatlmp_market_ercot")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("inputs", help="list the inputs, which are missing, and how to get each")
    o = sub.add_parser("outline", help="write the Census Texas outline (texas.wkb) into the extract folder")
    o.add_argument("states", type=Path, help="the Census cartographic boundary file of the states, "
                                             "cb_2025_us_state_500k.zip (census.gov)")
    o.add_argument("--extract", type=Path, default=None, help="the extract folder (default: this package's)")
    b = sub.add_parser("build", help="build the case from the public inputs (docs/markets/ercot.md)")
    b.add_argument("--source", type=Path, default=None,
                   help="your OpenStreetMap file (.osm.pbf covering -107,25.5,-93,36.6 lon/lat, or a .gpkg with the "
                        "power layers): cut ERCOT's extract from it first")
    b.add_argument("--hour", default=None, help="local hour ending, YYYY-MM-DDTHH (default: build.DEFAULT_HOUR)")
    b.add_argument("--extract", type=Path, default=None, help="the OSM extract folder (default: this package's)")
    b.add_argument("--out", type=Path, default=None, help="the build folder (default: $CHATLMP_DATA/market-ercot)")
    v = sub.add_parser("verify", help="measure the case ercot-osm opens and write its verification.json to "
                                      "<data>/markets/verification/ercot.json")
    v.add_argument("--out", type=Path, default=None, help="the case folder (default: the one ercot-osm opens)")
    v.add_argument("--extract", type=Path, default=None,
                   help="the OSM extract it was built from, for N1, N3 and N4 (default: the one recorded in the case's "
                        "build report, found beside the build, in `markets build ercot`'s build folder or in this "
                        "package's folder)")
    v.add_argument("--prices", type=Path, nargs="+", default=None,
                   help="your own downloaded ERCOT price reports (NP4-190-CD csv/zip or NP4-180-ER xlsx): runs P1 here")
    v.add_argument("--write", type=Path, default=None,
                   help="where to write the document (default: <data>/markets/verification/ercot.json, outside every "
                        "release asset, where the case notice reads it; ercot-local.json with --prices)")
    a = ap.parse_args(argv)
    from . import paths

    if a.cmd == "inputs":
        from .case import default_dir

        missing = paths.check(paths.EXTRACT)
        print(json.dumps({"folder": str(paths.OUT), "missing": missing, "optional": paths.check_optional(),
                          "ercot_osm_opens": str(default_dir())}, indent=1))
        return 1 if missing else 0
    if a.cmd == "outline":
        from .outline import write

        try:
            print(json.dumps(write(a.states, (a.extract or paths.EXTRACT) / "texas.wkb"), indent=1))
        except (FileNotFoundError, ValueError) as e:
            return _error("invalid", str(e), "pass the Census states file, cb_2025_us_state_500k.zip, as downloaded "
                                             "from census.gov")
        return 0
    if a.cmd == "build":
        from .build import DEFAULT_HOUR, build

        if a.source is not None and a.extract is not None:
            return _error("invalid", "--source and --extract both given", "give --source to cut a new extract, or "
                          "--extract to build from one you already have")
        try:
            if a.source is not None:
                from .release import _texas, extract

                root = a.out or paths.OUT
                ext = root / "extract"
                if not (ext / "texas.wkb").is_file() and not (paths.EXTRACT / "texas.wkb").is_file():
                    return _error("missing", f"the Texas outline is missing ({paths.EXTRACT / 'texas.wkb'})",
                                  "make it first: `python -m chatlmp_market_ercot outline <cb_2025_us_state_500k.zip>` "
                                  "(the Census Bureau's states file, census.gov), then build again")
                extract(a.source, root, log=print)
                if not (ext / "texas.wkb").is_file():
                    (ext / "texas.wkb").write_bytes(_texas(None).read_bytes())
            else:
                ext = a.extract
            build(out=a.out, extract=ext, hour=a.hour or DEFAULT_HOUR)
            print(_opens(Path(a.out) if a.out else paths.OUT))
        except FileNotFoundError as e:
            return _error("missing", str(e), "`python -m chatlmp_market_ercot inputs` lists each input, where it "
                                             "goes and where to get it (docs/markets/ercot.md)")
        except ValueError as e:
            return _error("invalid", str(e), "docs/markets/ercot.md, 'Build it'")
        except Exception as e:  # noqa: BLE001: a release refusal carries its own fix
            fix = getattr(e, "fix", None)
            if fix is None:
                raise
            return _error(getattr(e, "kind", "invalid"), str(e), fix)
        return 0
    from .verify import DocumentError, verify

    gone = [p.name for p in a.prices or () if not p.is_file()]
    if gone:  # before anything is solved, and never blamed on the case
        return _error("missing", f"--prices: no such file: {', '.join(gone)}",
                      "pass the ERCOT price reports you downloaded (DAM Settlement Point Prices, NP4-190-CD, csv or "
                      "zip; or the yearly NP4-180-ER workbook), each by its path")
    try:
        rep = verify(out=a.out, extract=a.extract, prices=a.prices, write_to=a.write)
    except FileNotFoundError as e:
        return _error("missing", str(e), "build the case first (`python -m chatlmp_market_ercot build`), or name its "
                                         "folder with --out")
    except DocumentError as e:  # not the user's files: the verifier wrote a document the shared schema refuses
        return _error("internal", str(e), "a fault in this package's verifier, not in your files: report it with this "
                                          "message (no verification.json was written)")
    except ValueError as e:
        if a.prices:
            fix = ("check the files given to --prices: ERCOT's DAM Settlement Point Prices (NP4-190-CD, csv or zip) or "
                   "the yearly NP4-180-ER workbook")
        else:
            fix = "rebuild the case (`python -m chatlmp_market_ercot build`) and verify again (docs/markets/ercot.md)"
        return _error("invalid", str(e), fix)
    if not rep["publishable"]:  # verify() has printed the summary and the path
        print("the document holds a price comparison: it stays on this machine (publishable: false), and no case "
              "notice quotes it")
    return 0


def _opens(built: Path) -> str:
    """After a build: which folder `ercot-osm` opens now, and, when it is not the one just built, why and how to open
    or measure the build."""
    from . import paths
    from .case import default_dir

    opens = default_dir()
    if opens.resolve() == built.resolve():
        return f"ercot-osm opens this build ({opens})"
    return (f"note: ercot-osm opens {opens}, not this build: it opens whichever of an installed release asset and "
            f"this package's own build ({paths.OUT}) was written last. Measure this build with `python -m "
            f"chatlmp_market_ercot verify --out {built}`")


if __name__ == "__main__":
    sys.exit(main())
