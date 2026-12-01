"""PJM's public network cases `pjm-osm` and `pjm-ac-osm` (`cases.py`), on an invented release asset
(`release_case.py`: a four-bus case written with the core's `write_case`, every figure invented). No real asset, no
network: the asset folder is written into a temporary data folder."""
from __future__ import annotations

import json
import subprocess
import sys

import numpy as np
import pytest

from chatlmp_pjm import cases as C
from conftest import PLUGINS, sandbox_env
from release_case import CASE_FOLDERS, write_asset


@pytest.fixture
def data(tmp_path, monkeypatch):
    """A data folder of its own, as `chatlmp_markets.release` reads it (`config.DATA`, read when called)."""
    from chatlmp import config

    root = tmp_path / "data"
    root.mkdir()
    monkeypatch.setattr(config, "DATA", root)
    return root


def _provider(cid: str):
    return next(c for c in C.CASES if c.id == cid)


def test_the_plugin_registers_both_cases_and_their_built_checks():
    from chatlmp_pjm.plugin import PLUGIN

    assert [c.id for c in PLUGIN.cases] == ["pjm-osm", "pjm-ac-osm"]
    assert {"pjm-osm", "pjm-ac-osm", "pjm.market", "pjm.data"} <= set(PLUGIN.built)
    assert all(c.reconstructed and c.title and c.description for c in PLUGIN.cases)


@pytest.mark.parametrize("cid", sorted(CASE_FOLDERS))
def test_each_case_is_available_and_loads_with_its_notice_and_terms(data, cid):
    write_asset(data)
    p = _provider(cid)
    assert p.available() == (True, "")
    assert [s.name for s in p.sources()] == ["case.npz", "case.json"]
    case = p.load()
    assert case.id == cid and case.nb == 4
    assert case.meta["notice"] == p.notice and "Approximate public reconstruction" in p.notice
    assert p.notice.endswith("Verification: not measured.")
    terms = case.meta["terms"]
    assert "OpenStreetMap" in terms and "ODbL" in terms and "not PJM's network model" in terms
    assert "placeholder" in terms and "generators" not in terms  # the release places no EIA generators or load


def test_the_titles_say_what_the_cases_hold():
    osm, ac = _provider("pjm-osm"), _provider("pjm-ac-osm")
    assert "AC-capable" not in ac.title and "AC does not converge yet" in ac.title
    for p in (osm, ac):
        assert "EIA" not in p.title and "placeholder" in p.description and "not PJM's model" in p.description


def test_a_verification_file_at_the_assets_top_gives_both_notices_its_line(data):
    write_asset(data, verification="2 of 6 checks measured (invented)")
    p = _provider("pjm-osm")
    line = C.verification_line(p.folder().parents[1])  # <data>/markets/pjm, where the packer puts the file
    assert line == "Verification: 2 of 6 checks measured (invented)." and p.notice.endswith(line)
    assert "verification.json" in [s.name for s in p.sources()]
    assert _provider("pjm-ac-osm").notice.endswith(line)  # one file measures the market: both cases read it


def test_a_label_is_printed_with_what_it_means(data):
    """A document with a label and no summary: the line gives the label, what blocks it and the document's own
    `label_meaning`, so a label is never read as more than it says."""
    root = write_asset(data)
    meaning = "Matched means consistent with the public data it was built from (invented wording)."
    (root / "verification.json").write_text(json.dumps(
        {"market": "pjm", "labels": {"label": "not matched", "blocking": ["G1", "L1"]}, "label_meaning": meaning}))
    assert _provider("pjm-osm").notice.endswith(f"Verification: not matched (blocking: G1, L1). {meaning}")


def test_the_file_verify_writes_by_default_gives_the_notice_its_line(data):
    """`chatlmp markets verify --market pjm` writes the user's own result outside the release asset
    (`<data>/markets/verification/pjm.json`, which a fetch keeps): both notices read it, before any packed file."""
    from chatlmp_markets.verify.reader import verification_path

    write_asset(data, verification="packed (invented)")
    own = verification_path("pjm")
    own.parent.mkdir(parents=True)
    own.write_text(json.dumps({"market": "pjm", "summary": "not matched (invented)"}))
    for cid in ("pjm-osm", "pjm-ac-osm"):
        notice = _provider(cid).notice
        assert "Verification, from your own local run" in notice and "packed (invented)" not in notice, notice
        assert notice.endswith("not the published verification: not matched (invented)."), notice
        assert own in _provider(cid).sources()


def test_a_case_with_no_costs_gets_the_studio_costs(data):
    root = write_asset(data)
    npz = root / CASE_FOLDERS["pjm-osm"] / "case.npz"
    with np.load(npz) as z:
        tables = {k: z[k] for k in z.files if k != "gencost"}
    np.savez_compressed(npz, **tables)
    case = _provider("pjm-osm").load()
    assert case.meta["costs"] == "studio" and case.gencost is not None and len(case.gencost) == case.ng


@pytest.mark.parametrize("published", [True, False])
@pytest.mark.parametrize("cid", sorted(CASE_FOLDERS))
def test_with_no_asset_neither_case_is_available_and_the_reason_says_how_to_get_it(data, cid, monkeypatch, published):
    """The reason follows the pins (`release.cases.released`), not the real `assets.json`: with the asset's pin filled
    in it says to fetch; without one, that the release is not published and the fetch refuses."""
    from chatlmp_markets.release import cases as RC

    monkeypatch.setattr(RC, "released", lambda asset: published and asset == "pjm")
    ok, why = _provider(cid).available()
    assert not ok and "docs/markets/pjm.md" in why
    if published:
        assert "run `chatlmp markets fetch pjm`; or a local" in why and "not published" not in why, why
    else:  # fetch is never offered as working
        assert "not published yet" in why and "`chatlmp markets fetch pjm` refuses" in why, why
    # a local build is named with what it needs, never as something that works today
    assert "chatlmp markets build pjm --source" in why and "cannot yet make from public OpenStreetMap data" in why
    assert _provider(cid).sources() == []
    with pytest.raises(FileNotFoundError, match="markets fetch pjm"):
        _provider(cid).load()


def _env(data):
    return sandbox_env(CHATLMP_PLUGINS=PLUGINS, CHATLMP_DATA=str(data), CHATLMP_API_PORT="1", CHATLMP_UI_PORT="1")


def _cli(env, *args: str, timeout: float = 300) -> tuple[int, dict]:
    p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", *args], capture_output=True, text=True, env=env,
                       timeout=timeout, stdin=subprocess.DEVNULL)
    return p.returncode, json.loads(p.stdout)


def test_doctor_lists_both_cases_and_the_packages_inputs(data):
    write_asset(data)
    code, doc = _cli(_env(data), "doctor")
    doc = (doc.get("error", {}).get("details") or doc)
    cases = {c["id"]: c for c in doc["cases"]}
    assert {"pjm-osm", "pjm-ac-osm"} <= set(cases), sorted(cases)
    assert {i["id"] for i in doc["inputs"]} >= {"pjm_params", "pjm_archive"}


def test_the_shared_verify_op_on_the_invented_case_refuses_without_the_public_inputs(data, tmp_path):
    """No EIA or Census files here: the shared verify refuses before solving, naming each file and its default place,
    and writes nothing (a run on the placeholder load alone would measure nothing the checks are for)."""
    root = write_asset(data)
    out = tmp_path / "verification.json"
    code, doc = _cli(_env(data), "markets", "verify", "--market", "pjm", "--case", str(root / CASE_FOLDERS["pjm-osm"]),
                     "--out", str(out))
    assert code != 0 and doc["error"]["code"] == "unavailable", doc
    assert all(f"--{k}" in doc["error"]["message"] for k in ("eia860", "eia861", "eia930", "counties")), doc
    assert not out.exists()
