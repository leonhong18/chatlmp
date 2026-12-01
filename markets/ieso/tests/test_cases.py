"""The network cases `ieso-osm` and `ieso-ac-osm` (`chatlmp_ieso.cases`) on an invented asset: a three-bus case with
invented names, written in the release layout under a sandboxed data folder. No case or asset ships with the package."""
from __future__ import annotations

import json
import subprocess
import sys

import numpy as np
import pytest

import kit
from chatlmp_ieso import cases as C

IDS = ("ieso-osm", "ieso-ac-osm")


def _tiny_case(folder, *, gencost: bool = False) -> None:
    """An invented three-bus case (one generator, two loads) as `case.npz` and `case.json`, the release's layout."""
    folder.mkdir(parents=True, exist_ok=True)
    bus = np.array([[1, 3, 0, 0, 0, 0, 1, 1, 0, 230, 1, 1.1, 0.9],
                    [2, 1, 50, 10, 0, 0, 1, 1, 0, 230, 1, 1.1, 0.9],
                    [3, 1, 30, 5, 0, 0, 1, 1, 0, 230, 1, 1.1, 0.9]], float)
    gen = np.zeros((1, 21))
    gen[0, :10] = [1, 80, 0, 100, -100, 1.0, 100, 1, 200, 0]
    branch = np.array([[1, 2, 0.01, 0.1, 0, 300, 300, 300, 0, 0, 1, -360, 360],
                       [2, 3, 0.01, 0.1, 0, 300, 300, 300, 0, 0, 1, -360, 360],
                       [1, 3, 0.01, 0.1, 0, 300, 300, 300, 0, 0, 1, -360, 360]], float)
    tables = {"bus": bus, "gen": gen, "branch": branch}
    if gencost:
        tables["gencost"] = np.array([[2, 0, 0, 2, 12.5, 0]], float)
    np.savez_compressed(folder / "case.npz", **tables)
    (folder / "case.json").write_text(json.dumps({
        "id": "invented", "name": "invented three-bus case", "base_mva": 100.0,
        "bus_names": ["ALPHA 230", "BRAVO 230", "CHARLIE 230"], "bus_lon": [-80.0, -79.9, -79.8],
        "bus_lat": [44.0, 44.1, 44.2], "bus_sub": [1, 2, 3], "sub_names": {"1": "ALPHA", "2": "BRAVO", "3": "CHARLIE"},
        "area_names": {"1": "ONT"}, "branch_kind": ["line", "line", "line"], "branch_ckt": ["1", "1", "1"],
        "gen_fuel": ["gas"], "meta": {"invented": "a test case: every name and number here is made up"}}))


def _asset(data, cases: dict, **extra) -> None:
    d = data / "markets" / C.ASSET
    d.mkdir(parents=True, exist_ok=True)
    (d / "asset.json").write_text(json.dumps({"name": C.ASSET, "release": "invented-test", "cases": cases, **extra}))


@pytest.fixture
def data(tmp_path, monkeypatch):
    """A sandboxed data folder that `release.data_root()` reads (`chatlmp.config.DATA`, read when called)."""
    from chatlmp import config

    root = tmp_path / "data"
    root.mkdir()
    monkeypatch.setattr(config, "DATA", root)
    return root


@pytest.mark.parametrize("published", [True, False])
def test_unavailable_before_the_asset_is_in_place_says_fetch_and_build(data, monkeypatch, published):
    """The reason follows the pins (`release.cases.released`), not the real `assets.json`: with the asset's pin filled
    in it says to fetch; without one, that nothing of the release is published."""
    from chatlmp_markets.release import cases as release_cases

    monkeypatch.setattr(release_cases, "released", lambda asset: published and asset == "ieso")
    for p in C.PROVIDERS:
        ok, why = p.available()
        assert not ok and "chatlmp markets fetch ieso" in why and "chatlmp markets build ieso" in why, why
        if published:
            assert "run `chatlmp markets fetch ieso` (the published data release)" in why, why
            assert "not published" not in why and "cannot get it" not in why, why
        else:  # fetch is never offered as working
            assert "nothing of the data release is published yet" in why and "cannot get it today" in why, why
        with pytest.raises(FileNotFoundError, match="markets fetch"):
            p.load()
    assert not C.network_built()


def test_available_after_and_load_gives_the_id_notice_terms_and_studio_costs(data):
    _tiny_case(data / "markets" / "ieso" / "cases" / "dc")
    _tiny_case(data / "markets" / "ieso" / "cases" / "ac", gencost=True)
    _asset(data, {"ieso-osm": "cases/dc", "ieso-ac-osm": "cases/ac"}, osm_extract="invented-extract")
    assert C.network_built()
    dc, ac = C.PROVIDERS
    assert dc.available() == (True, "") and ac.available() == (True, "")
    case = dc.load()
    assert case.id == "ieso-osm" and case.name == dc.title
    assert case.meta["notice"] == dc.notice and "Not IESO's model and not endorsed by IESO" in case.meta["notice"]
    # OpenStreetMap's plants and a placeholder load: EIA's data only assign the US side's stations to areas
    assert "which area each station on the US side is in" in case.meta["notice"]
    assert "placeholder load" in case.meta["notice"]
    assert case.meta["notice"].endswith("Verification: not measured.")  # no label printed, so no label sentence
    assert "AC does not converge yet" in C.PROVIDERS[1].title and "AC-capable" not in C.PROVIDERS[1].title
    assert "OpenStreetMap" in case.meta["terms"] and case.meta["asset"] == {"release": "invented-test",
                                                                             "osm_extract": "invented-extract"}
    assert case.meta["costs"] == "studio" and case.gencost is not None and "studio" in case.meta["cost_models"]
    own = ac.load()
    assert own.id == "ieso-ac-osm" and "costs" not in own.meta  # its own costs are kept
    assert {str(s.name) for s in dc.sources()} >= {"asset.json", "case.npz", "case.json", "verification.json"}


def test_an_asset_json_pointing_outside_its_folder_is_not_followed(data):
    _tiny_case(data / "elsewhere")
    _asset(data, {"ieso-osm": "../../elsewhere", "ieso-ac-osm": "/etc"})
    assert not any(p.available()[0] for p in C.PROVIDERS)


def _verification(checks: dict) -> dict:
    """An invented schema-2 document, built with the shared schema's own helpers (every status and figure made up)."""
    from chatlmp_markets.verify import schema
    from chatlmp_markets.verify.run import summary_line

    doc = {"schema_version": schema.SCHEMA_VERSION, "market": "ieso", "name": "IESO", "built": "2026-11-30T00:00:00Z",
           "case": {"id": "ieso-osm", "folder": "cases/dc", "fingerprint": "0" * 64, "buses": 3, "branches": 3,
                    "generators": 1},
           "hour": None, "inputs": {}, "checks": checks, "labels": schema.labels(checks),
           "label_meaning": schema.meaning("IESO"), "notice": "an invented test document", "publishable": True,
           "local_only": False, "caveats": []}
    doc["summary"] = summary_line(doc)
    return doc


def test_a_verification_in_place_changes_the_notice_line(data):
    """The notice quotes the shared verification line (`verify.reader`): the label, what blocks it, and what the label
    means and does not mean; the user's own run, outside the asset folder, wins over one packed in the asset."""
    from chatlmp_markets.verify import CHECKS, schema

    assert C.verification_line() == "Verification: not measured."
    checks = {c: schema.not_measured(c, "an invented test status") for c in CHECKS}
    checks["N1"] = schema.check("N1", "fail", 0.5, reason="an invented failure")
    doc = _verification(checks)
    assert schema.validate(doc) == [], schema.validate(doc)
    packed = data / "markets" / "ieso" / "verification.json"  # a document packed in the release asset
    packed.parent.mkdir(parents=True)
    packed.write_text(json.dumps(doc))
    line = C.verification_line()
    assert line.startswith("Verification: not matched (blocking: N1, "), line
    assert schema.meaning("IESO").rstrip(".") in line  # what the label means, printed beside it
    assert C.PROVIDERS[0].notice.endswith(line)
    own = C.verification_path()  # the user's own run: <data>/markets/verification/ieso.json, outside the asset
    assert data / "markets" / "ieso" not in own.parents
    own.parent.mkdir(parents=True)
    other = dict(checks, N1=schema.check("N1", "pass", 0.95))
    own.write_text(json.dumps(_verification(other)))
    assert "blocking: N1" not in C.verification_line() and "blocking: N2" in C.verification_line()
    own.write_text("{not json")
    assert C.verification_line() == line  # an unreadable own run counts as absent: the packed one is quoted


def test_the_pages_verify_command_finds_the_release_cases_and_writes_where_the_notice_reads(data):
    """`chatlmp markets verify --market ieso` (docs/markets/ieso.md) needs no --case or --out: it measures the East
    core `east-osm` with `ieso-ac-osm` for S2, both found in the release layout, and writes where the notice reads."""
    from chatlmp_markets.verify.__main__ import default_out, resolve_case

    with pytest.raises(FileNotFoundError, match="markets build east"):
        resolve_case("ieso", None, None)
    _tiny_case(data / "markets" / "east" / "cases" / "east")
    (data / "markets" / "east" / "asset.json").write_text(json.dumps(
        {"name": "east", "release": "invented-test", "cases": {"east-osm": "cases/east"}}))
    _tiny_case(data / "markets" / "ieso" / "cases" / "ac")
    _asset(data, {"ieso-ac-osm": "cases/ac"})
    case, ac = resolve_case("ieso", None, None)
    assert case.resolve() == (data / "markets" / "east" / "cases" / "east").resolve(), case
    assert ac is not None and ac.resolve() == (data / "markets" / "ieso" / "cases" / "ac").resolve(), ac
    assert default_out("ieso", False) == C.verification_path()


def _cli(data, tmp_path, *argv):
    env = kit.env(None, CHATLMP_DATA=str(data), CHATLMP_AGENT_DATA=str(tmp_path / "agent"))
    p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", *argv], capture_output=True, text=True, env=env,
                       timeout=300, stdin=subprocess.DEVNULL)
    return p.returncode, json.loads(p.stdout.strip().splitlines()[-1])


def test_a_dc_power_flow_solves_and_doctor_lists_both_cases_with_their_notice(data, tmp_path):
    _tiny_case(data / "markets" / "ieso" / "cases" / "dc")
    _asset(data, {"ieso-osm": "cases/dc"})
    code, out = _cli(data, tmp_path, "dc", "--case", "ieso-osm")
    assert code == 0, out
    assert "Not IESO's model" in out.get("notice", ""), list(out)
    code, doc = _cli(data, tmp_path, "doctor", "--no-ui")
    body = doc if "cases" in doc else doc["error"]["details"]
    listed = {c["id"]: c for c in body["cases"]}
    for cid in IDS:
        assert cid in listed and "Not IESO's model" in (listed[cid]["notice"] or ""), listed.get(cid)
    assert listed["ieso-osm"]["available"] is True and listed["ieso-ac-osm"]["available"] is False
    assert "chatlmp markets fetch ieso" in listed["ieso-ac-osm"]["reason"]
