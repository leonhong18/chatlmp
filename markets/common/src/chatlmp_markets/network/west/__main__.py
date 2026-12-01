"""`python -m chatlmp_markets.network.west build --inputs PUBLIC.yaml [--enrich LOCAL.yaml] --out DIR [--refresh]`

`--inputs` names the public inputs (`build.load_inputs`); `--enrich` adds CAISO files the user downloaded, on their own
machine only (`build.load_enrich`: an enriched build is never published). `--out` gets the Western core, its assignment,
ties and slices. What the build derives from OpenStreetMap stays in DIR, never in git."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .build import build, load_enrich, load_inputs


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="python -m chatlmp_markets.network.west", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="build the core, the assignment, the ties and the slices")
    b.add_argument("--inputs", required=True, type=Path, help="a YAML naming the public inputs (gpkg, eia860, eia861, eia930, census_counties, "
                   "optional footprints)")
    b.add_argument("--enrich", type=Path, help="a YAML naming CAISO files you downloaded (caiso_constraints, caiso_nodes): "
                   "local only, never published")
    b.add_argument("--out", required=True, type=Path)
    b.add_argument("--refresh", action="store_true", help="read the OSM source again")
    a = ap.parse_args(argv)
    sources = load_inputs(a.inputs)
    enrich = load_enrich(a.enrich) if a.enrich else None
    r = build(sources, a.out, enrich=enrich, refresh=a.refresh)
    print(json.dumps({"enriched": r["enriched"], "tie_status": r["tie_status"], "assignment": r["assignment"]["by_tier"]}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
