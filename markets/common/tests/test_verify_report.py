"""`chatlmp markets verify`: the verification.json schema and label rule, and a whole run on an invented six-bus case
with invented EIA-shaped inputs (G1, L1, L2, S1-S3 measured; N1-N4 not measured without a network report; P1 local
only, on an invented price file).

# INVENTED: every case, unit, county, sale, demand figure and price in this file is made up; none is real data.
"""
from __future__ import annotations

import json
from pathlib import Path
import math

import numpy as np
import pandas as pd
import pytest
from chatlmp.model.case import Case
from chatlmp.osm_region.case import write_case

from chatlmp_markets.verify import CHECKS, JSON_SCHEMA, MATCHED, labels, validate
from chatlmp_markets.verify import run as R
from chatlmp_markets.verify.schema import SCHEMA_VERSION, check, not_measured


# ---- the schema and the label rule ------------------------------------------------------------------------------
def _checks(**status) -> dict:
    out = {}
    for cid in CHECKS:
        st = status.get(cid, "reported" if cid == "N4" else "pass")
        out[cid] = check(cid, st, 1.0, {"x": 1}, reason="because" if st in ("fail", "not_measured",
                                                                            "not_applicable") else "")
    return out


def _doc(checks: dict, publishable: bool = True) -> dict:
    from chatlmp_markets.verify.schema import meaning

    return {"schema_version": SCHEMA_VERSION, "market": "pjm", "name": "x", "built": "2026-01-01T00:00:00Z",
            "case": {"id": "c", "folder": "c", "fingerprint": "0", "buses": 1, "branches": 1, "generators": 1},
            "hour": None, "inputs": {}, "checks": checks, "labels": labels(checks), "label_meaning": meaning("PJM"),
            "notice": "INVENTED", "publishable": publishable, "local_only": not publishable, "caveats": []}


def test_a_version_1_document_stays_valid_by_its_own_rules():
    # a file written before version 2 (ERCOT's committed one, say) has no notice or local_only: it validates by the
    # rules it was written under until its producer writes it again; a version-2 document must carry both
    doc = _doc(_checks(), publishable=False)  # P1 passes in this fixture, so the file is not publishable
    old = {k: v for k, v in doc.items() if k not in ("notice", "local_only", "label_meaning")}
    assert validate({**old, "schema_version": 1}) == []
    assert "missing 'notice'" in validate(old)
    assert validate({**doc, "schema_version": 3})[0].startswith("schema_version 3")


def test_every_check_passing_is_verified():
    lab = labels(_checks())
    assert lab["label"] == "verified" and lab["matched"] and lab["verified"] and lab["blocking"] == []


def test_matched_needs_the_case_to_solve():
    lab = labels(_checks(S1="fail", P1="not_measured"))
    assert lab["label"] == "not matched" and lab["blocking"][0] == "S1"


def test_the_label_says_what_it_does_not_mean():
    from chatlmp_markets.verify.schema import meaning

    m = meaning("PJM")
    assert m.startswith("Matched means the case is consistent with the public data it was built from")
    assert "does not mean its topology, impedances, ratings, flows or prices match PJM's" in m
    assert "at least 24 hours" in m


def test_p1_not_measured_leaves_matched():
    lab = labels(_checks(P1="not_measured"))
    assert lab["label"] == "matched" and lab["blocking"] == ["P1"]


def test_n2_not_applicable_does_not_block_but_not_measured_does():
    assert labels(_checks(N2="not_applicable", P1="not_measured"))["matched"]
    lab = labels(_checks(G1="not_measured", P1="not_measured"))
    assert lab["label"] == "not matched" and lab["blocking"][0] == "G1" and "G1" in lab["not_measured"]


def test_a_failure_blocks_and_is_named():
    lab = labels(_checks(L2="fail"))
    assert lab["label"] == "not matched" and "L2" in lab["blocking"] and lab["failing"] == ["L2"]


def test_validate_accepts_a_well_formed_document():
    assert validate(_doc(_checks(), publishable=False)) == []


@pytest.mark.parametrize("break_it, says", [
    (lambda d: d["checks"].pop("S2"), "expected exactly"),
    (lambda d: d["checks"]["G1"].update(status="fail"), "needs its reason"),
    (lambda d: d["checks"]["G1"].update(status="reported"), "never just reported"),
    (lambda d: d["checks"]["L1"].update(status="not_applicable", reason="r"), "only N2"),
    (lambda d: d["checks"]["N4"].update(status="pass"), "has no bar"),
    (lambda d: d["labels"].update(label="matched"), "labels.label"),
    (lambda d: d.update(publishable=True), "publishable: false"),
    (lambda d: d.update(local_only=False), "local_only: true"),
    (lambda d: d["checks"]["P1"].update(status="reported"), "never just reported"),
    (lambda d: d.update(label_meaning="matched"), "label_meaning"),
    (lambda d: d.pop("caveats"), "missing 'caveats'"),
    (lambda d: d.pop("notice"), "missing 'notice'"),
])
def test_validate_names_what_is_wrong(break_it, says):
    d = _doc(_checks(), publishable=False)  # every check passing, P1 among them: "verified"
    break_it(d)
    errs = validate(d)
    assert any(says in e for e in errs), errs


def test_ac_with_synthetic_compensation_is_its_own_status_never_a_pass():
    from chatlmp_markets.verify.schema import COMPENSATED

    checks = _checks()
    checks["S2"] = check("S2", COMPENSATED, 0.95, {"compensation": "shunt capacitors at 12 buses, 400 MVAr"})
    lab = labels(checks)
    assert lab["label"] == "matched" and lab["blocking"] == ["S2"]
    assert lab["qualified"] == ["S2: AC converges with synthetic reactive compensation"]
    assert validate(_doc(checks, publishable=False)) == []
    bare = _checks()
    bare["S2"] = check("S2", COMPENSATED, 0.95, {"x": 1})
    assert any("must say what was added" in e for e in validate(_doc(bare, publishable=False)))
    other = _checks()
    other["S3"] = {**other["S3"], "status": COMPENSATED, "figures": {"compensation": "x"}}
    assert any("only S2" in e for e in validate(_doc(other, publishable=False)))
    with pytest.raises(ValueError, match="status"):
        check("S3", COMPENSATED, 1.0, {"compensation": "x"})
    from chatlmp_markets.verify.schema import STATUSES

    assert COMPENSATED not in STATUSES  # every check's statuses; S2 alone adds this one


def _radial() -> Case:
    """A source at bus 1 feeding 80 MW over a long 69 kV radial to bus 3: the far end sags below 0.9 pu without
    reactive support. # INVENTED"""
    bus = np.array([[1, 3, 0, 0, 0, 0, 1, 1, 0, 138, 1, 1.1, 0.9],
                    [2, 1, 0, 0, 0, 0, 1, 1, 0, 69, 1, 1.1, 0.9],
                    [3, 1, 80, 40, 0, 0, 1, 1, 0, 69, 1, 1.1, 0.9]], dtype=float)
    gen = np.zeros((1, 21))
    gen[0, [0, 7, 8, 3, 4, 5, 6]] = [1, 1, 500, 300, -300, 1.0, 500]
    br = np.zeros((2, 13))
    br[0] = [1, 2, 0.005, 0.05, 0.0, 300, 300, 300, 1.0, 0, 1, -360, 360]
    br[1] = [2, 3, 0.04, 0.12, 0.0, 300, 300, 300, 0, 0, 1, -360, 360]
    return Case(id="radial", name="invented radial", base_mva=100.0, bus=bus, gen=gen, branch=br,
                gencost=np.array([[2, 0, 0, 3, 0.0, 10.0, 0.0]]), bus_names=["Src 138", "Mid 69", "End 69"],
                bus_lat=np.array([40.0, 40.1, 40.2]), bus_lon=np.array([-80.0, -80.0, -80.0]), geo=True,
                area_names={1: "PJM"}, gen_fuel=["gas"])


def test_s2_with_synthetic_compensation_is_qualified_and_keeps_both_runs():
    from chatlmp.engine.network import topology
    from chatlmp.model.case import PG
    from chatlmp_markets.verify import checks as C
    from chatlmp_markets.verify.schema import COMPENSATED

    case = _radial()
    pg = np.array([80.0])
    theta = np.zeros(3)
    without, _ = C.s2_at(case, pg, theta)
    assert without["status"] == "fail" and without["figures"]["vm_min"] < 0.9
    entry, result = C.s2_with_compensation(case, pg, theta, without)
    f = entry["figures"]
    assert entry["status"] == COMPENSATED and result.converged
    assert f["without_compensation"]["vm_min"] < 0.9 and f["with_synthetic_compensation"]["vm_min"] >= 0.9
    comp = f["compensation"]
    # buses by row (End 69 is row 2), never by OpenStreetMap's name
    assert comp["rule"].startswith("synthetic:") and comp["total_mvar"] > 0 and comp["largest"][0][0] == 2
    assert comp["largest"][0][2] <= 30.0  # the 69 kV cap
    # the full per-bus record, with names, rides beside the entry for the caller to write to the data folder, never in
    # the document
    assert "per_bus" not in comp and entry["per_bus"][0] == ["End 69", 69.0, comp["largest"][0][2], "synthetic"]
    assert case.bus[:, 5].sum() == 0 and case.meta.get("bus_shunt_synthetic_mvar") is None  # the input is untouched
    assert topology(case).live.all() and case.gen[0, PG] == 0
    checks = _checks()
    checks["S2"] = entry
    assert labels(checks)["qualified"] == ["S2: AC converges with synthetic reactive compensation"]


def test_check_refuses_unknown_ids_and_statuses():
    with pytest.raises(ValueError, match="unknown check"):
        check("Z9", "pass")
    with pytest.raises(ValueError, match="status"):
        check("G1", "ok")
    assert not_measured("G1", "why")["reason"] == "why"


def test_the_matched_set_includes_the_case_solving():
    assert MATCHED == ("N1", "N2", "N3", "G1", "L1", "L2", "S1")


# ---- a whole run on an invented case -----------------------------------------------------------------------------
def _case() -> Case:
    """Six buses: 1-3 in area 1 ("PJM") near (40.0, -76.0), 4-6 in area 2 ("MISO") near (41.0, -88.0)."""
    bus = np.array([
        # id type Pd Qd Gs Bs area Vm Va kV zone Vmax Vmin
        [1, 3, 50, 0, 0, 0, 1, 1, 0, 230, 1, 1.1, 0.9],
        [2, 1, 50, 0, 0, 0, 1, 1, 0, 138, 1, 1.1, 0.9],
        [3, 1, 50, 0, 0, 0, 1, 1, 0, 138, 1, 1.1, 0.9],
        [4, 2, 100, 0, 0, 0, 2, 1, 0, 345, 1, 1.1, 0.9],
        [5, 2, 100, 0, 0, 0, 2, 1, 0, 345, 1, 1.1, 0.9],
        [6, 1, 100, 0, 0, 0, 2, 1, 0, 345, 1, 1.1, 0.9],
    ], dtype=float)
    gen = np.zeros((3, 21))
    gen[:, [0, 7, 8, 3, 4, 5, 6]] = [[1, 1, 100, 50, -30, 1, 100], [4, 1, 800, 400, -240, 1, 800],
                                     [5, 1, 300, 150, -90, 1, 300]]
    br = np.zeros((7, 13))
    pairs = [(1, 2), (2, 3), (1, 3), (3, 4), (4, 5), (5, 6), (4, 6)]
    for k, (f, t) in enumerate(pairs):
        br[k, :] = [f, t, 0.002, 0.02, 0.02, 1000, 1000, 1000, 0, 0, 1, -360, 360]
    br[3, 5] = 200  # the tie
    return Case(id="invented6", name="invented six-bus case", base_mva=100.0, bus=bus, gen=gen, branch=br,
                gencost=np.array([[2, 0, 0, 3, 0.0, 1.0, 0.0]] * 3),
                bus_names=[f"B{i}" for i in range(1, 7)],
                bus_lat=np.array([40.0, 40.05, 40.1, 41.0, 41.05, 41.1]),
                bus_lon=np.array([-76.0, -75.95, -75.9, -88.0, -87.95, -87.9]), geo=True,
                bus_sub=np.arange(6), sub_names={i: f"S{i}" for i in range(6)}, area_names={1: "PJM", 2: "MISO"},
                gen_fuel=["gas", "gas", "wind"], meta={"caveats": ["INVENTED"]})


def _units() -> pd.DataFrame:
    rows = [  # plant near bus 1 (230 kV), plant near bus 3 (138 kV), one 600 km away (never placed)
        dict(plant_id=1, generator_id="G1", plant_name="Invented Gas", state="PA", ba="PJM", lat=40.01, lon=-76.01,
             nameplate_mw=400.0, summer_mw=380.0, energy_source="NG", technology="Natural Gas Fired Combined Cycle",
             fuel="gas", grid_kv=230.0, status="OP", year=2025),
        dict(plant_id=2, generator_id="PV", plant_name="Invented Solar", state="PA", ba="PJM", lat=40.11, lon=-75.89,
             nameplate_mw=100.0, summer_mw=100.0, energy_source="SUN", technology="Solar Photovoltaic", fuel="solar",
             grid_kv=138.0, status="OP", year=2025),
        dict(plant_id=3, generator_id="C1", plant_name="Invented Far Coal", state="PA", ba="PJM", lat=45.0,
             lon=-70.0, nameplate_mw=5.0, summer_mw=5.0, energy_source="BIT", technology="Conventional Steam Coal",
             fuel="coal", grid_kv=np.nan, status="OP", year=2025),
        dict(plant_id=4, generator_id="X", plant_name="Invented Elsewhere", state="IL", ba="MISO", lat=41.0,
             lon=-88.0, nameplate_mw=999.0, summer_mw=999.0, energy_source="NG", technology="", fuel="gas",
             grid_kv=345.0, status="OP", year=2025),
    ]
    return pd.DataFrame(rows)


EIA930_HEADER = ("Balancing Authority,Data Date,Hour Number,Local Time at End of Hour,UTC Time at End of Hour,"
                 "Demand (MW),Net Generation (MW),Total Interchange (MW),"
                 "Net Generation (MW) from Solar without Integrated Battery Storage")


@pytest.fixture
def inputs(tmp_path, monkeypatch):
    """Invented EIA-shaped inputs: the EIA-930 CSV and the gazetteer as files, the EIA-860 and EIA-861 workbooks as
    frames (their readers are tested with their own fixtures)."""
    import chatlmp_markets.fleet as F
    import chatlmp_markets.load as L

    folder = tmp_path / "eia"
    folder.mkdir()
    csv = folder / "EIA930_BALANCE_2026_Jan_Jun.csv"
    csv.write_text(EIA930_HEADER + "\n"
                   "PJM,01/15/2026,15,01/15/2026 3:00:00 PM,01/15/2026 8:00:00 PM,300,350,50,60\n"
                   "MISO,01/15/2026,14,01/15/2026 2:00:00 PM,01/15/2026 8:00:00 PM,300,300,0,0\n")
    gaz = folder / "2024_Gaz_counties_national.txt"
    gaz.write_text("USPS\tGEOID\tANSICODE\tNAME\tALAND\tAWATER\tALAND_SQMI\tAWATER_SQMI\tINTPTLAT\tINTPTLONG   \n"
                   "PA\t99001\t0\tAlpha County\t1\t0\t1\t0\t40.0\t-76.0\n"
                   "PA\t99003\t0\tBeta County\t1\t0\t1\t0\t40.1\t-75.9\n")
    for name in ("eia8602025.zip", "f8612025.zip"):
        (folder / name).write_bytes(b"INVENTED placeholder: the readers are replaced in this test")
    sales = pd.DataFrame([dict(utility_id=1, utility_name="Invented Utility", state="PA", ba="PJM",
                               service_type="Bundled", sales_mwh=1000.0, year=2025)])
    territories = pd.DataFrame([dict(utility_id=1, state="PA", county="Alpha"),
                                dict(utility_id=1, state="PA", county="Beta")])
    monkeypatch.setattr(F, "read_units", lambda path, cache_dir=None: _units())
    monkeypatch.setattr(L, "read_sales", lambda path: sales)
    monkeypatch.setattr(L, "read_territories", lambda path: territories)
    return R.Inputs(eia860=folder / "eia8602025.zip", eia861=folder / "f8612025.zip", eia930=[csv], counties=gaz)


@pytest.fixture
def case_dir(tmp_path):
    out = tmp_path / "case"
    write_case(_case(), out)
    return out


def test_a_whole_run_measures_generation_load_and_the_solves(case_dir, inputs):
    doc = R.verify("pjm", case_dir, inputs)
    assert validate(doc) == []
    c = doc["checks"]
    g1 = c["G1"]
    assert g1["status"] == "fail" and g1["figures"]["footprint_mw"] == pytest.approx(505.0)
    assert g1["figures"]["placed_mw"] == pytest.approx(500.0) and "coal" in g1["reason"]
    assert c["L1"]["status"] == "pass" and c["L1"]["value"] == pytest.approx(1.0)
    assert doc["hour"] == "2026-01-15T20:00Z"
    assert c["S1"]["status"] == "pass" and c["S1"]["figures"]["islands"] == 1
    assert c["S3"]["status"] == "pass"
    assert c["L2"]["status"] in ("pass", "fail") and c["L2"]["figures"]["eia930_mw"] == 50.0
    assert c["S2"]["status"] in ("pass", "fail") and "converged" in c["S2"]["figures"]
    for cid in ("N1", "N2", "N3", "N4", "P1"):
        assert c[cid]["status"] == "not_measured" and c[cid]["reason"]
    assert doc["labels"]["label"] == "not matched" and doc["publishable"] is True
    fleet = doc["injections"]["fleet"]
    assert fleet["added_gens"] == 2 and fleet["removed_gens"] == 1
    assert doc["injections"]["load"]["demand_mw"] == 300
    assert doc["case"]["folder"] == "case" and "/" not in doc["case"]["folder"]


def test_the_area_load_is_the_hours_demand_and_the_case_files_are_untouched(case_dir, inputs):
    before = {p.name: p.read_bytes() for p in case_dir.iterdir()}
    doc = R.verify("pjm", case_dir, inputs)
    assert doc["checks"]["L1"]["figures"]["model_mw"] == pytest.approx(300.0)
    assert {p.name: p.read_bytes() for p in case_dir.iterdir()} == before


def test_a_market_eia_does_not_cover_is_not_measured_with_the_reason(tmp_path, inputs):
    case = _case()
    case.area_names = {1: "IESO", 2: "MISO"}
    write_case(case, tmp_path / "ieso")
    doc = R.verify("ieso", tmp_path / "ieso", inputs)
    for cid in ("G1", "L1", "L2"):
        assert doc["checks"][cid]["status"] == "not_measured" and "Ontario" in doc["checks"][cid]["reason"]
    assert doc["checks"]["S1"]["status"] == "pass" and doc["checks"]["S3"]["status"] == "pass"


def test_missing_inputs_are_not_measured_never_passed(case_dir):
    doc = R.verify("pjm", case_dir, R.Inputs())
    for cid in ("G1", "L1", "L2"):
        assert doc["checks"][cid]["status"] == "not_measured"
    assert doc["labels"]["label"] == "not matched"


def test_p1_is_local_only_on_an_invented_price_file(case_dir, inputs, tmp_path):
    prices = tmp_path / "invented-prices.csv"
    prices.write_text("# INVENTED: not real prices\nlocation,lmp,congestion,hour\nHUB_A,30.0,1.0,2026-01-15T20:00Z\n"
                      "HUB_B,31.0,2.0,2026-01-15T20:00Z\nZONE_C,20.0,-6.0,2026-01-15T20:00Z\n"
                      "ZONE_D,19.0,-7.0,2026-01-15T20:00Z\n")
    pmap = tmp_path / "invented-map.csv"
    pmap.write_text("# INVENTED: not a real node map\nlocation,bus\nHUB_A,1\nHUB_A,2\nHUB_B,B3\nZONE_C,4\nZONE_D,B6\n"
                    "ZONE_D,99\n")
    doc = R.verify("pjm", case_dir, inputs, prices=prices, location_map=pmap)
    p1 = doc["checks"]["P1"]
    # one hour compared: the figures are shown, but the bar needs 24 hours, so P1 is not measured, never a pass
    assert p1["status"] == "not_measured" and "24" in p1["reason"] and p1["figures"]["local_only"] is True
    assert p1["figures"]["hours_compared"] == 1 and p1["figures"]["location_hours"] == 4
    assert p1["figures"]["map_entries_unknown"] == 1
    assert doc["publishable"] is False and doc["local_only"] is True and validate(doc) == []
    out = R.write(doc, tmp_path / "out" / "verification-local.json")
    back = json.loads(out.read_text())
    assert back["publishable"] is False and back["checks"]["P1"]["status"] == "not_measured"


def test_p1_has_a_bar_over_24_hours():
    from chatlmp_markets.verify.prices import p1

    case = _case()
    published = pd.DataFrame({"location": ["A", "B", "C"] * 24, "lmp": [30.0, 20.0, 10.0] * 24,  # INVENTED
                              "congestion": [5.0, -1.0, -6.0] * 24,
                              "hour": [f"2030-01-01T{h:02d}:00Z" for h in range(24) for _ in range(3)]})
    pmap = pd.DataFrame({"location": ["A", "B", "C"], "bus": ["1", "2", "4"]})
    # model congestion (LMP - λ 20) +11, -1, -11 against published +5, -1, -6: every sign agrees
    good = [(f"2030-01-01T{h:02d}:00Z", np.array([31.0, 19.0, 0.0, 9.0, 0.0, 0.0]), 20.0) for h in range(24)]
    ok = p1(case, good, published, pmap)
    assert ok["status"] == "pass" and ok["figures"]["hours_compared"] == 24 and ok["value"] > 0.99
    bad = [(h, -lmp, lam) for h, lmp, lam in good]
    assert p1(case, bad, published, pmap)["status"] == "fail"
    assert p1(case, good[:23], published, pmap)["status"] == "not_measured"
    # the bar counts distinct hours: 24 solves of one hour are one hour compared, and never fill it
    same = [good[0]] * 24
    once = p1(case, same, published, pmap)
    assert once["status"] == "not_measured" and once["figures"]["hours_compared"] == 1
    assert once["figures"]["hours_solved"] == 1 and once["figures"]["solves_left_out"] == 23
    # a solve without an hour is never compared
    assert p1(case, [(None, *good[0][1:])] * 24, published, pmap)["figures"]["hours_compared"] == 0


def test_a_price_file_without_hours_is_refused(tmp_path):
    from chatlmp_markets.verify.prices import read_published

    flat = tmp_path / "invented-prices.csv"  # INVENTED: 24 rows of one location and no hour
    flat.write_text("location,lmp\n" + "HUB_A,30.0\n" * 24)
    with pytest.raises(ValueError, match="needs the column"):
        read_published(flat)
    odd = tmp_path / "invented-bad-hour.csv"
    odd.write_text("location,lmp,hour\nHUB_A,30.0,2030-01-01T01:00Z\nHUB_B,31.0,not an hour\n")
    with pytest.raises(ValueError, match="does not parse"):
        read_published(odd)


def test_miso_offers_no_price_comparison(tmp_path, inputs):
    case = _case()
    case.area_names = {1: "MISO", 2: "PJM"}
    write_case(case, tmp_path / "m")
    prices = tmp_path / "p.csv"
    prices.write_text("location,lmp\nA,1\n")
    # price files are refused before anything is read, with MISO's terms named
    with pytest.raises(ValueError, match="derivative works"):
        R.verify("miso", tmp_path / "m", inputs, prices=prices, location_map=prices)
    doc = R.verify("miso", tmp_path / "m", inputs)
    assert doc["checks"]["P1"]["status"] == "not_measured" and "derivative works" in doc["checks"]["P1"]["reason"]
    assert doc["publishable"] is True and doc["price_comparison"] is False
    assert "not price-verified" in doc["ceiling"] and doc["ceiling"] in doc["summary"]
    # the most MISO can be: every check but P1 passing gives "matched, not price-verified", never "verified"
    from chatlmp_markets.verify.schema import CHECKS, labels

    passing = {c: {"status": "pass"} for c in CHECKS}
    passing["N4"] = {"status": "reported"}
    assert labels(passing, price_comparison=False)["label"] == "matched, not price-verified"
    assert labels(passing)["label"] == "verified"


def test_p1_needs_both_files(case_dir, inputs, tmp_path):
    prices = tmp_path / "p.csv"
    prices.write_text("location,lmp\nA,1\n")
    doc = R.verify("pjm", case_dir, inputs, prices=prices)
    assert doc["checks"]["P1"]["status"] == "not_measured" and doc["publishable"] is False


def test_network_checks_come_from_the_build_report(case_dir, inputs, tmp_path):
    from chatlmp_markets.verify.caseio import fingerprint

    body = {"checks": {
        "N1": {"status": "pass", "value": 0.97, "figures": {"by_kv": {"345": 0.98}}},
        "N2": {"status": "not_applicable", "value": None, "figures": {}, "reason": "no official figure"},
        "N3": {"status": "fail", "value": 0.8, "figures": {"pairs": "8/10"}, "reason": "two pairs missing"},
        "N4": {"status": "reported", "value": 0.4, "figures": {"records": 0.4}}}}
    rep = tmp_path / "network-checks.json"
    # a report that names no fingerprint and lists no case is refused: nothing ties its figures to this case
    rep.write_text(json.dumps(body))
    with pytest.raises(ValueError, match="nothing ties"):
        R.verify("pjm", case_dir, inputs, network_checks=rep)
    rep.write_text(json.dumps({**body, "fingerprint": fingerprint(case_dir)}))
    doc = R.verify("pjm", case_dir, inputs, network_checks=rep)
    assert [doc["checks"][c]["status"] for c in ("N1", "N2", "N3", "N4")] == ["pass", "not_applicable", "fail",
                                                                            "reported"]
    assert validate(doc) == []
    # N2 not applicable counts toward matched unmeasured, and says so
    assert doc["checks"]["N2"]["by_construction"] and doc["labels"]["counted_unmeasured"] == ["N2"]
    assert doc["checks"]["N1"]["figures"]["case_tie"] == "fingerprint matches"
    # the report is an input of the document, by name and sha256, and the command that reproduces it names it
    assert doc["inputs"]["network_checks"]["file"] == "network-checks.json" and doc["inputs"]["network_checks"]["sha256"]
    assert "--network-checks <network-checks>" in doc["reproduce"]["command"]


def test_packing_a_release_does_not_change_a_cases_fingerprint(case_dir, tmp_path):
    """What the packer stamps on `case.json` (`meta.terms`, `meta.osm_extract`) is not the network's content: a
    verification measured on a build ties to the released asset made from it."""
    import shutil

    from chatlmp_markets.release.packer import _stamped_case
    from chatlmp_markets.verify.caseio import fingerprint

    packed = tmp_path / "packed"
    shutil.copytree(case_dir, packed)
    (packed / "case.json").write_bytes(_stamped_case(packed / "case.json", "invented-extract-2026-01-01"))
    meta = json.loads((packed / "case.json").read_text())["meta"]
    assert meta["terms"] and meta["osm_extract"] == "invented-extract-2026-01-01"
    assert fingerprint(packed) == fingerprint(case_dir)
    doc = json.loads((packed / "case.json").read_text())
    doc["meta"]["base_mva"] = "changed"  # any other change is still a different network
    (packed / "case.json").write_text(json.dumps(doc))
    assert fingerprint(packed) != fingerprint(case_dir)


def test_a_network_check_report_of_another_build_is_refused(case_dir, inputs, tmp_path):
    from chatlmp_markets.verify.caseio import fingerprint

    body = {"N1": {"status": "pass", "value": 0.97, "figures": {}}}
    rep = tmp_path / "n.json"
    rep.write_text(json.dumps({"market": "pjm", "case": {"id": "invented6", "fingerprint": "0" * 64}, "checks": body}))
    with pytest.raises(ValueError, match="another build"):
        R.verify("pjm", case_dir, inputs, network_checks=rep)
    rep.write_text(json.dumps({"market": "pjm", "case": {"id": "west-osm"}, "checks": body}))
    with pytest.raises(ValueError, match="measures the case 'west-osm'"):
        R.verify("pjm", case_dir, inputs, network_checks=rep)
    rep.write_text(json.dumps({"market": "pjm", "case": {"id": "invented6", "fingerprint": fingerprint(case_dir)},
                               "checks": body}))
    doc = R.verify("pjm", case_dir, inputs, network_checks=rep)
    assert doc["checks"]["N1"]["figures"]["case_tie"] == "fingerprint matches"
    rep.write_text(json.dumps({"market": "pjm", "summary": "not a report"}))
    with pytest.raises(ValueError, match="not a network-check report"):
        R.verify("pjm", case_dir, inputs, network_checks=rep)


def test_a_report_listing_its_cases_is_tied_by_case_npz_checksum(case_dir, inputs, tmp_path):
    # the network build's own shape: every case of the market, with its case.npz sha256 and whether the checks were
    # measured on its build (the packer copies case.npz unchanged, so a fetched case matches)
    from chatlmp_markets.verify.caseio import file_sha256

    sha = file_sha256(case_dir / "case.npz")
    body = {"N1": {"status": "pass", "value": 0.97, "figures": {}}}

    def report(cases):
        rep = tmp_path / "n.json"
        rep.write_text(json.dumps({"market": "pjm", "cases": cases, "checks": body}))
        return rep

    doc = R.verify("pjm", case_dir, inputs, network_checks=report(
        {"pjm-osm": {"case_npz_sha256": sha, "measured_here": True}}))
    assert doc["checks"]["N1"]["figures"]["case_tie"] == "case.npz checksum matches the report's pjm-osm"
    with pytest.raises(ValueError, match="another build"):
        R.verify("pjm", case_dir, inputs, network_checks=report(
            {"pjm-osm": {"case_npz_sha256": "0" * 64, "measured_here": True}}))
    with pytest.raises(ValueError, match="not measured on this case's build"):
        R.verify("pjm", case_dir, inputs, network_checks=report(
            {"spp-west-osm": {"case_npz_sha256": sha, "measured_here": False}}))
    # the whole network measured, the market's AC case listed: tied through the AC case, and said so
    ac = tmp_path / "ac"
    write_case(_case(), ac)
    listed = {"pjm-ac-osm": {"case_npz_sha256": file_sha256(ac / "case.npz"), "measured_here": True}}
    tie = R.read_network_checks(report(listed), "pjm", None, (), {"case": ("east-osm", "f" * 64),
                                                                  "AC case": ("pjm-ac-osm", file_sha256(ac / "case.npz"))})
    assert "AC case this run used (pjm-ac-osm) matches the report's pjm-ac-osm" in tie["N1"]["figures"]["case_tie"]
    assert "east-osm" in tie["N1"]["figures"]["case_tie"]


def test_a_slice_s_own_boundary_record_keeps_its_injections(tmp_path, inputs, case_dir):
    from chatlmp.model.case import BUS_I, PD

    sl = _case()
    sl.meta["slice"] = {"spec": "pjm", "note": "INVENTED"}
    sl.bus[2, PD] += 30.0
    sl.meta["boundary"] = {"rule": "INVENTED", "bus": [int(sl.bus[2, BUS_I])], "mw": [30.0], "total_mw": 30.0}
    write_case(sl, tmp_path / "slice")
    own = R.verify("pjm", tmp_path / "slice", inputs)  # no --core: the slice's record is enough
    cored = R.verify("pjm", tmp_path / "slice", inputs, core=case_dir)
    assert own["injections"]["load"]["boundary_kept_mw"] == pytest.approx(30.0)
    assert own["case"]["boundary"].endswith("(meta.boundary)") and cored["case"]["boundary"].endswith("(--core)")
    assert own["checks"]["L1"]["figures"]["model_mw"] == pytest.approx(cored["checks"]["L1"]["figures"]["model_mw"])
    sl.meta["boundary"]["bus"] = [999]
    write_case(sl, tmp_path / "bad")
    with pytest.raises(ValueError, match="does not hold"):
        R.verify("pjm", tmp_path / "bad", inputs)


def test_the_fingerprint_follows_the_content_not_the_file_bytes(case_dir, tmp_path):
    from chatlmp_markets.verify.caseio import fingerprint

    before = fingerprint(case_dir)
    j = json.loads((case_dir / "case.json").read_text())
    j.setdefault("meta", {})["report"] = {"built": "another clock time", "extract_bytes": 123}
    (case_dir / "case.json").write_text(json.dumps(j, indent=3))
    assert fingerprint(case_dir) == before  # the build report and the layout are not the network
    j["bus_names"][0] = "Renamed"
    (case_dir / "case.json").write_text(json.dumps(j))
    assert fingerprint(case_dir) != before


def test_ercot_runs_through_the_shared_verifier(tmp_path, inputs):
    case = _case()
    case.area_names = {1: "ERCOT", 2: "MISO"}
    write_case(case, tmp_path / "e")
    doc = R.verify("ercot", tmp_path / "e", inputs)
    assert validate(doc) == [] and doc["case"]["area"] == "ERCOT" and doc["checks"]["S1"]["status"] != "not_measured"


def test_a_case_without_the_market_s_area_is_refused(case_dir, inputs):
    # the fixture holds PJM and MISO only: SPP (say, its western footprint on the West's network) is never
    # measured as if it were an empty area
    with pytest.raises(ValueError, match="no bus in Southwest Power Pool's area 'SPP'.*Eastern Interconnection"):
        R.verify("spp", case_dir, inputs)


def test_an_interchange_file_is_refused_with_the_file_verify_reads(case_dir, inputs, tmp_path):
    wrong = tmp_path / "EIA930_INTERCHANGE_2026_Jan_Jun.csv"
    wrong.write_text("x\n")
    inputs.eia930 = [wrong]
    with pytest.raises(ValueError, match="BALANCE files"):
        R.verify("pjm", case_dir, inputs)


def test_a_missing_workbook_reader_is_an_error_with_the_fix(case_dir, inputs, monkeypatch):
    import chatlmp_markets.fleet as F

    def no_reader(*a, **k):
        raise ImportError("Missing optional dependency 'openpyxl'")

    monkeypatch.setattr(F, "read_units", no_reader)
    with pytest.raises(R.MissingReader) as e:
        R.verify("pjm", case_dir, inputs)
    assert "openpyxl" in e.value.fix


def test_the_document_names_no_element_by_its_openstreetmap_name(tmp_path, inputs):
    from chatlmp.model.case import RATE_A

    case = _case()
    case.bus_names = [f"Invented Substation {i}" for i in range(1, 7)]
    case.branch[:, RATE_A] = 1.0  # every limit binds, so S3 lists its binding branches
    write_case(case, tmp_path / "named")
    doc = R.verify("pjm", tmp_path / "named", inputs)
    text = json.dumps(doc)
    assert "Invented Substation" not in text  # a shipped document gives rows and kV, never OpenStreetMap's names
    assert doc["checks"]["S3"]["figures"]["top_binding"][0]["label"].startswith("branch row ")


def test_s2_rows_are_the_measured_case_s_rows():
    shared = {"p": 1.0, "bus": 1}  # the compensated run's mismatch is the entry's own: one dict in two places
    figs = {"last_mismatch": shared, "with_synthetic_compensation": {"last_mismatch": shared},
            "without_compensation": {"last_mismatch": {"bus": 0}},
            "compensation": {"largest": [[2, 69.0, 30.0]], "moved": [{"bus": 0, "to": 2, "kv": 69.0}]}}
    R._to_network_rows(figs, np.array([10, 20, 30]))  # the AC case's rows 0-2 are the network's 10, 20, 30
    assert figs["last_mismatch"]["bus"] == 20 and figs["with_synthetic_compensation"]["last_mismatch"]["bus"] == 20
    assert figs["without_compensation"]["last_mismatch"]["bus"] == 10
    assert figs["compensation"]["largest"] == [[30, 69.0, 30.0]]
    assert figs["compensation"]["moved"] == [{"bus": 10, "to": 30, "kv": 69.0}]


def test_the_document_credits_every_input_with_its_licence(case_dir, inputs):
    doc = R.verify("pjm", case_dir, inputs)
    assert all(v.get("licence") for v in doc["inputs"].values()), doc["inputs"]
    assert "Census" in doc["notice"] and "PUDL" not in doc["notice"]  # no Form 1 ratings applied here
    assert "pudl_form1" not in doc["inputs"]
    assert any("copy of that case" in c for c in doc["caveats"])
    # EIA's credit names the form and the release's data period, and how EIA asks to be cited (with the publication
    # date, which the files do not carry); PUDL's CC-BY credit gives the licence's address
    assert doc["inputs"]["eia860"]["credit"] == "Source: U.S. Energy Information Administration, Form EIA-860, data for 2025"
    assert doc["inputs"]["eia930"]["data_period"] == "2026 Jan-Jun" and "publication date" in doc["inputs"]["eia930"]["cite"]
    pudl = R.Inputs(pudl=inputs.eia860).describe()["pudl_form1"]  # any file stands in: only the credit is read here
    assert "https://creativecommons.org/licenses/by/4.0/" in pudl["credit"] and pudl["licence"] == "CC-BY-4.0"


def test_the_written_file_is_plain_json_and_matches_the_json_schema(case_dir, inputs, tmp_path):
    doc = R.verify("pjm", case_dir, inputs)
    out = R.write(doc, tmp_path / "v" / "verification.json")
    text = out.read_text()
    assert "NaN" not in text and "Infinity" not in text
    back = json.loads(text)
    assert validate(back) == []
    jsonschema = pytest.importorskip("jsonschema")
    jsonschema.validate(back, JSON_SCHEMA)


def test_the_command_writes_the_file_and_answers_with_the_label(case_dir, inputs, tmp_path):
    from chatlmp_markets.verify.command import VerifyIn, run_verify

    out = tmp_path / "cmd" / "verification.json"
    res = run_verify(VerifyIn(market="pjm", case=str(case_dir), eia860=str(inputs.eia860), eia861=str(inputs.eia861),
                              eia930=[str(p) for p in inputs.eia930], counties=str(inputs.counties), out=str(out)), None)
    assert res["label"] == "not matched" and res["checks"]["G1"]["status"] == "fail" and res["publishable"] is True
    written = json.loads(out.read_text())
    assert validate(written) == []
    # what the document prints beside the label reaches the result: by construction, the notice, the case and hour
    assert res["checks"]["L1"]["by_construction"] == written["checks"]["L1"]["by_construction"]
    assert res["labels"]["by_construction"] == ["L1"] and res["labels"] == written["labels"]
    assert res["notice"] == written["notice"] and "not endorsed" in res["notice"]
    assert res["case"]["case_id"] == "invented6" and res["case"]["fingerprint"] == written["case"]["fingerprint"]
    assert "id" not in res["case"]  # the envelope would read `case.id` as a registered case and swap the notice
    assert res["hour"] == written["hour"] and res["reproduce"] == written["reproduce"]


def test_the_command_refuses_before_solving_without_the_eia_files(case_dir, tmp_path, monkeypatch):
    from chatlmp import config
    from chatlmp.agent.errors import AgentError
    from chatlmp_markets.verify import checks as C
    from chatlmp_markets.verify.command import VerifyIn, run_verify

    monkeypatch.setattr(config, "DATA", tmp_path / "empty-data")
    monkeypatch.setattr(C, "s3", lambda case: pytest.fail("solved without the inputs"))
    with pytest.raises(AgentError) as e:
        run_verify(VerifyIn(market="pjm", case=str(case_dir), out=str(tmp_path / "v.json")), None)
    msg = e.value.message
    assert e.value.code == "unavailable"
    for default in ("<data>/eia860/eia860*.zip", "<data>/eia861/f861*.zip",
                    "<data>/market/raw/eia/EIA930_BALANCE_*.csv", "<data>/census/*Gaz_counties*.zip"):
        assert default in msg, msg
    assert not (tmp_path / "v.json").exists()


def test_scope_all_replaces_every_area_eia_reports_and_market_only_its_own(case_dir, inputs):
    every = R.verify("pjm", case_dir, inputs)  # not a slice: the default is the whole network
    assert every["injections"]["scope"] == "all"
    assert every["injections"]["areas_applied"] == ["PJM", "MISO"] and every["injections"]["areas_kept"] == []
    own = R.verify("pjm", case_dir, inputs, scope="market")
    assert own["injections"]["areas_applied"] == ["PJM"] and own["injections"]["areas_kept"] == ["MISO"]
    assert any("MISO keep the network's own injections" in c for c in own["caveats"])
    with pytest.raises(ValueError, match="scope"):
        R.verify("pjm", case_dir, inputs, scope="everything")


def test_a_slice_keeps_its_boundary_injections(tmp_path, inputs, case_dir):
    from chatlmp.model.case import PD

    sl = _case()
    sl.meta["slice"] = {"spec": "pjm", "note": "INVENTED"}
    sl.bus[2, PD] += 30.0  # bus 3 (PJM): a boundary injection of 30 MW folded into its load, as a slice builder does
    write_case(sl, tmp_path / "slice")
    # without the network it was cut from, the slice is measured as shipped: no load replaced, L1 and L2 not measured
    bare = R.verify("pjm", tmp_path / "slice", inputs)
    assert bare["injections"]["areas_applied"] == [] and bare["case"]["kind"] == "slice"
    assert bare["checks"]["L1"]["status"] == "not_measured" and "--core" in bare["checks"]["L1"]["reason"]
    with pytest.raises(ValueError, match="scope all"):
        R.verify("pjm", tmp_path / "slice", inputs, scope="all")
    # with it, the area's load is replaced and the 30 MW kept: L1 counts the load part, L2 leaves the boundary out
    doc = R.verify("pjm", tmp_path / "slice", inputs, core=case_dir)
    assert doc["injections"]["scope"] == "market" and doc["injections"]["areas_applied"] == ["PJM"]
    assert doc["injections"]["load"]["boundary_kept_mw"] == pytest.approx(30.0)
    assert doc["checks"]["L1"]["figures"]["model_mw"] == pytest.approx(300.0)
    assert doc["case"]["boundary"] == "kept, computed from the network it was cut from (--core)" and validate(doc) == []
    assert doc["checks"]["L2"]["status"] != "not_measured"  # a slice with a modelled ring: its interchange is solved
    # a `-ac` case (every tie a fixed injection): the interchange is set by the cut, so L2 is not measured there
    sl.meta["slice"] = {"spec": "pjm-ac", "ring": {}, "inject": ["MISO"], "note": "INVENTED"}
    write_case(sl, tmp_path / "ac")
    ac = R.verify("pjm", tmp_path / "ac", inputs, core=case_dir)
    assert ac["checks"]["L2"]["status"] == "not_measured" and "set by the cut" in ac["checks"]["L2"]["reason"]


def test_several_markets_share_one_solve(case_dir, inputs, monkeypatch):
    from chatlmp_markets.verify import checks as C

    calls = []
    real = C.s3
    monkeypatch.setattr(C, "s3", lambda case: calls.append(1) or real(case))
    docs, summary = R.verify_many(["pjm", "miso"], case_dir, inputs)
    assert len(calls) == 1 and set(docs) == {"pjm", "miso"}
    assert docs["miso"]["checks"]["G1"]["status"] == "pass" and docs["miso"]["checks"]["L1"]["status"] == "pass"
    assert docs["miso"]["checks"]["L1"]["figures"]["method"].startswith("equal over buses")  # no invented MISO sales
    assert docs["pjm"]["checks"]["S3"]["status"] == docs["miso"]["checks"]["S3"]["status"]
    assert docs["pjm"]["checks"]["S3"]["figures"]["market_area"]["buses"] == 3
    assert docs["pjm"]["checks"]["S1"]["figures"]["market_area"]["branches_judged"] == 4  # 1-2, 2-3, 1-3 and the tie
    assert "one_solve" in docs["pjm"]["reproduce"] and "pjm, miso" in docs["pjm"]["reproduce"]["one_solve"]
    assert {a["area"] for a in summary["areas"]} == {"PJM", "MISO"} and summary["hour"] == "2026-01-15T20:00Z"
    for d in docs.values():
        assert validate(d) == []


def test_s3_keeps_both_readings(case_dir, inputs):
    f = R.verify("pjm", case_dir, inputs)["checks"]["S3"]["figures"]
    assert f["optimal"] is True and f["pass_if_optimal_only"] is True and f["strict_reading"]
    assert "lmp" in f["market_area"]


def test_network_checks_for_several_markets_in_one_file(case_dir, inputs, tmp_path):
    from chatlmp_markets.verify.caseio import fingerprint

    rep = tmp_path / "network-checks.json"
    rep.write_text(json.dumps({"fingerprint": fingerprint(case_dir), "markets": {
        "pjm": {"checks": {"N1": {"status": "pass", "value": 0.97, "figures": {"x": 1}}}},
        "miso": {"checks": {"N1": {"status": "fail", "value": 0.8, "figures": {"x": 1}, "reason": "short"}}}}}))
    docs, _ = R.verify_many(["pjm", "miso"], case_dir, inputs, network_checks=rep)
    assert docs["pjm"]["checks"]["N1"]["status"] == "pass" and docs["miso"]["checks"]["N1"]["status"] == "fail"
    assert docs["pjm"]["checks"]["N2"]["status"] == "not_measured"


def test_area_labels_map_to_eia_codes():
    from chatlmp_markets.verify.markets import area_codes, spec

    reported = {"NYIS", "SWPP", "PJM", "FPL", "TEC", "ERCO", "ISNE"}
    assert area_codes("NYISO", reported) == ("NYIS",) and area_codes("SPP", reported) == ("SWPP",)
    assert area_codes("PJM", reported) == ("PJM",) and area_codes("FRCC", reported) == ("FPL", "TEC")
    assert area_codes("IESO", reported) == () and area_codes("UNASSIGNED", reported) == ()
    assert area_codes("ERCOT", reported) == ("ERCO",) and spec("ercot").ba == "ERCO"


def test_reported_bas_lists_the_files_authorities(inputs):
    from chatlmp_markets.load import reported_bas

    assert reported_bas(inputs.eia930) == {"PJM", "MISO"}


def test_the_cut_reproduces_the_networks_dc_flows_on_every_kept_branch():
    from chatlmp.engine.dcpf import dc_power_flow
    from chatlmp.engine.network import topology
    from chatlmp.model.case import PD, PG
    from chatlmp.model.costs import studio_gencost
    from chatlmp_markets.verify import checks as C
    from chatlmp_markets.verify.cut import cut_at_ties

    case = _case()
    case.gencost = studio_gencost(case)
    _, opf = C.s3(case)
    keep = np.array([True, True, True, False, False, False])
    cut, summary = cut_at_ties(case, keep, opf.pg, opf.pf, case_id="invented-ac")
    assert (cut.nb, cut.nl, cut.ng, summary["ties_cut"]) == (3, 3, 1, 1)
    r = dc_power_flow(cut, topology(cut), pg=cut.gen[:, PG])
    assert np.allclose(r.pf, opf.pf[:3], atol=1e-6)  # branches 1-2, 2-3, 1-3
    assert summary["tie_export_mw"] == pytest.approx(opf.pf[3], abs=1e-3)  # the tie 3-4, out of the kept buses
    assert cut.bus[:, PD].sum() == pytest.approx(150.0 + opf.pf[3], abs=1e-6)


def test_s2_runs_on_the_markets_ac_case_at_the_runs_injections(case_dir, inputs, tmp_path):
    from chatlmp_markets.verify.cut import cut_at_ties

    whole = _case()
    sub, _ = cut_at_ties(whole, np.array([True] * 3 + [False] * 3), whole.gen[:, 1], np.zeros(whole.nl),
                         case_id="invented6-ac")
    write_case(sub, tmp_path / "ac")
    doc = R.verify("pjm", case_dir, inputs, ac_case=tmp_path / "ac")
    s2 = doc["checks"]["S2"]
    assert s2["figures"]["case"] == "invented6-ac" and s2["figures"]["cut"]["ties_cut"] == 1
    assert s2["status"] == "pass" and s2["figures"]["converged"] is True
    assert s2["figures"]["market_area"]["buses"] == 3 and "network_ac" in s2["figures"]
    assert any("AC case rebuilt" in c for c in doc["caveats"]) and validate(doc) == []


def _renumbered(case: Case, offset: int) -> Case:
    out = case.copy()
    out.bus[:, 0] += offset
    out.branch[:, :2] += offset
    out.gen[:, 0] += offset
    return Case(**{k: getattr(out, k) for k in ("id", "name", "base_mva", "bus", "gen", "branch", "gencost",
                                                "bus_names", "bus_lon", "bus_lat", "geo", "bus_sub", "sub_names",
                                                "area_names", "branch_kind", "branch_ckt", "gen_fuel", "meta")})


def test_the_ac_case_is_matched_by_what_its_buses_are_not_their_numbers(tmp_path):
    from chatlmp_markets.verify.cut import cut_at_ties, keep_mask

    whole = _case()
    sub, _ = cut_at_ties(whole, np.array([True] * 3 + [False] * 3), whole.gen[:, 1], np.zeros(whole.nl))
    renumbered = _renumbered(sub, 500)  # a slice numbers its own buses
    assert keep_mask(whole, renumbered).tolist() == [True, True, True, False, False, False]
    moved = renumbered.copy()
    moved.bus_lat = moved.bus_lat + 0.5  # not this network's buses
    with pytest.raises(ValueError, match="different builds"):
        keep_mask(whole, moved)


def test_a_case_saved_without_costs_reads_back(tmp_path):
    from chatlmp_markets.verify.caseio import read_case

    case = _case()
    case.gencost = None  # write_case saves it as an object array, which is never unpickled
    write_case(case, tmp_path / "nocost")
    back = read_case(tmp_path / "nocost")
    assert back.gencost is None and back.nb == 6 and back.ng == 3


def test_the_defaults_follow_the_release_layout(tmp_path, monkeypatch):
    from chatlmp_markets.verify import __main__ as M

    net, ac = tmp_path / "east" / "core", tmp_path / "pjm" / "pjm-ac"
    monkeypatch.setattr(M, "release_cases", lambda m: (net, ac) if m == "pjm" else (None, None))
    assert M.resolve_case("pjm", None, None) == (net, ac)  # the interconnection's network, and the AC case for S2
    other = tmp_path / "mine"
    assert M.resolve_case("pjm", other, None) == (other, None)  # a case of your own: no AC case assumed
    # outside every asset (a re-fetch replaces the asset folder), where the shared reader looks
    from chatlmp import config

    assert M.default_out("pjm", False) == Path(config.DATA) / "markets" / "verification" / "pjm.json"
    assert M.default_out("pjm", True).name == "pjm-local.json"


@pytest.mark.parametrize("published", [True, False])
def test_a_missing_network_says_how_to_get_it_as_the_pins_stand(monkeypatch, published):
    """The asset it needs is named with its fetch, offered as working only when its pin is filled in (`released`), and
    the build and --case beside it; the op's fix says the same."""
    from chatlmp_markets.release import cases as RC
    from chatlmp_markets.verify import __main__ as M

    monkeypatch.setattr(M, "release_cases", lambda m: (None, None))
    monkeypatch.setattr(RC, "released", lambda asset: published and asset == "east")
    with pytest.raises(FileNotFoundError) as e:
        M.resolve_case("miso", None, None)
    why, fix = str(e.value), M.fetch_or_build("miso")
    assert "markets build east" in why and "--case" in why and "--case" in fix and "docs/markets/data.md" in fix
    if published:
        assert "fetch the east asset (`chatlmp markets fetch east`)" in why, why
        assert "fetch the interconnection's asset (chatlmp markets fetch east)" in fix, fix
        assert "refuses" not in why and "refuses" not in fix and "not published" not in why
    else:  # fetch is never presented as working while the release is not published
        assert "once the network data release is published" in why and "that fetch refuses" in why, why
        assert "chatlmp markets fetch east refuses until the network data release pins it" in fix, fix


def test_one_reader_and_one_line_for_every_case_notice(tmp_path, monkeypatch, case_dir, inputs):
    from chatlmp_markets.verify import reader

    monkeypatch.setattr(reader, "verification_dir", lambda: tmp_path / "v")
    assert reader.verification_line("pjm") == "Verification: not measured."
    doc = R.verify("pjm", case_dir, inputs)
    asset = tmp_path / "asset"
    asset.mkdir()
    (asset / "verification.json").write_text(json.dumps(doc))
    published = reader.verification_line("pjm", asset)  # the asset's packed file: the published verification
    assert published.startswith("Verification: not matched (blocking: ") and "Matched means" in published
    R.write(doc, reader.verification_path("pjm"))
    line = reader.verification_line("pjm", asset)  # the user's own run first, and it says whose run it is
    assert line.startswith(f"Verification, from your own local run of {doc['built'][:10]} (hour 2026-01-15T20:00Z; "
                           "inputs: EIA-860, EIA-861, EIA-930, Census counties; without FERC Form 1 ratings or N1-N4 "
                           "report), not the published verification: not matched (blocking: "), line
    assert line.endswith(published.removeprefix("Verification: "))
    assert reader.verification_line("pjm") == line
    assert reader.verification_line("miso", asset) == "Verification: not measured."  # another market's file


def test_the_document_carries_a_summary_and_a_headline(case_dir, inputs):
    doc = R.verify("pjm", case_dir, inputs)
    # a provider's notice: the label, what blocks it, and what the label means and does not mean
    assert doc["summary"] == (f"not matched (blocking: {', '.join(doc['labels']['blocking'])}). "
                              + doc["label_meaning"])
    assert doc["label_meaning"].startswith("Matched means") and "not endorsed" in doc["notice"]
    s = doc["headline"]
    assert s.startswith("not matched; ") and "G1 0.990 of EIA-860 nameplate placed (fail)" in s
    assert "L1 load 1.000 of EIA-930 demand (pass, by construction)" in s and "prices not measured" in s
    assert "\n" not in s and doc["checks"]["L1"]["by_construction"] and doc["labels"]["by_construction"] == ["L1"]
    converged = {**doc, "checks": {**doc["checks"], "S2": {**doc["checks"]["S2"], "status": "fail", "figures": {
        "with_synthetic_compensation": {"converged": True, "buses_outside_band": 40}}}}}
    assert "AC converges only with synthetic reactive compensation, 40 buses outside" in R.headline_line(converged)


def test_s1_can_fail_three_ways():
    from chatlmp.model.case import BR_STATUS, BR_X, PMAX
    from chatlmp.model.costs import studio_gencost
    from chatlmp_markets.verify import checks as C

    base = _case()
    base.gencost = studio_gencost(base)
    _, opf = C.s3(base)
    ok = C.s1(base, opf)
    assert ok["status"] == "pass" and ok["figures"]["dispatch"] == "the DC-OPF's (S3)"
    assert ok["figures"]["imbalance_before_reference_mw"] == pytest.approx(0.0, abs=1e-6)
    split = base.copy()
    split.branch[3, BR_STATUS] = 0  # the tie: two islands
    assert "2 islands" in C.s1(split)["reason"]
    short = base.copy()
    short.gen[:, PMAX] = 10.0
    assert "cannot meet the load" in C.s1(short)["reason"]
    steep = base.copy()
    steep.branch[3, BR_X] = 5.0  # a tie so long its DC angle passes 30 degrees
    r = C.s1(steep)
    assert r["status"] == "fail" and "over 30 degrees" in r["reason"] and r["figures"]["max_branch_angle_deg"] > 30


def test_s1_leaves_equivalent_branches_out_of_the_angle_rule_and_counts_them():
    """A slice's equivalent branch stands for a whole eliminated part of the network: its angle difference is a
    path's, not a branch's. The same steep branch fails S1 as a line and passes, counted and reported, as an
    equivalent."""
    from chatlmp.model.case import BR_X
    from chatlmp.model.costs import studio_gencost
    from chatlmp_markets.verify import checks as C

    steep = _case()
    steep.gencost = studio_gencost(steep)
    steep.branch[3, BR_X] = 5.0  # the tie: its DC angle passes 30 degrees
    steep.branch_kind = np.array(["line"] * steep.nl, dtype=object)
    as_line = C.s1(steep)
    assert as_line["status"] == "fail" and as_line["figures"]["branches_over_angle"] == 1
    assert as_line["figures"]["equivalent_branches_left_out"] == 0 and "equivalent_max_angle_deg" not in \
        as_line["figures"]
    steep.branch_kind[3] = "equivalent"  # the same branch, as a slice's stand-in for what it eliminated
    entry, angles = C.s1_angles(steep)
    f = entry["figures"]
    assert entry["status"] == "pass", entry.get("reason")
    assert f["equivalent_branches_left_out"] == 1 and f["branches_judged"] == 6 and f["branches_over_angle"] == 0
    assert f["equivalent_max_angle_deg"] == pytest.approx(as_line["figures"]["max_branch_angle_deg"])
    assert f["equivalent_branches_over_angle"] == 1 and f["max_branch_angle_deg"] < 30
    assert "equivalent" in entry["bar_detail"]
    # each market's own part of the one solve: PJM's area (buses 1-3) holds the equivalent's end too
    pjm = C.with_area(entry, steep, angles, np.array([0, 1, 2]))["figures"]["market_area"]
    assert pjm["branches_judged"] == 3 and pjm["branches_over_angle"] == 0 and pjm["equivalent_branches_left_out"] == 1


def test_s1_and_s3_give_each_market_its_own_part_of_the_one_solve():
    """One solve of the whole network, read per market: S1's branches over the angle limit and S3's relaxed limits
    with an end in each market's area, by the same tolerance as the whole network's count."""
    from types import SimpleNamespace

    from chatlmp_markets.verify import checks as C
    from chatlmp_markets.verify.schema import check

    case = _case()  # branches 1-2, 2-3, 1-3 (PJM), 3-4 (the tie), 4-5, 5-6, 4-6 (MISO)
    angles = C.Angles(rows=np.arange(7), deg=np.array([5.0, 6.0, 4.0, 12.0, 41.0, 3.0, 2.0]),
                      judged=np.ones(7, dtype=bool), overloaded=np.array([0, 1, 0, 0, 0, 0, 0], dtype=bool))
    s1 = check("S1", "fail", 41.0, {"branches_over_angle": 1}, reason="INVENTED")
    pjm, miso = np.array([0, 1, 2]), np.array([3, 4, 5])
    a1 = C.with_area(s1, case, angles, pjm)["figures"]["market_area"]
    b1 = C.with_area(s1, case, angles, miso)["figures"]["market_area"]
    assert (a1["branches_over_angle"], b1["branches_over_angle"]) == (0, 1)
    assert (a1["branches_judged"], b1["branches_judged"]) == (4, 4) and (a1["overloads"], b1["overloads"]) == (1, 0)
    assert b1["worst_branch"].startswith("branch row 4:") and a1["max_branch_angle_deg"] == 12.0
    # S3: a relaxed limit inside MISO, and solver noise under the tolerance inside PJM, which never counts
    opf = SimpleNamespace(mu=np.zeros(7), violation=np.array([0.0, 0.005, 0.0, 0.0, 2.0, 0.0, 0.0]),
                          lmp=np.full(6, 20.0))
    s3 = check("S3", "fail", 1, {"violations": 1}, reason="INVENTED")
    a3 = C.with_area(s3, case, opf, pjm)["figures"]["market_area"]
    b3 = C.with_area(s3, case, opf, miso)["figures"]["market_area"]
    assert (a3["violations"], b3["violations"]) == (0, 1)


def test_l2_has_a_floor_scaled_to_the_area_s_demand():
    from chatlmp_markets.verify import checks as C

    # an hour whose net interchange is near zero: 10% of it would allow 1.4 MW; 1% of 75,000 MW of demand allows 750
    assert C.l2_band(14.0, 75_000.0) == (pytest.approx(750.0), "1% of the area's demand")
    assert C.l2_band(-2_000.0, 15_000.0) == (pytest.approx(200.0), "10% of the net interchange")
    assert C.l2_band(50.0, None)[0] == pytest.approx(5.0)


def test_l2_states_its_gap_as_a_share_of_demand(case_dir, inputs):
    doc = R.verify("pjm", case_dir, inputs)
    f = doc["checks"]["L2"]["figures"]
    # PJM's invented hour: 300 MW of demand, 50 MW of net interchange: the floor (3 MW) is under 10% (5 MW)
    assert f["demand_mw"] == 300 and f["tolerance_mw"] == pytest.approx(5.0)
    assert f["tolerance_rule"] == "10% of the net interchange"
    assert f["gap_share_of_demand"] == pytest.approx(abs(f["error_mw"]) / 300, abs=1e-4)
    assert "1% of the area's EIA-930 demand" in doc["checks"]["L2"]["bar"]
    assert "of the area's demand" in doc["headline"]


def test_s3_never_reads_optimal_with_a_limit_relaxed():
    from chatlmp.model.case import RATE_A
    from chatlmp.model.costs import studio_gencost
    from chatlmp_markets.verify import checks as C

    case = _case()
    case.gencost = studio_gencost(case)
    case.gen[0, 8] = 100.0  # PJM's own unit: 100 MW for 150 MW of load
    case.branch[3, RATE_A] = 10.0  # the tie carries 10 MW: 40 MW must be relaxed
    entry, _ = C.s3(case)
    f = entry["figures"]
    assert entry["status"] == "fail" and f["violations"] == 1 and f["solver_status"].lower() == "optimal"
    assert f["status"] == "optimal with 1 branch limits relaxed at the penalty" and f["pass_if_optimal_only"] is True


def test_a_pass_on_explanations_is_marked_and_a_block_reported_beside_is_never_judged(case_dir, inputs, tmp_path):
    """Two readings of the network build's report made explicit: N3 passing only because its misses are explained (a
    note written for the build, not a measurement) is marked in by_construction; a block of another footprint's
    figures that a note says is never judged keeps no per-row "judged" and no "failing"."""
    from chatlmp_markets.verify.caseio import fingerprint

    west = {"measure": "route_km", "classes": [{"class": "345", "ratio": 0.92, "judged": True},
                                               {"class": "115", "ratio": 0.70, "judged": True},
                                               {"class": "60", "ratio": None, "judged": False}],
            "failing": ["115"], "ratio": 0.85}
    rep = tmp_path / "n.json"
    rep.write_text(json.dumps({"market": "pjm", "fingerprint": fingerprint(case_dir), "checks": {
        "N1": {"status": "pass", "value": 0.97, "figures": {"by_construction": False, "west_route_km": west,
                                                              "west_note": "INVENTED: reported beside, never judged"}},
        "N3": {"status": "pass", "value": 0.9, "reason": "invented miss, explained",
               "figures": {"by_construction": False, "passes_on_explanations": ["AAA/BBB"]}}}}))
    doc = R.verify("pjm", case_dir, inputs, network_checks=rep)
    n3 = doc["checks"]["N3"]
    assert "AAA/BBB" in n3["by_construction"] and "without the explanations it would fail" in n3["by_construction"]
    assert n3["figures"]["by_construction"] is True and "N3" in doc["labels"]["by_construction"]
    block = doc["checks"]["N1"]["figures"]["west_route_km"]
    assert block["judged"] is False and block["under_bar"] == ["115"] and "failing" not in block
    assert all("judged" not in row for row in block["classes"])
    assert [row["counts_under_class_rule"] for row in block["classes"]] == [True, True, False]
    assert doc["checks"]["N1"]["status"] == "pass" and not doc["checks"]["N1"].get("by_construction")
    assert any("never change the status" in c for c in doc["caveats"])
    assert any(r[0] == "N3" and r[1] == "pass (by construction)" for r in R.summary_rows(doc))


def test_n2_rows_carry_their_publication_s_citation(case_dir, tmp_path):
    """N2's official rows reach the document with the citation the network checks attach; a report written before
    rows carried one gets it from the package's own table, or a note that the table has none."""
    from chatlmp_markets.network.checks import NO_CITATION
    from chatlmp_markets.verify.caseio import fingerprint

    rows = [{"class": "100-500", "metric": "circuit_km", "official": 1050.0, "measured": 1000.0, "ratio": 0.952,
             "source": "Invented MD&A official circuit-km"},  # INVENTED figures; the source names the MD&A kind
            {"class": "230", "metric": "circuit_km", "official": 100.0, "measured": 100.0, "ratio": 1.0,
             "source": "Invented official figure E"},
            {"class": "115", "metric": "circuit_km", "official": 10.0, "measured": 10.0, "ratio": 1.0,
             "source": "Invented official figure F", "document": "Invented report", "edition": "1", "url": None}]
    rep = tmp_path / "n.json"
    rep.write_text(json.dumps({"market": "ieso", "fingerprint": fingerprint(case_dir), "checks": {
        "N2": {"status": "pass", "value": 0.952, "figures": {"rows": rows}}}}))
    got = R.read_network_checks(rep, "ieso", fingerprint(case_dir))["N2"]["figures"]["rows"]
    assert got[0]["document"].startswith("Hydro One Limited") and got[0]["url"].startswith("https://www.hydroone.com/")
    assert got[1]["document"] is None and got[1]["citation_note"] == NO_CITATION
    assert got[2]["document"] == "Invented report"  # a row that carries its citation keeps it


def test_a_network_check_report_with_the_case_is_used_by_default(case_dir, inputs, tmp_path):
    """A report in the asset (`network-checks/<market>.json` at its top) is read without --network-checks; one that
    does not tie to the case is left out with the reason, never read as the case's."""
    import shutil

    from chatlmp_markets.verify.caseio import fingerprint

    asset = tmp_path / "asset"
    shutil.copytree(case_dir, asset / "cases" / "pjm")
    (asset / "asset.json").write_text(json.dumps({"asset": "invented", "cases": {"x": "cases/pjm"}}))
    (asset / "network-checks").mkdir()
    body = {"N1": {"status": "pass", "value": 0.97, "figures": {}}}
    report = asset / "network-checks" / "pjm.json"
    report.write_text(json.dumps({"market": "pjm", "fingerprint": fingerprint(case_dir), "checks": body}))
    assert R.default_network_checks(asset / "cases" / "pjm") == asset / "network-checks"
    doc = R.verify("pjm", asset / "cases" / "pjm", inputs)
    assert doc["checks"]["N1"]["status"] == "pass" and doc["inputs"]["network_checks"]["file"] == "pjm.json"
    assert doc["inputs"]["network_checks"]["found"] == "found with the case"
    report.write_text(json.dumps({"market": "pjm", "fingerprint": "0" * 64, "checks": body}))
    stale = R.verify("pjm", asset / "cases" / "pjm", inputs)
    assert stale["checks"]["N1"]["status"] == "not_measured" and "does not tie" in stale["checks"]["N1"]["reason"]
    assert "network_checks" not in stale["inputs"]
    # given explicitly, the same report is refused
    with pytest.raises(ValueError, match="another build"):
        R.verify("pjm", asset / "cases" / "pjm", inputs, network_checks=report)


def test_without_one_beside_the_case_the_release_layout_s_report_is_read(case_dir, inputs, tmp_path, monkeypatch):
    """A market's slice sits in its own asset; its build's N1-N4 report in the east or west asset
    (`release.layout.network_checks_file`) is read without --network-checks."""
    from chatlmp_markets.verify.caseio import fingerprint

    report = tmp_path / "east" / "network-checks" / "pjm.json"
    report.parent.mkdir(parents=True)
    report.write_text(json.dumps({"market": "pjm", "fingerprint": fingerprint(case_dir),
                                  "checks": {"N1": {"status": "fail", "value": 0.5, "figures": {}, "reason": "INVENTED"}}}))
    monkeypatch.setattr(R, "_layout_checks", lambda market: report if market == "pjm" else None)
    doc = R.verify("pjm", case_dir, inputs)
    assert doc["checks"]["N1"]["status"] == "fail" and doc["inputs"]["network_checks"]["file"] == "pjm.json"


def test_a_report_is_checked_before_anything_is_solved(case_dir, inputs, tmp_path, monkeypatch):
    from chatlmp_markets.verify import checks as C

    rep = tmp_path / "n.json"
    rep.write_text(json.dumps({"market": "pjm", "checks": {"N1": {"status": "pass", "value": 1.0, "figures": {}}}}))
    monkeypatch.setattr(C, "s3", lambda case: pytest.fail("solved before the report was checked"))
    with pytest.raises(ValueError, match="nothing ties"):
        R.verify("pjm", case_dir, inputs, network_checks=rep)
    prices = tmp_path / "p.csv"
    prices.write_text("location,lmp\nA,1\n")  # INVENTED, and no hour column
    with pytest.raises(ValueError, match="hour"):
        R.verify("pjm", case_dir, inputs, prices=prices, location_map=prices)


def test_an_ac_case_ties_only_once_its_buses_are_the_case_s(case_dir, inputs, tmp_path):
    """The AC case's case.npz checksum ties a report to this case only because every bus of the AC case is a bus of
    the case measured; an AC case of another build is refused before the solve."""
    from chatlmp_markets.verify.caseio import file_sha256
    from chatlmp_markets.verify.cut import cut_at_ties

    whole = _case()
    sub, _ = cut_at_ties(whole, np.array([True] * 3 + [False] * 3), whole.gen[:, 1], np.zeros(whole.nl),
                         case_id="invented6-ac")
    write_case(sub, tmp_path / "ac")
    rep = tmp_path / "n.json"
    rep.write_text(json.dumps({"market": "pjm", "cases": {"pjm-ac-osm": {
        "case_npz_sha256": file_sha256(tmp_path / "ac" / "case.npz"), "measured_here": True}},
        "checks": {"N1": {"status": "pass", "value": 0.97, "figures": {}}}}))
    doc = R.verify("pjm", case_dir, inputs, ac_case=tmp_path / "ac", network_checks=rep)
    tie = doc["checks"]["N1"]["figures"]["case_tie"]
    assert "every bus of invented6-ac is a bus of the case measured (invented6)" in tie, tie
    assert "--ac-case <ac-case>" in doc["reproduce"]["command"]
    moved = sub.copy()
    moved.bus_lat = moved.bus_lat + 0.5  # not this network's buses
    write_case(moved, tmp_path / "other-ac")
    with pytest.raises(ValueError, match="different builds"):
        R.verify("pjm", case_dir, inputs, ac_case=tmp_path / "other-ac", network_checks=rep)


def test_the_document_records_the_command_that_reproduces_it_and_no_path(case_dir, inputs, tmp_path):
    doc = R.verify("pjm", case_dir, inputs, hour="2026-01-15T20:00Z", scope="all")
    r = doc["reproduce"]
    assert r["command"] == ("chatlmp markets verify --market pjm --case <case> --scope all --hour 2026-01-15T20:00Z "
                            "--eia860 eia8602025.zip --eia861 f8612025.zip --eia930 EIA930_BALANCE_2026_Jan_Jun.csv "
                            "--counties 2024_Gaz_counties_national.txt")
    assert "fingerprint" in r["folders"]["<case>"] and "east-osm" in r["folders"]["<case>"]
    assert str(tmp_path) not in json.dumps(doc) and str(Path.home()) not in json.dumps(doc)


def test_the_kept_areas_placeholder_load_and_capacity_are_stated(case_dir, inputs):
    own = R.verify("pjm", case_dir, inputs, scope="market")
    inj = own["injections"]
    # MISO keeps the network's own: 3 x 100 MW of placeholder load, its two units' 800 + 300 MW
    assert inj["areas_kept"] == ["MISO"] and inj["kept_load_mw"] == pytest.approx(300.0)
    assert inj["kept_pmax_mw"] == pytest.approx(1100.0) and inj["applied_demand_mw"] == pytest.approx(300.0)
    assert any("MISO keep the network's own injections" in c and "1,100 MW in service" in c and "300 MW" in c
               for c in own["caveats"])


def test_a_market_without_its_own_layer_still_gives_the_hour_it_was_solved_at(tmp_path, inputs):
    case = _case()
    case.area_names = {1: "IESO", 2: "MISO"}
    write_case(case, tmp_path / "ieso")
    doc = R.verify("ieso", tmp_path / "ieso", inputs)
    assert doc["hour"] == "2026-01-15T20:00Z"  # MISO's layer is for that hour, so the solve is
    assert doc["notice"].startswith("Approximate public reconstruction of the IESO transmission network")
    assert "the Ontario's" not in json.dumps(doc)


def test_a_network_report_for_another_market_is_refused(case_dir, inputs, tmp_path):
    rep = tmp_path / "miso.json"
    rep.write_text(json.dumps({"market": "miso", "checks": {"N1": {"status": "pass", "value": 1.0, "figures": {}}}}))
    with pytest.raises(ValueError, match="not of 'pjm'"):
        R.verify("pjm", case_dir, inputs, network_checks=rep)


def test_unknown_market_is_refused(case_dir):
    with pytest.raises(ValueError, match="verify knows"):
        R.verify("nowhere", case_dir, R.Inputs())


def test_clean_turns_nan_and_numpy_into_json():
    assert R.clean({"a": np.float64("nan"), "b": [np.int64(2), math.inf], "c": np.bool_(True)}) == \
        {"a": None, "b": [2, None], "c": True}
