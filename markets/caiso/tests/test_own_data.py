"""Everything the package keeps sits under `<data>/caiso/`, never in the release asset's folder `<data>/markets/caiso/`,
which `chatlmp markets fetch caiso` replaces whole: an imported file, a back-cast result and a node registry survive a
fake asset folder being replaced. Invented files only, in a fresh folder of the package's sandbox."""
from __future__ import annotations

import json
import shutil

import hardening_support as H
from chatlmp_caiso import files as F
from chatlmp_caiso.backcast import provider as P
from oasis_fixtures import build

DAM = "20261101_20261101_DAM_LMP_GRP_N_N_v12_csv"


def _asset(data, release: str) -> None:
    """A fake release asset `caiso`, written whole as a fetch writes it."""
    root = data / "markets" / "caiso"
    shutil.rmtree(root, ignore_errors=True)
    (root / "cases" / "caiso").mkdir(parents=True)
    (root / "asset.json").write_text(json.dumps({"asset": "caiso", "release": release,
                                                 "cases": {"caiso-osm": "cases/caiso"}}))


def test_own_data_survives_the_asset_folder_being_replaced(monkeypatch):
    from chatlmp import config

    box = H.fresh("own-data")
    data = box / "data"
    data.mkdir()
    monkeypatch.setattr(config, "DATA", data)
    for k in ("CHATLMP_DATA", P.FILES_ENV, P.RESULTS_ENV, P.NODES_ENV):
        monkeypatch.delenv(k, raising=False)
    asset = data / "markets" / "caiso"
    _asset(data, "invented-1")

    d = P.CaisoData()
    got = d.import_files([build(DAM, box)])
    assert got["imported"] == 1, got
    result = d.results_root() / "E0" / "rows.json"
    result.parent.mkdir(parents=True)
    result.write_text('{"invented": true}')
    registry = P.nodes_root() / "nodes.csv"
    registry.parent.mkdir(parents=True)
    registry.write_text("node,kind\nINVENTED_NODE,node\n")
    for p in (d.files_dir(), d.results_root(), P.nodes_root()):
        assert p.parent == F.own_root() == data / "caiso" and asset not in p.parents, p

    _asset(data, "invented-2")  # a fetch replaces <data>/markets/caiso whole
    assert json.loads((asset / "asset.json").read_text())["release"] == "invented-2"
    assert [x.isoformat() for x in d.days("dam-lmp-grp")] == ["2026-11-01"]
    assert result.read_text() == '{"invented": true}' and d.nodes_dir() == registry.parent
