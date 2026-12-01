"""An invented network release for PJM's cases: a tiny four-bus case written with the core's `write_case` as
`<data>/markets/pjm/cases/pjm/` (the DC slice) and `cases/pjm-ac/` (physical branches only), with an `asset.json` in the
release's format. Every bus, name, position and number is invented; nothing is a PJM or OpenStreetMap figure."""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np

CASE_FOLDERS = {"pjm-osm": "cases/pjm", "pjm-ac-osm": "cases/pjm-ac"}


def invented_case(case_id: str):
    from chatlmp.model.case import Case

    bus = np.array([
        # id type Pd Qd Gs Bs area Vm Va kV zone Vmax Vmin
        [1, 3, 40, 10, 0, 0, 1, 1, 0, 230, 1, 1.1, 0.9],
        [2, 1, 60, 15, 0, 0, 1, 1, 0, 230, 1, 1.1, 0.9],
        [3, 1, 50, 10, 0, 0, 1, 1, 0, 138, 1, 1.1, 0.9],
        [4, 2, 0, 0, 0, 0, 1, 1, 0, 138, 1, 1.1, 0.9],
    ], dtype=float)
    gen = np.zeros((2, 21))
    gen[:, [0, 7, 8, 3, 4, 5, 6]] = [[1, 1, 300, 150, -90, 1, 300], [4, 1, 120, 60, -36, 1, 120]]
    branch = np.zeros((4, 13))
    for k, (f, t) in enumerate([(1, 2), (2, 3), (1, 3), (3, 4)]):
        branch[k, :] = [f, t, 0.002, 0.02, 0.02, 500, 500, 500, 0, 0, 1, -360, 360]
    return Case(id=case_id, name="invented four-bus case", base_mva=100.0, bus=bus, gen=gen, branch=branch,
                gencost=np.array([[2, 0, 0, 3, 0.01, 20.0, 0.0], [2, 0, 0, 3, 0.0, 1.0, 0.0]]), bus_names=["ALDER 230", "BIRCH 230", "CEDAR 138", "DUNE 138"],
                bus_lat=np.array([40.0, 40.05, 40.1, 40.15]), bus_lon=np.array([-76.0, -75.95, -75.9, -75.85]),
                geo=True, bus_sub=np.arange(4), sub_names={i: f"Invented {i}" for i in range(4)},
                area_names={1: "PJM"}, branch_kind=np.array(["line"] * 4, dtype=object),
                branch_ckt=["1"] * 4, gen_fuel=["gas", "wind"], meta={"caveats": ["INVENTED"]})


def write_asset(data: Path, verification: str | None = None) -> Path:
    """The invented asset under `<data>/markets/pjm`; `verification` writes a `verification.json` at the asset's top,
    where the packer puts it."""
    from chatlmp.osm_region.case import write_case

    root = Path(data) / "markets" / "pjm"
    for cid, rel in CASE_FOLDERS.items():
        write_case(invented_case(cid), root / rel)
    if verification is not None:
        (root / "verification.json").write_text(json.dumps({"summary": verification}))
    (root / "asset.json").write_text(json.dumps({
        "format": 1, "asset": "pjm", "release": "2026.11.30", "built": "2026-11-30", "licence": "ODbL-1.0",
        "cases": CASE_FOLDERS, "osm_extract": "2026-10-08", "sources": [],
        "notice": "INVENTED test asset: not a reconstruction of anything."}))
    return root
