"""The three-pass DAM orchestrator (what-if only) and the intertie wiring, on the shared PassGraph, with a known answer."""
from __future__ import annotations

from datetime import date, datetime, timezone

import pytest
from chatlmp_markets.clearing import AreaSpec, Bid, Curve, Demand, Node, Offer, Problem, ThreePart, intertie_split

from chatlmp_ieso import market
from chatlmp_ieso.rules import clipping, interchange, passes

DAY = date(2026, 11, 8)
WHEN = datetime(2026, 11, 8, 18, tzinfo=timezone.utc)  # hour-ending 13 EST
ZONES = ("XASI", "XBSI")  # invented intertie zones (a real Market reads its zones from your own files)
INTERTIES = ("XA.ALPHAPORT_XASI:LMP", "XB.BRAVOPORT_XBSI:LMP")
HOURLY = {"xasi.export": 500.0, "xasi.import": 400.0, "xbsi.export": 500.0, "xbsi.import": 400.0}


@pytest.fixture(scope="module")
def m(table):
    return market.build(DAY, table, interties=INTERTIES)


def supply(nuke_mw=400.0, gas_mw=300.0, peak_mw=200.0) -> Problem:
    """Nuclear always on at $5; a gas unit worth starting at the average forecast; a peaker needed only at the peak."""
    p = Problem()
    p.add_area(AreaSpec("ONT"))
    p.add_node(Node("ont", "ONT"))
    p.add_offer(Offer("nuke", "ont", Curve.blocks([(nuke_mw, 5.0)])))
    p.add_offer(Offer("gas", "ont", Curve.blocks([(gas_mw, 40.0)]),
                      three_part=ThreePart(startup=500.0, min_mw=100.0)))
    p.add_offer(Offer("peaker", "ont", Curve.blocks([(peak_mw, 90.0)]),
                      three_part=ThreePart(startup=2000.0, min_mw=50.0)))
    return p


def run(table, m, problem, avg=500.0, peak=800.0):
    return passes.run_dam(m, table, DAY, problem, forecast_avg=Demand(fixed={"ont": avg}),
                          forecast_peak=Demand(fixed={"ont": peak}))


def test_three_passes_carry_commitments_and_pass_three_sets_the_price(m, table):
    r = run(table, m, supply())
    assert r.assumed and r.graph.order == ("p1", "p2", "p3") and r.graph.setter == "p3"
    assert r.graph["p1"].commitments == {"gas": 1, "peaker": 0}  # the average forecast needs the gas unit only
    assert r.graph["p2"].commitments == {"gas": 1, "peaker": 1}  # the peak forecast adds the peaker
    assert r.graph["p3"].commitments == {"gas": 1, "peaker": 1}  # fixed from Pass 2 ("ODG3 = ODG2")
    q = r.graph.quantities
    assert q.dispatch["peaker"] == pytest.approx(50.0) and q.dispatch["nuke"] == pytest.approx(350.0)  # peaker at minimum
    assert q.dispatch["gas"] == pytest.approx(100.0)  # gas at its minimum, the rest on nuclear
    assert r.prices["ont"]["lmp"] == pytest.approx(5.0)  # nuclear is marginal: fixed units cannot set the price


def test_scheduling_and_pricing_runs_are_both_solved_and_only_pass_three_settles(m, table):
    r = run(table, m, supply())
    p3 = r.graph["p3"].result
    assert set(p3.solutions) == {"dam.p3.sched", "dam.p3.pric"} and p3.quantities is p3.solutions["dam.p3.sched"]
    assert set(r.graph["p1"].result.solutions) == {f"dam.p1{s}.{k}" for s in ("", ".ref", ".mit") for k in ("sched", "pric")}
    assert r.graph["p1"].result.publisher("energy") == "dam.p1.mit.pric"


def test_clip_and_resplit_runs_on_the_pass_three_prices(m, table):
    from chatlmp_ieso.rules import penalties

    prob = supply(nuke_mw=100.0, gas_mw=100.0, peak_mw=100.0)  # 900 MW on 300 MW of supply: shortage
    prob.add_offer(Offer("scarce", "ont", Curve.blocks([(2000.0, 2100.0)])))
    r = run(table, m, prob, avg=900.0, peak=900.0)
    assert r.raw["ont"]["energy"] == pytest.approx(2100.0)
    assert r.prices["ont"]["energy"] == pytest.approx(table.value("caps.mmcp", DAY))
    assert r.prices["ont"]["lmp"] == pytest.approx(table.value("caps.mmcp", DAY))
    assert penalties.tables()["sched"].lookup("nisl", None) == "sched.nisl"


def test_reference_levels_and_mitigation_are_assumed_and_hook_in(m, table):
    mitigated = {"gas": Offer("gas", "ont", Curve.blocks([(300.0, 10.0)]), three_part=ThreePart(startup=500.0, min_mw=100.0))}
    r = passes.run_dam(m, table, DAY, supply(), forecast_avg=Demand(fixed={"ont": 500.0}),
                       forecast_peak=Demand(fixed={"ont": 800.0}), mitigated=mitigated)
    assert r.graph["p3"].result.solutions["dam.p3.sched"].problem.offers["gas"].curve == mitigated["gas"].curve
    assert r.graph["p1"].result.solutions["dam.p1.mit.sched"].problem.offers["gas"].curve == mitigated["gas"].curve
    assert r.graph["p1"].result.solutions["dam.p1.sched"].problem.offers["gas"].curve != mitigated["gas"].curve
    assert r.graph["p1"].result.notes["dam.p1.ref.sched"]["reference_levels"] == "none given"


def test_pre_dispatch_honours_the_day_ahead_commitments(m, table):
    from chatlmp_markets.clearing import Demand as D

    da = run(table, m, supply())
    g = passes.graph(m, "rt", table, DAY)
    res = g.solve(supply(), {"forecast_avg": D(fixed={"ont": 500.0})}, prior=da.graph)
    assert res["pd"].commitments["peaker"] == 1  # committed day ahead (Pass.carry_da)
    assert res["rt"].commitments == res["pd"].commitments  # real time keeps PD's


def _with_interties(m, table, *, prior=None, nisl=150.0, nisl_row=True):
    p = Problem()
    p.add_area(AreaSpec("ONT"))
    p.add_node(Node("ont", "ONT", load=500.0))
    p.add_offer(Offer("gen", "ont", Curve.blocks([(1000.0, 40.0)])))
    p.add_bid(Bid("sink", "ont", Curve.blocks([(600.0, 5.0)], side="bid")))
    links = interchange.add_interties(p, m, table, WHEN, "ont", zones=ZONES, prior=prior, hourly=HOURLY, nisl=nisl,
                                      nisl_row=nisl_row)
    p.add_offer(Offer("import_mi", "XASI", Curve.blocks([(400.0, 15.0)])))
    return p, links


def test_interties_join_the_problem_and_the_nisl_prices_into_the_zone(m, table):
    p, links = _with_interties(m, table, prior={"ONT-XASI": 0.0, "ONT-XBSI": 0.0})
    assert links == {"XASI": "ONT-XASI", "XBSI": "ONT-XBSI"}
    assert p.links["ONT-XASI"].limit_ab == 500.0 and p.links["ONT-XASI"].limit_ba == 400.0
    s = p.solve()
    assert s.flows["ONT-XASI"] == pytest.approx(-150.0)  # imports want 400, the NISL holds them to 150 from 0
    sp = intertie_split(s, "ONT-XASI")
    assert sp["zone"] == pytest.approx(sp["internal"] + sp["ext_cong"] + sp["nisl"])
    assert sp["zone"] == pytest.approx(15.0) and sp["nisl"] == pytest.approx(15.0 - s.lmp("ont"))


def test_hour_one_may_disregard_the_nisl_and_later_hours_do_not(m, table):
    assert not interchange.nisl_applies(table, DAY, 1) and interchange.nisl_applies(table, DAY, 2)
    with pytest.raises(interchange.MissingLimit, match="open"):  # with a row built, the open value must be assumed
        _with_interties(m, table, prior=None, nisl=None)
    q = Problem()
    q.add_area(AreaSpec("ONT"))
    q.add_node(Node("ont", "ONT", load=500.0))
    q.add_offer(Offer("gen", "ont", Curve.blocks([(1000.0, 40.0)])))
    interchange.add_interties(q, m, table, WHEN, "ont", zones=ZONES, hourly=HOURLY, nisl_row=False)
    q.add_offer(Offer("import_mi", "XASI", Curve.blocks([(400.0, 15.0)])))
    assert q.solve().flows["ONT-XASI"] == pytest.approx(-400.0)  # no row: only the link limit binds


def test_what_if_day_carries_the_flows_as_the_nisl_prior(m, table):
    seen: list = []

    def hour(he, prior):
        seen.append(prior)
        # hour 1 is free of the NISL (no prior, no row); building one around invented 0 MW flows is refused
        p, _ = _with_interties(m, table, prior=prior, nisl=200.0, nisl_row=prior is not None)
        return p, Demand(), Demand()

    out = passes.run_dam_day(m, table, DAY, hour)
    assert seen[0] is None and seen[1] == dict(out[1].graph.quantities.flows)
    assert out[1].graph.quantities.flows["ONT-XASI"] == pytest.approx(-400.0)  # hour 1 takes the whole import limit
    assert out[2].graph.quantities.flows["ONT-XASI"] == pytest.approx(-400.0)  # and later hours keep it
    assert out[24].prices["ont"]["lmp"] == pytest.approx(40.0)


def test_pd_lookahead_rule(table):
    assert passes.pd_lookahead_hours(table, DAY, 10) == 15  # the rest of the day
    assert passes.pd_lookahead_hours(table, DAY, 21) == 4 + 24  # plus all of the next day


def test_rt_intertie_price_rule():
    assert passes.rt_intertie_lmp(30.0, 2.5) == pytest.approx(32.5)


def test_clip_rule_on_assembled_prices():
    c = passes.clip_node({"energy": 2100.0, "loss": 210.0, "congestion": -90.0, "lmp": 2220.0}, -100.0, 2000.0)
    assert c["energy"] == 2000.0 and c["lmp"] == 2000.0
    assert c["loss"] == pytest.approx(200.0)  # rescaled with the clipped reference price
    assert c["congestion"] == pytest.approx(-200.0)  # keeps its sign, takes the remainder


def test_worked_clip_examples():
    # PRef above the cap, loss rescaled, congestion keeps its sign
    c = clipping.clip(2050.0, 102.5, -200.0, 0.05, -100.0, 2000.0)
    assert (c.pref, c.lmp) == (2000.0, 1952.5) and c.loss == pytest.approx(100.0) and c.congestion == pytest.approx(-147.5)
    # only the LMP is clipped; congestion would change sign, so it is zero and the loss takes the remainder
    c = clipping.clip(1990.0, 30.0, 100.0, 30.0 / 1990.0, -100.0, 2000.0)
    assert (c.pref, c.lmp, c.congestion) == (1990.0, 2000.0, 0.0) and c.loss == pytest.approx(10.0)
    # below the floor: PRef and the LMP clipped, loss rescaled, the remainder positive like the congestion
    c = clipping.clip(-150.0, -15.0, 20.0, 0.1, -100.0, 2000.0)
    assert (c.pref, c.lmp) == (-100.0, -100.0) and c.loss == pytest.approx(-10.0) and c.congestion == pytest.approx(10.0)
    assert c.clipped
    # nothing to clip
    c = clipping.clip(40.0, 2.0, -1.0, 0.05, -100.0, 2000.0)
    assert not c.clipped and c.lmp == pytest.approx(41.0)


@pytest.mark.parametrize("pref,loss,cong", [(2100.0, 210.0, -90.0), (1990.0, 30.0, 100.0), (-150.0, -15.0, 20.0),
                                            (2500.0, 0.0, 0.0), (40.0, 2.0, -1.0), (1500.0, 600.0, 0.0)])
def test_the_rule_agrees_with_the_shared_vectorized_clip(pref, loss, cong):
    from chatlmp_markets.backcast import ieso_clip_resplit

    c = clipping.clip(pref, loss, cong, loss / pref if pref else 0.0, -100.0, 2000.0)
    lmp, p, l2, c2 = ieso_clip_resplit(pref, loss, cong, -100.0, 2000.0)
    assert (float(lmp), float(p), float(l2), float(c2)) == pytest.approx((c.lmp, c.pref, c.loss, c.congestion))
