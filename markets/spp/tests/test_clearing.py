"""SPP's runs and passes on the shared clearing core: the market's declared transforms, tables and hooks all resolve; the
pricing run's composite offer sets the IMP §3.1.1 worked-example prices through the market's own chain; RUC's objective
ignores energy cost above the minimum; the raise-to-flow relaxation binds at the VRL."""
from __future__ import annotations

from datetime import date, datetime, timezone

import pytest

from chatlmp_markets.clearing import (AreaSpec, Curve, Demand, FastStartUnit, Node, Offer, Problem, Row, ThreePart)
from chatlmp_spp import clearing as C
from chatlmp_spp import market as M
from chatlmp_spp.rules import NotYetSupported

DAY = date(2026, 11, 7)


@pytest.fixture(scope="module")
def m():
    return M.on(DAY)


def test_every_pass_of_the_market_makes_a_chain(m):
    for p in (*m.da_passes, *m.rt_chain):
        C.chain(m, p.id, DAY)  # a transform, table or run nothing supplies would be refused here
    assert set(C.graph(m, "da", DAY).passes) == {"mdra", "da_market", "da_ruc"}
    assert set(C.graph(m, "rt", DAY).passes) == {"id_ruc", "st_ruc", "lookahead", "rtbm"}


def fast_start_problem(lo=0.0):
    """IMP §3.1.1's unit: start-up $100, no-load $50, 10 MW, offer $15, minimum run 26 minutes; a 5 MW load it serves."""
    p = Problem()
    p.add_area(AreaSpec("SWPP"))
    p.add_node(Node("n", "SWPP", load=5.0))
    p.add_offer(Offer("fsr", "n", Curve.blocks([(10.0, 15.0)]),
                      three_part=ThreePart(startup=100.0, no_load=50.0, min_mw=lo, status="free")))
    return p


UNIT = FastStartUnit("fsr", start_min=10, min_run_min=26, startup=100.0, no_load=50.0, eco_max=10.0)


def test_the_composite_offer_prices_the_worked_example_through_the_market_day_ahead(m):
    res = C.chain(m, "da_market", DAY, units=(UNIT,)).solve(fast_start_problem())
    assert res["da_scuc"].ok and res["da_pricing"].lam["SWPP"] == pytest.approx(30.0)
    assert res.quantities.dispatch["fsr"] == pytest.approx(5.0)
    assert res.notes["da_pricing"]["fast_start"]


def test_the_composite_offer_prices_the_worked_example_in_real_time(m):
    p = fast_start_problem()
    prior = {"da_market": {}, "da_ruc": {}}  # no DA commitment carried in: the short-term RUC commits it
    res = C.graph(m, "rt", DAY, units=(UNIT,)).solve(p, {"forecast_avg": Demand(), "bids": Demand()}, prior=prior)
    assert res.setter == "rtbm"
    assert res.prices()["n"]["energy"] == pytest.approx(45.0)


def capped_problem(offer: float):
    """A fast-start unit with a flat `offer`, start-up $1,000, no no-load, Max Economic 10 MW, serving a 5 MW load."""
    p = Problem()
    p.add_area(AreaSpec("SWPP"))
    p.add_node(Node("n", "SWPP", load=5.0))
    p.add_offer(Offer("fsr", "n", Curve.blocks([(10.0, offer)]),
                      three_part=ThreePart(startup=1000.0, no_load=0.0, min_mw=0.0, status="free")))
    return p


CAPPED = FastStartUnit("fsr", start_min=10, min_run_min=26, startup=1000.0, no_load=0.0, eco_max=10.0)


def test_the_composite_offer_is_capped_at_the_safety_net_energy_offer_cap(m):
    """IMP Rev 121 §3.1.1 (p. 45): "FSRs composite Energy Offer Curve will be subject to the Energy offer cap
    described under Section 8.2.5"; §8.2.5(1) (p. 363): Safety-Net Energy Offer Cap = $1000/MWh (AE §3.3.1 says the same,
    citing AE §4.1.1). The text caps the curve and names no component to drop first, so the composite is clipped.
    Hand case: offer $990, start-up $1,000, 10 MW, minimum run 26 min. DA: 26 min rounds up to one hourly interval, so the
    start-up adds $1,000 / (10 MW x 1 h) = $100 and the composite is $1,090, capped to $1,000. RTBM: 26 min rounds up to
    six five-minute intervals (0.5 h), so it adds $1,000 / (10 MW x 0.5 h) = $200, giving $1,190, capped to $1,000."""
    da = C.chain(m, "da_market", DAY, units=(CAPPED,)).solve(capped_problem(990.0))
    assert da["da_pricing"].lam["SWPP"] == pytest.approx(1000.0)
    rt = C.graph(m, "rt", DAY, units=(CAPPED,)).solve(capped_problem(990.0), {"forecast_avg": Demand(), "bids": Demand()},
                                                       prior={"da_market": {}, "da_ruc": {}})
    assert rt.prices()["n"]["energy"] == pytest.approx(1000.0)


def test_a_verified_offer_above_the_safety_net_keeps_its_composite_up_to_2000(m):
    """IMP Rev 121 §8.2.2.3(12) (p. 350): an Energy Offer Curve above $1,000/MWh is a verified one, and "for
    purposes of LMP calculation ... will be limited to a maximum of $2,000/MWh" (the unverified default is $1,000, applied
    to the offer before it clears). Hand case, DA, the same unit (adder $100): offer $1,500 gives $1,600, under the cap;
    offer $1,950 gives $2,050, capped to $2,000."""
    assert C.chain(m, "da_market", DAY, units=(CAPPED,)).solve(capped_problem(1500.0))["da_pricing"].lam["SWPP"] == \
        pytest.approx(1600.0)
    assert C.chain(m, "da_market", DAY, units=(CAPPED,)).solve(capped_problem(1950.0))["da_pricing"].lam["SWPP"] == \
        pytest.approx(2000.0)


def shortage_problem():
    """20 MW of load and 10 MW of supply at $25: the balance is short 10 MW, priced at a $1,000 shortage cap."""
    p = Problem()
    p.add_area(AreaSpec("SWPP", price_cap=1000.0))
    p.add_node(Node("n", "SWPP", load=20.0))
    p.add_offer(Offer("g", "n", Curve.blocks([(10.0, 25.0)])))
    return p


def test_the_load_shed_offset_is_a_real_time_rule_and_a_day_ahead_shortage_still_prices(m):
    """Tariff AE §6.2.5 (under §6.2, Real-Time Balancing Market; eff. 2026-04-01) and IMP Rev 121 §4.4.2.3.5
    (p. 193): "SPP will clear the pricing solution in the RTBM SCED ... but will also offset the impact of the SPP Balancing
    Authority's shedding load". AE §3.3.1(2)(d) points to that section. The offset is a real-time rule, so a day-ahead
    shortage is not refused as shed load. Hand case: 10 MW short in the day-ahead market, priced at the $1,000 shortage cap."""
    da = C.chain(m, "da_market", DAY).solve(shortage_problem())
    assert da["da_sced"].shortage["SWPP"] == pytest.approx(10.0)
    assert da["da_pricing"].lam["SWPP"] == pytest.approx(1000.0)
    assert "load_shed_offset" not in da.notes.get("da_pricing", {})
    with pytest.raises(NotYetSupported, match="load was shed"):  # the real-time stub still refuses what it cannot price
        C.graph(m, "rt", DAY).solve(shortage_problem(), {"forecast_avg": Demand(), "bids": Demand()},
                                    prior={"da_market": {}, "da_ruc": {}})


def test_the_day_ahead_graph_carries_commitments_into_ruc(m):
    res = C.graph(m, "da", DAY, units=(UNIT,)).solve(fast_start_problem(), {"bids": Demand(), "forecast_avg": Demand()})
    assert res.setter == "da_market" and res["da_market"].commitments == {"fsr": 1}
    assert res["da_ruc"].commitments["fsr"] == 1
    assert res["da_market"].notes["mitigation"].startswith("not tested")


def test_ruc_minimizes_commitment_cost_only(m):
    """Unit b is cheaper to commit but dearer to run: RUC commits b, a DA market commits a."""
    def problem():
        p = Problem()
        p.add_area(AreaSpec("SWPP"))
        p.add_node(Node("n", "SWPP", load=5.0))
        p.add_offer(Offer("a", "n", Curve.blocks([(10.0, 5.0)]), three_part=ThreePart(startup=200.0, no_load=0.0, min_mw=0.0)))
        p.add_offer(Offer("b", "n", Curve.blocks([(10.0, 500.0)]), three_part=ThreePart(startup=1.0, no_load=0.0, min_mw=0.0)))
        return p

    da = C.chain(m, "da_market", DAY).solve(problem())
    ruc = C.chain(m, "mdra", DAY).solve(problem())
    assert da.quantities.commitment["a"] == 1 and da.quantities.commitment["b"] == 0
    assert ruc.quantities.commitment["b"] == 1 and ruc.quantities.commitment["a"] == 0


def test_a_violated_line_binds_at_the_vrl_in_the_pricing_run(m):
    """IMP §4.1.4.1: the limit is raised to the solved flow; the row binds there at its first band's price, $1,500."""
    p = Problem()
    p.add_area(AreaSpec("SWPP"))
    p.add_node(Node("a", "SWPP"))
    p.add_node(Node("b", "SWPP", load=100.0))
    p.add_offer(Offer("g", "a", Curve.blocks([(200.0, 10.0)])))
    p.add_row(Row("line", {"a": 1.0, "b": -1.0}, upper=93.0, cls="base"))
    res = C.chain(m, "da_market", DAY).solve(p)
    assert res["da_pricing"].relaxed == {"line": "raise_to_flow"}
    assert res["da_pricing"].mu["line"] == pytest.approx(1500.0)


def test_the_load_shed_offset_refuses_a_shortage_it_cannot_price(m):
    from types import SimpleNamespace

    with pytest.raises(NotYetSupported):
        C.load_shed_offset(Problem(), SimpleNamespace(source=SimpleNamespace(shortage={"SWPP": 5.0}), notes={}))
    ctx = SimpleNamespace(source=SimpleNamespace(shortage={}), notes={})
    assert isinstance(C.load_shed_offset(Problem(), ctx), Problem) and "load_shed_offset" in ctx.notes
