"""CAISO's network cases (`cases.py`) on an invented case: unavailable with the fetch and build commands until an asset
holds it, then available, loaded with its id, notice, terms and studio costs, solved by a DC power flow through the agent
CLI and listed by `chatlmp doctor` with its notice. An `asset.json` that points outside its folder is not followed, and
a `verification.json` in place changes the notice. Every folder is a fresh one in the package's sandbox; the four buses,
the generator and the load are invented and stand for no real place."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

import hardening_support as H
from chatlmp_caiso import cases as C

INVENTED = "SYNTHETIC: an invented four-bus case for the CAISO provider tests; no real network, place or unit."


def invented_case(case_id: str):
    """Four invented buses in a ring, one gas generator and one load, no costs (the provider adds studio costs)."""
    from chatlmp.model.case import Case

    bus = np.zeros((4, 13))
    bus[:, 0] = [1, 2, 3, 4]
    bus[:, 1] = [3, 1, 1, 1]  # bus 1 the reference
    bus[2, 2] = 80.0  # an invented load of 80 MW at bus 3
    bus[:, 6], bus[:, 7], bus[:, 9], bus[:, 10], bus[:, 11], bus[:, 12] = 1, 1.0, 230.0, 1, 1.1, 0.9
    gen = np.zeros((1, 21))
    gen[0, :10] = [1, 80.0, 0, 50, -50, 1.0, 100, 1, 200.0, 0]
    branch = np.zeros((4, 13))
    for i, (f, t) in enumerate(((1, 2), (2, 3), (3, 4), (4, 1))):
        branch[i, :11] = [f, t, 0.01, 0.1, 0.02, 150, 150, 150, 0, 0, 1]
        branch[i, 11:] = [-360, 360]
    return Case(id=case_id, name="invented", base_mva=100.0, bus=bus, gen=gen, branch=branch,
                bus_names=["ALPHA 230", "BRAVO 230", "CHARLIE 230", "DELTA 230"],
                bus_lon=np.array([-120.0, -119.9, -119.9, -120.0]), bus_lat=np.array([37.0, 37.0, 36.9, 36.9]), geo=True,
                bus_sub=np.arange(4), sub_names={0: "ALPHA", 1: "BRAVO", 2: "CHARLIE", 3: "DELTA"},
                area_names={1: "INVENTED"}, branch_kind=np.array(["line"] * 4, dtype=object),
                branch_ckt=["1"] * 4, gen_fuel=["gas"], meta={"note": INVENTED})


def place_asset(data: Path, cases: dict[str, str], *, with_files: bool = True) -> Path:
    """An invented `caiso` asset under `<data>/markets/caiso`: `asset.json` naming `cases` (id -> folder), and each
    named folder written as the core's case writer writes it (`write`)."""
    root = data / "markets" / C.ASSET
    root.mkdir(parents=True, exist_ok=True)
    (root / "SYNTHETIC").write_text(INVENTED + "\n")
    (root / "asset.json").write_text(json.dumps({"asset": C.ASSET, "release": "invented-0", "osm_extract": "invented",
                                                 "cases": cases}))
    if with_files:
        for cid, rel in cases.items():
            write(invented_case(cid), root / rel)
    return root


def write(case, out: Path) -> None:
    """The core's two files, `case.npz` without a gencost table (`write_case` stores a missing one as an object array,
    which `read_case` refuses to unpickle), so the provider's studio costs are what the case gets."""
    from chatlmp.osm_region.case import write_case

    write_case(case, out)
    np.savez_compressed(out / "case.npz", bus=case.bus, gen=case.gen, branch=case.branch)


@pytest.fixture
def data(monkeypatch, request):
    """A fresh data folder for one test, as `chatlmp.config.DATA` (the release layout reads it when called)."""
    from chatlmp import config

    d = H.fresh(f"cases-{request.node.name[:60]}") / "data"
    d.mkdir()
    monkeypatch.setattr(config, "DATA", d)
    monkeypatch.delenv("CHATLMP_DATA", raising=False)  # the package's own folder (<data>/caiso) follows it too
    return d


@pytest.mark.parametrize("published", [True, False])
def test_unavailable_until_an_asset_holds_it_and_says_how_to_get_it(data, monkeypatch, published):
    """The reason follows the pins (`release.cases.released`), not the real `assets.json`: with the asset's pin filled
    in it says to fetch; without one, that the release is not published and the fetch refuses."""
    from chatlmp_markets.release import cases as release_cases

    monkeypatch.setattr(release_cases, "released", lambda asset: published and asset == "caiso")
    for p in C.PROVIDERS:
        ok, why = p.available()
        assert ok is False and "markets build caiso" in why and "docs/markets/data.md" in why
        if published:
            assert "run `chatlmp markets fetch caiso` (the published data release)" in why, why
            assert "not published" not in why and "refuses" not in why, why
        else:  # fetch is never offered as working
            assert "not published yet" in why and "refuses until a commit pins it" in why, why
        with pytest.raises(FileNotFoundError, match="markets fetch caiso"):
            p.load()
        assert p.reconstructed is True and p.notice.endswith("Verification: not measured.")
        assert "Not CAISO's model and not endorsed by CAISO" in p.notice and "trading decisions" in p.notice
    assert [p.id for p in C.PROVIDERS] == ["caiso-osm", "caiso-ac-osm"]
    assert "DC" in C.PROVIDERS[0].title and "AC does not converge yet" in C.PROVIDERS[1].title
    assert "AC-capable" not in C.PROVIDERS[1].title + C.PROVIDERS[1].description
    assert "placeholder load" in C.PROVIDERS[0].description and "EIA-930 load is placed" in C.TERMS


def test_available_and_loaded_with_its_notice_terms_and_costs(data):
    place_asset(data, {"caiso-osm": "cases/caiso", "caiso-ac-osm": "cases/caiso-ac"})
    p = C.CaisoCaseProvider("caiso-osm")
    assert p.available() == (True, "")
    assert {x.name for x in p.sources()} == {"asset.json", "caiso.json", "verification.json", "case.npz", "case.json"}
    case = p.load()
    assert case.id == "caiso-osm" and case.name == p.title and case.meta["notice"] == p.notice
    assert "OpenStreetMap" in case.meta["terms"] and case.meta["asset"] == {"release": "invented-0",
                                                                            "osm_extract": "invented"}
    assert case.meta["costs"] == "studio" and case.gencost is not None and len(case.gencost) == 1


def test_an_asset_pointing_outside_its_folder_is_not_followed(data):
    outside = data / "elsewhere"
    write(invented_case("caiso-osm"), outside)
    place_asset(data, {"caiso-osm": "../../elsewhere"}, with_files=False)
    ok, why = C.CaisoCaseProvider("caiso-osm").available()
    assert ok is False and "markets build caiso" in why


def invented_verification(checks: dict) -> dict:
    """A schema-2 document for CAISO, built from the shared schema's helpers (the invented case named in it stands for
    no real network), with the summary line the verifier adds."""
    from chatlmp_markets.verify import run as R
    from chatlmp_markets.verify import schema as S

    doc = {"schema_version": S.SCHEMA_VERSION, "market": C.ASSET, "name": "California ISO",
           "built": "2026-12-01T00:00:00Z",
           "case": {"id": "west-osm", "folder": "west", "fingerprint": "0" * 16, "buses": 4, "branches": 4,
                    "generators": 1},
           "hour": None, "inputs": {}, "checks": checks, "labels": S.labels(checks), "label_meaning": S.meaning("CAISO"),
           "notice": INVENTED, "publishable": True, "local_only": False, "caveats": []}
    assert S.validate(doc) == [], S.validate(doc)
    doc["summary"] = R.summary_line(doc)
    return doc


def test_a_verification_in_place_changes_the_notice(data):
    from chatlmp_markets.verify import reader
    from chatlmp_markets.verify.schema import CHECKS, check, not_measured

    p, ac = C.CaisoCaseProvider("caiso-osm"), C.CaisoCaseProvider("caiso-ac-osm")
    assert p.notice.endswith("Verification: not measured.")
    checks = {c: not_measured(c, "invented: not run") for c in CHECKS}
    checks["N1"] = check("N1", "fail", 0.5, reason="invented")
    packed = data / "markets" / "caiso" / "verification.json"  # one packed in the asset
    packed.parent.mkdir(parents=True, exist_ok=True)
    packed.write_text(json.dumps(invented_verification(checks)))
    assert "Verification: not matched (blocking: N1, N2, N3" in p.notice
    assert "Matched means the case is consistent with the public data" in p.notice  # a printed label says what it means
    assert "match CAISO's" in p.notice and "only runs on your machine" in p.notice
    own = reader.verification_path(C.ASSET)  # what `markets verify --market caiso` writes, outside every asset, wins
    assert own == data / "markets" / "verification" / "caiso.json" and own in C.verification_files()
    own.parent.mkdir(parents=True, exist_ok=True)
    checks = {c: check(c, "pass", 1.0) for c in CHECKS} | {"N4": check("N4", "reported", 0.1),
                                                          "P1": not_measured("P1", "invented: no prices")}
    own.write_text(json.dumps(invented_verification(checks)))
    mine = reader.verification_line(C.ASSET, packed.parent)  # worded by the shared reader, which names your own run
    assert p.notice.endswith(mine) and "matched (blocking: P1). Matched means" in mine
    assert ac.notice == p.notice  # one line for the market: the verifier measures CAISO on the West network
    own.write_text("{not json")  # an unreadable file counts as absent: the asset's own is next
    assert "Verification: not matched (blocking: N1" in p.notice


def _cli(env, *args):
    p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", *args], capture_output=True, text=True, env=env,
                       stdin=subprocess.DEVNULL, timeout=240, cwd=H.ROOT)
    lines = [x for x in p.stdout.splitlines() if x.strip()]
    return p, (json.loads(lines[-1]) if lines else None)


def test_a_dc_power_flow_solves_and_doctor_lists_both_cases_with_their_notice():
    box = H.fresh("cases-cli")
    data = box / "data"
    place_asset(data, {"caiso-osm": "cases/caiso"})
    env = H.environment(box / "files", box / "results", CHATLMP_DATA=str(data), CHATLMP_AGENT_DATA=str(box / "agent"))
    p, doc = _cli(env, "dc", "--case", "caiso-osm")
    assert p.returncode == 0, p.stdout[-2000:] + p.stderr[-2000:]
    assert doc["provenance"]["case"]["id"] == "caiso-osm" and "Not CAISO's model" in doc.get("notice", ""), doc
    _, doc = _cli(env, "doctor")
    rows = (doc.get("cases") or doc.get("error", {}).get("details", {}).get("cases") or [])
    by = {r["id"]: r for r in rows}
    assert {"caiso-osm", "caiso-ac-osm"} <= set(by), list(by)
    assert by["caiso-osm"]["available"] is True and by["caiso-ac-osm"]["available"] is False
    for cid in ("caiso-osm", "caiso-ac-osm"):
        assert "Approximate public reconstruction of the CAISO" in by[cid].get("notice", ""), by[cid]
