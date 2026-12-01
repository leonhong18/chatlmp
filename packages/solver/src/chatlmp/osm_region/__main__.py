"""Build a region from an OpenStreetMap source.

    uv run python -P -m chatlmp.osm_region build REGION.yaml --source FILE.gpkg --out DIR [--refresh]

`FILE` is a GeoPackage of OSM power layers or an OSM extract (`.osm.pbf`); see docs/osm-region.md. `DIR` gets `extract/`
(the snapshot it re-reads unless `--refresh`), `case.npz`, `case.json` and `report.json`.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .case import dc_check, to_case, write_case
from .network import build_network
from .region import load_config
from .source import extract, open_source


def build(config: Path, source: Path, out: Path, refresh: bool = False, log=print) -> dict:
    cfg = load_config(config)
    log(f"{cfg.name}: extract …")
    ext = extract(open_source(source), cfg, out=out, refresh=refresh, log=log)
    log("network …")
    net = build_network(ext, cfg, log=log)
    case = to_case(net, cfg, ext)
    write_case(case, out)
    report = {"name": cfg.name, **case.meta["report"], "dc": dc_check(case), "caveats": case.meta["caveats"]}
    (out / "report.json").write_text(json.dumps(report, indent=1, default=str))
    log(json.dumps({k: report[k] for k in ("summary", "dc")}, indent=1))
    return report


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="python -m chatlmp.osm_region", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="build a region and solve a DC power flow on it")
    b.add_argument("config", type=Path, help="the region's YAML config")
    b.add_argument("--source", type=Path, required=True, help="a GeoPackage of OSM power layers, or an .osm.pbf extract")
    b.add_argument("--out", type=Path, required=True, help="the output directory")
    b.add_argument("--refresh", action="store_true", help="read the source again even if a snapshot exists")
    a = ap.parse_args(argv)
    build(a.config, a.source, a.out, a.refresh)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
