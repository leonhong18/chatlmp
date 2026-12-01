"""The Western core's pieces and a whole build, on invented fixtures only (`tests/fixtures/west_small.py`). Every CAISO
constraint ID and node name below is invented in CAISO's format (INVNT…, XMPL…, bus numbers 99xxx); BA codes are EIA's."""
from __future__ import annotations

import json

import numpy as np
import pandas as pd
import pytest
from shapely.geometry import Point

from chatlmp.model.case import BR_B, BR_R, BR_STATUS, BR_X, BUS_AREA, Case
from chatlmp.engine.dcpf import dc_power_flow
from chatlmp.engine.network import topology
from chatlmp.osm_region.region import Extract

from chatlmp_markets.network.west import (MARKET_AREA, SPP_WEST, EDAM, Ring, SliceSpec, Stations, check, constraint_buses, eia860_records,
                                          operator_area, pair_table, propagate, published_pairs, reduce_dc, resolve, slice_case, solve_dc,
                                          transfer_pairs, west_polygon, WestParameters)
from chatlmp_markets.network.west import region as region_mod
from chatlmp_markets.network.west.assign import _line_area, plant_prior
from chatlmp_markets.network.west.build import run
from chatlmp_markets.network.west.evidence import (AreaRecord, caiso_constraint_records, caiso_pnode_records, caiso_resource_stations, in_extent, read_xlsx, state_of_stations,
                                                   utility_records)
from chatlmp_markets.network.west.slices import area_hops, net_injection, susceptance, _angles
from chatlmp_markets.network.west.ties import interchange, seams
from chatlmp_markets.nodes.areas import Assignment, Branch, ties

from fixtures import west_small as W


def _stations(rows) -> Stations:
    return Stations(pd.DataFrame(rows, columns=["key", "name", "lon", "lat", "kvs", "operators"]))


# ------------------------------------------------------------------------------------------------ region
def test_outline_keeps_the_west_and_the_far_side_of_each_tie_out():
    p = west_polygon()
    dc_ends = [(e.lon, e.lat) for link in region_mod.DC_LINKS for e in link.ends]  # every DC end, the ties' Western yards too
    for lon, lat in [(-122.4, 37.7), (-112.1, 33.4), (-106.5, 31.85), (-114.1, 51.0), *dc_ends]:
        assert p.contains(Point(lon, lat)), (lon, lat)
    for lon, lat in [(-96.0, 40.0), (-101.0, 41.2), (-102.9, 34.3), (-103.5, 32.0), (-106.45, 31.6), (-104.0, 46.0)]:
        assert not p.contains(Point(lon, lat)), (lon, lat)


def test_west_parameters_add_the_western_classes_with_rescaled_ratings():
    p = WestParameters()
    assert p.kv_class(60e3) == 60.0 and p.kv_class(66e3) == 69.0 and p.kv_class(287e3) == 287.0 and p.kv_class(100e3) == 100.0
    assert p.line_type(60.0, None).mva == pytest.approx(p.line_type(69.0, None).mva * 60 / 69, abs=0.1)
    assert "69 kV row" in p.line_type(60.0, None).label
    # a typical-table row is left as it was
    assert p.line_type(345.0, None).label == WestParameters(tuple(k for k in region_mod.KV_CLASSES if k != 287.0)).line_type(345.0, None).label


def test_prepare_extract_makes_converter_yards_ordinary_ac_yards():
    S = pd.DataFrame({"osm_id": [1, 2, 3, 4], "name": ["Invented Converter Station", "Invented HVDC Tie", "Ordinary", None],
                      "substation": ["converter", "converter", "transmission", "converter"], "frequency": ["0;60", "60", "60", "0"],
                      "voltage": ["500000"] * 4, "operator": [None] * 4, "ref": [None] * 4, "wkb": ["00"] * 4})
    ext = Extract(lines=pd.DataFrame(), substations=S, plants=pd.DataFrame())
    out, keep = region_mod.prepare_extract(ext)
    assert keep == {1, 2, 4}
    assert out.substations.frequency.tolist() == [None, None, "60", None]
    assert out.substations.name.tolist()[:2] == ["Invented Converter Station", "Invented DC Tie"]


def test_market_areas():
    assert {"CISO", "PACE", "PACW", "PGE"} == EDAM and EDAM < MARKET_AREA
    assert SPP_WEST == {"WACM", "WAUW"} and not (SPP_WEST & MARKET_AREA)


# ------------------------------------------------------------------------------------------------ evidence
def test_read_xlsx_handles_blank_cells(tmp_path):
    p = W.write_xlsx(tmp_path / "a.xlsx", [["t"], ["A", "B", "C"], [1, None, 3], ["x", "y"]])
    d = read_xlsx(p, header=1)
    assert d.columns.tolist() == ["A", "B", "C"] and d.iloc[0, 2] == "3" and d.iloc[0, 1] is None and d.iloc[1, 2] is None


def test_eia860_records_reach_voltage_generation_only_and_extent():
    st = _stations([("S1", "A", -120.0, 37.0, (230.0,), ""), ("S2", "B", -119.0, 37.0, (500.0,), ""), ("S3", "C", -107.0, 40.0, (115.0,), "")])
    plants = pd.DataFrame({"plant": [1, 2, 3, 4, 5], "name": list("abcde"), "state": ["CA", "CA", "CA", "CO", "CA"],
                           "lat": [37.0, 37.0, 37.5, 40.0, 37.0], "lon": [-120.001, -119.001, -120.0, -107.0, -120.001],
                           "ba": ["CISO", "CISO", "CISO", "CISO", "AVRN"], "kv": [(230.0,), (115.0,), (230.0,), (115.0,), (230.0,)]})
    recs = eia860_records(plants, st)
    # S1 by plant a; S2's plant names 115 kV at a 500 kV yard; plant c is out of reach; S3 is outside CISO's extent; AVRN is generation-only
    assert [(r.station, r.area) for r in recs] == [("S1", "CISO")]


def test_utility_records_need_one_ba_in_the_state():
    st = _stations([("S1", "A", -120.0, 37.0, (), "Pacific Gas & Electric Co."), ("S2", "B", -119.0, 37.0, (), "Multi Co"), ("S3", "C", -119.0, 37.0, (), "Unknown")])
    utilities = pd.DataFrame({"utility": ["Pacific Gas & Electric Co", "Multi Co", "Multi Co"], "state": ["CA", "CA", "CA"], "ba": ["CISO", "CISO", "BANC"]})
    assert [(r.station, r.area) for r in utility_records(utilities, st, {"S1": "CA", "S2": "CA", "S3": "CA"})] == [("S1", "CISO")]


def test_operator_table_regional_rules_and_anchors():
    assert operator_area("Western Area Power Administration", "CO", 40.0, -105.0) == "WACM"
    assert operator_area("WAPA", "AZ", 33.0, -112.0) == "WALC"
    assert operator_area("Western Area Power Administration", "MT", 47.0, -108.0) == "WAUW"
    assert operator_area("PacifiCorp", "OR", 44.0, -121.0) == "PACW" and operator_area("Rocky Mountain Power", "UT", 40.0, -112.0) == "PACE"
    assert operator_area("Valley Electric Association", "NV", 36.2, -116.0) == "CISO"
    assert operator_area("Yampa Valley Electric Association", "CO", 40.5, -107.5) is None  # the regex is anchored
    assert operator_area("Pacific Gas and Electric", "NV", 40.5, -107.5) is None  # outside its extent
    assert in_extent("CISO", -120.0, 37.0) and not in_extent("SWPP", -100.0, 37.0)


def test_constraint_buses_and_resource_stations():
    ids = ["99001_INVNTA  _230_99002_INVNTB_230_BR_1 _1", "99208_XMPL TWN_69.0_99408_XMPLVLY_69.0_BR_1 _1", "INVNTC_EXP_NG"]
    got = constraint_buses(ids)
    assert got["99001"] == ("INVNTA", 230.0) and got["99208"] == ("XMPL TWN", 69.0) and got["99408"] == ("XMPLVLY", 69.0)
    assert len(got) == 4
    nodes = ["INVNTA_7_UNIT", "POD_INVNTB_2_XMPL1-APND", "AZPS_XMPLPT345_AZPS-APND", "XMPL_1_PDRP901-APND", "DGAP_XMPL-APND"]
    assert caiso_resource_stations(nodes) == {"INVNTA", "INVNTB"}


def test_caiso_names_match_only_stations_in_california():
    st = _stations([("CA1", "Invented Lake Substation", -121.8, 36.8, (230.0,), ""), ("NV1", "Example Ridge Substation", -114.9, 36.4, (500.0,), "")])
    state = {"CA1": "CA", "NV1": "NV"}
    assert [(r.station, r.area) for r in caiso_pnode_records(["INVENTEDLAKE_2_UNIT", "EXAMPLERIDGE_5_UNIT"], st, state)] == [("CA1", "CISO")]
    assert caiso_constraint_records(["99001_EXAMPLER  _500_99002_OTHER_500_BR_1 _1"], st, state) == []


def test_transfer_pairs_read_the_interface_names():
    # invented names in the two interface formats; SRP-SCL is an invented pair (no such interface exists)
    assert transfer_pairs(["SRP_SRP.SCL-APND", "TEPC_XMPLPT345_PNM-APND", "PACW_XMPL-APND", "LADWP_XMPLPT_NEVP-APND"]) == {
        ("SCL", "SRP"), ("PNM", "TEPC"), ("LDWP", "NEVP")}


def test_state_of_stations_is_the_nearest_plant_state():
    st = _stations([("S1", "A", -120.0, 37.0, (), "")])
    plants = pd.DataFrame({"plant": [1, 2], "name": ["a", "b"], "state": ["CA", "NV"], "lat": [37.0, 39.0], "lon": [-120.1, -117.0], "ba": ["CISO", "NEVP"], "kv": [(), ()]})
    assert state_of_stations(plants, st) == {"S1": "CA"}


# ----------------------------------------------------------------------------------------------- assignment
def test_resolve_precedence_records_operator_polygon_extent():
    st = _stations([("S1", "A", -120.0, 37.0, (), "NV Energy"), ("S2", "B", -119.5, 37.0, (), "NV Energy"), ("S3", "C", -119.0, 37.0, (), ""),
                    ("S4", "D", -103.0, 40.0, (), "")])
    square = np.array([[-119.2, 36.5], [-118.8, 36.5], [-118.8, 37.5], [-119.2, 37.5], [-119.2, 36.5]])
    far = np.array([[-103.5, 39.5], [-102.5, 39.5], [-102.5, 40.5], [-103.5, 40.5], [-103.5, 39.5]])
    res = resolve(st, [AreaRecord("S1", "CISO", "eia-860")], {"PACE": [far], "CISO": [square]}, {"S1": "CA", "S2": "NV", "S3": "CA", "S4": "CO"})
    a = res.assignment
    assert (a["S1"].tier, a["S1"].area) == ("record", "CISO")  # a record outranks the operator tag
    assert (a["S2"].tier, a["S2"].area) == ("operator", "NEVP")
    assert (a["S3"].tier, a["S3"].area, a["S3"].weak) == ("polygon", "CISO", True)
    assert not a["S4"].assigned  # a stray ring of PACE cannot reach past its extent


def test_records_that_disagree_are_a_conflict():
    st = _stations([("S1", "A", -120.0, 37.0, (), "")])
    a = resolve(st, [AreaRecord("S1", "CISO", "x"), AreaRecord("S1", "BANC", "y")], {}, {"S1": "CA"}).assignment["S1"]
    assert not a.assigned and a.conflict == ("BANC", "CISO")


def test_line_area_needs_a_clear_majority():
    assert _line_area({"Bonneville Power Administration": 4, "BC Hydro": 2}, "WA", 48.9, -122.6) == {"BPAT"}
    assert _line_area({"Bonneville Power Administration": 2, "BC Hydro": 2}, "WA", 48.9, -122.6) == set()
    assert _line_area({"Some Other": 5}, "WA", 48.9, -122.6) == set()


def test_plant_prior_is_weak_and_needs_votes():
    st = _stations([("S1", "A", -120.0, 37.0, (), ""), ("S2", "B", -119.0, 37.05, (), "")])
    plants = pd.DataFrame({"plant": range(4), "name": list("abcd"), "state": ["CA"] * 4, "lat": [37.0, 37.01, 37.02, 37.05], "lon": [-120.05, -120.05, -120.05, -119.0],
                           "ba": ["CISO", "CISO", "CISO", "BANC"], "kv": [()] * 4})
    out = plant_prior({"S1": Assignment("S1", None, "none"), "S2": Assignment("S2", None, "none")}, plants, st)
    assert out["S1"].area == "CISO" and out["S1"].weak
    assert not out["S2"].assigned  # one plant votes


def test_propagate_fills_nodes_and_breaks_conflicts_weakly():
    a = {"A": Assignment("A", "CISO", "record"), "B": Assignment("B", None, "none"), "C": Assignment("C", None, "record", conflict=("CISO", "BANC"))}
    br = [Branch("1", "A", "B", 230.0), Branch("2", "B", "C", 230.0), Branch("3", "C", "D", 230.0)]
    out = propagate(a, br, {"A": (-120.0, 37.0), "B": (-120.0, 37.1), "C": (-120.0, 37.2), "D": (-120.0, 37.3)})
    assert (out["B"].area, out["B"].weak, out["B"].sources) == ("CISO", True, ("graph",))
    assert (out["C"].area, out["C"].conflict, out["C"].sources) == ("CISO", ("CISO", "BANC"), ("conflict-graph",))
    assert out["D"].area == "CISO"


# ----------------------------------------------------------------------------------------------------- ties
def _pairs():
    report = ties([Branch("b1", "A", "B", 230.0), Branch("b2", "A", "C", 115.0), Branch("b3", "B", "D", 69.0)],
                  {"A": Assignment("A", "WACM", "record"), "B": Assignment("B", "PSCO", "polygon", weak=True), "C": Assignment("C", "WACM", "record"),
                   "D": Assignment("D", "PACE", "record")})
    return pair_table(report, {"b1": 500.0, "b2": 100.0, "b3": 50.0}), report


def test_pair_table_keeps_voltage_and_weakness():
    p, _ = _pairs()
    assert p.to_dict("records") == [{"area_a": "PACE", "area_b": "PSCO", "kv": 69.0, "n": 1, "n_weak": 1, "mw": 50.0},
                                    {"area_a": "PSCO", "area_b": "WACM", "kv": 230.0, "n": 1, "n_weak": 1, "mw": 500.0}]


def test_interchange_and_published_pairs_roll_up_and_reconcile(tmp_path):
    f = tmp_path / "e.csv"
    f.write_text('"Balancing Authority","Directly Interconnected Balancing Authority","Interchange (MW)"\nCISO,NEVP,100\nCISO,NEVP,-300\nNEVP,CISO,-90\nNEVP,CISO,310\nSWPW,PSCO,50\n')
    pub = published_pairs(interchange([f]), {"CISO", "NEVP", "SWPW", "PSCO"})
    row = pub.set_index(["area_a", "area_b"]).loc[("CISO", "NEVP")]
    assert row["mean_abs_a"] == 200.0 and row["mean_abs_b"] == 200.0 and row["mean_abs"] == 200.0 and row["active"]
    assert pub[(pub.area_a == "PSCO") & (pub.area_b == "SWPW")].active.item()


def test_check_statuses_and_rollup():
    pairs = pd.DataFrame([{"area_a": "PSCO", "area_b": "WACM", "kv": 230.0, "n": 2, "n_weak": 0, "mw": 1000.0},
                          {"area_a": "AVA", "area_b": "BPAT", "kv": 230.0, "n": 1, "n_weak": 0, "mw": 100.0}])
    pub = pd.DataFrame([{"area_a": "PSCO", "area_b": "SWPW", "hours": 10, "mean_abs_a": 300.0, "mean_abs_b": 320.0, "p99_abs": 800.0, "mean_abs": 310.0, "active": True},
                        {"area_a": "AVA", "area_b": "BPAT", "hours": 10, "mean_abs_a": 300.0, "mean_abs_b": 320.0, "p99_abs": 800.0, "mean_abs": 310.0, "active": True},
                        {"area_a": "CISO", "area_b": "SRP", "hours": 10, "mean_abs_a": 5.0, "mean_abs_b": 5.0, "p99_abs": 20.0, "mean_abs": 5.0, "active": True},
                        {"area_a": "AVRN", "area_b": "BPAT", "hours": 10, "mean_abs_a": 5.0, "mean_abs_b": 5.0, "p99_abs": 20.0, "mean_abs": 5.0, "active": True}])
    out = check(pairs, pub, {("BHBA", "SWPP"): 200.0}, {("AVA", "BPAT")}).set_index(["area_a", "area_b"])
    assert out.loc[("PSCO", "SWPW"), "status"] == "match" and out.loc[("PSCO", "SWPW"), "ties"] == 2
    assert out.loc[("AVA", "BPAT"), "status"] == "short" and out.loc[("AVA", "BPAT"), "weim_path"]
    assert out.loc[("CISO", "SRP"), "status"] == "missing_in_network"
    assert out.loc[("AVRN", "BPAT"), "status"] == "missing_in_network" and "generation-only" in out.loc[("AVRN", "BPAT"), "note"]
    assert out.loc[("BHBA", "SWPP"), "status"] == "not_published" and out.loc[("BHBA", "SWPP"), "dc_mw"] == 200.0


def test_seams_lists_only_the_pairs_touching_the_area():
    p, _ = _pairs()
    assert seams(p, {"WACM"}).area_b.tolist() == ["WACM"]


# ---------------------------------------------------------------------------------------------------- slices
def _ring_case() -> Case:
    # 6 buses, one area each (a meshed 3-bus ring: 500 kV 0-1-2; 115 kV 3-4-5 hanging off it): the low side is what a ring reduces
    bus = np.zeros((6, 13))
    bus[:, 0] = np.arange(1, 7)
    bus[:, 1] = 1
    bus[0, 1] = 3
    bus[:, 9] = [500.0, 500.0, 500.0, 115.0, 115.0, 115.0]
    bus[:, 11], bus[:, 12] = 1.05, 0.95
    bus[:, 7] = 1.0
    bus[3:, 2] = [30.0, 50.0, 20.0]
    gen = np.zeros((2, 21))
    gen[:, 0] = [1, 6]
    gen[:, 1] = [80.0, 40.0]
    gen[:, 8] = [200.0, 80.0]
    gen[:, 3], gen[:, 4] = 100.0, -100.0
    gen[:, 5] = 1.0
    gen[:, 6] = 100.0
    gen[:, 7] = 1.0
    br = np.array([[1, 2, 0.0, 0.05], [2, 3, 0.0, 0.05], [1, 3, 0.0, 0.06], [2, 4, 0.0, 0.2], [3, 5, 0.0, 0.25], [4, 5, 0.0, 0.2], [4, 6, 0.0, 0.2], [5, 6, 0.0, 0.3]])
    branch = np.zeros((len(br), 13))
    branch[:, :4] = br
    branch[:, 5:8] = 500.0
    branch[:, 10] = 1.0
    branch[:, 12], branch[:, 11] = 360.0, -360.0
    case = Case(id="ring", name="ring", base_mva=100.0, bus=bus, gen=gen, branch=branch,
                branch_kind=np.array(["line"] * len(br), dtype=object), branch_ckt=["1"] * len(br), gen_fuel=["gas", "gas"],
                bus_names=[f"b{i}" for i in range(6)], bus_lon=np.arange(6.0), bus_lat=np.arange(6.0), geo=True, area_names={1: "A", 2: "B"})
    case.bus[:, BUS_AREA] = [1, 1, 2, 2, 2, 2]
    return case


def test_kron_reduction_is_exact_on_the_kept_buses():
    case = _ring_case()
    keep = np.array([True, True, True, False, False, False])
    red = reduce_dc(case, keep, min_eq_b=0.0)
    assert red.eq_b.min() > 0 and len(red.dropped) == 0
    assert red.injection[keep].sum() == pytest.approx(net_injection(case)[~keep].sum(), abs=1e-9)
    f, t, b = susceptance(case)
    full = _angles(case.nb, f, t, b, net_injection(case) / 100.0, 0)
    nb = np.flatnonzero(keep)
    kf = keep[f] & keep[t]
    fr = np.r_[f[kf], red.eq_f]
    to = np.r_[t[kf], red.eq_t]
    br = np.r_[b[kf], red.eq_b]
    rhs = (net_injection(case) + red.injection)[keep] / 100.0
    reduced = _angles(len(nb), np.searchsorted(nb, fr), np.searchsorted(nb, to), br, rhs, 0)
    assert np.allclose(reduced, full[nb], atol=1e-9)


def test_elimination_of_a_series_chain_gives_the_series_susceptance():
    case = _ring_case()
    # with 3 and 5 kept and 4 eliminated (a series path through bus 4 at bus index 4), the equivalent is 1/(0.2+0.3)... by the b rule
    keep = np.array([True, True, True, True, False, True])
    red = reduce_dc(case, keep, min_eq_b=0.0)
    got = dict(zip(zip(red.eq_f.tolist(), red.eq_t.tolist()), red.eq_b.tolist()))
    bb = [5.0, 4.0, 3.3333333333333335]  # 1/0.2, 1/0.25, 1/0.3
    # eliminate bus 4 (neighbours 3 (via 4-5 of 0.2), 2 (0.25), 5 (0.3))
    assert got[(2, 3)] == pytest.approx(bb[0] * bb[1] / sum(bb), abs=1e-9)


def test_a_slice_keeps_the_market_detailed_and_solves():
    case = _ring_case()
    areas = np.array(["A", "A", "A", "B", "B", "B"], dtype=object)
    spec = SliceSpec("t", frozenset({"A"}), (Ring(99, 230.0),))
    sc, rep = slice_case(case, areas, spec, min_eq_b=0.0)
    assert sc.nb == 3 and rep["detailed_buses"] == 3 and rep["eliminated_buses"] == 3 and rep["dropped_buses"] == 0
    assert rep["equivalents"] >= 1 and (sc.branch_kind == "equivalent").sum() == rep["equivalents"]
    assert sc.branch[:, BR_STATUS].all() and sc.gen.shape[0] == 1
    dc = solve_dc(sc)
    assert dc["islands"] == 1 and dc["dead_buses"] == 0
    assert rep["exactness"]["max_mw"] < 1e-6  # exact when nothing was pruned
    assert sc.bus[:, 3].sum() >= 0 and not (sc.branch[:, BR_X] == 0).any()
    # the Ward injections are carried apart from the load: slice PD = the core's PD + the boundary part
    b = sc.meta["boundary"]
    added = np.zeros(sc.nb)
    added[np.array(b["bus"], dtype=int) - 1] = b["mw"]
    assert np.allclose(sc.bus[:, 2], case.bus[:3, 2] + added) and b["bus"]


def test_a_ring_keeps_its_floor_and_dc_ends_stay():
    case = _ring_case()
    areas = np.array(["A", "A", "B", "B", "B", "B"], dtype=object)
    spec = SliceSpec("t", frozenset({"A"}), (Ring(99, 230.0),))
    links = [{"name": "tie", "kind": "east_west_tie", "rating_mw": 100.0, "buses": [4]}]
    sc, rep = slice_case(case, areas, spec, links, min_eq_b=0.0)
    assert sc.nb == 4  # 0, 1, 2 (500 kV) and the DC end at bus 4
    assert sc.meta["dc_links"][0]["in_slice"] and rep["dc_links"][0]["buses"] == sc.meta["dc_links"][0]["buses"]


def test_area_hops_walks_the_area_graph():
    g = {"A": {"B"}, "B": {"A", "C"}, "C": {"B"}}
    assert area_hops(g, ["A"]) == {"A": 0, "B": 1, "C": 2}


def test_a_slice_with_no_kept_bus_refuses():
    with pytest.raises(ValueError, match="no bus is kept"):
        slice_case(_ring_case(), np.array(["B"] * 6, dtype=object), SliceSpec("t", frozenset({"Z"}), (Ring(99, 9999.0),)))


# ------------------------------------------------------------------------------------------------- a whole build
def test_small_build_end_to_end(tmp_path, monkeypatch):
    fp = W.install_footprints(monkeypatch)
    src = W.write_sources(tmp_path / "src")
    out = tmp_path / "out"
    spec = SliceSpec("t", frozenset({"CISO"}), (Ring(99, 230.0),))
    r = run(W.extract_frames(), src, out, specs=(spec,), cfg_overrides={"polygon": W.POLY}, log=lambda *a: None)
    assert r["core"]["buses"] > 0 and r["core"]["dc"]["islands"] == 1 and r["enriched"] == []
    assert fp.calls == [(src.eia861, src.census_counties, ("CISO", "PACE", "PACW", "PGE", "WACM", "WAUW"))]
    assert set(fp.read_geojson(out / "footprints.geojson")) == {"CISO"}
    assign = pd.read_csv(out / "assignment.csv").set_index("station")
    tiers = assign.tier.to_dict()
    assert set(assign.area.dropna()) <= {"CISO", "NEVP"} and "record" in tiers.values()
    pair = pd.read_csv(out / "ties_by_pair_kv.csv")
    assert ((pair.area_a == "CISO") & (pair.area_b == "NEVP") & (pair.kv == 230.0)).any()
    chk = pd.read_csv(out / "tie_check.csv").set_index(["area_a", "area_b"])
    assert chk.loc[("CISO", "NEVP"), "status"] == "match" and chk.loc[("CISO", "NEVP"), "active"]
    assert chk.loc[("AZPS", "CISO"), "status"] == "missing_in_network" and chk.loc[("AZPS", "CISO"), "ties"] == 0
    assert chk.weim_path.isna().all()  # no CAISO node list read: unknown, not false
    cov = json.loads((out / "coverage.json").read_text())
    assert cov["route_km_by_class_in_seed"]["CISO"]["network"]["230"] > 0
    assert cov["footprint_missing"] == ["PACE", "PACW", "PGE", "WACM", "WAUW"]
    assert (out / "slices" / "t" / "case.npz").is_file() and r["slices"]["t"]["dc"]["islands"] == 1
    slice_rep = json.loads((out / "slices" / "t" / "report.json").read_text())
    assert slice_rep["exactness"]["max_mw"] < 1.0
    # nothing here wrote outside the temporary folders
