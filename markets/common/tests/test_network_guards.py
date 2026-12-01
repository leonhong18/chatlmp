"""Guards on the network builds: the area resolver's votes, rounds, inputs and ties, the DC elements of a slice, the
Western area graph, the Eastern tie table and the Maritime provinces. Invented data only: nothing here reads an
OpenStreetMap or market file, and no figure here was measured on a real build."""
from __future__ import annotations

import math
import re

import numpy as np
import pandas as pd
import pytest

from chatlmp.model.case import BR_STATUS, BR_X, BUS_AREA, BUS_I, BUS_TYPE, F_BUS, GEN_BUS, GEN_STATUS, PMAX, RATE_A, REF, T_BUS, Case

from chatlmp_markets.network import east, east_evidence as EV, gate as G, slices as SL
from chatlmp_markets.network.assign import Decision, Evidence, Policy, resolve, spread_majority
from chatlmp_markets.network.west import slices as WS
from chatlmp_markets.network.west.assign import propagate
from chatlmp_markets.nodes.areas import Assignment, Branch


def _stations(rows):
    """(key, name, lon, lat, [kv], operators) → the station frame the collectors read."""
    return pd.DataFrame([{"key": k, "name": n, "lon": x, "lat": y, "kv": kv, "kind": "station", "operators": ops, "osm_ids": [],
                          "tokens": EV.station_tokens(n)} for k, n, x, y, kv, ops in rows])


def _plants(rows):
    """(plant, name, lon, lat, ba, mw) → EIA-860 plants at 345 kV."""
    return pd.DataFrame([{"plant": p, "name": n, "lon": x, "lat": y, "ba": ba, "owner": None, "grid_kv": 345.0, "mw": mw, "state": "IL", "nodes": []}
                         for p, n, x, y, ba, mw in rows])


# ---- a plant's megawatts are not a count of records ------------------------------------------------------------------
def test_a_small_plant_does_not_outvote_a_market_record():
    """One PJM record against one 12 MW plant whose BA is MISO is one record against one: a conflict the record tier
    does not settle (the dominance rule needs twice the votes), not a MISO station."""
    st = _stations([("S", "Toy Substation", -90.0, 40.0, [345.0], "")])
    plant = EV.collect_eia860(st, _plants([(7, "Small Solar", -90.0, 40.01, "MISO", 12.0)]), None)
    assert [(e.station, e.area, e.source) for e in plant] == [("S", "MISO", "eia860-near")]
    assert "12 MW" in plant[0].detail  # the plant's size stays in what the evidence says
    pjm = Evidence("S", "PJM", "pjm-contingency", "record", detail="named in the contingency list")
    d = resolve(["S"], plant + [pjm])["S"]
    assert d.area is None and d.tier == "none"
    assert set(d.conflict) == {"record:MISO", "record:PJM"}


def test_megawatts_rank_plants_within_eia860_only():
    """Two plants at one station share EIA-860's one vote by their MW: alone, the larger one's BA wins the tier (at a
    conflict's confidence); against a PJM record, EIA-860's split vote does not outweigh it."""
    st = _stations([("S", "Toy Substation", -90.0, 40.0, [345.0], "")])
    plants = EV.collect_eia860(st, _plants([(1, "Big Coal", -90.0, 40.01, "MISO", 100.0), (2, "Small Gas", -90.01, 40.0, "PJM", 12.0)]), None)
    by = {e.area: e for e in plants}
    assert sum(e.weight for e in plants) == pytest.approx(1.0)
    assert by["MISO"].weight == pytest.approx(100 / 112) and by["PJM"].weight == pytest.approx(12 / 112)
    alone = resolve(["S"], plants)["S"]
    assert alone.area == "MISO" and alone.tier == "record" and set(alone.conflict) == {"record:MISO", "record:PJM"}
    pjm = Evidence("S", "PJM", "pjm-contingency", "record")
    assert resolve(["S"], plants + [pjm])["S"].area is None


# ---- the graph tier runs to a fixed point -----------------------------------------------------------------------------
def _chain(n):
    return [f"S{i}" for i in range(n)], [(f"S{i}", f"S{i + 1}") for i in range(n - 1)]


def test_the_graph_tier_reaches_the_end_of_a_long_radial_chain():
    stations, adj = _chain(30)
    out = resolve(stations, [Evidence("S0", "PJM", "pjm-contingency", "record")], adjacency=adj)
    assert all(out[s].area == "PJM" for s in stations)
    assert out["S29"].tier == "graph" and out["S29"].confidence < out["S1"].confidence


def test_a_round_limit_a_caller_sets_reports_the_stations_it_left():
    stations, adj = _chain(30)
    out = resolve(stations, [Evidence("S0", "PJM", "pjm-contingency", "record")], adjacency=adj, policy=Policy(graph_rounds=5))
    assert [s for s in stations if out[s].assigned] == stations[:6]
    left = out["S6"]
    assert left.area is None and left.sources == ("graph-rounds-limit",)
    lone = resolve(["A", "B"], [Evidence("A", "PJM", "pjm-contingency", "record")], adjacency=[], policy=Policy(graph_rounds=5))["B"]
    assert lone.sources == ()  # nothing could reach it: not the limit's doing


def test_spread_majority_and_the_western_propagate_reach_the_end_of_a_chain():
    stations, adj = _chain(30)
    placed = spread_majority({"S0": "WACM", **{s: None for s in stations[1:]}}, {}, adj)
    assert set(placed) == set(stations[1:]) and placed["S29"] == ("WACM", "graph")
    a = {"S0": Assignment("S0", "WACM", "record")}
    out = propagate(a, [Branch(str(i), x, y, 230.0) for i, (x, y) in enumerate(adj)])
    assert out["S29"].area == "WACM"


# ---- inputs read once, graph ties recorded, weights checked ----------------------------------------------------------
def test_a_barrier_given_as_an_iterator_still_stops_the_graph_tier():
    ev = [Evidence("S1", "ERCOT", "spp-generator", "record")]
    kw = dict(polygons={"P": object()}, positions={}, adjacency=[("S1", "S2")], contains=lambda g, lon, lat: np.zeros(len(lon), bool))
    assert resolve(["S1", "S2"], ev, barrier=[("S1", "S2")], **kw)["S2"].area is None
    d = resolve(["S1", "S2"], ev, barrier=iter([("S1", "S2")]), **kw)["S2"]
    assert (d.area, d.tier) == (None, "none")


def test_an_adjacency_given_as_an_iterator_still_reaches_the_graph_tier():
    ev = [Evidence("S1", "ERCOT", "spp-generator", "record")]
    d = resolve(["S1", "S2"], ev, polygons={"P": object()}, positions={}, adjacency=iter([("S1", "S2")]),
                contains=lambda g, lon, lat: np.zeros(len(lon), bool))["S2"]
    assert (d.area, d.tier) == ("ERCOT", "graph")


def test_a_graph_tie_is_a_conflict_not_an_alphabetical_pick():
    ev = [Evidence("L", "PJM", "osm-station-operator", "operator"), Evidence("R", "MISO", "osm-station-operator", "operator")]
    d = resolve(["L", "M", "R"], ev, adjacency=[("L", "M"), ("M", "R")])["M"]
    assert d.area is None and d.tier == "none"
    assert set(d.conflict) == {"graph:MISO", "graph:PJM"}


def test_a_graph_tie_left_standing_reports_itself_and_what_it_blocks():
    """A station still tied when the spread stops is listed as a tie (source `graph-tie`), and the stations reached only
    through it say so (`graph-behind-tie`) rather than ending unassigned with nothing said."""
    ev = [Evidence("L", "PJM", "osm-station-operator", "operator"), Evidence("R", "MISO", "osm-station-operator", "operator")]
    out = resolve(["L", "M", "R", "Z1", "Z2", "Q"], ev, adjacency=[("L", "M"), ("M", "R"), ("M", "Z1"), ("Z1", "Z2")])
    assert (out["M"].area, out["M"].sources) == (None, ("graph-tie",)) and set(out["M"].conflict) == {"graph:MISO", "graph:PJM"}
    assert [(out[s].area, out[s].sources) for s in ("Z1", "Z2")] == [(None, ("graph-behind-tie",))] * 2
    assert out["Q"].sources == ()  # unconnected: nothing to report


def test_a_graph_tie_waits_for_a_neighbour_a_later_round_assigns():
    ev = [Evidence("L", "PJM", "osm-station-operator", "operator"), Evidence("R", "MISO", "osm-station-operator", "operator"),
          Evidence("Y", "PJM", "osm-station-operator", "operator")]
    out = resolve(["L", "M", "R", "X", "Y"], ev, adjacency=[("L", "M"), ("M", "R"), ("M", "X"), ("X", "Y")])
    assert out["X"].area == "PJM"  # round 1
    d = out["M"]  # tied in round 1; X, assigned then, breaks it in round 2
    assert d.area == "PJM" and d.tier == "graph" and set(d.conflict) == {"graph:PJM", "graph:MISO"}


def test_a_graph_majority_keeps_the_minority_listed():
    ev = [Evidence(k, a, "osm-station-operator", "operator") for k, a in (("L1", "PJM"), ("L2", "PJM"), ("R", "MISO"))]
    d = resolve(["L1", "L2", "M", "R"], ev, adjacency=[("L1", "M"), ("L2", "M"), ("R", "M")])["M"]
    assert d.area == "PJM" and set(d.conflict) == {"graph:PJM", "graph:MISO"}


@pytest.mark.parametrize("w", [0.0, -1.0, math.nan, math.inf])
def test_evidence_refuses_a_weight_that_is_not_positive_and_finite(w):
    with pytest.raises(ValueError, match="weight"):
        Evidence("S", "PJM", "eia860-ref", "record", weight=w)


def test_a_line_of_no_length_gives_no_operator_evidence():
    rules = [EV.OperatorRule(re.compile("ameren", re.I), frozenset(), "MISO", None, "", "")]
    st = _stations([("S1", "A", -90.0, 40.0, [138.0], "")])
    out = EV.collect_operators(st, {"S1": {"Ameren": 0.0}}, rules, {"S1": "IL"})
    assert out == []
    out = EV.collect_operators(st, {"S1": {"Ameren": 4.0}}, rules, {"S1": "IL"})
    assert [(e.source, e.area, e.weight) for e in out] == [("osm-line-operator", "MISO", 4.0)]


# ---- a DC element is placed on a station near it, or reported unmatched -----------------------------------------------
def _dc_case(buses):
    """(name, lon, lat, kv) per bus, one area; a line from each bus to the first."""
    n = len(buses)
    bus = np.zeros((n, 13))
    bus[:, BUS_I] = np.arange(1, n + 1)
    bus[:, BUS_TYPE] = 1
    bus[0, BUS_TYPE] = REF
    bus[:, BUS_AREA] = 1
    bus[:, 9] = [b[3] for b in buses]
    gen = np.zeros((1, 21))
    gen[0, GEN_BUS], gen[0, PMAX], gen[0, GEN_STATUS] = 1, 100.0, 1
    branch = np.zeros((max(n - 1, 1), 13))
    for i in range(1, n):
        branch[i - 1, [F_BUS, T_BUS]] = 1, i + 1
    branch[:, BR_X], branch[:, RATE_A], branch[:, BR_STATUS] = 0.1, 100.0, 1
    return Case(id="dc", name="dc", base_mva=100.0, bus=bus, gen=gen, branch=branch, bus_names=[b[0] for b in buses],
                bus_lon=np.array([b[1] for b in buses]), bus_lat=np.array([b[2] for b in buses]), area_names={1: "PJM"},
                branch_kind=np.array(["line"] * max(n - 1, 1), dtype=object))


def _north(lat, km):
    return lat + km / 111.0


def test_neptune_is_not_matched_to_a_junction_far_from_its_one_point():
    """Neptune's one point (between its two terminals) can be far from every station, its nearest 230 kV bus a junction
    on a line. That is no terminal: the row says unmatched and names no bus. The buses and distances are invented."""
    nep = next(t for t in east.DC_TIES if t.name.startswith("Neptune"))
    case = _dc_case([("Junction 9001 230", nep.lon, _north(nep.lat, 12.0), 230.0), ("Toy Substation 230", nep.lon, _north(nep.lat, 30.0), 230.0)])
    rows = SL.dc_ties_for_slice(SL.SliceSpec("pjm", ("PJM",)), case, [nep], np.array(["PJM", "PJM"], dtype=object))
    assert len(rows) == 1
    r = rows[0]
    assert r["matched"] is False and r["bus"] is None and r["bus_name"] is None
    assert "Toy Substation 230" in r["note"]  # the nearest station is named, at its distance, in the note


def test_a_dc_element_takes_the_station_not_the_nearer_junction():
    tie = east.DcTie("T", "hvdc", -80.0, 40.0, 300.0, "PJM", 230.0)
    case = _dc_case([("Junction 5 230", -80.0, _north(40.0, 1.0), 230.0), ("Toy Converter 230", -80.0, _north(40.0, 3.0), 230.0)])
    r = SL.dc_ties_for_slice(SL.SliceSpec("pjm", ("PJM",)), case, [tie], np.array(["PJM", "PJM"], dtype=object))[0]
    assert r["matched"] is True and r["bus"] == 2 and r["bus_name"] == "Toy Converter 230" and r["distance_km"] == pytest.approx(3.0, abs=0.05)


def test_a_ring_areas_element_with_a_station_10_km_off_is_listed_unmatched():
    """A ring area's element whose nearest retained station is 10 km away is in this slice's network, so it stays
    listed, but as unmatched: 10 km from a tie's location is not its terminal."""
    tie = east.DcTie("T", "async-tie", -75.0, 44.0, 500.0, "NYISO/HQ", 230.0)
    case = _dc_case([("Toy Substation 230", -75.0, _north(44.0, 10.0), 230.0), ("Home Substation 230", -76.0, 44.0, 230.0)])
    rows = SL.dc_ties_for_slice(SL.SliceSpec("pjm", ("PJM",), {"NYISO": 230.0}), case, [tie], np.array(["NYISO", "PJM"], dtype=object))
    assert [(r["name"], r["matched"], r["bus"]) for r in rows] == [("T", False, None)]
    assert rows[0]["distance_km"] == pytest.approx(10.0, abs=0.05)


# ---- the unassigned label is not an area of the Western area graph ---------------------------------------------------
def _area_case(n, pairs):
    bus = np.zeros((n, 13))
    bus[:, BUS_I] = np.arange(1, n + 1)
    bus[:, BUS_TYPE] = 1
    bus[0, BUS_TYPE] = REF
    bus[:, 9] = 230.0
    gen = np.zeros((1, 21))
    gen[0, GEN_BUS], gen[0, PMAX], gen[0, GEN_STATUS] = 1, 100.0, 1
    branch = np.zeros((len(pairs), 13))
    branch[:, [F_BUS, T_BUS]] = np.array(pairs) + 1
    branch[:, BR_X], branch[:, RATE_A], branch[:, BR_STATUS] = 0.1, 100.0, 1
    return Case(id="ag", name="ag", base_mva=100.0, bus=bus, gen=gen, branch=branch, branch_kind=np.array(["line"] * len(pairs), dtype=object))


def test_unassigned_buses_far_apart_are_not_one_hub_of_the_area_graph():
    U = WS.UNASSIGNED
    areas = np.array(["A", U, U, "C", "E", "D"], dtype=object)
    case = _area_case(6, [(0, 1), (2, 5), (0, 3), (3, 4), (4, 5)])  # A-U1 and U2-D: two unrelated unassigned buses
    g = WS.area_graph(case, areas)
    assert U not in g and all(U not in v for v in g.values())
    assert WS.area_hops(g, ["A"]) == {"A": 0, "C": 1, "E": 2, "D": 3}


def test_a_chain_of_unassigned_buses_still_joins_the_areas_at_its_ends():
    U = WS.UNASSIGNED
    case = _area_case(4, [(0, 1), (1, 2), (2, 3)])  # A - U - U - B: physically adjacent through buses with no area
    g = WS.area_graph(case, np.array(["A", U, U, "B"], dtype=object))
    assert U not in g and g["A"] == {"B"} and g["B"] == {"A"}


def test_an_unassigned_bus_is_as_far_as_the_nearest_area_its_run_touches_plus_one():
    U = WS.UNASSIGNED
    areas = np.array(["A", U, U, "C", "E", "D"], dtype=object)
    case = _area_case(6, [(0, 1), (2, 5), (0, 3), (3, 4), (4, 5)])
    hops = WS.area_hops(WS.area_graph(case, areas), ["A"])
    assert list(WS._unassigned_hops(case, areas, hops)) == [0, 1, 4, 0, 0, 0]  # U1 touches the market; U2 only D, 3 hops out


# ---- the tie table's terminal columns follow the sorted areas ---------------------------------------------------------
def test_tie_table_columns_follow_the_sorted_areas():
    buses = pd.DataFrame({"node": ["A", "B"], "kv": [345.0, 345.0]})
    br = pd.DataFrame({"f": [1], "t": [0], "kind": ["line"], "kv": [345.0], "km": [10.0], "ways": ["1"]})  # from SPP to MISO
    dec = {"A": Decision("A", "MISO", "record", 0.9, ("r",), "NSP"), "B": Decision("B", "SPP", "operator", 0.7, ("o",))}
    r = G.tie_table(br, buses, dec, {"A": "station", "B": "station"}).iloc[0]
    assert (r["area_a"], r["a"], r["sub_a"], r["tier_a"], r["conf_a"]) == ("MISO", "A", "NSP", "record", 0.9)
    assert (r["area_b"], r["b"], r["sub_b"], r["tier_b"], r["conf_b"]) == ("SPP", "B", None, "operator", 0.7)


# ---- southern New Brunswick is New Brunswick -------------------------------------------------------------------------
@pytest.mark.parametrize("place,lon,lat,prov", [
    ("Saint John", -66.06, 45.27, "NB"), ("Point Lepreau", -66.46, 45.07, "NB"), ("Fredericton", -66.64, 45.96, "NB"),
    ("Moncton", -64.78, 46.09, "NB"), ("Sackville", -64.37, 45.90, "NB"),
    ("Halifax", -63.57, 44.65, "NS"), ("Amherst", -64.21, 45.83, "NS"), ("Digby", -65.76, 44.62, "NS"),
    ("Yarmouth", -66.12, 43.84, "NS"), ("Sydney", -60.19, 46.14, "NS")])
def test_maritime_provinces(place, lon, lat, prov):
    # `province_of` needs an Ontario polygon; the Maritimes lie east of any Ontario outline, so a box for it changes
    # none of these answers.
    from shapely.geometry import box

    ontario = box(-95.15, 41.7, -74.3, 56.9)
    assert EV.province_of(lon, lat, ontario) == prov, place
