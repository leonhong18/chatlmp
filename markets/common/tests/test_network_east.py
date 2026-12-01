"""The Eastern Interconnection pieces on small invented fixtures: the area resolver's tiers, the
evidence collectors, the tie and coverage checks, the reduced-ring slices, and the core's cut rules on a hand-built
network. Nothing here reads a real file. Station names and the operators' record tokens (PJM bus-model names, SPP
named records, NYISO node names) are invented in the operators' formats (XMPL…, INVENTED…); zone, BA and area codes are
public vocabulary."""
from __future__ import annotations

import re

import numpy as np
import pandas as pd
import pytest
import shapely
from shapely.geometry import LineString, Point, box

from chatlmp.model.case import ANGMAX, ANGMIN, BR_STATUS, BR_X, BUS_AREA, BUS_I, BUS_TYPE, GEN_BUS, GEN_STATUS, PD, PG, PMAX, QMAX, QMIN, RATE_A, REF, TAP, VG, Case
from chatlmp.osm_region import Extract, RegionConfig, WayView, build_network, to_case
from pyproj import Transformer

from chatlmp_markets.network import assign as A, east, east_evidence as EV, gate as G, slices as SL
from chatlmp_markets.network.assign import Decision, Evidence, Policy, resolve, spread_subareas


# ---- the resolver -----------------------------------------------------------------------------------------------------
def ev(station, area, tier, source="src", weight=1.0, sub=None, detail=""):
    return Evidence(station, area, source, tier, weight=weight, sub=sub, detail=detail)


def test_first_tier_that_answers_wins_and_keeps_all_evidence():
    d = resolve(["S1"], [ev("S1", "PJM", "record", "pjm-contingency"), ev("S1", "MISO", "operator", "osm-station-operator")])["S1"]
    assert d.area == "PJM" and d.tier == "record" and d.sources == ("pjm-contingency",)
    assert {e.source for e in d.evidence} == {"pjm-contingency", "osm-station-operator"}


def test_operator_tier_answers_when_no_record_has():
    d = resolve(["S1"], [ev("S1", "SPP", "operator", "osm-station-operator")])["S1"]
    assert (d.area, d.tier) == ("SPP", "operator") and d.confidence == pytest.approx(0.75)


def test_conflict_with_a_dominant_area_is_resolved_at_a_lower_confidence():
    d = resolve(["S1"], [ev("S1", "PJM", "record", weight=3.0), ev("S1", "MISO", "record", weight=1.0)])["S1"]
    assert d.area == "PJM" and d.conflict == ("record:PJM", "record:MISO")
    assert d.confidence == pytest.approx(0.8 * 0.6)


def test_conflict_without_dominance_passes_to_the_next_tier_and_is_kept():
    d = resolve(["S1"], [ev("S1", "PJM", "record"), ev("S1", "MISO", "record"), ev("S1", "MISO", "operator", "osm-station-operator")])["S1"]
    assert d.area == "MISO" and d.tier == "operator"
    assert set(d.conflict) == {"record:PJM", "record:MISO"}


def test_a_lower_tier_never_overrides_records():
    d = resolve(["S1"], [ev("S1", "PJM", "record")], polygons={"MISO": box(0, 0, 1, 1)}, positions={"S1": (0.5, 0.5)})["S1"]
    assert d.area == "PJM"


def test_polygon_is_a_prior_only_where_exactly_one_contains_the_station():
    polys = {"PJM": box(0, 0, 2, 2), "MISO": box(1, 0, 3, 2)}
    out = resolve(["A", "B"], [], polygons=polys, positions={"A": (0.5, 1), "B": (1.5, 1)})
    assert (out["A"].area, out["A"].tier, out["A"].confidence) == ("PJM", "polygon", 0.35)
    assert out["B"].area is None and out["B"].tier == "none"  # the overlap: no answer from either polygon
    assert set(out["B"].conflict) == {"polygon:PJM", "polygon:MISO"}


def test_the_upper_great_plains_overlap_needs_records_or_operators():
    polys = {"SPP": box(0, 0, 2, 2), "MISO": box(0, 0, 2, 2)}
    out = resolve(["A", "B"], [ev("A", "SPP", "operator", "osm-line-operator")], polygons=polys, positions={"A": (1, 1), "B": (1, 1)},
                  adjacency=[("A", "B")])
    assert out["A"].area == "SPP" and out["A"].tier == "operator"
    assert out["B"].area == "SPP" and out["B"].tier == "graph"


def test_a_polygon_label_yields_to_neighbours_at_stronger_tiers():
    polys = {"PJM": box(0, 0, 1, 1), "MISO": box(5, 5, 6, 6)}
    evid = [ev("B", "MISO", "operator", "osm-station-operator"), ev("C", "MISO", "record", "eia860-ref")]
    out = resolve(["A", "B", "C"], evid, polygons=polys, positions={"A": (0.5, 0.5), "B": (0.5, 0.6), "C": (0.5, 0.7)},
                  adjacency=[("A", "B"), ("A", "C")])
    assert out["A"].area == "MISO" and out["A"].tier == "graph" and "polygon-overridden" in out["A"].sources
    assert "polygon:PJM" in out["A"].conflict


def test_graph_tier_spreads_along_the_network_with_falling_confidence_and_stops_at_a_barrier():
    evid = [ev("A", "PJM", "operator", "osm-station-operator")]
    out = resolve(["A", "B", "C", "D"], evid, adjacency=[("A", "B"), ("B", "C"), ("C", "D")], barrier=[("C", "D")], policy=Policy(graph_decay=0.5))
    assert out["B"].area == "PJM" and out["C"].area == "PJM"
    assert out["B"].confidence > out["C"].confidence
    assert out["D"].area is None


def test_spread_subareas_fills_local_areas_inside_one_area_only():
    d = {"A": Decision("A", "MISO", "operator", 0.7, ("x",), "NSP"), "B": Decision("B", "MISO", "operator", 0.7, ("x",)),
         "C": Decision("C", "SPP", "operator", 0.7, ("x",), "XMPB")}  # an invented sub-area code
    out = spread_subareas(d, [("A", "B"), ("B", "C")], areas=("MISO",))
    assert out["B"].sub == "NSP" and "sub-adjacent" in out["B"].sources
    assert out["C"].sub == "XMPB"
    assert spread_subareas(d, [("B", "C")], areas=("MISO",))["B"].sub is None


def test_curated_traps_stand_above_every_other_tier():
    nodes = pd.DataFrame({"key": ["S1", "S2"], "name": ["Wilton Center Substation", "Dumont Substation"], "kv": [[765.0], [765.0, 345.0]]})
    evid = east.curated_evidence(nodes) + [ev("S1", "MISO", "operator", "osm-station-operator"), ev("S2", "MISO", "record", "eia860-ref")]
    out = resolve(["S1", "S2"], evid)
    assert out["S1"].area == "PJM" and out["S1"].tier == "curated" and out["S1"].sub == "COMED"
    assert out["S2"].area == "PJM" and out["S2"].sub == "AEP"


def test_evidence_rejects_an_unknown_tier():
    with pytest.raises(ValueError, match="evidence tier"):
        Evidence("S", "A", "x", "rumour")


# ---- the collectors ---------------------------------------------------------------------------------------------------
def stations(rows):
    """Node frames for the collectors: (key, name, lon, lat, [kv]) and optional operators."""
    return pd.DataFrame([{"key": r[0], "name": r[1], "lon": r[2], "lat": r[3], "kv": r[4], "kind": "station", "operators": r[5] if len(r) > 5 else "",
                          "osm_ids": [], "tokens": EV.station_tokens(r[1])} for r in rows])


def test_station_tokens_strip_substation_words_and_truncate_like_an_ems_name():
    t = EV.station_tokens("Xmpl Millpond Substation 69 kV")
    assert "XMPLMILLPOND" in t and "XMPLMILL" in t
    assert EV.station_tokens(None) == set()


def test_pjm_record_needs_one_clear_match_in_the_polygon_at_the_voltage():
    nodes = stations([("S1", "Xmplstone Substation", -80.0, 40.0, [230.0]), ("S2", "Xmplstone Substation", -80.1, 40.1, [230.0]),
                      ("S3", "Xmpl Millpond Substation", -79.9, 39.9, [69.0]), ("S4", "Xmplvale Substation", -60.0, 40.0, [138.0])])
    busm = pd.DataFrame({"station": ["XMPLSTON", "XMPLMILL", "XMPLVALE"], "zone": ["DOM", "AEP", "DOM"], "kv": [230.0, 69.0, 138.0]})
    cont = pd.DataFrame({"station": ["XMPLMILL"], "kv": [69.0]})
    poly = box(-81, 39, -79, 41)
    out = EV.collect_pjm(nodes, busm, cont, poly)
    assert [(e.station, e.area, e.sub) for e in out] == [("S3", "PJM", "AEP")]
    assert out[0].tier == "record" and "XMPLMILL" in out[0].detail


def test_named_records_need_a_polygon_or_a_state_set():
    nodes = stations([("S1", "Xmplhaze Substation", -97.0, 36.0, [69.0]), ("S2", "Xmplgrnt Substation", -97.1, 36.1, [345.0]), ("S3", "Xmplbowl Green Substation", -86.0, 37.0, [161.0])])
    # the codes and the map from them to areas are invented, as a user writes the map from their own files
    codes = {"XMPA": ("SPP", "XMPA"), "XMPB": ("SPP", "XMPB"), "XMPT": ("TVA", None)}
    rows = pd.DataFrame({"area": ["XMPA", "XMPB", "XMPT", "NOPE"], "token": ["XMPLHAZE", "XMPLGRNT", "XMPLBOWL", "XMPLHAZE"], "kv": [69.0, 345.0, 161.0, 69.0]})
    polys = {"SPP": box(-98, 35, -96, 37)}
    out = EV.collect_named(nodes, rows, "spp-node-area", polys, states={"S3": "KY"}, area_codes=codes)
    by = {(e.station, e.area, e.sub) for e in out}
    assert ("S1", "SPP", "XMPA") in by and ("S2", "SPP", "XMPB") in by
    assert ("S3", "TVA", None) in by  # TVA has no polygon here: the state set answers
    assert not [e for e in out if e.area == "NOPE"]  # a code the map does not name is skipped
    assert not EV.collect_named(nodes, rows.iloc[[2]], "spp-node-area", polys, states={"S3": "WI"}, area_codes=codes)  # outside TVA's states
    assert not EV.collect_named(nodes, rows, "spp-node-area", polys, states={"S3": "KY"}, area_codes={})  # no map, no records


def test_eia860_reference_beats_coordinates_and_skips_small_or_foreign_plants():
    nodes = stations([("S1", "A", -90.0, 40.0, [138.0]), ("S2", "B", -90.1, 40.0, [345.0])])
    plants = pd.DataFrame({"plant": [1, 2, 3], "name": ["P1", "P2", "P3"], "lat": [40.001, 40.0, 40.0], "lon": [-89.999, -90.1, -90.0], "ba": ["MISO", "PJM", "ERCO"],
                           "owner": [None] * 3, "grid_kv": [138.0, 345.0, 138.0], "mw": [100.0, 5.0, 100.0], "state": ["IL"] * 3, "nodes": [["N1"], [], []]})
    ref = pd.DataFrame({"ref_eia": ["1"], "lon": [-90.0001], "lat": [40.0001]})
    out = EV.collect_eia860(nodes, plants, ref)
    assert [(e.station, e.area, e.source) for e in out] == [("S1", "MISO", "eia860-ref")]
    assert "LMP node N1" in out[0].detail


def test_nyiso_generator_coordinates_and_nodes():
    nodes = stations([("S1", "Xmplridge Substation", -74.5, 41.5, [345.0]), ("S2", "Invented Hollow Substation", -73.5, 40.5, [345.0])])
    gens = pd.DataFrame({"Generator Name": ["G1"], "Latitude": [40.5001], "Longitude": [-73.4999], "Zone": ["I"], "Active": ["Y"]})
    gens = gens.rename(columns={"Generator Name": "Generator Name"})
    nodes_tbl = pd.DataFrame({"Node Name": ["XMPLRIDGE_345KV_BK"], "Zone": ["G"]})
    poly = box(-75, 40, -72, 42)
    out = EV.collect_nyiso(nodes, gens, nodes_tbl, polygon=poly)
    assert sorted((e.station, e.sub, e.source) for e in out) == [("S1", "G", "nyiso-node"), ("S2", "I", "nyiso-generator")]


def _rules(tmp_path, rows):
    p = tmp_path / "rules.csv"
    pd.DataFrame(rows, columns=["pattern", "states", "area", "sub", "source", "note"]).to_csv(p, index=False)
    return EV.load_operator_rules(p)


def test_operator_rules_pick_the_first_match_for_the_stations_state(tmp_path):
    rules = _rules(tmp_path, [(r"\bduke\b", "IN", "MISO", "CIN", "eia861", ""), (r"\bduke\b", "OH;KY", "PJM", "DEOK", "eia861", ""), (r"\bduke\b", "", "DUK", "", "eia861", "")])
    assert EV.match_operator("Duke Energy", "IN", rules).area == "MISO"
    assert EV.match_operator("Duke Energy", "OH", rules).sub == "DEOK"
    assert EV.match_operator("Duke Energy", "NC", rules).area == "DUK"
    assert EV.match_operator("Duke Street Utility", "IA", rules).area == "DUK"


def test_collect_operators_reads_station_and_line_tags_and_eia861(tmp_path):
    rules = _rules(tmp_path, [("ameren", "", "MISO", "AMRN", "eia861", "")])
    nodes = stations([("S1", "A", -90.0, 40.0, [138.0], "Ameren"), ("S2", "B", -89.0, 40.0, [138.0], "Tiny Utility Co")])
    e861 = pd.DataFrame({"name": ["Tiny Utility Co"], "state": ["IL"], "ba": ["MISO"], "utility": [1]})
    out = EV.collect_operators(nodes, {"S2": {"Ameren": 12.0}}, rules, {"S1": "IL", "S2": "IL"}, e861)
    by = {(e.station, e.source, e.area) for e in out}
    assert ("S1", "osm-station-operator", "MISO") in by and ("S2", "osm-line-operator", "MISO") in by
    assert ("S2", "osm-station-operator", "MISO") in by  # EIA-861: the exact utility name in that state, one BA
    tag = next(e for e in out if e.station == "S1")
    line = next(e for e in out if e.source == "osm-line-operator")
    assert tag.weight > line.weight


def test_state_and_province_reading():
    counties = pd.DataFrame({"state": ["IL", "IN", "ND"], "lon": [-89.0, -86.0, -100.0], "lat": [40.0, 40.0, 47.0]})
    lon = np.array([-89.1, -86.2, -100.0])
    lat = np.array([40.1, 40.2, 47.0])
    assert list(EV.state_of(lon, lat, counties)) == ["IL", "IN", "ND"]
    ca = EV.country_mask(np.array([-100.0, -80.0]), np.array([55.0, 40.0]), pd.DataFrame({"lon": [-100.0, -80.0], "lat": [55.0, 40.0], "country": ["Canada", "United States"]}))
    assert list(ca) == [True, False]
    on = box(-95.15, 41.7, -74.3, 56.9)  # province_of needs the Ontario polygon
    assert EV.province_of(-105.0, 52.0, on) == "SK" and EV.province_of(-98.0, 50.0, on) == "MB" and EV.province_of(-65.0, 46.0, on) == "NB"


# ---- ties, published pairs, coverage -----------------------------------------------------------------------------------
def tie_inputs():
    buses = pd.DataFrame({"node": ["A", "B", "C", "J1"], "kv": [345.0, 345.0, 345.0, 345.0]})
    br = pd.DataFrame({"f": [0, 1, 0], "t": [1, 2, 3], "kind": ["line", "line", "line"], "kv": [345.0, 345.0, 345.0], "km": [10.0, 20.0, 5.0], "ways": ["1", "2", "3"]})
    decisions = {"A": Decision("A", "MISO", "record", 0.9, ("r",), "NSP"), "B": Decision("B", "SPP", "operator", 0.7, ("o",)), "C": Decision("C", "SPP", "operator", 0.7, ("o",)),
                 "J1": Decision("J1", "SPP", "polygon", 0.35, ("polygon",))}
    kinds = {"A": "station", "B": "station", "C": "station", "J1": "junction"}
    return buses, br, decisions, kinds


def test_tie_table_marks_strong_ties_and_keeps_the_local_area():
    buses, br, dec, kinds = tie_inputs()
    t = G.tie_table(br, buses, dec, kinds)
    assert list(t["pair"]) == ["MISO/SPP", "MISO/SPP"]
    assert list(t["strong"]) == [True, False]  # the second tie's far end is a junction labelled by a polygon
    assert list(t["sub_a"]) == ["NSP", "NSP"]
    summary = G.tie_summary(t)
    assert summary.iloc[0].to_dict()["branches"] == 2 and summary.iloc[0].to_dict()["strong"] == 1


def test_pairs_vs_published_flags_each_side_and_explains():
    buses, br, dec, kinds = tie_inputs()
    t = G.tie_table(br, buses, dec, kinds)
    pub = pd.DataFrame({"a": ["SPP", "PJM"], "b": ["MISO", "MISO"], "source": ["EIA-930", "EIA-930"], "mean_abs_mw": [100.0, 2000.0]})
    out = G.pairs_vs_published(t, pub, explain={("MISO", "PJM"): "not in this toy network"}).set_index("pair")
    assert out.at["MISO/SPP", "status"] == "both" and out.at["MISO/SPP", "ties"] == 2
    assert out.at["MISO/PJM", "status"] == "published-only" and "toy" in out.at["MISO/PJM", "note"]


def test_eia930_pairs_merge_both_directions():
    rows = pd.DataFrame({"Balancing Authority": ["SWPP", "MISO", "SWPP"], "Directly Interconnected Balancing Authority": ["MISO", "SWPP", "TVA"], "Interchange (MW)": [10, -30, 0]})
    out = G.eia930_pairs(rows).set_index(["a", "b"])
    assert out.loc[("MISO", "SWPP"), "mean_abs_mw"] == pytest.approx(20.0)
    assert out.loc[("SWPP", "TVA"), "active_hours"] == 0


def test_coverage_counts_route_and_circuit_km_inside_the_polygon():
    branches = pd.DataFrame({"f": [0, 0, 1], "t": [1, 1, 2], "kind": ["line", "line", "transformer"], "kv": [345.0, 345.0, 230.0], "km": [111.0, 111.0, 0.0]})
    # one route of two circuits along the 40th parallel, 1 degree of longitude long, half inside the polygon
    paths = pd.Series([[[-90.0, 40.0], [-89.0, 40.0]], [[-90.0, 40.0], [-89.0, 40.0]], None])
    poly = box(-90.5, 39.5, -89.5, 40.5)
    cov = G.coverage(branches, paths, {"X": poly}, simplify_m=1.0).set_index("kv")
    assert cov.at[345.0, "circuit_km"] == pytest.approx(2 * cov.at[345.0, "route_km"], rel=1e-6)
    assert cov.at[345.0, "route_km"] == pytest.approx(42.7, abs=1.0)  # 0.5° of longitude at 40°N is about 42.7 km


def test_yardsticks_sum_a_class_and_judge_the_band():
    cov = pd.DataFrame({"area": ["X", "X", "X"], "kv": [345.0, 138.0, 69.0], "route_km": [100.0, 50.0, 10.0], "circuit_km": [120.0, 50.0, 10.0]})
    ys = pd.DataFrame({"market": ["X", "X", "X"], "class": ["all", "100-199", "345"], "metric": ["route_km", "route_km", "circuit_km"], "value": [200.0, 60.0, 100.0],
                       "low": [0.7, 0.9, 0.9], "high": [1.1, 1.1, 1.1], "source": ["s", "s", "s"]})
    out = G.yardsticks(cov, ys)
    assert list(out["measured"]) == [160.0, 50.0, 120.0]
    assert list(out["ok"]) == [True, False, False]


def _raw_lines(rows, crs="EPSG:5070"):
    """An extract's lines frame: (osm_id, voltage, circuits, frequency, name, [lon/lat points]), geometry as hex WKB in `crs`."""
    t = Transformer.from_crs(4326, crs, always_xy=True)
    return pd.DataFrame([{"osm_id": r[0], "voltage": r[1], "circuits": r[2], "cables": None, "frequency": r[3], "name": r[4],
                          "wkb": LineString([t.transform(*p) for p in r[5]]).wkb_hex} for r in rows])


def test_raw_osm_coverage_counts_tagged_ac_ways_on_the_same_footprint():
    along = [(-90.0, 40.0), (-89.0, 40.0)]  # half inside the polygon: about 42.7 km
    lines = _raw_lines([
        (1, "345000", "2", None, None, along),  # one route, two circuits
        (2, "345000;138000", "2", None, None, along),  # a 345 kV route; one circuit at each voltage
        (3, "138000", None, "60", None, along),
        (4, "345000", None, "0", None, along),  # DC by its frequency tag
        (5, "345000", None, None, "Square Butte HVDC", along),  # DC by its name
        (6, None, None, None, None, along),  # no voltage tag
        (7, "34500", None, None, None, along),  # below the region's floor
        (8, "345000", None, None, None, [(-80.0, 40.0), (-79.0, 40.0)]),  # outside the polygon
    ])
    poly = box(-90.5, 39.5, -89.5, 40.5)
    raw = G.raw_osm_coverage(lines, {"X": poly}, src_crs="EPSG:5070", simplify_m=1.0).set_index("kv")
    half = 42.7
    assert raw.at[345.0, "route_km"] == pytest.approx(2 * half, abs=2.0)  # ways 1 and 2, once each
    assert raw.at[345.0, "circuit_km"] == pytest.approx(3 * half, abs=3.0)  # two circuits on 1, one on 2
    assert raw.at[138.0, "route_km"] == pytest.approx(half, abs=1.0)  # way 3 only: way 2 routes at its highest class
    assert raw.at[138.0, "circuit_km"] == pytest.approx(2 * half, abs=2.0)  # way 3 and way 2's 138 kV circuit
    assert set(raw.index) == {345.0, 138.0}


def test_n1_table_puts_the_network_beside_raw_osm_with_ratios():
    net = pd.DataFrame({"area": ["X", "X"], "kv": [345.0, 138.0], "route_km": [90.0, 40.0], "circuit_km": [180.0, 40.0]})
    raw = pd.DataFrame({"area": ["X", "X", "X"], "kv": [345.0, 138.0, 69.0], "route_km": [100.0, 50.0, 10.0], "circuit_km": [200.0, 50.0, 10.0]})
    t = G.n1_table(net, raw).set_index("class")
    assert list(t.index) == ["345", "138", "69", "all"]
    assert t.at["345", "route_ratio"] == 0.9 and t.at["69", "network_route_km"] == 0.0 and t.at["69", "route_ratio"] == 0.0
    assert t.at["all", "raw_osm_route_km"] == 160.0 and t.at["all", "route_ratio"] == round(130 / 160, 3)
    assert t.at["all", "circuit_ratio"] == round(220 / 260, 3)
    s = G.n1_summary(t.reset_index())
    assert s["X"]["route_ratio"] == round(130 / 160, 3)


def test_the_packaged_operator_table_loads_past_its_comment_line():
    from chatlmp_markets.network.east_build import operator_rules_path

    path = operator_rules_path({})
    assert path.name == "operator_rules.csv" and path.read_text().startswith("#")
    assert "heuristic" in path.read_text().splitlines()[0]
    rules = EV.load_operator_rules(path)
    assert len(rules) > 100 and rules[0].area == "CPLE"
    assert EV.match_operator("Ameren Illinois", "IL", rules).area == "MISO"
    assert EV.match_operator("Duke Energy", "OH", rules).sub == "DEOK"


def test_spp_check_counts_ties_per_miso_local_area(tmp_path):
    from chatlmp_markets.network.enrich import load_spp_codes, spp_tie_check

    # an invented tie-flow file and the user's invented map of its columns
    (tmp_path / "codes.csv").write_text("code,area,sub,kind\nXAEC,AECI,,\nXLBA,MISO,LBA1,\nXLBB,MISO,LBA2,\nXDC1,,,dc\nXDC2,SPP,,dc\n")
    codes = load_spp_codes(tmp_path / "codes.csv")
    ties = pd.DataFrame({"pair": ["MISO/SPP", "MISO/SPP", "AECI/SPP"], "area_a": ["MISO", "MISO", "AECI"], "area_b": ["SPP", "SPP", "SPP"], "sub_a": ["LBA1", "LBA3", None],
                         "sub_b": [None, None, None], "kv": [345.0, 115.0, 161.0], "strong": [True, False, True]})
    tf = pd.DataFrame({"XAEC": [100.0, -200.0], "XLBA": [5.0, 5.0], "XLBB": [1.0, 3.0], "XDC1": [2.0, 2.0], "XDC2": [1.0, 1.0], "XNONE": [9.0, 9.0]})
    out = spp_tie_check(ties, tf, codes).set_index("neighbour")
    assert out.at["XLBA", "model_ties"] == 1 and out.at["XLBA", "kvs"] == "345" and out.at["XAEC", "model_ties"] == 1
    assert out.at["XLBB", "model_ties"] == 0 and out.at["XLBB", "mean_abs_mw"] == 2.0
    assert out.at["XDC1", "kind"] == "dc" and out.at["XDC2", "kind"] == "dc"
    assert "XNONE" not in out.index  # a column the map does not name is skipped


def test_spp_files_need_the_users_code_map(tmp_path):
    from chatlmp_markets.network import enrich

    nodes = stations([("S1", "A", -97.0, 36.0, [69.0])])
    with pytest.raises(ValueError, match="spp_codes"):
        enrich.collect(nodes, {"spp_registry": str(tmp_path / "registry.csv")}, {}, {})
    (tmp_path / "bad.csv").write_text("code,area\nX,SPP\n")
    with pytest.raises(ValueError, match="sub, kind|sub and kind|missing"):
        enrich.load_spp_codes(tmp_path / "bad.csv")


# ---- slices ---------------------------------------------------------------------------------------------------------
def small_core() -> Case:
    """A 7-bus ring: areas A (buses 1-2), B (3-4, a 230 kV backbone and a 115 kV leaf), C (5-6) and D (7, to be cut)."""
    bus = np.zeros((7, 13))
    bus[:, BUS_I] = np.arange(1, 8)
    bus[:, BUS_TYPE] = 1
    bus[0, BUS_TYPE] = REF
    bus[:, BUS_AREA] = [1, 1, 2, 2, 3, 3, 4]
    bus[:, 7], bus[:, 11], bus[:, 12] = 1.0, 1.1, 0.9
    bus[:, 9] = [345, 345, 230, 115, 230, 115, 230]
    bus[:, PD] = [10, 30, 20, 25, 15, 30, 0]
    gen = np.zeros((3, 21))
    gen[:, GEN_BUS] = [1, 5, 7]
    gen[:, PG] = [60, 40, 30]
    gen[:, PMAX] = [200, 100, 100]
    gen[:, QMAX], gen[:, QMIN] = 50, -50
    gen[:, VG], gen[:, 6] = 1.0, 100.0
    gen[:, GEN_STATUS] = 1
    branch = np.zeros((8, 13))
    branch[:, :3] = [[1, 2, 0], [2, 3, 0], [3, 4, 0], [3, 5, 0], [5, 6, 0], [6, 1, 0], [4, 6, 0], [5, 7, 0]]
    branch[:, BR_X] = [0.1, 0.2, 0.3, 0.25, 0.15, 0.3, 0.2, 0.4]
    branch[:, RATE_A] = 1000.0
    branch[:, TAP] = 0.0
    branch[:, BR_STATUS] = 1
    branch[:, ANGMIN], branch[:, ANGMAX] = -360, 360
    return Case(id="toy", name="toy", base_mva=100.0, bus=bus, gen=gen, branch=branch, bus_lon=np.arange(7.0), bus_lat=np.zeros(7), area_names={1: "A", 2: "B", 3: "C", 4: "D"},
                bus_sub=np.arange(7), gen_fuel=["gas"] * 3, branch_kind=np.array(["line"] * 8, dtype=object))


def test_an_ac_slice_keeps_its_market_physical_and_fixes_every_tie():
    case = small_core()
    areas = np.array([case.area_names[int(a)] for a in case.bus[:, BUS_AREA]], dtype=object)
    spec = SL.ac_spec(SL.SliceSpec("s", ("A", "C"), {"B": 230.0}), set(areas))
    assert spec.name == "s-ac" and spec.ring == {} and set(spec.inject) == {"B", "D"}
    c, rep, x = SL.build_slice(case, spec, areas, tol=0.0, max_per_bus=1000)
    assert rep.equivalent_branches == 0 and "equivalent" not in set(c.branch_kind)
    assert c.nb == 4  # A's buses 1-2 and C's 5-6; B and D are cut at their ties
    # its caveat says physical branches only (no equivalents), and its area map lists only the areas it holds
    assert c.meta["caveats"][-1] == SL.slice_caveat(0, 0, ["B", "D"]) and "equivalents from" not in c.meta["caveats"][-1]
    assert c.area_names == {1: "A", 3: "C"}
    assert rep.flow_error_mw == pytest.approx(0.0, abs=1e-6)  # the core's tie flows are the injections
    assert np.isclose(c.bus[:, PD].sum() - c.gen[:, PG].sum(), 0.0, atol=1e-6)
    # the cut ties' flows are carried apart from the load, so new load can replace the load and keep them
    b = c.meta["boundary"]
    core_pd = case.bus[x["R"], PD]
    added = np.zeros(c.nb)
    added[np.array(b["bus"], dtype=int) - 1] = b["mw"]
    assert np.allclose(c.bus[:, PD], core_pd + added) and b["bus"] and "add `mw` back" in b["rule"]
    assert b["total_mw"] == pytest.approx(sum(b["mw"]))


def test_an_ac_slice_joins_a_stranded_pocket_through_its_neighbours_buses():
    case = small_core()
    case.bus[6, BUS_AREA] = 1  # bus 7 is A's too, but reaches buses 1-2 only through C's (and B's) yards
    areas = np.array([case.area_names[int(a)] for a in case.bus[:, BUS_AREA]], dtype=object)
    spec = SL.ac_spec(SL.SliceSpec("s", ("A",)), set(areas))
    c, rep, _ = SL.build_slice(case, spec, areas, tol=0.0, max_per_bus=1000)
    assert rep.islands == 2  # cut by its labels alone, the pocket is an island of its own
    joined, joins = SL.ac_areas(case, areas, spec.detail)
    assert len(joins) == 2 and set(areas[joins]) <= {"B", "C"} and set(joined[joins]) == {"A"}
    c, rep, x = SL.build_slice(case, spec, joined, tol=0.0, max_per_bus=1000)
    assert rep.islands == 1 and rep.equivalent_branches == 0 and c.nb == 5
    conn = SL.connector_buses(x["R"], joins)  # the slice's own numbers of the two connector buses
    assert len(conn) == 2 and {c.area_names[int(c.bus[i - 1, BUS_AREA])] for i in conn} <= {"B", "C"}
    assert rep.flow_error_mw == pytest.approx(0.0, abs=1e-6)
    assert sorted(c.area_names[int(a)] for a in c.bus[:, BUS_AREA]).count("A") == 3  # the connectors keep their own areas
    assert len(SL.connectors(case, areas, ("C",))) == 0  # one part already: nothing to join


def test_retained_mask_keeps_detail_and_ring_above_the_level():
    case = small_core()
    spec = SL.SliceSpec("s", ("A",), {"B": 230.0})
    keep = SL.retained_mask(case, spec)
    assert list(np.flatnonzero(keep)) == [0, 1, 2]  # A's two buses and B's 230 kV bus


def test_reduction_is_exact_for_the_retained_network():
    case = small_core()
    spec = SL.SliceSpec("s", ("A",), {"B": 230.0})
    c, rep, x = SL.build_slice(case, spec, tol=0.0, max_per_bus=1000)
    assert rep.islands == 1 and rep.eliminated_buses == 4
    assert rep.flow_error_mw == pytest.approx(0.0, abs=1e-6)
    assert rep.dropped_equivalent_share == 0.0
    assert c.meta["caveats"][-1].startswith("A slice: the system outside it reduced to DC equivalents")
    assert c.area_names == {k: v for k, v in case.area_names.items() if k in {int(a) for a in c.bus[:, BUS_AREA]}}
    # the ring keeps every retained branch and adds equivalents between frontier buses only
    assert set(c.branch_kind) == {"line", "equivalent"}
    assert (c.branch_kind == "line").sum() == 2
    # PTDFs at retained buses: exact too
    err = SL.ptdf_error(case, c, x["R"], x["br_keep"], [(0, 2), (1, 2), (0, 1)])
    assert err == pytest.approx(0.0, abs=1e-9)


def test_a_slice_reference_lies_in_the_detail_area():
    case = small_core()
    spec = SL.SliceSpec("s", ("C",), {"B": 230.0})
    c, rep, x = SL.build_slice(case, spec, tol=0.0, max_per_bus=1000)
    assert x["topo_s"].ref == int(np.flatnonzero(c.bus[:, 1] == REF)[0])
    assert rep.flow_error_mw == pytest.approx(0.0, abs=1e-6)


def test_an_area_cut_at_its_ties_keeps_the_base_flows_as_injections():
    case = small_core()
    spec = SL.SliceSpec("s", ("A", "B", "C"), {}, inject=("D",))
    c, rep, x = SL.build_slice(case, spec, tol=0.0, max_per_bus=1000)
    assert rep.flow_error_mw == pytest.approx(0.0, abs=1e-6)
    assert c.nb == 6  # bus 7, area D, is gone and its unit with it; no equivalent replaces it
    assert "equivalent" not in set(c.branch_kind)
    assert np.isclose(c.bus[:, PD].sum() - c.gen[:, PG].sum(), 0.0, atol=1e-6)


def test_dropping_weak_equivalents_never_splits_the_slice():
    case = small_core()
    # a very high tolerance would drop every equivalent; connectivity must still hold
    c, rep, x = SL.build_slice(case, SL.SliceSpec("s", ("A",), {"B": 345.0}), tol=0.5, max_per_bus=1)
    assert rep.islands == 1


def test_the_dc_tables_say_where_each_figure_and_position_comes_from():
    """Each DC element's rating has a stated source or is marked unverified; no note carries an operations status (a
    date, a derate); positions from OpenStreetMap are given to 0.01°, rough ones to 0.1° (`east.DC_TIES`,
    `west.region.DC_LINKS`)."""
    from chatlmp_markets.network.west import region as WR

    names = {t.name for t in east.DC_TIES}
    assert set(east.RATING_SOURCE) <= names and east.OSM_POSITIONED <= names
    assert {east.rating_source(n) for n in names} <= {"puct", "wapa-faq", "unverified"}
    assert set(WR.LINK_RATING_SOURCE) <= {l.name for l in WR.DC_LINKS}
    dated = re.compile(r"\b(19|20)\d\d-\d\d-\d\d\b|\blimited to\b|\boutage\b|\buntil\b", re.I)
    assert not [t.name for t in east.DC_TIES if dated.search(t.note)]
    assert not [l.name for l in WR.DC_LINKS if dated.search(l.note)]
    for t in east.DC_TIES:
        places = 2 if t.name in east.OSM_POSITIONED else 1
        assert round(t.lon, places) == t.lon and round(t.lat, places) == t.lat, t.name


def test_dc_elements_of_a_slice_are_listed_at_a_nearby_bus():
    case = small_core()
    tie = east.DcTie("T", "async-tie", 2.03, 0.0, 200.0, "B/X", 230.0)
    out = SL.dc_ties_for_slice(SL.SliceSpec("s", ("B",)), case, [tie, east.DcTie("U", "async-tie", 0.0, 0.0, 100.0, "Y/Z", 230.0)])
    assert [r["name"] for r in out] == ["T"]
    assert out[0]["bus"] == 3 and out[0]["fixed_injection_mw"] == 0.0 and out[0]["matched"] is True  # bus 3 is 3.3 km away


def test_specs_are_the_market_slices_only():
    """The East build makes one slice per market (and its `-ac` case): no slice that no asset holds."""
    from chatlmp_markets.release.layout import LAYOUT

    names = {s.name for s in SL.SPECS}
    assert names == set(SL.MARKETS) == {"pjm", "miso", "spp", "nyiso", "ieso"}
    east_folders = {p.path for parts in LAYOUT.values() for p in parts if p.build == "east" and p.path}
    assert {f"slices/{n}{s}" for n in names for s in ("", SL.AC_SUFFIX)} <= east_folders


def test_the_caveat_says_how_the_outside_is_represented():
    assert SL.slice_caveat(12, 30, ["MHEB"]) == (
        "A slice: the system outside it reduced to DC equivalents from the full core; MHEB cut at its ties, the core's "
        "flows fixed there as injections; placeholder injections")
    assert SL.slice_caveat(0, 0, ["B", "D"]) == (
        "A slice: physical branches only, no equivalent branch; B, D cut at their ties, the core's flows fixed there "
        "as injections; placeholder injections")
    assert SL.slice_caveat(0, 0, list("ABCDE")).startswith("A slice: physical branches only, no equivalent branch; 5 "
                                                           "other areas cut at their ties")
    assert "equivalents" not in SL.slice_caveat(0, 0, ["B"]) and "equivalents" in SL.slice_caveat(3, 4, [])


# ---- the core's region ------------------------------------------------------------------------------------------------
def test_region_config_loads_with_the_eastern_voltage_classes():
    cfg = east.region()
    assert cfg.min_kv == 60.0 and cfg.polygon.is_valid and cfg.name == "eastern-interconnection"
    assert 765.0 in cfg.params.classes and 69.0 in cfg.params.classes
    assert shapely.contains_xy(cfg.polygon, -89.0, 40.0)  # the Midwest
    assert not shapely.contains_xy(cfg.polygon, -71.2, 46.8)  # Quebec City: Québec is not in the region


def test_the_ercot_cut_takes_ways_mostly_inside_the_drawn_footprint():
    """A way more than half inside the footprint is cut; one that only reaches into it (an SPP line ending at a DC tie
    on its edge) stays; one wholly outside stays."""
    to_m = Transformer.from_crs(4326, "EPSG:5070", always_xy=True)

    def line(points):
        return LineString([to_m.transform(*p) for p in points])

    geom = np.array([line([(-97.5, 31.0), (-97.0, 31.0)]),  # inside
                     line([(-96.4, 31.0), (-95.6, 31.0)]),  # 0.625 of it inside (the edge at -95.9)
                     line([(-96.1, 31.0), (-95.1, 31.0)]),  # 0.2 inside
                     line([(-94.0, 31.0), (-93.5, 31.0)])], dtype=object)  # outside
    view = WayView(ways=pd.DataFrame({"osm_id": [1, 2, 3, 4]}), volts=pd.Series([[345000.0]] * 4), vmax=pd.Series([345.0] * 4),
                   op=pd.Series([""] * 4), geom=geom, xy=np.zeros((4, 2)), lon=np.zeros(4), lat=np.zeros(4))
    cut = east.ercot_cut(box(-100.0, 30.0, -95.9, 32.0), "EPSG:5070")
    assert cut.name == "ercot_region"
    assert list(cut.mask(view)) == [True, True, False, False]


def test_dc_ties_are_named_once_and_typed():
    names = [t.name for t in east.DC_TIES]
    assert len(names) == len(set(names))
    assert {t.kind for t in east.DC_TIES} <= {"async-tie", "hvdc", "vft"}
    assert all(-125 < t.lon < -50 and 25 < t.lat < 65 for t in east.DC_TIES)


def test_the_drawn_footprint_keeps_the_excluded_network_out_of_the_island():
    """A hand-built region: stations P, Q (the island) and R, S inside a drawn 'ERCOT' footprint, with the way from Q that
    would join them to the island in OSM mostly inside it. The footprint's cut must keep R and S out."""
    to_m = Transformer.from_crs(4326, "EPSG:5070", always_xy=True)
    to_xy = lambda lon, lat: to_m.transform(lon, lat)

    def line(points):
        return LineString([to_xy(*p) for p in points]).wkb_hex

    def yard(lon, lat):
        x, y = to_xy(lon, lat)
        return box(x - 100, y - 100, x + 100, y + 100).wkb_hex

    lines = pd.DataFrame({"osm_id": [101, 102, 103, 104], "type": ["line"] * 4, "line": [None] * 4, "voltage": ["345000"] * 4, "frequency": ["60"] * 4, "circuits": ["1"] * 4,
                          "cables": [None] * 4, "wires": [None] * 4, "operator": ["PJM Op"] * 4, "name": [None] * 4, "ref": [None] * 4, "location": [None] * 4,
                          "wkb": [line([(-90.0, 40.0), (-89.5, 40.0)]), line([(-89.5, 40.0), (-89.0, 40.0)]), line([(-89.0, 40.0), (-89.0, 39.0)]), line([(-89.0, 39.0), (-88.5, 39.0)])]})
    subs = pd.DataFrame({"osm_id": [1, 2, 3, 4], "name": ["P", "Q", "R", "S"], "voltage": ["345000"] * 4, "substation": ["transmission"] * 4, "operator": [None] * 4, "ref": [None] * 4,
                         "frequency": ["60"] * 4, "wkb": [yard(-90.0, 40.0), yard(-89.0, 40.0), yard(-89.0, 39.0), yard(-88.5, 39.0)]})
    plants = pd.DataFrame({"osm_id": [], "name": [], "source": [], "output": [], "operator": [], "wkb": []})
    ext = Extract(lines, subs, plants, None)
    ercot = box(-89.5, 38.0, -88.0, 39.6)  # 103 runs 0.6 of its length inside, 104 all of it; 101 and 102 lie outside
    cfg = RegionConfig("t", polygon=box(-91, 38, -88, 41), crs="EPSG:5070", cuts=[east.ercot_cut(ercot, "EPSG:5070")], seeds=[(-90.0, 40.0)])
    net = build_network(ext, cfg, log=lambda *_: None)
    assert set(net.buses["node"]) == {"S1", "S2"}  # P and Q; the ways inside the footprint, and with them R and S, are gone
    assert net.report["cut"] == {"ercot_region": 2}


def test_keep_converters_names_interior_hvdc_yards_only():
    # invented names: the first matches the list's "dorsey converter" entry, the other two name tie yards the list leaves out
    subs = pd.DataFrame({"osm_id": [1, 2, 3], "name": ["Dorsey converter (invented)", "Stegall yard (invented)", "Lamar tie (invented)"]})
    assert east.converter_keep_ids(subs) == {1}
    assert east.converter_keep_ids(subs, extra=[9]) == {1, 9}
