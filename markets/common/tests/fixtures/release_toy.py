"""INVENTED: a release asset `toy` for the shared release cases (`chatlmp_markets.release.cases`), and a plug-in that
registers its two cases. Every bus, name, position and number is made up; nothing is an ISO's, EIA's or OpenStreetMap
figure, and `toy` is no market.

`write_asset(data)` writes `<data>/markets/toy/` as the release lays an asset out (`asset.json` naming each case's
folder, `cases/<folder>/case.npz` and `case.json` written with the core's `write_case`, a `verification.json` at the
asset's top when one is given, where the packer puts it, and a `SYNTHETIC` file at the asset's root): `toy-osm` with
costs, `toy-ac-osm` with none. `PLUGIN` (requires `markets`, as a market package does) registers `CASES`; load it with
`CHATLMP_PLUGINS=chatlmp_markets.plugin,release_toy`.
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np

from chatlmp.plugins import Plugin
from chatlmp_markets.release.cases import built, market_cases

ASSET = "toy"
MARKET = "TOY"
TERMS = "INVENTED terms: OpenStreetMap ODbL and public-domain sources, as a release case's terms read."
FETCH_NOTE = "an invented asset; nothing is downloaded"
CASE_FOLDERS = {"toy-osm": "cases/toy", "toy-ac-osm": "cases/toy-ac"}
SYNTHETIC = "INVENTED test asset for the shared release cases: not a reconstruction of anything.\n"

CASES = market_cases(ASSET, market=MARKET, terms=TERMS, fetch_note=FETCH_NOTE,
                     dc=("TOY · invented release case, DC slice", "An invented four-bus case. Not any ISO's model."),
                     ac=("TOY · invented release case, AC-capable", "An invented four-bus case. Not any ISO's model."))


def invented_case(case_id: str, costs: bool = True):
    """A four-bus invented case (`costs=False`: no gencost, as a release case may come)."""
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
    gencost = np.array([[2, 0, 0, 3, 0.01, 20.0, 0.0], [2, 0, 0, 3, 0.0, 1.0, 0.0]]) if costs else None
    return Case(id=case_id, name="invented four-bus case", base_mva=100.0, bus=bus, gen=gen, branch=branch,
                gencost=gencost, bus_names=["TOY ALDER 230", "TOY BIRCH 230", "TOY CEDAR 138", "TOY DUNE 138"],
                bus_lat=np.array([10.0, 10.05, 10.1, 10.15]), bus_lon=np.array([20.0, 20.05, 20.1, 20.15]),
                geo=True, bus_sub=np.arange(4), sub_names={i: f"Invented {i}" for i in range(4)},
                area_names={1: "TOY"}, branch_kind=np.array(["line"] * 4, dtype=object),
                branch_ckt=["1"] * 4, gen_fuel=["gas", "wind"], meta={"caveats": ["INVENTED"]})


def write_asset(data: Path | str, verification: dict | str | None = None, terms: str | None = None) -> Path:
    """The invented asset under `<data>/markets/toy`; `verification` (a JSON object, or raw text) is written as the
    asset's `verification.json`, at its top; `terms` as each case's packed `meta.terms`, as the packer stamps it."""
    from chatlmp.osm_region.case import write_case

    root = Path(data) / "markets" / ASSET
    for cid, rel in CASE_FOLDERS.items():
        case = invented_case(cid, costs=cid == "toy-osm")
        if terms is not None:
            case.meta["terms"] = terms
        write_case(case, root / rel)
        if cid != "toy-osm":  # no gencost table at all (write_case would store None as an object array)
            with np.load(root / rel / "case.npz", allow_pickle=True) as z:
                tables = {k: z[k] for k in z.files if k != "gencost"}
            np.savez_compressed(root / rel / "case.npz", **tables)
    if verification is not None:
        text = verification if isinstance(verification, str) else json.dumps(verification)
        (root / "verification.json").write_text(text)
    (root / "SYNTHETIC").write_text(SYNTHETIC)
    (root / "asset.json").write_text(json.dumps({
        "format": 1, "asset": ASSET, "release": "invented", "built": "2026-11-30", "licence": "ODbL-1.0",
        "cases": CASE_FOLDERS, "sources": [], "notice": SYNTHETIC.strip()}))
    return root


PLUGIN = Plugin(name="release-toy", title="An invented release asset's cases (test)", requires=("markets",),
                cases=CASES, features={c.id: f"{c.title}: from the invented release asset" for c in CASES},
                built=built(CASES))
