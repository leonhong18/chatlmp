"""The reserve framework's parts one at a time (clearing/reserves.py): demand curves, offline and online awards
under a commitment, load resources, mileage, shared caps, ramp sharing (SPP's worked example), energy limits, the
data-model wiring, the dual records and the refusals."""
from __future__ import annotations

import math
from dataclasses import replace
from datetime import date, datetime, timezone

import pytest

import samples
from reserve_toys import Toy, probe_value

from chatlmp_markets.clearing import (Bid, Curve, DemandCurve, EnergyLimit, Offer, PenaltyRule, PenaltyTable,
                                      RampShare, ReserveError, ReserveOffer, ReserveRequirement, ResourceCap, Row,
                                      Scenario, SolveOptions, ThreePart, location_nodes, price_output,
                                      requirements_from_market, single_product)
from chatlmp_markets.model import Citation, Param, PenaltyClass, Product
from chatlmp_markets.params import ParamTable

INF = math.inf


# ---- demand curves -------------------------------------------------------------------------------------------------
def test_demand_curve_steps_resolve_against_the_quantity():
    c = DemandCurve(((50, 40.0), (50, 100.0), (INF, 750.0)))
    assert c.resolve(400, "min") == ([(50, 40.0), (50, 100.0), (300, 750.0)], [])
    assert c.resolve(70, "min") == ([(50, 40.0), (20, 100.0)], [])  # never short by more than the quantity
    assert c.resolve(400, "max")[0][-1] == (INF, 750.0)               # an excess has no floor
    share = DemandCurve(((0.25, 275.0), (0.25, 550.0), (INF, 1100.0)), basis="share")
    assert share.resolve(200, "min")[0] == [(50, 275.0), (50, 550.0), (100, 1100.0)]
    pjm = DemandCurve(((INF, 850.0),), ((190, 300.0),))
    assert pjm.resolve(150, "min") == ([(150, 850.0)], [(190, 300.0)])
    with pytest.raises(ReserveError, match="no beyond"):
        pjm.resolve(150, "max")


def test_demand_curve_from_demand_order_splits_at_the_quantity():
    c = DemandCurve.from_demand([(30, 5000.0), (20, 400.0), (10, 15.0), (40, 2.0)], 55)
    assert c.violation == ((5, 15.0), (20, 400.0), (30, 5000.0))
    assert c.beyond == ((5, 15.0), (40, 2.0))
    short = DemandCurve.from_demand([(30, 5000.0)], 50)  # the curve stops short of the quantity: not bought
    assert short.violation == ((20, 0.0), (30, 5000.0)) and short.beyond == ()


@pytest.mark.parametrize("kw,match", [
    (dict(violation=((10, 50.0), (10, 40.0))), "violation prices decrease"),
    (dict(beyond=((10, 5.0), (10, 6.0))), "beyond prices increase"),
    (dict(violation=((INF, 50.0), (10, 60.0))), "only the last violation step may be inf"),
    (dict(violation=((10, 50.0),), beyond=((10, 60.0),)), "first beyond step is priced above"),
    (dict(beyond=((INF, 1.0),)), "only the last violation step"),
    (dict(violation=((0, 50.0),)), "widths are > 0"),
])
def test_demand_curve_refuses_shapes_an_lp_cannot_honour(kw, match):
    with pytest.raises(ReserveError, match=match):
        DemandCurve(**kw)


def test_a_beyond_step_buys_past_the_requirement_and_can_set_the_price():
    """PJM's second step: $300/MW for 190 MW beyond the reliability requirement (M11 §4.3.3)."""
    def toy(cheap_mw):
        t = Toy().node("n", load=100).product("SR")
        t.unit("a", "n", 500, 20, reserves={"SR": (cheap_mw, 2.0)})
        t.unit("b", "n", 500, 30, reserves={"SR": (400, 350.0)})
        t.req("sr", {"SR"}, 150, curve=DemandCurve(((INF, 850.0),), ((190, 300.0),)))
        return t
    s = toy(400).solve()
    assert s.procured["sr"] == pytest.approx(340.0) and s.sigma["sr"] == pytest.approx(2.0)
    assert not s.penalty_priced[("requirement", "sr")]
    s = toy(250).solve()  # the beyond step is bought only to 250 MW: it sets the price
    assert s.procured["sr"] == pytest.approx(250.0) and s.sigma["sr"] == pytest.approx(300.0)
    assert s.penalty_priced[("requirement", "sr")] and s.reserve_shortfall["sr"] == pytest.approx(0.0)
    assert s.sigma["sr"] == pytest.approx(probe_value(toy(250), "SR", "n"))


def test_hours_scale_the_objective_not_the_prices():
    t = Toy().node("n", load=100).product("SR")
    t.unit("a", "n", 150, 20, reserves={"SR": (80, 2.0)})
    t.unit("b", "n", 100, 30, reserves={"SR": (80, 3.0)})
    t.req("sr", {"SR"}, 100, 500)
    p1 = t.build()
    s1 = t.solve(p1)
    p4 = t.build()
    p4.hours = 0.25
    s4 = t.solve(p4)
    assert s1.sigma["sr"] == pytest.approx(s4.sigma["sr"]) and s1.lam == pytest.approx(s4.lam)
    assert s4.objective == pytest.approx(s1.objective * 0.25)


# ---- resources -----------------------------------------------------------------------------------------------------
def test_a_free_commitment_carries_online_or_offline_awards_and_prices_with_fixed_integers():
    """A combustion turbine whose commitment the MIP chooses: off, it gives offline 10-minute reserve up to its
    offline capability; on, it gives synchronized reserve within its headroom. Prices come from the LP with the
    commitment fixed (the MIP dual convention)."""
    def toy(load):
        t = Toy().node("n", load=load).product("SR").product("NSR", online=False, offline=True)
        t.unit("big", "n", 300, 20, reserves={"SR": (30, 1.0)})
        t.units.append(dict(id="ct", node="n", mw=100, price=60, status="free", min_mw=40,
                            reserves={"SR": (50, 2.0), "NSR": (0, 1.5, 80)}))
        t.req("sr", {"SR"}, 30, 1000).req("tot", {"SR", "NSR"}, 100, 1000)
        return t
    s = toy(250).solve()
    assert s.commitment["ct"] == 0 and s.dispatch["ct"] == 0.0
    assert s.reserve[("ct", "NSR")] == pytest.approx(70.0) and s.reserve.get(("ct", "SR"), 0.0) == 0.0
    assert any("fixed integers" in x for x in s.info["passes"])
    s = toy(330).solve()  # the CT must run: it carries online SR within its headroom, no offline NSR
    assert s.commitment["ct"] == 1
    assert s.reserve.get(("ct", "NSR"), 0.0) == pytest.approx(0.0)
    assert s.dispatch["ct"] + s.reserve.get(("ct", "SR"), 0.0) <= 100.0 + 1e-6


def test_a_load_resource_gives_up_reserve_by_consuming_less():
    t = Toy().node("n").product("SR")
    t.unit("g", "n", 200, 30, reserves={"SR": (10, 5.0)})
    t.extra.append(lambda p: (p.add_bid(Bid("load", "n", Curve.blocks([(120, 100.0)], side="bid"), min_mw=40)),
                              p.add_reserve_offer(ReserveOffer("load", "SR", 100, 1.0))))
    t.req("sr", {"SR"}, 90, 1000)
    s = t.solve()
    assert s.bids["load"] == pytest.approx(120.0)
    assert s.reserve[("load", "SR")] == pytest.approx(80.0)  # consumption − up reserve ≥ the bid's 40 MW minimum
    assert s.reserve[("g", "SR")] == pytest.approx(10.0) and s.sigma["sr"] == pytest.approx(5.0)
    assert s.mcp("SR", "load") == s.mcp("SR", "n")  # a resource's price is its node's


def test_mileage_cost_folds_into_the_capacity_clearing():
    t = Toy().node("n", load=50).product("REG", minutes=5, mileage=True)
    t.unit("a", "n", 200, 20)
    t.unit("b", "n", 200, 21)
    t.extra.append(lambda p: (p.add_reserve_offer(ReserveOffer("a", "REG", 40, 1.0, mileage_price=2.0,
                                                               mileage_ratio=3.0)),
                              p.add_reserve_offer(ReserveOffer("b", "REG", 40, 4.0))))
    t.req("reg", {"REG"}, 30, 500)
    s = t.solve()  # a costs 1 + 2·3 = $7, b $4: b clears
    assert s.reserve[("b", "REG")] == pytest.approx(30.0) and s.sigma["reg"] == pytest.approx(4.0)
    t2 = Toy().node("n").product("SR")
    t2.unit("a", "n", 10, 1)
    with pytest.raises(ReserveError, match="has no mileage"):
        t2.extra.append(lambda p: p.add_reserve_offer(ReserveOffer("a", "SR", 5, 1.0, mileage_price=1.0)))
        t2.build()


def test_a_shared_capability_and_an_energy_limit_cap_the_awards():
    t = Toy().node("n", load=10).product("SPIN").product("NSPIN", minutes=30)
    t.product("ESR", duration_h=2.0)
    t.unit("g", "n", 300, 20, reserves={"SPIN": (100, 1.0), "NSPIN": (100, 0.5)})
    t.unit("bat", "n", 50, 0.0, reserves={"ESR": (50, 0.1)})
    t.unit("peaker", "n", 100, 90, reserves={"SPIN": (100, 9.0), "NSPIN": (100, 9.0), "ESR": (100, 9.0)})
    t.extra.append(lambda p: (p.add_resource_cap(ResourceCap("g10", "g", {"SPIN", "NSPIN"}, 120)),
                              p.add_energy_limit(EnergyLimit("bat_soc", "bat", 60.0))))
    t.req("spin", {"SPIN"}, 100, 500).req("ns", {"NSPIN"}, 100, 500).req("esr", {"ESR"}, 50, 500)
    s = t.solve()
    assert s.reserve[("g", "SPIN")] + s.reserve[("g", "NSPIN")] == pytest.approx(120.0)
    assert s.reserve[("bat", "ESR")] == pytest.approx(30.0)  # 60 MWh over a 2-hour duration
    assert s.reserve[("peaker", "ESR")] == pytest.approx(20.0)


@pytest.mark.parametrize("share,spin", [(0.0, 40.0), (0.2, 50.0), (1.0, 100.0)])
def test_ramp_sharing_reproduces_spps_worked_example(share, spin):
    """IMP §4.1.6 Exhibit 4-3: ramp rate 10 MW/min; energy clears 30 MW (from 0) over 5 minutes, using 6 MW/min; the
    4 MW/min left give 40 MW of spin over 10 minutes; with 20% sharing 40 / 0.8 = 50 MW. Full sharing leaves the
    spin to its own capability (100 MW here)."""
    t = Toy().node("n", load=30).product("SPIN")
    t.unit("u", "n", 200, 20, reserves={"SPIN": (100, 1.0)})
    t.unit("other", "n", 200, 1e5, reserves={"SPIN": (200, 400.0)})  # spin only: its energy never runs
    t.extra.append(lambda p: p.add_ramp_share(RampShare("u_spin", "u", 10.0, {"SPIN"}, share, energy_minutes=5.0,
                                                        prior=0.0)))
    t.req("spin", {"SPIN"}, 150, 1000)
    s = t.solve()
    assert s.dispatch["u"] == pytest.approx(30.0)
    assert s.reserve[("u", "SPIN")] == pytest.approx(spin)


def test_ramp_sharing_counts_only_an_energy_move_in_the_reserves_direction():
    t = Toy().node("n", load=30).product("SPIN")
    t.unit("u", "n", 200, 20, reserves={"SPIN": (200, 1.0)})
    t.extra.append(lambda p: p.add_ramp_share(RampShare("r", "u", 10.0, {"SPIN": 10.0}, energy_minutes=5.0,
                                                        prior=80.0)))
    t.req("spin", {"SPIN"}, 150, 1000)
    s = t.solve()  # moving down 50 MW frees no up-ramp: spin ≤ 10 MW/min × 10 min
    assert s.reserve[("u", "SPIN")] == pytest.approx(100.0)


# ---- the data model, dual records and pricing runs -------------------------------------------------------------
def _cite():
    return Citation("MST", "2026-09-16", "§15.4.7")


def test_requirements_from_the_market_record():
    m = samples.nyiso_like()
    t = Toy("NYCA").node("w").node("f").node("j").node("k")
    p = t.build()
    nodes = location_nodes(m, p, listed={"EAST": ["f"], "NYC": ["j"], "LI": ["k"]})
    assert nodes["NYCA"] == {"w", "f", "j", "k"} and nodes["EAST"] == {"f", "j", "k"}
    assert nodes["SENY"] == {"j", "k"} and nodes["NYC"] == {"j"}
    day = date(2026, 1, 1)
    table = ParamTable("nyiso_like", [Param("nyiso_like", k, v, day, None, _cite(), "high")
                                      for k, v in (("req.spin10.nyca", 655), ("req.10t.east", 1200),
                                                   ("req.30.nyc", 1250), ("ir.factor", 0.45))])
    end = datetime(2026, 3, 1, 17, tzinfo=timezone.utc)
    curves = {"curve.spin10": DemandCurve(((INF, 775.0),)), "curve.10t": lambda q: DemandCurve(((q / 10, 40.0),
                                                                                                  (INF, 775.0))),
              "curve.30": DemandCurve(((INF, 25.0),))}
    m2 = replace(m, requirements=m.requirements + (
        replace(m.requirements[0], id="dep", quantity="ir.factor", curve=None, kind="scenario"),))
    reqs, scens = requirements_from_market(m2, table, end, "EPT", nodes, curves=curves, share_caps={"r10s_nyca": 0.1})
    by = {r.id: r for r in reqs}
    assert by["r10s_nyca"].quantity == 655 and by["r10s_nyca"].nodes == nodes["NYCA"]
    assert by["r10s_nyca"].share_cap == 0.1
    assert by["r10t_east"].curve.violation == ((120.0, 40.0), (INF, 775.0)) and by["r10t_east"].location == "EAST"
    assert by["r30_nyc"].products == {"spin10", "nsr10", "op30"} and by["r30_nyc"].nodes == {"j"}
    assert [(s.id, s.factor, s.nodes) for s in scens] == [("dep", 0.45, nodes["NYCA"])]
    with pytest.raises(ReserveError, match="no demand curve"):
        requirements_from_market(m, table, end, "EPT", nodes, curves={})


def test_location_sets_follow_their_area_and_dated_members():
    m = samples.nyiso_like()
    p = Toy("NYCA").node("a").node("b").build()
    table = ParamTable("nyiso_like", [Param("nyiso_like", "east.members", ("b",), date(2026, 1, 1), None, _cite(),
                                            "medium")])
    m2 = replace(m, location_sets=tuple(replace(s, members="east.members") if s.id == "EAST" else s
                                        for s in m.location_sets))
    nodes = location_nodes(m2, p, table=table, interval_end=datetime(2026, 2, 1, tzinfo=timezone.utc), base="EPT")
    assert nodes["EAST"] == {"b"} and nodes["NYC"] == frozenset()
    with pytest.raises(ReserveError, match="unknown nodes"):
        location_nodes(m, p, listed={"NYC": ["zz"]})


def test_single_product_requirements_and_dual_records():
    t = Toy().node("n", load=50).product("A").product("B")
    t.unit("g", "n", 200, 20, reserves={"A": (30, 1.0), "B": (30, 2.0)})
    t.reqs.extend(single_product(["A", "B"], {"A": 20, "B": 50}, curves={"B": DemandCurve(((INF, 100.0),))},
                                 location="SYS"))
    s = t.solve()
    assert s.sigma["A"] == pytest.approx(1.0) and s.sigma["B"] == pytest.approx(100.0)  # B is short by 20 MW
    assert s.reserve_shortfall["B"] == pytest.approx(20.0)
    duals = {(d.kind, d.id): d for d in s.duals()}
    assert duals[("requirement", "B")].penalty_priced and not duals[("requirement", "A")].penalty_priced
    out = price_output(s, market="toy", run="dispatch", interval_end=datetime(2026, 1, 1, 1, tzinfo=timezone.utc),
                       stamp="s1", params_as_of=date(2026, 1, 1))
    assert out.penalty_priced[("requirement", "B")] is True


def test_reserves_carry_into_the_pricing_run():
    """A pricing transform (another penalty table) re-solves on the dispatch; the reserve rows go with it, so the
    requirement duals come from the pricing LP."""
    t = Toy().node("n1").node("n2", load=200).product("SR")
    t.unit("g1", "n1", 300, 20, reserves={"SR": (50, 1.0)})
    t.unit("g2", "n2", 300, 40, reserves={"SR": (50, 3.0)})
    t.req("sr", {"SR"}, 60, 500)
    t.extra.append(lambda p: p.add_row(Row("line", {"n1": 1.0}, 150.0, cls="base")))
    hi, lo = PenaltyClass("hi", ((0, 5000.0),), "margin_mw"), PenaltyClass("lo", ((0, 30.0),), "margin_mw")
    s = t.build().solve(SolveOptions(penalties=PenaltyTable("d", (PenaltyRule("*", "*", "hi"),)),
                                     pricing_penalties=PenaltyTable("p", (PenaltyRule("*", "*", "lo"),)),
                                     classes=[hi, lo]))
    assert s.ok and s.info["pricing_run"]
    assert s.dispatch["g1"] == pytest.approx(150.0)  # the line holds g1 to 150 MW; g2 serves the rest
    assert s.reserve[("g1", "SR")] == pytest.approx(50.0) and s.reserve[("g2", "SR")] == pytest.approx(10.0)
    assert s.sigma["sr"] == pytest.approx(3.0) and s.mcp("SR", "n1") == pytest.approx(3.0)


# ---- refusals ------------------------------------------------------------------------------------------------------
def _base():
    t = Toy().node("n").product("SR").product("NSR", online=False, offline=True).product("REG", mileage=True)
    t.unit("g", "n", 100, 20)
    t.unit("ct", "n", 50, 80, status="off")
    return t


@pytest.mark.parametrize("add,match", [
    (lambda p: p.add_reserve_offer(ReserveOffer("g", "XX", 10)), "unknown product"),
    (lambda p: p.add_reserve_offer(ReserveOffer("zz", "SR", 10)), "unknown resource"),
    (lambda p: p.add_reserve_offer(ReserveOffer("g", "SR", 10, offline_mw=5)), "cannot be provided offline"),
    (lambda p: p.add_reserve_offer(ReserveOffer("g", "NSR", 10)), "cannot be provided online"),
    (lambda p: p.add_reserve_offer(ReserveOffer("g", "NSR", 0, offline_mw=5)), "needs a three-part offer"),
    (lambda p: [p.add_reserve_offer(ReserveOffer("g", "SR", 10)) for _ in range(2)], "defined twice"),
    (lambda p: p.add_requirement(ReserveRequirement("r", {"SR"}, "min", 10, nodes={"zz"})), "unknown node"),
    (lambda p: p.add_requirement(ReserveRequirement("r", {"XX"}, "min", 10)), "unknown product"),
    (lambda p: p.add_scenario(Scenario("s", {"SR"}, 0.5, rows=("nope",))), "unknown row"),
    (lambda p: p.add_ramp_share(RampShare("r", "g", 5.0, {"NSR"}, direction="down")), "is a up product"),
    (lambda p: p.add_product(Product("SR", "up", 10, True, False)), "defined twice"),
    (lambda p: p.add_resource_cap(ResourceCap("c", "zz", {"SR"}, 5)), "unknown resource"),
])
def test_refusals(add, match):
    p = _base().build()
    with pytest.raises(ReserveError, match=match):
        add(p)


def test_record_refusals():
    with pytest.raises(ReserveError, match="not a string"):
        ReserveRequirement("r", "SR", "min", 10)
    with pytest.raises(ReserveError, match="is a `Scenario`"):
        ReserveRequirement("r", {"SR"}, "min", 10, kind="scenario")
    with pytest.raises(ReserveError, match="share_cap"):
        ReserveRequirement("r", {"SR"}, "min", 10, share_cap=1.5)
    with pytest.raises(ReserveError, match="factor"):
        Scenario("s", {"SR"}, 0.0)
    with pytest.raises(ReserveError, match=">= 0"):
        ReserveOffer("g", "SR", -1)
    with pytest.raises(ReserveError, match="share must be"):
        RampShare("r", "g", 1.0, {"SR"}, share=2.0)
    with pytest.raises(ReserveError, match="no beyond"):
        ReserveRequirement("r", {"SR"}, "max", 10, DemandCurve(((INF, 5.0),), ((5, 1.0),)))
    with pytest.raises(Exception):
        Offer("x", "n", Curve.blocks([(5, 1.0)]), three_part=ThreePart(status="maybe"))
