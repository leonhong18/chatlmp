"""Run the match from saved public files: `python -m chatlmp_nyiso.nodes --inputs inputs.json --out <folder>`.

`inputs.json` names every file (no default, no fetching):

    {"generators": ..., "transmission": ..., "priced": ..., "zones": ...,        # P-19, P-66, P-2B and P-2A of one day
     "day": "2026-11-05",
     "gold_book": ..., "counties": ..., "eia860": ...,                           # text of the Gold Book; gazetteer zip; EIA-860 zip
     "dam_constraints": ..., "rt_constraints": ..., "appendix": ...,             # station pairs (optional)
     "slice": ..., "core": ..., "decisions": ..., "footprint": ..., "gpkg": ...}  # the network

`--install` also copies the registry to `$CHATLMP_DATA/nyiso/nodes` (`files.data_home()`, outside the release's asset
folder), where `markets.nodes` reads it. Curated
decisions, when there are any, come from `--curation <folder>` (its `decisions.csv`, the shared store's format).
"""
from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path

from chatlmp_markets.nodes.curation import CurationStore

from .. import data
from . import match as M
from . import network, output, sources


def read_inputs(cfg: dict) -> M.Inputs:
    """The saved files through the package's adapters."""
    p = {k: Path(v) for k, v in cfg.items() if k != "day"}
    pts = sources.points(p["generators"], p["transmission"])
    known = {q.ptid for q in pts}
    edges: list[tuple[str, str, float, str]] = []
    if "dam_constraints" in p:
        edges += M.edges_from_constraints(data.parse("dam-constraints", p["dam_constraints"]).records)
    if "rt_constraints" in p:
        edges += M.edges_from_constraints(data.parse("rt-constraints", p["rt_constraints"]).records)
    if "appendix" in p:
        edges += M.edges_from_appendix(p["appendix"])
    return M.Inputs(pts, sources.priced(p["priced"]), sources.gold_book(p["gold_book"]), sources.counties(p["counties"]),
                    sources.eia860(p["eia860"], known, {q.name.upper(): q.ptid for q in pts}), edges, cfg["day"],
                    sources.records(p["generators"], p["transmission"]))


def zones_of(path: Path) -> list[dict]:
    seen: dict[str, dict] = {}
    for r in data.parse("dam-lbmp-zone", path).records:
        seen.setdefault(r.name, {"name": r.name, "ptid": r.ptid, "source": Path(path).name})
    return sorted(seen.values(), key=lambda z: z["name"])


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m chatlmp_nyiso.nodes", description="Match NYISO's pricing nodes to the rebuilt network.")
    ap.add_argument("--inputs", required=True, type=Path, help="JSON naming every input file")
    ap.add_argument("--out", required=True, type=Path, help="folder for the match table, queue, coverage and registry")
    ap.add_argument("--curation", type=Path, help="a curation folder holding decisions.csv (curated beats automatic)")
    ap.add_argument("--install", action="store_true", help="also copy the registry to $CHATLMP_DATA/nyiso/nodes")
    a = ap.parse_args(argv)
    cfg = json.loads(a.inputs.read_text())
    sources.refuse_masked(*(Path(v) for k, v in cfg.items() if k != "day"))  # every input, before any is read
    net = network.load(Path(cfg["slice"]), Path(cfg["core"]), Path(cfg["decisions"]), Path(cfg["footprint"]), Path(cfg["gpkg"]))
    inputs = read_inputs(cfg)
    curated = CurationStore(a.curation).decisions() if a.curation else {}
    outcome = M.run(inputs, net, curated=curated)
    t = output.tables(outcome, net, outcome["would"], inputs.day)
    nodes, aggregates = output.registry_rows(outcome, inputs.day, f"P-19 and P-66 of {inputs.day}", zones_of(Path(cfg["zones"])))
    output.write(a.out, t, nodes=nodes, aggregates=aggregates)
    print(json.dumps({"out": str(a.out), "points": t.coverage["points"], "gate": t.coverage["gate"].get("why"),
                      "placed": len(outcome["result"].placed) + len(outcome["tx_result"].placed), "would_pass": len(outcome["would"]),
                      "queue": len(t.queue)}, indent=1))
    if a.install:
        from ..files import data_home

        target = data_home() / "nodes"
        target.mkdir(parents=True, exist_ok=True)
        for f in ("nodes.csv", "aggregates.csv"):
            shutil.copy2(a.out / "registry" / f, target / f)
        print(f"registry installed in {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
