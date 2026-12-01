"""The public network cases `miso-osm` and `miso-ac-osm` from the network data release (`chatlmp_miso.cases`), on an
invented release only (`tests/fixtures/release_case.py`: a four-bus case, every figure made up; no real asset, no
network). Both are found through `chatlmp_markets.release.case_dir`, load with the release's notice and the terms, say
how to get them when absent, show in `chatlmp doctor`, and the shared `markets verify` runs on them."""
from __future__ import annotations

import json
import subprocess
import sys

import pytest
from conftest import sandbox_env

import release_case as RC

PLUGINS = "chatlmp_markets.plugin,chatlmp_miso.plugin"  # this package and `markets` only


@pytest.fixture
def data(tmp_path, monkeypatch):
    """A temporary data directory as the core's `config.DATA`, which the release reads when called."""
    from chatlmp import config

    d = tmp_path / "data"
    d.mkdir()
    monkeypatch.setattr(config, "DATA", d)
    return d


def _cases():
    from chatlmp_miso.cases import CASES

    return {c.id: c for c in CASES}


def test_the_plugin_registers_both_cases_as_built_features():
    from chatlmp_miso.plugin import PLUGIN

    ids = [c.id for c in PLUGIN.cases]
    assert ids == ["miso-osm", "miso-ac-osm"]
    assert set(ids) <= set(PLUGIN.built) and set(ids) <= set(PLUGIN.features)
    assert "miso.market" in PLUGIN.features and PLUGIN.needs  # the existing fields stay
    for c in PLUGIN.cases:
        assert c.reconstructed is True and c.title and c.description and "not MISO's model" in c.description


def test_both_cases_are_available_and_load_with_the_notice_and_terms(data):
    from chatlmp_markets import release

    RC.write_asset(data)
    for cid, c in _cases().items():
        ok, why = c.available()
        assert ok and why == "", (cid, why)
        assert c.folder() == data / "markets" / "miso" / RC.CASE_FOLDERS[cid]
        assert [p.name for p in c.sources()] == ["case.npz", "case.json"]
        case = c.load()
        assert case.id == cid and case.nb == 4
        assert case.meta["notice"] == f"{release.notice('miso')} Verification: not measured."
        assert c.notice == case.meta["notice"]  # declared, so the lists show it unloaded
        terms = case.meta["terms"]
        for phrase in ("OpenStreetMap", "ODbL 1.0", "offered under the ODbL", "EIA", "Census", "public domain",
                       "Typical parameters by voltage class", "not MISO's network model"):
            assert phrase in terms, phrase
        assert case.meta.get("costs") is None  # the invented case carries its own gencost


def test_a_verification_at_the_assets_top_is_one_line_of_both_notices(data):
    RC.write_asset(data, verification="invented check summary")
    c = _cases()["miso-osm"]
    assert c.load().meta["notice"].endswith("Verification: invented check summary.")
    assert [p.name for p in c.sources()] == ["case.npz", "case.json", "verification.json"]
    assert _cases()["miso-ac-osm"].load().meta["notice"].endswith("Verification: invented check summary.")


def test_the_users_own_verify_result_comes_first_and_a_label_carries_its_meaning(data):
    """`chatlmp markets verify --market miso` writes the user's own result outside the release asset
    (`<data>/markets/verification/miso.json`, which a fetch keeps): both notices read it before a packed file, and a
    label is printed with the document's own `label_meaning`."""
    from chatlmp_markets.verify.reader import verification_path

    RC.write_asset(data, verification="packed (invented)")
    meaning = "Matched means consistent with the public data it was built from (invented wording)."
    own = verification_path("miso")
    own.parent.mkdir(parents=True)
    own.write_text(json.dumps({"market": "miso", "labels": {"label": "not matched", "blocking": ["G1"]},
                               "label_meaning": meaning}))
    for c in _cases().values():
        assert "Verification, from your own local run" in c.notice and "packed (invented)" not in c.notice, c.notice
        assert c.notice.endswith(f"not the published verification: not matched (blocking: G1). {meaning}"), c.notice
        assert own in c.sources()


def test_a_case_with_no_costs_gets_fuel_based_studio_costs(data):
    RC.write_asset(data, costs=False)
    case = _cases()["miso-osm"].load()
    assert case.meta["costs"] == "studio" and case.gencost is not None and case.gencost.shape[0] == case.ng
    assert "studio" in case.meta["cost_models"]


@pytest.mark.parametrize("published", [True, False])
def test_with_no_asset_neither_case_is_available_and_the_reason_names_how_to_get_it(data, monkeypatch, published):
    """The reason follows the pins (`release.cases.released`), not the real `assets.json`: with the asset's pin filled
    in it says to fetch; without one, that the release is not published and the fetch refuses."""
    from chatlmp_markets.release import cases as release_cases

    monkeypatch.setattr(release_cases, "released", lambda asset: published and asset == "miso")
    fetch = (("run `chatlmp markets fetch miso` (nothing is downloaded from MISO); or a local",) if published else
             ("not published yet", "`chatlmp markets fetch miso` refuses", "nothing is downloaded from MISO"))
    for cid, c in _cases().items():
        ok, why = c.available()
        assert not ok, cid
        for phrase in (*fetch, "chatlmp markets build miso --source", "--inputs",
                       "cannot yet make from public OpenStreetMap data", "docs/markets/miso.md"):
            assert phrase in why, (cid, phrase, why)
        assert published is ("not published" not in why), (cid, why)
        assert c.sources() == []
        with pytest.raises(FileNotFoundError, match="chatlmp markets fetch miso"):
            c.load()


def test_a_folder_missing_its_files_is_not_available(data):
    root = RC.write_asset(data)
    (root / RC.CASE_FOLDERS["miso-ac-osm"] / "case.npz").unlink()
    ok, why = _cases()["miso-ac-osm"].available()
    assert not ok and "has no case.npz:" in why and "chatlmp markets fetch miso" in why  # the file it lacks, by name
    assert _cases()["miso-osm"].available()[0]


def _cli(data, *args, timeout: float = 300) -> subprocess.CompletedProcess:
    env = sandbox_env(CHATLMP_PLUGINS=PLUGINS, CHATLMP_DATA=str(data))
    return subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", *args], env=env, capture_output=True, text=True,
                          timeout=timeout, stdin=subprocess.DEVNULL)


def test_doctor_lists_both_cases_and_the_packages_inputs(tmp_path):
    data = tmp_path / "data"
    RC.write_asset(data)
    p = _cli(data, "doctor")
    doc = json.loads(p.stdout)
    doc = doc.get("error", {}).get("details", doc)  # doctor answers with the report in an error when no case is ready
    cases = {c["id"]: c for c in doc["cases"]}
    for cid in ("miso-osm", "miso-ac-osm"):
        assert cases[cid]["available"] is True and cases[cid]["plugin"] == "miso", cases[cid]
        assert "not endorsed by MISO" in cases[cid]["notice"]
        assert doc["features"][cid]["ready"] is True
    inputs = {i["id"] for i in doc["inputs"]}
    assert {"miso_params", "miso_archive"} <= inputs, inputs
    assert doc["features"]["miso.market"]["ready"] is True


def test_doctor_without_the_release_says_how_to_get_the_cases(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    doc = json.loads(_cli(data, "doctor").stdout)
    doc = doc.get("error", {}).get("details", doc)
    cases = {c["id"]: c for c in doc["cases"]}
    for cid in ("miso-osm", "miso-ac-osm"):
        assert cases[cid]["available"] is False and "chatlmp markets fetch miso" in cases[cid]["reason"]
        assert doc["features"][cid]["ready"] is False


def test_markets_verify_on_the_invented_case_refuses_without_the_public_inputs(tmp_path):
    """The shared `markets verify` on the invented DC case, with no EIA or Census files: it refuses before solving,
    naming each file and its default place, and writes nothing; a document packed at the asset's top then gives the
    notice its label."""
    data = tmp_path / "data"
    root = RC.write_asset(data)
    out = tmp_path / "verification.json"
    p = _cli(data, "markets", "verify", "--market", "miso", "--case", str(root / RC.CASE_FOLDERS["miso-osm"]),
             "--out", str(out))
    assert p.returncode != 0, p.stdout[-2000:] + p.stderr[-2000:]
    err = json.loads(p.stdout.strip().splitlines()[-1])["error"]
    assert err["code"] == "unavailable" and all(f"--{k}" in err["message"] for k in ("eia860", "eia861", "eia930",
                                                                                       "counties")), err
    assert not out.exists()
    (root / "verification.json").write_text(json.dumps(
        {"market": "miso", "labels": {"label": "not matched", "blocking": ["L2"]}, "label_meaning": "Invented."}))
    from chatlmp_miso.cases import verification_line

    line = verification_line(root)
    assert line.startswith("Verification: ") and "not matched" in line and "Invented." in line
