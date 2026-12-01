"""External areas (chatlmp_markets.externals). Synthetic toys."""
from __future__ import annotations

import math

import pytest

from chatlmp_markets.clearing import (AreaSpec, Curve, LinkRamp, LinkSpec, Node, Offer, PriceError, Problem, Row,
                                      Scenario, assemble, branch_rows)
from chatlmp_markets.clearing.runs import Chain
from chatlmp_markets.externals import (ExternalAsynchronousResource, ExternalEquivalent, ExternalError, LoopFlow,
                                       ParallelFlow, ProxyRule, proxy_prices, proxy_rows)
from chatlmp_markets.model import Area, Market, Reference, Run

BUS = Reference("bus", bus="a")
INF = math.inf


def two_nodes(load_b: float = 100.0) -> Problem:
    p = Problem()
    p.add_area(AreaSpec("A"))
    p.add_node(Node("a", "A"))
    p.add_node(Node("b", "A", load=load_b))
    p.add_offer(Offer("gen", "a", Curve.blocks([(1000.0, 30.0)])))
    return p


def test_an_external_equivalent_is_a_fixed_injection_at_interface_nodes():
    p = ExternalEquivalent("mh", {"a": 20.0, "b": 30.0})(two_nodes())
    s = p.solve()
    assert s.dispatch["gen"] == pytest.approx(50.0) and s.injection["b"] == pytest.approx(-70.0)


def test_equivalents_spread_by_factors_and_scale_to_a_net_interchange():
    e = ExternalEquivalent.from_factors("mh", 100.0, {"a": 1.0, "b": 3.0})
    assert dict(e.injections) == pytest.approx({"a": 25.0, "b": 75.0})
    assert dict(e.scaled(40.0).injections) == pytest.approx({"a": 10.0, "b": 30.0})
    with pytest.raises(ExternalError, match="sum to more than 0"):
        ExternalEquivalent.from_factors("x", 1.0, {"a": 0.0})
    with pytest.raises(ExternalError, match="cannot be scaled"):
        ExternalEquivalent("x", {"a": 5.0, "b": -5.0}).scaled(1.0)


def test_a_loop_flow_moves_the_row_flow_and_leaves_the_balance_alone():
    p = two_nodes()
    p.add_row(Row("flow", {"a": 0.5, "b": -0.5}, 500.0))
    base = p.solve()
    q = p.copy()
    LoopFlow("loop", {"a": 40.0}, {"b": 40.0})(q)
    s = q.solve()
    assert s.dispatch["gen"] == pytest.approx(base.dispatch["gen"])  # energy unchanged
    assert s.row_flow["flow"] == pytest.approx(base.row_flow["flow"] + 40.0)  # flow moved by SF·ΔP


def test_a_loop_that_does_not_balance_is_refused():
    with pytest.raises(ExternalError, match="differ by 5"):
        LoopFlow("loop", {"a": 45.0}, {"b": 40.0})


def test_a_parallel_flow_forecast_shifts_a_row():
    p = two_nodes()
    p.add_row(Row("g", {"a": 1.0}, 500.0))
    s0 = p.solve()
    q = p.copy()
    ParallelFlow("pf", {"g": 25.0})(q)
    assert q.solve().row_flow["g"] == pytest.approx(s0.row_flow["g"] + 25.0)
    assert p.rows["g"].f0 == 0.0  # the copy took it


def test_a_parallel_flow_covers_both_directions_and_scenario_copies():
    from chatlmp_markets.clearing import ReserveOffer
    from chatlmp_markets.model import Product

    p = two_nodes()
    p.add_rows(branch_rows("line", {"a": 0.5}, 400.0))
    p.add_product(Product("spin", "up", 10, True, False))
    p.add_reserve_offer(ReserveOffer("gen", "spin", 50.0, 1.0))
    p.add_scenario(Scenario("iru", {"spin"}, 0.5))
    ParallelFlow("pf", {"line": 10.0})(p)
    assert p.rows["line:+"].f0 == 10.0 and p.rows["line:-"].f0 == -10.0
    assert p.rows["line:+@iru"].f0 == 10.0 and p.rows["line:-@iru"].f0 == -10.0


def test_a_parallel_flow_can_name_one_direction_or_one_scenario_copy():
    from chatlmp_markets.clearing import ReserveOffer
    from chatlmp_markets.model import Product

    p = two_nodes()
    p.add_rows(branch_rows("line", {"a": 0.5}, 400.0))
    p.add_product(Product("spin", "up", 10, True, False))
    p.add_reserve_offer(ReserveOffer("gen", "spin", 50.0, 1.0))
    p.add_scenario(Scenario("iru", {"spin"}, 0.5))
    ParallelFlow("pf", {"line:-": 7.0, "line:+@iru": 3.0})(p)
    assert p.rows["line:-"].f0 == 7.0 and p.rows["line:+@iru"].f0 == 3.0
    assert p.rows["line:+"].f0 == 0.0


def test_a_parallel_flow_on_an_unknown_row_is_refused():
    with pytest.raises(ExternalError, match="no row or element 'nope'"):
        ParallelFlow("pf", {"nope": 1.0})(two_nodes())


def test_an_external_asynchronous_resource_clears_behind_a_dc_link():
    p = two_nodes()
    ear = ExternalAsynchronousResource("mh", "b", 80.0, 40.0, offer=Curve.blocks([(200.0, 12.0)]),
                                       loss=((0.0, 0.0), (100.0, 5.0)))
    ear(p)
    s = p.solve()
    assert s.flows["ear:mh"] == pytest.approx(80.0)  # to the tie's import limit
    assert s.link_loss["ear:mh"] == pytest.approx(4.0)
    assert s.dispatch["mh:import"] == pytest.approx(80.0)
    assert s.dispatch["gen"] == pytest.approx(100.0 - 80.0 * 0.95)
    assert s.lam["ear:mh"] == pytest.approx(12.0) and s.lmp("b") == pytest.approx(30.0)
    assert s.link_mu["ear:mh"] > 0


def test_an_ear_exports_when_its_bid_is_worth_more():
    p = two_nodes(load_b=10.0)
    ExternalAsynchronousResource("mh", "b", 80.0, 40.0, bid=Curve.blocks([(200.0, 60.0)], side="bid"))(p)
    s = p.solve()
    assert s.flows["ear:mh"] == pytest.approx(-40.0) and s.bids["mh:export"] == pytest.approx(40.0)


def test_an_ear_ramps_and_can_carry_its_own_rows():
    p = two_nodes()
    ExternalAsynchronousResource("mh", "b", 80.0, 40.0, offer=Curve.blocks([(200.0, 12.0)]),
                                 ramp=LinkRamp(10.0, 5.0, 2.0))(p)
    p.add_row(Row("mh_sum", {}, 15.0, links={"ear:mh": 1.0}, kind="aggregate", cls="other"))
    s = p.solve()
    assert s.flows["ear:mh"] == pytest.approx(15.0) and s.eta["mh_sum"] > 0  # the row is tighter than the ramp's 20


def test_an_ear_needs_a_side_and_a_node():
    with pytest.raises(ExternalError, match="give an offer or a bid"):
        ExternalAsynchronousResource("x", "b", 1.0, 1.0)
    with pytest.raises(ExternalError, match="unknown node"):
        ExternalAsynchronousResource("x", "zz", 1.0, 1.0, offer=Curve.blocks([(1.0, 1.0)]))(two_nodes())


def test_a_transform_runs_in_a_chain():
    run = Run("d", "dispatch", ("ext",), "t", "free", None, frozenset({"lmp"}))
    res = Chain([run], transforms={"ext": ExternalEquivalent("x", {"a": 15.0})}, tables={"t": None}).solve(two_nodes())
    assert res["d"].dispatch["gen"] == pytest.approx(85.0)


# ---- proxy buses ----------------------------------------------------------------------------------------------------
def nyiso_links():
    areas = (Area("NYCA", "east", BUS, BUS, "LBMP"), Area("HQ", "quebec", BUS, BUS, "proxy", balance=False))
    return Market("toy", "toy", "UTC", areas=areas), [
        LinkSpec("hq_import", "proxy", "NYCA", "HQ", 100.0, 200.0, at_a="hq"),
        LinkSpec("inner", "dc", "NYCA", "NYCA2", 50.0, 50.0),
    ]


def test_a_proxy_link_with_no_far_balance_becomes_a_limit_row():
    m, links = nyiso_links()
    kept, rows = proxy_rows(m, links)
    assert [l.id for l in kept] == ["inner"] and len(rows) == 1
    r = rows[0]
    assert r.id == "proxy:hq_import" and dict(r.nodes) == {"hq": 1.0}
    assert (r.upper, r.lower) == (200.0, -100.0)  # 200 into the market, 100 out of it
    assert r.kind == "aggregate" and r.component == "congestion"


def test_a_proxy_row_binds_transactions_and_prices_the_proxy():
    m, links = nyiso_links()
    _, rows = proxy_rows(m, links)
    p = Problem()
    p.add_area(AreaSpec("NYCA"))
    p.add_node(Node("hq", "NYCA"))
    p.add_node(Node("load", "NYCA", load=500.0))
    p.add_offer(Offer("hq_import", "hq", Curve.blocks([(900.0, 20.0)])))
    p.add_offer(Offer("gen", "load", Curve.blocks([(1000.0, 40.0)])))
    p.add_rows(rows)
    s = p.solve()
    pr = assemble(s)
    assert s.dispatch["hq_import"] == pytest.approx(200.0)
    assert pr["hq"]["lmp"] == pytest.approx(20.0) and pr["hq"]["congestion"] == pytest.approx(-20.0)


def test_proxy_rows_need_a_node_and_one_balanced_end():
    m, _ = nyiso_links()
    with pytest.raises(ExternalError, match="attach it"):
        proxy_rows(m, [LinkSpec("x", "proxy", "NYCA", "HQ", 1.0, 1.0)])
    both = Market("toy", "toy", "UTC", areas=(Area("A", "east", BUS, BUS, "x", balance=False),
                                              Area("B", "east", BUS, BUS, "x", balance=False)))
    with pytest.raises(ExternalError, match="neither of its areas"):
        proxy_rows(both, [LinkSpec("y", "proxy", "A", "B", 1.0, 1.0, at_a="n")])


def test_a_non_competitive_proxy_floors_imports_and_caps_exports_at_zero():
    """MST 17.1.6: an import is paid at least $0 and an export pays at most $0; a positive price still applies to one
    direction, the difference booked to congestion and the unbounded total kept."""
    prices = {"low": {"energy": 30.0, "loss": 0.0, "congestion": -40.0, "lmp": -10.0},
              "high": {"energy": 30.0, "loss": 0.0, "congestion": 5.0, "lmp": 35.0}}
    out = proxy_prices(prices, [ProxyRule("low", 0.0, 0.0), ProxyRule("high", 0.0, 0.0)])
    assert out["low"]["import"]["lmp"] == pytest.approx(0.0)
    assert out["low"]["import"]["congestion"] == pytest.approx(-30.0)
    assert out["low"]["import"]["uncapped"] == pytest.approx(-10.0)
    assert out["low"]["export"]["lmp"] == pytest.approx(-10.0)
    assert out["high"]["import"]["lmp"] == pytest.approx(35.0)
    assert out["high"]["export"]["lmp"] == pytest.approx(0.0)
    assert out["high"]["export"]["congestion"] == pytest.approx(-30.0)


def test_a_competitive_proxy_is_unchanged_and_an_unknown_proxy_is_refused():
    prices = {"p": {"energy": 30.0, "loss": 0.0, "congestion": -40.0, "lmp": -10.0}}
    out = proxy_prices(prices, [ProxyRule("p")])
    assert out["p"]["import"] == out["p"]["export"] == prices["p"]
    with pytest.raises(PriceError, match="no price"):
        proxy_prices(prices, [ProxyRule("q")])
