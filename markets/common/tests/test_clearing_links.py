"""Areas and links: AC transfers at an average loss rate, controllable DC links (directional limits, loss curve,
ramp, shadow price), radial interties with NISL rows and the ICP split, proxy buses, links joined at nodes, and links
resolved from a market's dated parameters."""
from __future__ import annotations

from datetime import date, datetime, timezone

import pytest

from chatlmp_markets.clearing import (AreaSpec, ClearingError, Curve, LinkRamp, LinkSpec, Node, Offer, Problem,
                                      Row, intertie_split, links_from_market, nisl_row)
from chatlmp_markets.model import Citation, Param
from chatlmp_markets.params import ParamTable


def two_areas(link, load_a=50.0, load_b=200.0, price_a=20.0, price_b=50.0, nodes=False, loss_b=0.0):
    p = Problem()
    p.add_area(AreaSpec("A"))
    p.add_area(AreaSpec("B"))
    p.add_node(Node("a", "A", load=load_a))
    p.add_node(Node("b", "B", load=load_b, loss=loss_b))
    p.add_offer(Offer("ga", "a", Curve.blocks([(400, price_a)])))
    p.add_offer(Offer("gb", "b", Curve.blocks([(400, price_b)])))
    p.add_link(link)
    return p


def test_ac_transfer_at_an_average_loss_rate():
    s = two_areas(LinkSpec("t", "ac_transfer", "A", "B", 100, 100, loss_rate=0.02)).solve()
    assert s.flows["t"] == pytest.approx(100.0) and s.link_loss["t"] == pytest.approx(2.0)
    assert s.dispatch["gb"] == pytest.approx(200 - 98)
    assert s.lam["B"] * 0.98 - s.lam["A"] == pytest.approx(s.link_mu["t"])
    assert s.link_mu["t"] == pytest.approx(50 * 0.98 - 20)


def test_dc_link_directional_limits_and_shadow_price_both_ways():
    s = two_areas(LinkSpec("dc", "dc", "A", "B", 80, 30)).solve()
    assert s.flows["dc"] == pytest.approx(80.0) and s.link_mu["dc"] == pytest.approx(30.0)
    s = two_areas(LinkSpec("dc", "dc", "A", "B", 80, 30), price_a=60.0, load_a=200, load_b=50).solve()
    assert s.flows["dc"] == pytest.approx(-30.0) and s.link_mu["dc"] == pytest.approx(-10.0)
    assert s.penalty_priced[("link", "dc")] is False


def test_directional_loss_curve_with_negative_flow_points():
    lk = LinkSpec("dc", "dc", "A", "B", 100, 100, loss=((-100, 6.0), (0, 0.0), (100, 2.0)))
    assert lk.pieces(1) == [(100.0, pytest.approx(0.02))] and lk.pieces(-1) == [(100.0, pytest.approx(0.06))]
    assert lk.loss_of(-50) == pytest.approx(3.0) and lk.loss_of(50) == pytest.approx(1.0)
    sym = LinkSpec("dc", "dc", "A", "B", 310, 310, loss=((0, 0), (100, 2), (310, 9)))
    assert sym.pieces(-1) == sym.pieces(1)
    with pytest.raises(ClearingError):
        LinkSpec("x", "dc", "A", "B", 100, 100, loss=((0, 0), (50, 5), (100, 6))).pieces(1)  # not convex
    with pytest.raises(ClearingError):
        LinkSpec("x", "dc", "A", "B", 100, 100, loss=((0, 1.0), (100, 3.0))).pieces(1)  # loss at zero flow


def test_ramp_limits_the_link_and_its_shadow_price_reflects_it():
    r = LinkRamp(prior=20.0, minutes=5.0, rates=4.0)
    assert r.bounds() == (pytest.approx(0.0), pytest.approx(40.0))
    s = two_areas(LinkSpec("dc", "dc", "A", "B", 100, 100, ramp=r)).solve()
    assert s.flows["dc"] == pytest.approx(40.0) and s.link_mu["dc"] == pytest.approx(30.0)
    seg = LinkRamp(prior=0.0, minutes=10.0, rates=((-300, -50, 2.0), (-50, 50, 10.0), (50, 300, 2.0)))
    assert seg.reach(True) == pytest.approx(50 + 2 * 5)  # 5 min at 10 MW/min to 50, then 5 min at 2 MW/min
    turn = LinkRamp(prior=-20.0, minutes=5.0, rates=10.0, turnaround=0.5)
    assert turn.reach(True) == pytest.approx(0 + 0.5 * 10 * 3)  # 2 min to zero, then 3 min at half rate
    assert turn.reach(False) == pytest.approx(-70.0)
    with pytest.raises(ClearingError):
        two_areas(LinkSpec("dc", "dc", "A", "B", 10, 10, ramp=LinkRamp(200.0, 1.0, 1.0))).solve()


def test_link_joined_at_nodes_carries_their_loss_factor_and_shift_factor():
    p = Problem()
    p.add_area("A")
    p.add_area("B")
    p.add_node("a1", "A", loss=0.0)
    p.add_node("a2", "A", load=100.0, loss=0.0)
    p.add_node("b1", "B", load=150.0, loss=0.03)
    p.add_offer(Offer("g1", "a1", Curve.blocks([(400, 20.0)])))
    p.add_offer(Offer("g2", "a2", Curve.blocks([(400, 80.0)])))
    p.add_offer(Offer("gb", "b1", Curve.blocks([(400, 60.0)])))
    p.add_link(LinkSpec("dc", "dc", "A", "B", 120, 120, at_a="a2", at_b="b1"))
    p.add_row(Row("a1-a2", {"a2": -1.0}, 150.0))  # a withdrawal at a2 (load or link export) flows a1→a2
    s = p.solve()
    assert s.flows["dc"] == pytest.approx(50.0)  # a1→a2 can carry 150: 100 of load plus 50 of export
    # a2's price is the value of a MW delivered at b1 (the link is not at its limit): LMP_b1 = λ_B·(1 − 0.03) = 60
    assert s.lmp("b1") == pytest.approx(60.0) and s.lmp("a2") == pytest.approx(60.0)
    assert s.mu["a1-a2"] == pytest.approx(60 - 20)
    assert s.lmp("a2") == pytest.approx(s.lam["B"] * 0.97)
    assert s.node_price["a2"] == pytest.approx(s.lmp("a2"))
    with pytest.raises(ClearingError):
        p.add_link(LinkSpec("bad", "dc", "A", "B", 1, 1, at_a="b1"))


def intertie_problem(nisl_up=1e9):
    """Ontario-shaped: an internal area and two radial intertie zones (Michigan, New York) whose external offers
    price imports; a NISL row over both interties' net import."""
    p = Problem()
    p.add_area("ON")
    p.add_area("MI")
    p.add_area("NY")
    p.add_node("int_mi", "ON")
    p.add_node("int_ny", "ON")
    p.add_node("load", "ON", load=900.0)
    p.add_node("mi_proxy", "MI")
    p.add_node("ny_proxy", "NY")
    p.add_offer(Offer("on_gen", "load", Curve.blocks([(600, 30.0), (400, 90.0)])))
    p.add_offer(Offer("mi_imp", "mi_proxy", Curve.blocks([(300, 25.0)])))
    p.add_offer(Offer("ny_imp", "ny_proxy", Curve.blocks([(300, 40.0)])))
    for z, at, node in (("MI", "int_mi", "mi_proxy"), ("NY", "int_ny", "ny_proxy")):
        p.add_link(LinkSpec(f"{z}-ON", "radial_intertie", z, "ON", 250, 250, at_b=at, at_a=None))
    p.add_row(Row("int_mi-load", {"int_mi": 1.0}, 1e9))
    p.add_row(nisl_row("nisl", {"MI-ON": 1.0, "NY-ON": 1.0}, prior=200.0, up=nisl_up))
    return p


def test_radial_interties_and_the_icp_split():
    s = intertie_problem().solve()
    assert s.flows["MI-ON"] == pytest.approx(250.0)  # cheap imports to the limit
    sp = intertie_split(s, "MI-ON")
    assert sp["zone"] == pytest.approx(sp["internal"] + sp["ext_cong"] + sp["nisl"])
    assert sp["ext_cong"] < 0 and sp["nisl"] == pytest.approx(0.0)  # import congestion lowers the zone's price
    assert sp["zone"] == pytest.approx(25.0)


def test_nisl_row_binds_and_moves_into_the_icp():
    s = intertie_problem(nisl_up=80.0).solve()  # net import may rise 80 MW from 200 (300 would be economic)
    assert s.flows["MI-ON"] + s.flows["NY-ON"] == pytest.approx(280.0)
    assert s.eta["nisl"] > 0.0 and s.penalty_priced[("aggregate", "nisl")] is False
    for z in ("MI-ON", "NY-ON"):
        sp = intertie_split(s, z)
        if abs(s.flows[z]) > 1e-6:
            assert sp["zone"] == pytest.approx(sp["internal"] + sp["ext_cong"] + sp["nisl"], abs=1e-6)
    assert intertie_split(s, "MI-ON")["nisl"] < 0


def test_proxy_bus_price_is_the_internal_price_plus_interface_congestion():
    p = Problem()
    p.add_area("NYCA")
    p.add_area("PJM_PROXY")
    p.add_node("keystone", "NYCA", load=500.0)
    p.add_node("pjm_gen", "PJM_PROXY")
    p.add_offer(Offer("nyca", "keystone", Curve.blocks([(800, 45.0)])))
    p.add_offer(Offer("pjm_sched", "pjm_gen", Curve.blocks([(800, 30.0)])))
    p.add_link(LinkSpec("keystone_proxy", "proxy", "PJM_PROXY", "NYCA", 300, 300, at_b="keystone"))
    s = p.solve()
    sp = intertie_split(s, "keystone_proxy")
    assert sp["zone"] == pytest.approx(30.0) and sp["internal"] == pytest.approx(45.0)
    assert sp["ext_cong"] == pytest.approx(-15.0)


def table(rows):
    cite = Citation("toy tariff", "2026-01-01", "§1")
    return ParamTable("spp_like", [Param("spp_like", k, v, date(2026, 1, 1), None, cite, "high") for k, v in rows])


def test_links_from_market_resolve_dated_limits_ramp_and_attachment():
    import samples

    m = samples.spp_like()
    t = table([("dc.west.ab", 310), ("dc.west.ba", 200), ("dc.west.ramp", 10.0)])
    at = datetime(2026, 3, 1, 18, tzinfo=timezone.utc)
    links, rows = links_from_market(m, t, at, "CPT", prior={"west_dc": 100.0}, minutes=5.0)
    (lk,) = links
    assert (lk.limit_ab, lk.limit_ba, lk.kind) == (310.0, 200.0, "dc")
    assert lk.loss == ((0, 0), (100, 2), (310, 9)) and rows == []
    assert lk.flow_bounds() == (pytest.approx(50.0), pytest.approx(150.0))
    p = Problem()
    for a in m.areas:
        p.add_area(a.id)
    p.add_node("e", "SWPP", load=10)
    p.add_node("w", "SWPW", load=300)
    p.add_offer(Offer("ge", "e", Curve.blocks([(600, 15.0)])))
    p.add_offer(Offer("gw", "w", Curve.blocks([(600, 40.0)])))
    p.add_link(lk)
    s = p.solve()
    assert s.flows["west_dc"] == pytest.approx(150.0)  # the ramp binds before the limit
    assert s.link_mu["west_dc"] > 0
