"""SPP's network cases from the data release (`chatlmp_spp.cases`), on an invented asset only: a five-bus case with
made-up names, one generator and one load, written in the release's layout under a sandboxed data root. No release, OSM
or EIA file is read."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from chatlmp_spp import cases as C
from conftest import PLUGINS, sandbox_env

FOLDERS = {"spp-osm": "spp", "spp-ac-osm": "spp-ac", "spp-west-osm": "spp-west", "spp-west-ac-osm": "spp-west-ac"}


def invented_case(folder: Path, gencost: bool = False) -> None:
    """INVENTED: five buses in a ring, one 300 MW gas generator at bus 1, one 120 MW load at bus 3 (made-up names)."""
    folder.mkdir(parents=True, exist_ok=True)
    bus = np.zeros((5, 13))
    bus[:, 0] = np.arange(1, 6)
    bus[:, 1] = 1
    bus[0, 1] = 3
    bus[2, 2] = 120.0
    bus[:, 6] = 1
    bus[:, 7] = 1.0
    bus[:, 9] = 345.0
    bus[:, 10] = 1
    bus[:, 11], bus[:, 12] = 1.1, 0.9
    gen = np.zeros((1, 21))
    gen[0, [0, 1, 3, 4, 5, 6, 7, 8]] = [1, 100.0, 200.0, -200.0, 1.0, 100.0, 1, 300.0]
    branch = np.zeros((5, 13))
    for k in range(5):
        branch[k, :11] = [k + 1, (k + 1) % 5 + 1, 0.001, 0.01, 0.0, 500.0, 500.0, 500.0, 0.0, 0.0, 1]
    branch[:, 11], branch[:, 12] = -360.0, 360.0
    tables = {"bus": bus, "gen": gen, "branch": branch}
    if gencost:
        tables["gencost"] = np.array([[2, 0, 0, 3, 0.01, 20.0, 0.0]])
    np.savez_compressed(folder / "case.npz", **tables)
    (folder / "case.json").write_text(json.dumps({
        "id": "invented", "name": "invented", "base_mva": 100.0, "bus_names": [f"INVENTED {i}" for i in range(1, 6)],
        "bus_lon": [-98.0, -97.9, -97.8, -97.9, -98.1], "bus_lat": [36.0, 36.1, 36.0, 35.9, 35.9],
        "bus_sub": [1, 2, 3, 4, 5], "sub_names": {str(i): f"INVENTED SUB {i}" for i in range(1, 6)},
        "area_names": {"1": "SPP"}, "branch_kind": ["line"] * 5, "branch_ckt": ["1"] * 5, "gen_fuel": ["gas"],
        "meta": {"synthetic": "INVENTED test case"}}))


def install(root: Path, cases=tuple(FOLDERS), asset: dict | None = None) -> Path:
    """An invented, unpacked `spp` asset under `root/markets/spp` holding `cases`."""
    base = root / "markets" / "spp"
    base.mkdir(parents=True, exist_ok=True)
    for cid in cases:
        invented_case(base / "cases" / FOLDERS[cid])
    doc = {"name": "spp", "release": "invented-test", "osm_extract": "invented",
           "cases": {cid: f"cases/{FOLDERS[cid]}" for cid in cases}}
    (base / "asset.json").write_text(json.dumps(asset if asset is not None else doc))
    return base


@pytest.fixture
def data_root(tmp_path, monkeypatch) -> Path:
    from chatlmp import config

    monkeypatch.setattr(config, "DATA", tmp_path / "data")
    (tmp_path / "data").mkdir()
    return tmp_path / "data"


def test_the_four_cases_match_the_release_layout():
    from chatlmp_markets.release.layout import LAYOUT

    assert C.CASE_IDS == ("spp-osm", "spp-ac-osm", "spp-west-osm", "spp-west-ac-osm")
    assert {p.case for p in LAYOUT[C.ASSET]} == set(C.CASE_IDS)
    for p in C.PROVIDERS:
        assert p.reconstructed and "public reconstruction" in p.title and "not SPP's model" in p.description
        # AC does not converge on any -ac-osm case yet: its title and description say so, and nothing says AC-capable
        assert (C.AC_GAP in p.title and C.AC_GAP in p.description) == ("-ac-" in p.id) and "AC-capable" not in p.title
        assert ("West" in p.title) == ("west" in p.id) and "EIA" not in p.title
        assert "placeholder load sized to the whole interconnection" in p.description


def test_the_notice_is_the_shared_one_and_the_terms_place_no_eia_data():
    from chatlmp_markets.release.layout import notice

    assert C.NOTICE == notice("spp") and "not endorsed by SPP" in C.NOTICE
    assert "No EIA generator, load or interchange data is placed" in C.TERMS


@pytest.mark.parametrize("published", [False, True])
def test_the_reason_follows_the_pins(data_root, monkeypatch, published):
    """Not the real `assets.json`: with the asset's pin filled in (`release.cases.released`) the reason says to fetch;
    without one, that the release is not uploaded and the fetch refuses."""
    from chatlmp_markets.release import cases as release_cases

    monkeypatch.setattr(release_cases, "released", lambda asset: published and asset == "spp")
    for p in C.PROVIDERS:
        ok, why = p.available()
        assert not ok and "markets fetch spp" in why and "markets build spp" in why and "docs/markets/data.md" in why
        assert "--inputs east=" in why and "--inputs west=" in why
        if published:
            assert "run `chatlmp markets fetch spp` (the published data release)" in why, why
            assert "not uploaded" not in why and "refuses" not in why, why
        else:  # fetch is never offered as working
            assert "not uploaded yet" in why and "refuses until a commit pins it" in why, why
        with pytest.raises(FileNotFoundError, match="not in place"):
            p.load()


def test_unavailable_until_the_asset_is_in_place_then_loaded_with_its_notice_and_costs(data_root):
    for p in C.PROVIDERS:
        ok, why = p.available()
        assert not ok and "markets fetch spp" in why and "markets build spp" in why and "docs/markets/data.md" in why
        assert "--inputs east=" in why and "--inputs west=" in why
        with pytest.raises(FileNotFoundError, match="not in place"):
            p.load()
    install(data_root)
    for p in C.PROVIDERS:
        assert p.available() == (True, "")
        case = p.load()
        assert case.id == p.id and case.name == p.title
        assert case.meta["notice"] == p.notice and "Not SPP's model" in p.notice and "not measured" in p.notice
        assert case.meta["terms"] == C.TERMS and "ODbL" in case.meta["terms"]
        assert case.meta["asset"] == {"name": "spp", "release": "invented-test", "osm_extract": "invented"}
        assert case.meta["costs"] == "studio" and case.gencost.shape == (1, 7)
    assert {str(x) for x in C.PROVIDERS[0].sources()} >= {str(data_root / "markets" / "spp" / "asset.json"),
                                                         str(data_root / "markets" / "spp" / "cases" / "spp" / "case.npz")}


def test_a_case_with_its_own_costs_keeps_them(data_root):
    install(data_root, cases=("spp-osm",))
    invented_case(data_root / "markets" / "spp" / "cases" / "spp", gencost=True)
    case = C.PROVIDERS[0].load()
    assert "costs" not in case.meta and case.gencost.tolist() == [[2, 0, 0, 3, 0.01, 20.0, 0.0]]


def test_an_asset_json_pointing_outside_its_folder_is_not_followed(data_root, tmp_path):
    invented_case(tmp_path / "elsewhere")
    install(data_root, cases=(), asset={"name": "spp", "cases": {"spp-osm": "../../../elsewhere",
                                                                  "spp-ac-osm": str(tmp_path / "elsewhere")}})
    assert not C.PROVIDERS[0].available()[0] and not C.PROVIDERS[1].available()[0]


def _invented_verification(**statuses) -> dict:
    """A schema-2 verification document for SPP built with the shared schema helpers: INVENTED figures, the checks
    named in `statuses` set to (status, value), the rest not measured."""
    from chatlmp_markets.verify import CHECKS, SCHEMA_VERSION, labels, validate
    from chatlmp_markets.verify.run import summary_line
    from chatlmp_markets.verify.schema import check, meaning, not_measured

    checks = {c: not_measured(c, "invented") for c in CHECKS}
    for cid, (status, value) in statuses.items():
        checks[cid] = check(cid, status, value, reason="" if status == "pass" else "invented")
    doc = {"schema_version": SCHEMA_VERSION, "market": "spp", "name": "SPP", "built": "2026-11-30T00:00:00Z",
           "case": {"id": "east-osm", "folder": "cases/east", "fingerprint": "0" * 64, "buses": 5, "branches": 5,
                    "generators": 1},
           "hour": None, "inputs": {}, "checks": checks, "labels": labels(checks), "label_meaning": meaning("SPP"),
           "notice": C.NOTICE, "publishable": True, "local_only": False, "caveats": []}
    doc["summary"] = summary_line(doc)
    assert validate(doc) == [], validate(doc)
    return doc


def test_the_shared_verification_line_reaches_the_notice(data_root):
    """The notice quotes the shared reader's line (`chatlmp_markets.verify.reader`), the one every market uses: the
    user's own `markets verify` result outside the asset, else the asset's; its label, what blocks it, and what the
    label means beside it. The West cases say the verifier does not measure them instead of quoting the East's label."""
    from chatlmp_markets.verify.reader import verification_line, verification_path

    east, west = C.PROVIDERS[0], C.PROVIDERS[2]
    assert C.verification_line() == "Verification: not measured."
    assert east.notice == f"{C.NOTICE} Verification: not measured."
    packed = data_root / "markets" / "spp" / "verification.json"
    packed.parent.mkdir(parents=True)
    packed.write_text(json.dumps(_invented_verification(N1=("pass", 0.95), N2=("fail", 0.5))))
    line = C.verification_line()
    assert line.startswith("Verification: not matched (blocking: N2, N3") and line.endswith(".")
    assert "does not mean its topology, impedances, ratings, flows or prices match SPP's" in line
    assert east.notice == f"{C.NOTICE} {line}"
    own = verification_path("spp")  # the user's own run wins over the asset's
    own.parent.mkdir(parents=True)
    own.write_text(json.dumps(_invented_verification(N2=("pass", 0.9))))
    mine = C.verification_line()  # worded by the shared reader, which names the user's own run as such
    assert mine == verification_line("spp", packed.parent) and mine != line
    assert "not matched (blocking: N1, N3" in mine and east.notice == f"{C.NOTICE} {mine}"
    assert own in east.sources()
    own.write_text("{not json")  # unreadable counts as absent: the asset's again
    assert C.verification_line() == line
    for p in C.PROVIDERS:
        assert (p.notice == f"{C.NOTICE} {C.WEST_NOT_MEASURED}") == ("west" in p.id)
    assert "SWPP" in C.WEST_NOT_MEASURED and "not measured" in west.notice


def _cli(data: Path, *args: str) -> dict:
    env = sandbox_env(CHATLMP_PLUGINS=PLUGINS, CHATLMP_DATA=str(data))
    p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", *args], env=env, capture_output=True, text=True,
                       timeout=300, stdin=subprocess.DEVNULL)
    return {"code": p.returncode, "doc": json.loads(p.stdout) if p.stdout.strip().startswith("{") else None,
            "stderr": p.stderr}


def test_doctor_lists_every_case_with_its_notice_and_a_dc_flow_solves(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    before = _cli(data, "doctor")["doc"]
    body = before if "cases" in before else before["error"]["details"]
    rows = {c["id"]: c for c in body["cases"]}
    assert set(C.CASE_IDS) <= set(rows)
    for cid in C.CASE_IDS:
        assert rows[cid]["available"] is False and "markets fetch spp" in rows[cid]["reason"]
        assert rows[cid]["notice"] and "Not SPP's model" in rows[cid]["notice"] and rows[cid]["plugin"] == "spp"
    install(data)
    after = _cli(data, "doctor")["doc"]
    body = after if "cases" in after else after["error"]["details"]
    assert all(c["available"] for c in body["cases"] if c["id"] in C.CASE_IDS)
    dc = _cli(data, "dc", "--case", "spp-osm")
    assert dc["code"] == 0, (dc["doc"], dc["stderr"][-2000:])
    d = dc["doc"].get("result", dc["doc"])
    assert "Not SPP's model" in json.dumps(d), "the notice travels with the result"
