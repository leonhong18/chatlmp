"""Regressions the network builder must not repeat: islands in the calibration grid, DC link ends, eliminated rings and
their dropped injections, assignment gaps, off-line generators, conflict stations, weak placements, and the evidence
collectors' location checks.

Everything is invented: hand-built rings, stations and plants, never a real OSM or market file. Station names, places and the operators' identifiers (CAISO constraint and node names, PJM bus-model names, SPP
named records, NYISO generators) are invented in the operators' formats; BA, zone and area codes are public vocabulary.
"""
from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pytest
from chatlmp.model.case import BR_STATUS, BR_X, TAP

from chatlmp_markets.network.calibrate import Grid, Method, Objective, Pair, pair_metrics, published_reference


# ---------------------------------------------------------------------------------------------------------- calibrate
def _bare_case(f, t, nb, x=None):
    """The minimum `Grid` reads: buses, branches with x = 0.1 (or `x`), all in service, slack at bus 0."""
    nl = len(f)
    br = np.zeros((nl, max(BR_STATUS, BR_X, TAP) + 1))
    br[:, BR_X] = 0.1 if x is None else x
    br[:, BR_STATUS] = 1
    return SimpleNamespace(nb=nb, nl=nl, f=np.array(f), t=np.array(t), ref_bus=0, branch=br)


RING_F, RING_T = [0, 1, 2, 3, 0], [1, 2, 3, 0, 2]


@pytest.mark.parametrize("label, f, t, nb, x", [
    ("a bus with no branch", RING_F, RING_T, 5, None),
    ("a floating island 4-5", RING_F + [4], RING_T + [5], 6, None),
    ("a floating island 4-5-6 with uneven x", RING_F + [4, 5, 4], RING_T + [5, 6, 6], 7, np.array([.1, .1, .1, .1, .1, .37, .11, .73])),
])
def test_an_island_in_the_case_keeps_the_base_case_pairs(label, f, t, nb, x):
    """An island in the case (every branch in service) does not leave B singular: `factor` grounds the island's buses, so
    the no-outage pairs are scored as well as the contingency pairs. The ring 0-1-2-3 with chord 0-2, all x = 0.1, has
    the monitored branch 0 (0→1) row −0.625, −0.25, −0.125 at buses 1, 2, 3 against the slack bus 0 (the 4-bus ring's own
    PTDF), so a correct model of the ring scores 0 whatever island sits beside it."""
    case = _bare_case(f, t, nb, x)
    ring = Grid(_bare_case(RING_F, RING_T, 4))
    lu = ring.factor(np.full(5, 10.0))
    buses = np.array([1, 2, 3])
    y = (10.0 * ring.solve(lu, ring.unit(0)))[buses]
    assert np.allclose(y, [-0.625, -0.25, -0.125])
    ref = published_reference()
    base = Pair("base", "e", 0, 1.0, (), buses, y, reference=ref)
    ctg = Pair("ctg", "e", 0, 1.0, (4,), buses, y, reference=ref)
    obj = Objective(Grid(case), [base, ctg], case.branch[:, BR_X].copy(), np.arange(case.nl), np.full(case.nl, 0.3), Method())
    rows = obj.rows(np.zeros(case.nl))
    assert rows[0] is not None, f"{label}: the base-case pair was dropped"
    assert np.allclose(rows[0][buses], y, atol=1e-9)
    assert rows[1] is not None
    m = pair_metrics(obj, np.zeros(case.nl), [0])
    assert m["pairs"] == 1 and m["rms_median"] == pytest.approx(0.0, abs=1e-9)
    # the island is found whatever the factorisation's round-off: its buses are grounded and listed, and a pair that
    # observes one of them is cut, as it is under a contingency that islands it
    island = np.arange(4, nb)
    assert Grid(case).factor(1.0 / case.branch[:, BR_X]).islanded.tolist() == [b >= 4 for b in range(nb)]
    seen = Pair("sees-island", "e", 0, 1.0, (), np.r_[buses, island[-1]], np.r_[y, 0.0], reference=ref)
    assert Objective(Grid(case), [seen], case.branch[:, BR_X].copy(), np.arange(case.nl), np.full(case.nl, 0.3),
                     Method()).rows(np.zeros(case.nl)) == [None]


# --------------------------------------------------------------------------------------------------- Western DC links
def _dc_case(rows, sub=None):
    """Buses as (kV, Δlon, Δlat) from the first DC link's end, with optional station ids."""
    from chatlmp_markets.network.west.region import DC_LINKS

    e = DC_LINKS[0].ends[0]
    bus = np.zeros((len(rows), 13))
    bus[:, 9] = [r[0] for r in rows]
    return SimpleNamespace(bus=bus, bus_lon=np.array([e.lon + r[1] for r in rows]), bus_lat=np.array([e.lat + r[2] for r in rows]),
                           bus_sub=None if sub is None else np.array(sub))


def test_a_dc_link_end_lands_on_the_converter_station_not_the_highest_voltage_bus_in_reach():
    """A DC link's end lands on the nearest station within `DC_REACH_KM`, and on that station's highest-voltage bus, not on
    a higher-voltage station farther off within reach; the distance and the bus's kV are kept as the evidence."""
    from chatlmp_markets.network.west.build import map_dc_links
    from chatlmp_markets.network.west.region import DC_LINKS

    name = DC_LINKS[0].name
    # bus 0: 230 kV, about 80 m east of the end; bus 1: 500 kV, about 7 km north
    got = next(d for d in map_dc_links(_dc_case([(230.0, 0.001, 0.0), (500.0, 0.0, 0.063)])) if d["name"] == name)
    assert got["buses"] == [0] and got["dist_km"][0] < 0.2 and got["kv"] == [230.0]
    # the converter station has two buses (230 and 500 kV) at one point: the end takes the station's 500 kV bus
    got = next(d for d in map_dc_links(_dc_case([(230.0, 0.001, 0.0), (500.0, 0.001, 0.0), (500.0, 0.0, 0.063)], sub=[7, 7, 8]))
               if d["name"] == name)
    assert got["buses"] == [1] and got["kv"] == [500.0]
    # without station ids, the buses at the nearest bus's own point are its station
    got = next(d for d in map_dc_links(_dc_case([(230.0, 0.001, 0.0), (500.0, 0.001, 0.0), (500.0, 0.0, 0.063)])) if d["name"] == name)
    assert got["buses"] == [1]
    # nothing within reach: no bus, no distance
    got = next(d for d in map_dc_links(_dc_case([(500.0, 0.5, 0.5)])) if d["name"] == name)
    assert got["buses"] == [None] and got["dist_km"] == [None] and got["kv"] == [None]


# ------------------------------------------------------------------------------------------------ Western slices
def _ring(areas=("M", "M", "M", "R", "R", "R")):
    """6 buses: a meshed 500 kV ring 0-1-2 and a 115 kV ring 3-4-5 hanging off it (the shape of `_ring_case` in
    tests/test_network_west.py). Loads 30/50/20 MW at 3/4/5; generators of 80 and 40 MW at buses 0 and 5. Returns the
    case and the area of each bus."""
    from chatlmp.model.case import BUS_AREA, Case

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
    br = np.array([[1, 2, 0.0, 0.05], [2, 3, 0.0, 0.05], [1, 3, 0.0, 0.06], [2, 4, 0.0, 0.2], [3, 5, 0.0, 0.25],
                   [4, 5, 0.0, 0.2], [4, 6, 0.0, 0.2], [5, 6, 0.0, 0.3]])
    branch = np.zeros((len(br), 13))
    branch[:, :4] = br
    branch[:, 5:8] = 500.0
    branch[:, 10] = 1.0
    branch[:, 12], branch[:, 11] = 360.0, -360.0
    names = sorted(set(areas))
    case = Case(id="ring", name="ring", base_mva=100.0, bus=bus, gen=gen, branch=branch,
                branch_kind=np.array(["line"] * len(br), dtype=object), branch_ckt=["1"] * len(br), gen_fuel=["gas", "gas"],
                bus_names=[f"b{i}" for i in range(6)], bus_lon=np.arange(6.0), bus_lat=np.arange(6.0), geo=True,
                area_names={i + 1: a for i, a in enumerate(names)})
    case.bus[:, BUS_AREA] = [names.index(a) + 1 for a in areas]
    return case, np.array(areas, dtype=object)


def test_a_negative_reactance_in_an_eliminated_ring_keeps_the_slice_exact():
    """An equivalent with a negative susceptance w = b_ei·b_ej/Σb (a series capacitor in the eliminated ring, here
    x(4-5) = −0.2) is kept at `min_eq_b=0`: eliminating buses 3, 4, 5 is a Schur complement whatever the signs, so with
    nothing pruned the kept branches carry the full network's flows."""
    from chatlmp_markets.network.west.slices import Ring, SliceSpec, reduce_dc, slice_case

    case, areas = _ring()
    case.branch[5, BR_X] = -0.2
    spec = SliceSpec("t", frozenset({"M"}), (Ring(99, 230.0),))
    sc, rep = slice_case(case, areas, spec, min_eq_b=0.0)
    assert rep["equivalents_pruned"] == 0 and rep["equivalents"] == 1
    assert rep["exactness"]["max_mw"] < 1e-6 and rep["exactness"]["max_angle_diff_rad"] < 1e-9
    red = reduce_dc(case, np.array([True, True, True, False, False, False]), min_eq_b=0.0)
    assert red.eq_b.tolist() and (sc.branch[sc.branch_kind == "equivalent", BR_X] == 1.0 / red.eq_b).all()


def test_the_pruning_floor_compares_an_equivalents_size_not_its_sign():
    """By hand: a chain 0 — 1 — 2 with b01 = 5 and b12 = −2 per unit (x = 0.2 and −0.5), bus 1 eliminated. Σb = 3,
    so the equivalent is w = 5 × (−2) / 3 = −3.333 per unit, and 10 MW at bus 1 moves 10 × 5/3 = 16.667 MW to bus 0 and
    10 × (−2)/3 = −6.667 MW to bus 2. A floor of 3 keeps it (|w| ≥ 3); a floor of 4 prunes it."""
    from chatlmp_markets.network.west.slices import reduce_dc

    br = np.zeros((2, 13))
    br[:, BR_X] = [0.2, -0.5]
    br[:, BR_STATUS] = 1
    chain = SimpleNamespace(nb=3, f=np.array([0, 1]), t=np.array([1, 2]), branch=br)
    keep = np.array([True, False, True])
    red = reduce_dc(chain, keep, injection=np.array([0.0, 10.0, 0.0]), min_eq_b=3.0)
    assert red.eq_f.tolist() == [0] and red.eq_t.tolist() == [2] and red.eq_b[0] == pytest.approx(-10.0 / 3.0)
    assert red.injection.tolist() == pytest.approx([50.0 / 3.0, 0.0, -20.0 / 3.0]) and red.pruned == 0
    red = reduce_dc(chain, keep, injection=np.array([0.0, 10.0, 0.0]), min_eq_b=4.0)
    assert len(red.eq_b) == 0 and red.pruned == 1


def test_an_eliminated_bus_with_near_zero_net_susceptance_is_refused():
    """Eliminating a bus divides its injection by the sum of its branches' susceptances; where a series capacitor cancels
    a line (+5 and −5 per unit) that sum is near zero and would move a huge injection onto the neighbours. Such an
    elimination is refused, naming the bus."""
    from chatlmp_markets.network.west.slices import reduce_dc

    case, _ = _ring()
    case.branch[:, BR_X] = [0.05, 0.05, 0.06, 0.2, 1e9, -0.2, 1e9, 0.3]  # bus 3: +5 to bus 1, −5 to bus 4, 1e-9 to bus 5
    with pytest.raises(ValueError, match=r"bus 3 .*susceptance"):
        reduce_dc(case, np.array([True, True, True, False, True, True]), min_eq_b=0.0)


def test_dropped_injection_is_the_dropped_components_total(monkeypatch):
    """By hand: with branches 2-4 and 3-5 open, buses 3, 4, 5 are an island of the ring's 115 kV side with no kept
    neighbour. Its net injection is −30 − 50 + (40 − 20) = −60 MW. The reduction moves each eliminated bus's injection
    onto the others and drops the last one holding all −60 MW, so the slice loses 60 MW, and the report says 60 MW (the
    component's total), not the last bus's own injection.

    `exactness` is stubbed: its full-network solve needs a core of one island and refuses this one (or, by round-off,
    factors it), which is not what this test is about."""
    from chatlmp_markets.network.west import slices as S

    case, areas = _ring()
    case.branch[[3, 4], BR_STATUS] = 0
    monkeypatch.setattr(S, "exactness", lambda *a, **k: {})
    _, rep = S.slice_case(case, areas, S.SliceSpec("t", frozenset({"M"}), (S.Ring(99, 230.0),)), min_eq_b=0.0)
    assert rep["dropped_buses"] == 1 and rep["eliminated_buses"] == 3
    assert rep["dropped_injection_mw"] == pytest.approx(60.0)
    red = S.reduce_dc(case, np.array([True, True, True, False, False, False]), min_eq_b=0.0)
    assert red.dropped_mw.tolist() == pytest.approx([-60.0])


def test_an_assignment_gap_inside_the_market_stays_detailed_and_is_counted():
    """A gap in the assignment inside the market's own area is the market's: it is kept in detail, not eliminated below
    the ring floor, and the report counts its buses and load under `unassigned`. Buses 3, 4, 5 (115 kV, 100 MW of load)
    are unassigned and touch only the market's buses 1 and 2: they stay, and the report says so."""
    from chatlmp_markets.network.west.slices import UNASSIGNED, Ring, SliceSpec, slice_case

    case, areas = _ring(("M", "M", "M", UNASSIGNED, UNASSIGNED, UNASSIGNED))
    sc, rep = slice_case(case, areas, SliceSpec("t", frozenset({"M"}), (Ring(99, 230.0),)), min_eq_b=0.0)
    assert sc.nb == 6 and rep["eliminated_buses"] == 0 and rep["detailed_buses"] == 3 and rep["ring_buses"] == 0
    assert rep["unassigned"] == {"buses": 3, "load_mw": 100.0, "inside_market": 3, "kept": 3, "eliminated": 0, "eliminated_load_mw": 0.0}
    assert rep["branches"] == 8 and rep["equivalents"] == 0


def test_an_unassigned_group_at_the_boundary_is_reduced_and_counted():
    """An unassigned group that also touches another area is at the boundary, not inside the market: it is a ring bus
    (115 kV, below the 230 kV floor, so eliminated), and the report counts it. Buses 3 and 4 (30 + 50 MW) touch the
    market (buses 1, 2) and area R (bus 5)."""
    from chatlmp_markets.network.west.slices import UNASSIGNED, Ring, SliceSpec, slice_case

    case, areas = _ring(("M", "M", "M", UNASSIGNED, UNASSIGNED, "R"))
    sc, rep = slice_case(case, areas, SliceSpec("t", frozenset({"M"}), (Ring(99, 230.0),)), min_eq_b=0.0)
    assert sc.nb == 3 and rep["eliminated_buses"] == 3
    assert rep["unassigned"] == {"buses": 2, "load_mw": 80.0, "inside_market": 0, "kept": 0, "eliminated": 2, "eliminated_load_mw": 80.0}
    assert rep["exactness"]["max_mw"] < 1e-6


# ------------------------------------------------------------------------------------------------ off-line generators
def _east_core():
    """A 7-bus ring (the shape of `small_core` in tests/test_network_east.py): areas A (buses 1-2), B (3-4), C (5-6) and
    D (7); loads 10/30/20/25/15/30/0 MW; generators of 60, 40 and 30 MW at buses 1, 5 and 7, all in service."""
    from chatlmp.model.case import (ANGMAX, ANGMIN, BUS_AREA, BUS_I, BUS_TYPE, GEN_BUS, GEN_STATUS, PD, PG, PMAX, QMAX, QMIN,
                                    RATE_A, REF, VG, Case)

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
    return Case(id="toy", name="toy", base_mva=100.0, bus=bus, gen=gen, branch=branch, bus_lon=np.arange(7.0), bus_lat=np.zeros(7),
                area_names={1: "A", 2: "B", 3: "C", 4: "D"}, bus_sub=np.arange(7), gen_fuel=["gas"] * 3,
                branch_kind=np.array(["line"] * 8, dtype=object))


def test_an_off_line_generator_is_not_counted_in_an_eastern_slices_injections():
    """By hand: an off-line unit (status 0) with PG 300 MW at bus 2. The core's DC solve leaves it out (status 0), so bus
    2's solved injection is −30 MW (its load). The slice writes PD = (Pg of its in-service generators) − (solved
    injection): 0 − (−30) = 30 MW, its own load, and the slice's flows stay the core's. Counting the off-line unit would
    make it 330 MW, a 300 MW shift to the slack."""
    from chatlmp.model.case import GEN_BUS, GEN_STATUS, PD, PG, PMAX
    from chatlmp_markets.network import slices as SL

    case = _east_core()
    off = np.zeros((1, case.gen.shape[1]))
    off[0, GEN_BUS], off[0, PG], off[0, PMAX], off[0, GEN_STATUS] = 2, 300.0, 400.0, 0
    case.gen = np.vstack([case.gen, off])
    case.gen_fuel = case.gen_fuel + ["gas"]
    c, rep, _ = SL.build_slice(case, SL.SliceSpec("s", ("A",), {"B": 230.0}), tol=0.0, max_per_bus=1000)
    assert c.bus[1, PD] == pytest.approx(30.0)
    assert rep.flow_error_mw == pytest.approx(0.0, abs=1e-6)


def test_an_off_line_generator_is_not_counted_in_a_western_slices_injections():
    """The same rule in the Western slices, by hand: the ring's 40 MW unit at bus 5 goes off line. The in-service net
    injection of the eliminated buses 3, 4, 5 is −30 − 50 − 20 = −100 MW, which the Ward reduction puts on the kept buses
    as +100 MW of load; counting the off-line unit would make it −60 MW, so 60 MW of load."""
    from chatlmp.model.case import GEN_STATUS, PD
    from chatlmp_markets.network.west.slices import Ring, SliceSpec, net_injection, slice_case

    case, areas = _ring()
    case.gen[1, GEN_STATUS] = 0
    assert net_injection(case).tolist() == pytest.approx([80.0, 0.0, 0.0, -30.0, -50.0, -20.0])
    sc, rep = slice_case(case, areas, SliceSpec("t", frozenset({"M"}), (Ring(99, 230.0),)), min_eq_b=0.0)
    assert sc.bus[:, PD].sum() == pytest.approx(100.0)
    assert rep["exactness"]["max_mw"] < 1e-6


# ------------------------------------------------------------------------------------------------- Western assignment
def test_a_conflict_station_takes_a_neighbours_area_only_where_it_can_be():
    """`spread_majority` tests `admissible` for a station whose records disagree as for an unanswered one, so it takes its
    neighbours' leading area only where that area can be. Station C, in Arizona (-111.0, 33.4), has conflicting records
    CISO and AZPS and two CISO neighbours: CISO cannot be there (`BA_EXTENT`), so C stays unassigned with its conflict
    listed, and what it blocked is not filled through it."""
    from chatlmp_markets.network.assign import spread_majority
    from chatlmp_markets.network.west import propagate
    from chatlmp_markets.nodes.areas import Assignment, Branch

    assert spread_majority({"A": "X", "B": None}, {"B": ["X", "Y"]}, [("A", "B")], admissible=lambda area, node: False) == {}
    a = {"A": Assignment("A", "CISO", "record"), "A2": Assignment("A2", "CISO", "record"),
         "C": Assignment("C", None, "record", conflict=("AZPS", "CISO"))}
    br = [Branch("1", "A", "C", 500.0), Branch("2", "A2", "C", 500.0), Branch("3", "C", "D", 500.0)]
    pos = {"A": (-114.6, 33.6), "A2": (-114.6, 33.5), "C": (-111.0, 33.4), "D": (-110.9, 33.4)}
    out = propagate(a, br, pos)
    assert not out["C"].assigned and out["C"].conflict == ("AZPS", "CISO")
    assert not out["D"].assigned
    # where the leading area can be, the conflict station still takes it, weakly, with the conflict listed
    pos_ok = {**pos, "C": (-114.7, 33.4), "D": (-114.8, 33.4)}
    out = propagate(a, br, pos_ok)
    assert (out["C"].area, out["C"].sources, out["C"].weak, out["C"].conflict) == ("CISO", ("conflict-graph",), True, ("AZPS", "CISO"))


def test_the_assignment_report_names_the_weak_step_that_placed_a_station():
    """`plant_prior` and `propagate` record their placements with tier `polygon` (the weakest tier
    `nodes.areas.Assignment` has), yet the report's `by_tier` and `assignment.csv`'s `tier` name the step that placed
    the station: `graph` and `plant-prior`; a polygon decision stays `polygon`."""
    import pandas as pd

    from chatlmp_markets.network.west.assign import areas_frame, plant_prior, propagate, summarize
    from chatlmp_markets.network.west.evidence import Stations
    from chatlmp_markets.nodes.areas import Assignment, Branch

    st = Stations(pd.DataFrame([("S1", "A", -120.0, 37.0, (), ""), ("S2", "B", -119.0, 37.05, (), "")],
                               columns=["key", "name", "lon", "lat", "kvs", "operators"]))
    plants = pd.DataFrame({"plant": range(3), "name": list("abc"), "state": ["CA"] * 3, "lat": [37.0, 37.01, 37.02],
                           "lon": [-120.05] * 3, "ba": ["CISO"] * 3, "kv": [()] * 3})
    a = {"S1": Assignment("S1", None, "none"), "S2": Assignment("S2", None, "none"), "P": Assignment("P", "CISO", "polygon", ("polygon",), weak=True),
         "R": Assignment("R", "CISO", "record", ("eia-860",))}
    out = propagate(plant_prior(a, plants, st), [Branch("1", "S1", "J", 230.0), Branch("2", "R", "S2", 230.0)])
    assert (out["S1"].sources, out["J"].sources, out["S2"].sources) == (("eia-860-nearby",), ("graph",), ("graph",))
    assert summarize(out)["by_tier"] == {"plant-prior": 1, "graph": 2, "polygon": 1, "record": 1}
    tier = areas_frame(out).set_index("station").tier.to_dict()
    assert tier == {"S1": "plant-prior", "S2": "graph", "P": "polygon", "R": "record", "J": "graph"}


# --------------------------------------------------------------------------------------------------- Western evidence
def _west_stations(rows):
    import pandas as pd

    from chatlmp_markets.network.west.evidence import Stations

    return Stations(pd.DataFrame(rows, columns=["key", "name", "lon", "lat", "kvs", "operators"]))


def test_the_far_end_of_a_tie_constraint_is_not_a_caiso_record():
    """A CAISO constraint ID names both buses of the monitored branch, and on a tie the far end is a neighbour's. A
    constraint bus whose station's own operator tag names another BA (here an LADWP station tied to an SCE one) is that
    BA's end of a tie: it is not recorded, and the station falls to its operator tier. The stations and constraint IDs
    are invented (CAISO's format, buses 99xxx)."""
    from chatlmp_markets.network.west.evidence import caiso_constraint_records

    st = _west_stations([("EAST_SCE", "Invented East", -117.35, 34.50, (500.0,), "Southern California Edison"),
                         ("WEST_LDWP", "Invented West", -117.40, 34.55, (500.0,), "LADWP"),
                         ("XMPL", "Example Aguila", -121.6, 36.9, (230.0,), "")])
    ids = ["99154_INVENTEDE_500_99045_INVENTEDW_500_BR_1 _1", "99750_INVNTA  _230_99797_EXAMPLEAG_230_BR_1 _1"]
    got = [(r.station, r.area) for r in caiso_constraint_records(ids, st, {k: "CA" for k in ("EAST_SCE", "WEST_LDWP", "XMPL")})]
    assert got == [("EAST_SCE", "CISO"), ("XMPL", "CISO")]  # a station with no operator tag stays a record


def test_a_station_outside_the_united_states_has_no_state():
    """A station's state is its nearest EIA-860 plant's only inside the United States: EIA-860 plants are all in the
    United States, so a station just south of the border (its nearest plant in San Diego) would otherwise read CA and
    could match a CAISO resource node as a CISO record. A station inside the outlines of the Mexican or Canadian areas
    (the region's own weak prior outlines, whose edges are the border) has no state, and a US station keeps its plant's.
    The station names and the node name are invented."""
    import pandas as pd

    from chatlmp_markets.network.west.evidence import caiso_pnode_records, state_of_stations

    plants = pd.DataFrame({"plant": [1, 2], "name": ["SD plant", "WA plant"], "state": ["CA", "WA"], "lat": [32.70, 48.95],
                           "lon": [-117.10, -122.75], "ba": ["CISO", "BPAT"], "kv": [(), ()]})
    st = _west_stations([("MX_XMPL", "Example Frontera", -116.95, 32.45, (230.0,), "CFE"),
                         ("SD", "Invented Mesa", -116.95, 32.70, (230.0,), ""),
                         ("BC_XMPL", "Example North", -122.80, 49.10, (230.0,), "BC Hydro")])
    state = state_of_stations(plants, st)
    assert state == {"SD": "CA"}
    assert caiso_pnode_records(["EXAMPLEFR_1_UNIT"], st, state) == []


# --------------------------------------------------------------------------------------------------- Eastern evidence
def _east_stations(rows):
    import pandas as pd

    from chatlmp_markets.network import east_evidence as EV

    return pd.DataFrame([{"key": r[0], "name": r[1], "lon": r[2], "lat": r[3], "kv": r[4], "kind": "station", "operators": "",
                          "osm_ids": [], "tokens": EV.station_tokens(r[1])} for r in rows])


def test_a_nyiso_generator_snaps_only_to_a_new_york_station():
    """NYISO's footprint is New York State: a NYISO generator snaps to the nearest station within reach that is in New
    York (by the stations' states, or else inside the polygon), never to a nearer neighbour's station just across a
    border river; with neither the collector refuses, since it could not tell a New York station from a neighbour's. The
    stations, their places and the generator are invented."""
    import pandas as pd
    from shapely.geometry import box

    from chatlmp_markets.network import east_evidence as EV

    # the neighbour's station is nearer the generator (about 270 m) than the New York one (about 925 m)
    st = _east_stations([("NY_XMPL", "Invented Falls", -75.50, 44.000, [230.0]), ("ON_XMPL", "Example Rapids", -75.49, 44.008, [230.0])])
    gen = pd.DataFrame({"Generator Name": ["XMPL UNIT"], "Zone": ["D"], "Latitude": [44.006], "Longitude": [-75.492], "Active": ["Y"]})
    ny = box(-80.0, 40.0, -72.0, 44.004)  # the New York side of the invented river
    assert [e.station for e in EV.collect_nyiso(st, gen, polygon=ny)] == ["NY_XMPL"]
    out = EV.collect_nyiso(st, gen, states={"NY_XMPL": "NY", "ON_XMPL": "ON"})
    assert [(e.station, e.area, e.sub) for e in out] == [("NY_XMPL", "NYISO", "D")]
    assert any(f"{m} m" in out[0].detail for m in (924, 925, 926))
    assert EV.collect_nyiso(st, gen, states={"NY_XMPL": "ON", "ON_XMPL": "ON"}) == []  # no New York station in reach
    with pytest.raises(ValueError, match="states"):
        EV.collect_nyiso(st, gen)


def test_a_pjm_name_outside_pjms_polygon_is_not_a_pjm_record():
    """A PJM name matches only a station inside PJM's polygon, with no buffer: a neighbour's station of the same name and
    voltage about 25 km outside it is not a PJM record, and does not make the inside match ambiguous either."""
    import pandas as pd
    from shapely.geometry import box

    from chatlmp_markets.network import east_evidence as EV

    poly = box(-80.0, 39.0, -75.0, 42.0)
    bm = pd.DataFrame({"station": ["XMPLFIELD"], "zone": ["APS"], "kv": [138.0]})  # an invented bus-model name
    cont = pd.DataFrame({"station": [], "kv": []})
    outside = _east_stations([("OUTSIDE_25km", "Xmplfield", -80.25, 40.0, [138.0])])
    assert EV.collect_pjm(outside, bm, cont, poly) == []
    both = _east_stations([("OUTSIDE_25km", "Xmplfield", -80.25, 40.0, [138.0]), ("INSIDE", "Xmplfield", -79.5, 40.0, [138.0])])
    assert [(e.station, e.sub) for e in EV.collect_pjm(both, bm, cont, poly)] == [("INSIDE", "APS")]


def test_a_named_record_needs_the_station_inside_the_areas_polygon():
    """`collect_named` matches a named record only to a station inside its area's polygon: a station of that name 0.2
    degrees outside SPP's polygon is not an SPP record. Station names and record tokens are invented."""
    import pandas as pd
    from shapely.geometry import box

    from chatlmp_markets.network import east_evidence as EV

    st = _east_stations([("OUT", "Xmplhaze Substation", -95.8, 36.0, [69.0]), ("IN", "Xmplgrnt Substation", -97.1, 36.1, [345.0])])
    rows = pd.DataFrame({"area": ["XMPA", "XMPB"], "token": ["XMPLHAZE", "XMPLGRNT"], "kv": [69.0, 345.0]})
    out = EV.collect_named(st, rows, "spp-node-area", {"SPP": box(-98, 35, -96, 37)},
                           area_codes={"XMPA": ("SPP", "XMPA"), "XMPB": ("SPP", "XMPB")})
    assert [(e.station, e.area, e.sub) for e in out] == [("IN", "SPP", "XMPB")]


# ----------------------------------------------------------------------------------------------- the looser fallbacks
def test_a_plants_ba_goes_to_its_nearest_station_only():
    """An EIA-860 plant places only its nearest station whose voltage agrees and where the BA can be, not every station
    within reach: a neighbour's yard 1.1 km from the plant does not take its BA, and the next nearest answers when the
    nearest's voltage contradicts the plant's."""
    import pandas as pd

    from chatlmp_markets.network.west.evidence import eia860_records

    st = _west_stations([("PLANT_YARD", "A", -111.0, 36.0, (345.0,), ""), ("NEIGHBOUR_YARD", "B", -110.988, 36.0, (345.0,), ""),
                         ("LOW_YARD", "C", -111.001, 36.0, (69.0,), "")])
    # the 69 kV yard is nearest the plant (18 m), the plant's 345 kV yard next (72 m), the neighbour's yard 1.1 km off
    plants = pd.DataFrame({"plant": [1], "name": ["P"], "state": ["AZ"], "lat": [36.0], "lon": [-111.0008], "ba": ["AZPS"], "kv": [(345.0,)]})
    assert [(r.station, r.area) for r in eia860_records(plants, st)] == [("PLANT_YARD", "AZPS")]


def test_a_canadian_province_needs_the_ontario_polygon_and_is_never_guessed():
    """`province_of` refuses without the Ontario polygon (longitude alone would put Kenora in Manitoba and Montreal in
    Ontario), and outside Ontario a station no rule places has no province ("")."""
    from shapely.geometry import box

    from chatlmp_markets.network import east_evidence as EV

    with pytest.raises(ValueError, match="Ontario polygon"):
        EV.province_of(-94.49, 49.77)
    ontario = box(-95.15, 41.7, -74.3, 56.9)  # a rough stand-in for the province's outline
    assert EV.province_of(-94.49, 49.77, ontario) == "ON"  # Kenora
    assert EV.province_of(-73.57, 45.50, ontario) == ""  # Montreal: not Ontario, and no rule places Quebec
    assert EV.province_of(-105.0, 52.0, ontario) == "SK" and EV.province_of(-98.0, 50.0, ontario) == "MB"
    assert EV.province_of(-65.0, 46.0, ontario) == "NB"
