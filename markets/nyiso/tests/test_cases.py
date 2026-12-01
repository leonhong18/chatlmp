"""The release cases `nyiso-osm` and `nyiso-ac-osm` (`cases.py`): found in an unpacked `nyiso` asset, loaded with the
release's notice and the sources' terms, refused with the fetch and build commands when absent, listed by `doctor`, and
measured by the shared `markets verify`. The asset here is a tiny invented case written with the core's `write_case`
into a temporary data directory; no real asset, no network.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
from conftest import PLUGINS, sandbox_env

from chatlmp_nyiso import cases as C

IDS = ("nyiso-osm", "nyiso-ac-osm")


def _tiny(case_id: str, costs: bool):
    """An invented 3-bus case (names, places and values all made up)."""
    from chatlmp.model.case import Case

    bus = np.array([[1, 3, 0, 0, 0, 0, 1, 1, 0, 345, 1, 1.1, 0.9],
                    [2, 1, 60, 10, 0, 0, 1, 1, 0, 345, 1, 1.1, 0.9],
                    [3, 1, 40, 5, 0, 0, 1, 1, 0, 345, 1, 1.1, 0.9]], float)
    gen = np.zeros((1, 21))
    gen[0, :10] = [1, 100, 0, 50, -50, 1.0, 100, 1, 200, 0]
    branch = np.array([[1, 2, 0.001, 0.01, 0.0, 500, 500, 500, 0, 0, 1, -360, 360],
                       [2, 3, 0.001, 0.01, 0.0, 500, 500, 500, 0, 0, 1, -360, 360],
                       [1, 3, 0.001, 0.01, 0.0, 500, 500, 500, 0, 0, 1, -360, 360]], float)
    return Case(id=case_id, name="invented", base_mva=100.0, bus=bus, gen=gen, branch=branch,
                gencost=np.array([[2, 0, 0, 3, 0.0, 20.0, 0.0]]) if costs else None,
                bus_names=["SYNTH A", "SYNTH B", "SYNTH C"], bus_lon=np.array([-75.0, -74.9, -74.8]),
                bus_lat=np.array([43.0, 43.1, 43.2]), geo=True, bus_sub=np.array([1, 2, 3]),
                sub_names={1: "SYNTH A", 2: "SYNTH B", 3: "SYNTH C"}, area_names={1: "NYISO"},
                branch_kind=np.array(["line"] * 3, dtype=object), branch_ckt=["1"] * 3, gen_fuel=["gas"], meta={})


def write_asset(data: Path) -> Path:
    """The invented `nyiso` asset under `data/markets/nyiso`: the DC case with costs, the AC case with none (its
    `case.npz` holds no `gencost` entry, as a case that carries no costs)."""
    from chatlmp.osm_region.case import write_case

    root = data / "markets" / "nyiso"
    write_case(_tiny("nyiso-osm", costs=True), root / "cases" / "nyiso")
    write_case(_tiny("nyiso-ac-osm", costs=False), root / "cases" / "nyiso-ac")
    npz = root / "cases" / "nyiso-ac" / "case.npz"
    with np.load(npz, allow_pickle=True) as z:
        kept = {k: z[k] for k in z.files if k != "gencost"}
    np.savez_compressed(npz, **kept)
    (root / "asset.json").write_text(json.dumps({
        "format": 1, "asset": "nyiso", "release": "invented", "licence": "ODbL-1.0",
        "cases": {"nyiso-osm": "cases/nyiso", "nyiso-ac-osm": "cases/nyiso-ac"}}))
    return root


@pytest.fixture
def data(tmp_path, monkeypatch):
    """A temporary data directory the release layer reads (`chatlmp.config.DATA`, read when called)."""
    from chatlmp import config

    d = tmp_path / "data"
    d.mkdir()
    monkeypatch.setattr(config, "DATA", d)
    return d


def test_both_cases_load_from_the_asset_with_the_notice_and_terms(data):
    write_asset(data)
    for p in C.PROVIDERS:
        assert p.reconstructed is True and p.id in IDS and p.title and p.description
        assert p.available() == (True, ""), p.available()
        assert {s.name for s in p.sources()} == {"case.npz", "case.json"}
        case = p.load()
        assert case.id == p.id
        assert case.meta["notice"].startswith("Approximate public reconstruction of the NYISO transmission network")
        assert case.meta["notice"].endswith("Verification: not measured.")
        assert "OpenStreetMap" in case.meta["terms"] and "ODbL" in case.meta["terms"]
        assert "public domain" in case.meta["terms"] and "not NYISO's network model" in case.meta["terms"]
    assert C.OSM.load().meta.get("costs") is None  # the case's own costs stay
    ac = C.AC_OSM.load()
    assert ac.meta["costs"] == "studio" and ac.gencost is not None and len(ac.gencost) == len(ac.gen)


MEANING = "Matched means consistent with the public data it was built from (invented wording)."


def test_a_verification_file_at_the_assets_top_gives_both_cases_its_line(data):
    """A label is printed with what blocks it and the document's own `label_meaning`, so it is never read as more. The
    packer puts the file at the asset's top (`<data>/markets/nyiso`): it measures the market, so both cases read it."""
    root = write_asset(data)
    (root / "verification.json").write_text(json.dumps(
        {"labels": {"label": "not matched", "blocking": ["G1", "L1"]}, "label_meaning": MEANING}))
    line = C.verification_line(root)
    assert line == f"Verification: not matched (blocking: G1, L1). {MEANING}"
    assert C.OSM.notice.endswith(line) and C.OSM.load().meta["notice"] == C.OSM.notice
    assert "verification.json" in {s.name for s in C.OSM.sources()}
    assert C.AC_OSM.notice.endswith(line)


def test_the_users_own_verify_result_gives_both_cases_their_line(data):
    """`chatlmp markets verify --market nyiso` writes the user's own result outside the release asset
    (`<data>/markets/verification/nyiso.json`, which a fetch keeps): it measures the market, so both notices read it,
    before the file packed at the asset's top."""
    from chatlmp_markets.verify.reader import verification_path

    root = write_asset(data)
    (root / "verification.json").write_text(json.dumps({"summary": "packed (invented)"}))
    own = verification_path("nyiso")
    own.parent.mkdir(parents=True)
    own.write_text(json.dumps({"market": "nyiso", "labels": {"label": "not matched", "blocking": ["S2"]},
                               "label_meaning": MEANING}))
    line = C.verification_line(root)  # the shared reader's line: the user's own run comes first
    assert "packed (invented)" not in line and f"not matched (blocking: S2). {MEANING}" in line, line
    for p in C.PROVIDERS:
        assert p.notice.endswith(line), p.notice
        assert own in p.sources()


@pytest.mark.parametrize("published", [True, False])
def test_without_the_asset_neither_case_is_available_and_the_reason_says_how_to_get_it(data, monkeypatch, published):
    """The reason follows the pins (`release.cases.released`), not the real `assets.json`: with the asset's pin filled
    in it says to fetch; without one, that the release is not published and the fetch refuses."""
    from chatlmp_markets.release import cases as release_cases

    monkeypatch.setattr(release_cases, "released", lambda asset: published and asset == "nyiso")
    for p in C.PROVIDERS:
        ok, why = p.available()
        assert ok is False and p.sources() == []
        if published:
            assert "run `chatlmp markets fetch nyiso`; or a local" in why and "not published" not in why, why
        else:  # fetch is never offered as working
            assert "not published yet" in why and "`chatlmp markets fetch nyiso` refuses" in why, why
        assert "chatlmp markets build nyiso --source" in why and "--inputs" in why and "docs/markets/nyiso.md" in why
        assert "cannot yet make from public OpenStreetMap data" in why  # a local build is never offered as working
        with pytest.raises(FileNotFoundError):
            p.load()


def test_a_case_folder_with_a_file_missing_is_not_available(data):
    root = write_asset(data)
    (root / "cases" / "nyiso-ac" / "case.npz").unlink()
    ok, why = C.AC_OSM.available()
    assert ok is False and "case.npz" in why and "chatlmp markets fetch nyiso" in why
    assert C.OSM.available() == (True, "")


def _cli(tmp_path, data: Path, *args: str) -> tuple[int, dict]:
    env = sandbox_env(CHATLMP_PLUGINS=PLUGINS, CHATLMP_DATA=str(data), CHATLMP_AGENT_DATA=str(tmp_path / "agent"))
    p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", *args], capture_output=True, text=True, env=env,
                       timeout=600, stdin=subprocess.DEVNULL)
    assert "Traceback" not in p.stderr, p.stderr[-3000:]
    return p.returncode, json.loads(p.stdout.strip().splitlines()[-1])


def test_doctor_lists_both_cases_and_the_packages_inputs(tmp_path):
    data = tmp_path / "data"
    write_asset(data)
    _, out = _cli(tmp_path, data, "doctor", "--no-ui")
    doc = out.get("error", {}).get("details", out) if "error" in out else out
    listed = {c["id"]: c for c in doc["cases"]}
    for cid in IDS:
        assert listed[cid]["available"] is True, listed[cid]
        assert "Approximate public reconstruction" in (listed[cid].get("notice") or ""), listed[cid]
        assert doc["features"][cid]["ready"] is True and doc["features"][cid]["plugin"] == "nyiso"
    assert {"nyiso_params", "nyiso_archive"} <= {i["id"] for i in doc["inputs"]}
    assert doc["features"]["nyiso.market"]["ready"] is True


def test_doctor_without_the_asset_says_both_cases_need_it(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    _, out = _cli(tmp_path, data, "doctor", "--no-ui")
    doc = out.get("error", {}).get("details", out) if "error" in out else out
    listed = {c["id"]: c for c in doc["cases"]}
    for cid in IDS:
        assert listed[cid]["available"] is False and doc["features"][cid]["ready"] is False


def test_markets_verify_on_the_invented_case_refuses_without_the_public_inputs(tmp_path, monkeypatch):
    """The shared `markets verify` on the DC case, with none of the public inputs (EIA, Census, the network build's
    report) and no price files: it refuses before solving, naming each EIA and Census file it needs, and writes
    nothing (a run on the placeholder load alone would measure nothing the checks are for). A document packed at the
    asset's top then gives the notice its line."""
    data = tmp_path / "data"
    asset = write_asset(data)
    case_dir = asset / "cases" / "nyiso"
    code, out = _cli(tmp_path, data, "markets", "verify", "--market", "nyiso", "--case", str(case_dir), "--out",
                     str(asset / "verification.json"))
    assert code != 0 and out["error"]["code"] == "unavailable", out
    assert all(f"--{k}" in out["error"]["message"] for k in ("eia860", "eia861", "eia930", "counties")), out
    assert not (asset / "verification.json").exists()
    (asset / "verification.json").write_text(json.dumps(
        {"labels": {"label": "not matched", "blocking": ["G1", "L2"]}, "label_meaning": MEANING}))
    from chatlmp import config

    monkeypatch.setattr(config, "DATA", data)
    # the notice quotes the shared reader's line: the label, what blocks it and what the label means
    line = C.verification_line(asset)
    assert C.OSM.notice.endswith(line) and line.startswith("Verification: not matched (blocking: G1, L2). ")
    assert MEANING in line
