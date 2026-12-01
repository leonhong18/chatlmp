"""Offer-curve semantics: slope and block curves, vertical jumps, the discretizers, three-part offers,
laminations, and the two-pass cutter against the exact curve prices."""
from __future__ import annotations

import math

import numpy as np
import pytest

from chatlmp_markets.clearing import (AreaSpec, Bid, Curve, CurveError, Cutter, Node, Offer, Problem, SolveOptions,
                                      ThreePart, average_blocks, from_quadratic, steps, uniform)


def test_slope_curve_segments_integrate_to_the_curve_between_the_limits():
    """`Curve.segments` on random slope curves with jumps: the pieces are contiguous from `lo` to `hi`, each starts at
    the curve's own price where it starts, and together they integrate to the curve's area between the limits."""
    rng = np.random.default_rng(1)
    for _ in range(200):
        n = int(rng.integers(2, 7))
        q = np.sort(rng.choice([0, 10, 20, 20, 35, 50, 50, 80], n))  # repeated MW: vertical jumps
        p = np.sort(rng.uniform(-20, 200, n))
        lo, hi = sorted(rng.uniform(q[0], q[-1], 2))
        segs = Curve(tuple(zip(q.tolist(), p.tolist())), "slope").segments(lo, hi)
        assert sum(s.width for s in segs) == pytest.approx(hi - lo, abs=1e-9)
        area = sum(s.width * s.price + 0.5 * s.slope * s.width ** 2 for s in segs)
        xs = np.linspace(lo, hi, 4001)
        want = float(np.trapezoid(np.interp(xs, q, p), xs)) if hi > lo else 0.0
        assert area == pytest.approx(want, rel=1e-3, abs=1e-2)


def test_block_curve_prices_each_block_up_to_its_point():
    c = Curve(((50, 10.0), (50, 99.0), (120, 20.0), (200, 35.0)), "block")
    segs = c.segments(0, 200)
    assert [(s.width, s.price, s.slope) for s in segs] == [(50, 10.0, 0.0), (70, 20.0, 0.0), (80, 35.0, 0.0)]
    assert c.price(50) == 10.0 and c.price(50.001) == 20.0 and c.price(500) == 35.0
    assert c.cost(0, 100) == pytest.approx(50 * 10 + 50 * 20)
    assert Curve.blocks([(50, 10), (70, 20)]).points == ((50, 10), (120, 20))


def test_slope_curve_vertical_jump_and_flat_ends():
    c = Curve(((10, 20.0), (10, 30.0), (30, 50.0)), "slope")
    segs = c.segments(0, 40)
    assert [(s.width, s.price, s.slope) for s in segs] == [(10, 20.0, 0.0), (20, 30.0, 1.0), (10, 50.0, 0.0)]
    assert c.price(10) == 20.0 and c.price(20) == 40.0 and c.price(35) == 50.0
    assert c.cost(0, 30) == pytest.approx(10 * 20 + 20 * 30 + 0.5 * 20 * 20)


def test_curve_order_problems_and_bad_points():
    assert Curve(((0, 10), (10, 5)), side="offer").problems()
    assert not Curve(((0, 50), (10, 20)), side="bid").problems()
    assert Curve(((0, 20), (10, 50)), side="bid").problems()
    with pytest.raises(CurveError):
        Curve(((10, 1), (5, 2)))
    with pytest.raises(CurveError):
        Curve(())
    with pytest.raises(CurveError):
        Curve(((0, math.nan),))
    p = Problem()
    p.add_area("A")
    p.add_node("n", "A")
    with pytest.raises(CurveError):
        p.add_offer(Offer("g", "n", Curve(((0, 10), (10, 5)))))


def test_miso_steps_discretizer_dime_steps_at_most_100():
    c = Curve(((0, 20.0), (100, 25.0)), "slope")
    s = steps(c, 0, 100, dp=0.10)
    assert len(s) == 50 and all(x.slope == 0 for x in s)
    assert s[0].price == pytest.approx(20.05) and s[-1].price == pytest.approx(24.95)
    assert sum(x.width * x.price for x in s) == pytest.approx(c.cost(0, 100))  # cost exact at the end
    wide = Curve(((0, 0.0), (100, 50.0)), "slope")
    assert len(steps(wide, 0, 100, dp=0.10, max_steps=100)) == 100
    blk = Curve(((10, 5.0), (20, 6.0)), "block")
    assert steps(blk, 0, 20) == blk.segments(0, 20)


def test_average_uniform_and_quadratic_discretizers():
    c = Curve(((0, 10.0), (40, 30.0), (100, 30.0)), "slope")
    avg = average_blocks(c, 0, 100)
    assert [(x.width, x.price) for x in avg] == [(40, 20.0), (60, 30.0)]
    u = uniform(c, 0, 40, 4)
    assert [x.price for x in u] == pytest.approx([12.5, 17.5, 22.5, 27.5])
    from chatlmp.model.costs import offer_curves

    w, sl = offer_curves(np.array([20.0]), np.array([0.05]), np.array([10.0]), np.array([110.0]), 4)
    q = from_quadratic(20.0, 0.05, 10.0, 110.0, 4)
    # the core gives each unit's widths per piece (units × pieces); a quadratic's are 4 equal pieces
    assert [x.width for x in q] == pytest.approx(list(w[0]))
    assert list(w[0]) == pytest.approx([25.0] * 4)
    assert [x.price for x in q] == pytest.approx(sl[0])


def one_area(*offers, load=100.0, bids=()):
    p = Problem()
    p.add_area(AreaSpec("A"))
    p.add_node(Node("n", "A", load=load))
    for o in offers:
        p.add_offer(o)
    for b in bids:
        p.add_bid(b)
    return p


@pytest.mark.parametrize("load", [37.3, 88.8, 141.1, 199.9])
def test_two_pass_cutter_prices_within_half_a_cent_of_the_exact_curve(load):
    """Two sloped offers and a sloped bid; the exact price solves Σ supply(π) − demand(π) = load."""
    o1 = Offer("g1", "n", Curve(((0, 10.0), (120, 70.0))))
    o2 = Offer("g2", "n", Curve(((0, 25.0), (150, 55.0))))
    bid = Bid("d", "n", Curve(((0, 90.0), (60, 15.0)), side="bid"))
    s = one_area(o1, o2, load=load, bids=[bid]).solve()
    assert s.ok and "dispatch: fine" in s.info["passes"]

    def net(pi):
        sup = np.clip((pi - 10) / 0.5, 0, 120) + np.clip((pi - 25) / 0.2, 0, 150)
        dem = np.clip((90 - pi) / 1.25, 0, 60)
        return sup - dem - load
    lo, hi = -100.0, 200.0
    for _ in range(200):
        mid = 0.5 * (lo + hi)
        lo, hi = (mid, hi) if net(mid) < 0 else (lo, mid)
    assert s.lam["A"] == pytest.approx(0.5 * (lo + hi), abs=0.005)
    single = one_area(o1, o2, load=load, bids=[bid]).solve(SolveOptions(cutter=Cutter(two_pass=False)))
    # one pass caps each piece at 5,000 steps, so its steps here are up to 1.5 cents: a coarser diagnostic
    assert single.lam["A"] == pytest.approx(0.5 * (lo + hi), abs=0.03)


def test_steep_partial_segment_gets_the_middle_pass():
    o = Offer("g", "n", Curve(((0, 0.0), (10, 4000.0))))  # $400/MW: coarse steps of $40 > window/1.5
    o2 = Offer("h", "n", Curve(((0, 1990.0), (10, 2010.0))))
    s = one_area(o, o2, load=12.0).solve()
    assert "dispatch: middle" in s.info["passes"]
    # exact: 400 x = 1990 + 2 (12 − x) → x = 5.0099, price = 2003.96
    x = (1990 + 24) / 402
    assert s.lam["A"] == pytest.approx(400 * x, abs=0.01)


def test_three_part_offer_mip_commits_and_prices_at_the_fixed_commitment():
    """The MIP dual convention (docs/interfaces.md): fix the integers at the dispatch solution, re-solve as an LP, read the
    duals. A peaker with a high start-up cost runs at its minimum; the LP with its commitment fixed prices energy at
    the marginal block, not at the peaker's average cost."""
    base = Offer("base", "n", Curve.blocks([(80, 20.0), (40, 60.0)]))
    peaker = Offer("pk", "n", Curve.blocks([(30, 40.0)], start=20), max_mw=50,
                   three_part=ThreePart(startup=300.0, no_load=50.0, min_mw=20, min_energy=20 * 45.0))
    s = one_area(base, peaker, load=110.0).solve()
    assert s.commitment["pk"] == 1
    assert s.dispatch["pk"] == pytest.approx(30.0) and s.dispatch["base"] == pytest.approx(80.0)
    assert s.lam["A"] == pytest.approx(40.0)  # the peaker's 40 $/MWh block above its minimum is marginal
    assert s.objective == pytest.approx(80 * 20 + 300 + 50 + 900 + 10 * 40)  # < 80·20 + 30·60 without it
    assert s.info["mip_objective"] == pytest.approx(s.objective)
    # off: too expensive to start for a small need; the expensive block is marginal
    s2 = one_area(base, peaker, load=85.0).solve()
    assert s2.commitment["pk"] == 0 and s2.lam["A"] == pytest.approx(60.0)
    # committed by status, start-up not paid when initially on
    on = Offer("pk", "n", Curve.blocks([(30, 40.0)], start=20), max_mw=50,
               three_part=ThreePart(300.0, 50.0, 20, 900.0, status="on", initially_on=True))
    s3 = one_area(base, on, load=85.0).solve()
    assert s3.commitment["pk"] == 1 and s3.dispatch["pk"] == pytest.approx(20.0)
    assert s3.lam["A"] == pytest.approx(20.0)
    assert "dispatch: coarse" in s3.info["passes"] and not any("MIP" in x for x in s3.info["passes"])


def test_lamination_that_cannot_set_price_is_held_in_the_pricing_run():
    """IESO Market Rules App. 7.5 §9.8: a hydro minimum-output lamination cannot set price. In the scheduling run it is marginal; the
    pricing run holds it at its schedule, so the next block sets the price."""
    hydro = Offer("hydro", "n", Curve(((40, 30.0), (100, 38.0)), "block", eligibility=("no", "yes")))
    thermal = Offer("th", "n", Curve.blocks([(200, 45.0)]))
    p = one_area(hydro, thermal, load=25.0)
    s = p.solve()
    assert s.info["pricing_run"] and s.info["incremental_pricing"]
    assert s.dispatch["hydro"] == pytest.approx(25.0)
    assert s.lam["A"] == pytest.approx(38.0)  # the next eligible offer up: the hydro's own second lamination
    s_all = p.solve(SolveOptions(apply_eligibility=False))
    assert s_all.lam["A"] == pytest.approx(30.0) and not s_all.info["pricing_run"]
    thermal_only = one_area(Offer("hydro", "n", Curve(((40, 30.0),), "block", eligibility=("no",))), thermal,
                            load=25.0).solve()
    assert thermal_only.lam["A"] == pytest.approx(45.0)


def test_lamination_up_to_schedule_sets_price_only_downward():
    """An energy-limited resource with a binding daily limit sets price only on MW up to its schedule."""
    elr = Offer("elr", "n", Curve.blocks([(50, 35.0)], eligibility=["up_to_schedule"]), max_mw=50)
    th = Offer("th", "n", Curve.blocks([(200, 45.0)]))
    p = one_area(elr, th, load=30.0)
    s = p.solve()
    # it can still be marginal downward: an extra MW of load cannot come from it, a MW less can
    assert s.dispatch["elr"] == pytest.approx(30.0)
    assert s.lam["A"] in (pytest.approx(35.0), pytest.approx(45.0))
    assert s.info["pricing_run"]


def test_bid_minimum_and_offer_minimum_are_fixed_and_costed():
    o = Offer("g", "n", Curve.blocks([(100, 20.0)]), min_mw=30)
    b = Bid("d", "n", Curve.blocks([(50, 100.0)], side="bid"), min_mw=10)
    s = one_area(o, load=40.0, bids=[b]).solve()
    assert s.dispatch["g"] == pytest.approx(90.0)
    assert s.bids["d"] == pytest.approx(50.0)
    assert s.objective == pytest.approx(90 * 20 - 50 * 100)


def test_bid_lamination_eligibility_triggers_the_pricing_run():
    """A dispatchable load's lamination that cannot set price is held like an offer's."""
    bid = Bid("dl", "n", Curve(((30, 70.0),), "block", side="bid", eligibility=("no",)))
    th = Offer("th", "n", Curve.blocks([(50, 20.0), (200, 80.0)]))
    s = one_area(th, load=40.0, bids=[bid]).solve()
    assert s.info["pricing_run"] and s.bids["dl"] == pytest.approx(10.0)
    assert s.lam["A"] == pytest.approx(80.0)  # the held bid cannot set 70; the next offer up does
    free = one_area(th, load=40.0, bids=[Bid("dl", "n", Curve(((30, 70.0),), "block", side="bid"))]).solve()
    assert free.lam["A"] == pytest.approx(70.0)
