"""The look-ahead gates (`clearing/lookahead.py` states the price definition).

- A ramp toy matched against an exhaustive optimum of the same horizon: dispatch and binding-interval prices.
- A storage toy whose state-of-charge shadow value shows in the binding-interval price.
- A rolling horizon whose carried state is right across runs.
- A one-interval horizon reproduces the clearing core's prices exactly.
"""
from __future__ import annotations

import math
import random
from datetime import datetime, timedelta, timezone

import pytest

from chatlmp_markets.clearing import (AreaSpec, Bid, ClearingError, Curve, DemandCurve, LinkSpec, Lookahead,
                                      LookaheadError, Node, Offer, PenaltyRule, PenaltyTable, Problem, Ramp,
                                      Relaxation, ReserveOffer, ReserveRequirement, Row, SolveOptions, State, Storage,
                                      Terminal, ThreePart, WindowPlan, assemble, identity_residual, plan, roll,
                                      solve_chain, stages, step_minutes)
from chatlmp_markets.clearing.runs import Chain
from chatlmp_markets.model import Horizon, ModelError, Pass, PenaltyClass, ProcessClock, Product, Run
from fixtures.lookahead_toys import INF, Case, Unit, brute, brute_price, lookahead

LMP_TOL = 1e-6


# ---- the ramp gate: an exhaustive optimum of the same horizon -------------------------------------------------------
def check_against_brute(case: Case) -> None:
    b = brute(case)
    assert math.isfinite(b.objective)
    s = lookahead(case).solve()
    assert s.ok
    assert s.objective == pytest.approx(b.objective, abs=1e-6)
    if b.unique:  # the optimum is one point: the dispatch is that point
        for t, want in enumerate(b.dispatch):
            assert s.steps[t].dispatch == pytest.approx({k: float(v) for k, v in want.items()}, abs=1e-6)
    for t in range(len(case.loads)):  # every free resource's price identity, term by term
        assert all(abs(x.residual) < LMP_TOL for x in s.setters(t)), f"interval {t}"
    left, right = brute_price(case)
    lmp = s.binding.lmp("n")
    if abs(right - left) < 1e-7:  # a unique dual: the price is the derivative
        assert lmp == pytest.approx(left, abs=LMP_TOL)
    else:  # a kink: any dual lies between the derivatives
        assert left - LMP_TOL <= lmp <= right + LMP_TOL


PRE_RAMP = Case(a=Unit(((30, 20.0),)), b=Unit(((100, 30.0),), up=1.0, down=1.0, prior=30), c=Unit(((200, 36.0),)),
                loads=(30, 100), minutes=(5, 15))
DOWN_RAMP = Case(a=Unit(((30, 30.0),)), b=Unit(((60, 20.0),), up=1.0, down=1.0, prior=25), c=Unit(((5, 999.0),)),
                 loads=(50, 10), minutes=(5, 15))


def test_a_future_ramp_shows_in_the_binding_price():
    """B is slow and interior at interval 0: one more MW of load there lets it stand one MW higher at interval 1, where
    it displaces C at $36. LMP_0 = $30 − ($36 − $30)·h1/h0 = $12, below every offer in the interval."""
    check_against_brute(PRE_RAMP)
    s = lookahead(PRE_RAMP).solve()
    assert s.binding.lmp("n") == pytest.approx(12.0, abs=LMP_TOL)
    assert s.steps[1].lmp("n") == pytest.approx(36.0, abs=LMP_TOL)
    assert s.ramp_mu[("offer:b", 1)] == pytest.approx(6.0, abs=LMP_TOL)
    # how the price is derived: B's offer plus the rent of the ramp row into the next, longer interval
    rent = s.rent("b")
    assert rent[("ramp", "offer:b", 1)] == pytest.approx(-6.0 * 3, abs=LMP_TOL)
    b = next(x for x in s.setters(0) if x.resource == "b")
    assert b.price == pytest.approx(30.0)
    assert b.residual == pytest.approx(0.0, abs=LMP_TOL)


def test_a_binding_down_ramp_raises_the_binding_price():
    """B is cheap and slow going down: it cannot run higher now because of how little load there is next, so the
    interval's price is the dearer A's, $30, and B collects the difference as rent from its down-ramp."""
    check_against_brute(DOWN_RAMP)
    s = lookahead(DOWN_RAMP).solve()
    assert s.binding.dispatch["b"] == pytest.approx(25.0, abs=1e-6)
    assert s.binding.lmp("n") == pytest.approx(30.0, abs=LMP_TOL)
    assert s.ramp_mu[("offer:b", 1)] < -1e-6  # the down limit binds into interval 1
    by = {x.resource: x for x in s.setters(0)}
    assert by["a"].rent == {}  # A has no cross-interval row: it sets the price as in a single interval
    assert by["b"].price == pytest.approx(20.0)
    assert sum(by["b"].rent.values()) == pytest.approx(10.0, abs=LMP_TOL)
    assert by["b"].residual == pytest.approx(0.0, abs=LMP_TOL)
    assert s.steps[1].lmp("n") == pytest.approx(20.0 + s.ramp_mu[("offer:b", 1)], abs=LMP_TOL)


@pytest.mark.parametrize("seed", range(12))
def test_random_horizons_match_the_exhaustive_optimum(seed):
    r = random.Random(seed)
    minutes = tuple(r.choice([5, 5, 10, 15]) for _ in range(r.randint(2, 3)))
    unit = lambda slow: Unit(tuple((r.randint(5, 15), float(r.randint(5, 90))) for _ in range(r.randint(1, 3))),
                             up=r.randint(1, 3) if slow else INF, down=r.randint(1, 3) if slow else INF,
                             prior=r.randint(0, 15) if slow else None)
    a, b = unit(True), unit(True)
    a = Unit(tuple(sorted(a.blocks, key=lambda x: x[1])), a.up, a.down, a.prior)
    b = Unit(tuple(sorted(b.blocks, key=lambda x: x[1])), b.up, b.down, b.prior)
    c = Unit(((200, float(r.randint(91, 150))),))
    loads = tuple(r.randint(10, 50) for _ in minutes)
    case = Case(a, b, c, loads, minutes)
    if not math.isfinite(brute(case).objective):
        pytest.skip("the drawn case has no feasible dispatch")
    check_against_brute(case)


def test_unequal_intervals_ramp_by_their_own_length():
    p = [Problem(hours=5 / 60), Problem(hours=15 / 60)]
    for q, load in zip(p, (10.0, 30.0)):
        q.add_area("A")
        q.add_node(Node("n", "A", load=load))
        q.add_offer(Offer("g", "n", Curve.blocks([(100, 10.0)])))
    # up 1 MW/min: from 5 MW to 10 in the first 5 minutes, then to 25 by the end of the next 15: 5 MW short at $9,000
    p[0].add_offer(Offer("s", "n", Curve.blocks([(100, 9000.0)])))
    p[1].add_offer(Offer("s", "n", Curve.blocks([(100, 9000.0)])))
    s = Lookahead(p, ramps=[Ramp("g", up=1.0)], initial=State(dispatch={"g": 5.0})).solve()
    assert s.binding.dispatch["g"] == pytest.approx(10.0)
    assert s.steps[1].dispatch["g"] == pytest.approx(25.0)
    assert s.steps[1].dispatch["s"] == pytest.approx(5.0)
    assert s.objective == pytest.approx(9000.0 * 5.0 / 4 + 10.0 * 10.0 / 12 + 10.0 * 25.0 / 4)


def test_a_sloped_offer_prices_through_the_cut():
    """The two-pass cutter runs over the horizon: a sloped offer's price reads its curve at its dispatch. g's ramp pins
    it at 50 MW in interval 1, so h takes the remaining 40 MW on its slope 10 + 0.5·MW: LMP = $30 (the cut's fine step
    is $0.01)."""
    steps = []
    for load in (30.0, 90.0):
        p = Problem(hours=1.0)
        p.add_area("A")
        p.add_node(Node("n", "A", load=load))
        p.add_offer(Offer("g", "n", Curve.blocks([(200, 8.0)])))
        p.add_offer(Offer("h", "n", Curve(((0, 10.0), (200, 110.0)))))
        steps.append(p)
    s = Lookahead(steps, ramps=[Ramp("g", up=20 / 60)], initial=State(dispatch={"g": 30.0})).solve()
    assert s.steps[1].dispatch["g"] == pytest.approx(50.0, abs=1e-6)
    assert s.steps[1].dispatch["h"] == pytest.approx(40.0, abs=1e-6)
    assert s.steps[1].lmp("n") == pytest.approx(30.0, abs=0.02)
    assert any(x.resource == "h" and abs(x.residual) < 0.02 for x in s.setters(1))


def test_commitment_status_breaks_the_ramp_chain():
    """A start is not a ramp: no ramp row joins an interval with the unit off to the next."""
    def step(status, load):
        p = Problem(hours=5 / 60)
        p.add_area("A")
        p.add_node(Node("n", "A", load=load))
        p.add_offer(Offer("g", "n", Curve.blocks([(50, 10.0)]), three_part=ThreePart(min_mw=20.0, min_energy=200.0,
                                                                                      status=status)))
        p.add_offer(Offer("f", "n", Curve.blocks([(200, 90.0)])))
        return p

    s = Lookahead([step("off", 15.0), step("on", 60.0)], ramps=[Ramp("g", up=0.1)],
                  initial=State(dispatch={"g": 0.0}, commitment={"g": 0})).solve()
    assert s.ok and s.steps[1].dispatch["g"] > 20.0 - 1e-6
    assert ("offer:g", 0) not in s.ramp_mu and ("offer:g", 1) not in s.ramp_mu


def test_soft_ramps_are_priced_and_flagged():
    p = Problem(hours=1.0)
    p.add_area("A")
    p.add_node(Node("n", "A", load=20.0))
    p.add_offer(Offer("g", "n", Curve.blocks([(100, 10.0)])))
    s = Lookahead([p], ramps=[Ramp("g", up=0.1, penalty=500.0)], initial=State(dispatch={"g": 0.0})).solve()
    # 6 MW of ramp available in 60 minutes, 14 MW over: the ramp row prices at its penalty, and its dual is flagged
    assert s.binding.dispatch["g"] == pytest.approx(20.0)
    assert s.ramp_slack[("offer:g", 0)] == pytest.approx(14.0)
    assert s.ramp_mu[("offer:g", 0)] == pytest.approx(500.0)
    assert s.penalty_priced[("ramp", "offer:g", 0)] is True
    assert s.binding.lmp("n") == pytest.approx(510.0)
    assert s.objective == pytest.approx(10.0 * 20.0 + 500.0 * 14.0)


def test_hard_ramps_infeasible_and_failed_solution_reads_cleanly():
    p = Problem(hours=1.0)
    p.add_area("A")
    p.add_node(Node("n", "A", load=20.0))
    p.add_offer(Offer("g", "n", Curve.blocks([(100, 10.0)])))
    s = Lookahead([p], ramps=[Ramp("g", up=0.1)], initial=State(dispatch={"g": 0.0})).solve()
    assert not s.ok and s.binding.status == s.status


# ---- the storage gate ----------------------------------------------------------------------------------------------
def battery_steps(load0=110.0, load1=130.0, energy=30.0, eta=1.0, hours=(1.0, 1.0)):
    """Interval 0's only flexible MW is the battery, at $5. Interval 1 has a $70 unit. Every MWh used now is one less
    against the $70 unit next interval: the battery's stored energy, not its offer, sets the first interval's price."""
    steps = []
    for t, (load, h) in enumerate(zip((load0, load1), hours)):
        p = Problem(hours=h)
        p.add_area("A")
        p.add_node(Node("n", "A", load=load))
        p.add_offer(Offer("g1", "n", Curve.blocks([(100, 20.0)])))
        p.add_offer(Offer("bat:d", "n", Curve.blocks([(40, 5.0)])))
        if t == 1:
            p.add_offer(Offer("g2", "n", Curve.blocks([(100, 70.0)])))
        steps.append(p)
    return Lookahead(steps, storage=[Storage("bat", 0.0, 100.0, discharge="bat:d", eta_discharge=eta)],
                     initial=State(soc={"bat": energy}))


def test_the_state_of_charge_value_shows_in_the_binding_price():
    s = battery_steps().solve()
    assert s.ok
    # the battery must cover 10 MW now, is left with 20 MWh and covers 20 of the 30 MW next interval
    assert s.binding.dispatch["bat:d"] == pytest.approx(10.0)
    assert s.steps[1].dispatch["g2"] == pytest.approx(10.0)
    assert s.soc[("bat", 0)] == pytest.approx(20.0)
    assert s.soc[("bat", 1)] == pytest.approx(0.0)
    # the shadow value is $65/MWh ($70 less the $5 offer) and it sets the binding price, far above any offer now
    assert s.soc_value[("bat", 0)] == pytest.approx(65.0)
    assert s.binding.lmp("n") == pytest.approx(70.0)
    assert s.prices()["n"]["energy"] == pytest.approx(70.0)
    d = next(x for x in s.setters(0) if x.resource == "bat:d")
    assert d.price == pytest.approx(5.0) and d.rent == {("soc", "bat", 0): pytest.approx(65.0)}
    assert d.residual == pytest.approx(0.0, abs=LMP_TOL)
    # a finite difference of the optimum confirms the dual: value of 1 MWh more in store, and of 1 MW more load
    up = battery_steps(energy=31.0).solve()
    assert s.objective - up.objective == pytest.approx(65.0, abs=1e-6)
    more = battery_steps(load0=111.0).solve()
    assert more.objective - s.objective == pytest.approx(70.0, abs=1e-6)


@pytest.mark.parametrize("eta", [1.0, 0.9])
@pytest.mark.parametrize("hours", [(1.0, 1.0), (0.25, 1.0)])
def test_the_shadow_value_scales_with_discharge_efficiency(eta, hours):
    s = battery_steps(eta=eta, hours=hours).solve()
    assert s.ok
    want_lmp = 70.0  # the future $70 is what the first interval's energy is worth
    assert s.binding.lmp("n") == pytest.approx(want_lmp, abs=1e-6)
    v = (70.0 - 5.0) * eta
    assert s.soc_value[("bat", 0)] == pytest.approx(v, abs=1e-6)
    assert next(x for x in s.setters(0) if x.resource == "bat:d").residual == pytest.approx(0.0, abs=1e-6)


def test_a_charge_bid_sets_the_binding_price_through_the_state_of_charge():
    """A charging battery's marginal value: bid + η_c·v. Energy is $40 now and $70 next, and the store is worth more at
    the end than either price nets: it charges now, up to its energy limit, inside its charge bid's block."""
    steps = []
    for t, (load, price) in enumerate(((50.0, 40.0), (10.0, 70.0))):
        p = Problem(hours=1.0)
        p.add_area("A")
        p.add_node(Node("n", "A", load=load))
        p.add_offer(Offer("g", "n", Curve.blocks([(200, price)])))
        p.add_offer(Offer("bat:d", "n", Curve.blocks([(40, 1.0)])))
        p.add_bid(Bid("bat:c", "n", Curve.blocks([(30, 2.0)], side="bid")))
        steps.append(p)
    s = Lookahead(steps, storage=[Storage("bat", 0.0, 20.0, "bat:d", "bat:c", eta_charge=0.8)],
                  initial=State(soc={"bat": 0.0}), terminal=[Terminal("bat", value=75.0)]).solve()
    assert s.ok
    assert s.binding.bids["bat:c"] == pytest.approx(25.0, abs=1e-6) and s.steps[1].bids["bat:c"] == pytest.approx(0.0, abs=1e-6)
    assert s.soc_value[("bat", 0)] == pytest.approx(47.5, abs=1e-6)
    c = next(x for x in s.setters(0) if x.resource == "bat:c")
    assert c.price == pytest.approx(2.0) and c.lmp == pytest.approx(40.0, abs=1e-6)
    assert c.residual == pytest.approx(0.0, abs=1e-6)
    assert c.rent == {("soc", "bat", 0): pytest.approx(0.8 * s.soc_value[("bat", 0)], abs=1e-6)}


def test_fixed_minimums_count_in_the_state_of_charge_at_their_efficiency():
    """A discharge offer's fixed minimum and a charge bid's fixed minimum move the store as any MW does: −d·h/η_d and
    +η_c·c·h, with no column carrying them."""
    p = Problem(hours=0.5)
    p.add_area("A")
    p.add_node(Node("n", "A", load=30.0))
    p.add_offer(Offer("g", "n", Curve.blocks([(100, 20.0)])))
    p.add_offer(Offer("bat:d", "n", Curve.blocks([(10, 1.0), (10, 90.0)]), min_mw=10.0))
    p.add_bid(Bid("bat:c", "n", Curve.blocks([(5, 99.0), (20, 1.0)], side="bid"), min_mw=5.0))
    s = Lookahead([p], storage=[Storage("bat", 0.0, 200.0, "bat:d", "bat:c", eta_charge=0.8, eta_discharge=0.5,
                                        exclusive=False)], initial=State(soc={"bat": 100.0})).solve()
    assert s.ok and s.binding.dispatch["bat:d"] == pytest.approx(10.0) and s.binding.bids["bat:c"] == pytest.approx(5.0)
    assert s.soc[("bat", 0)] == pytest.approx(100.0 + 0.8 * 5.0 * 0.5 - 10.0 * 0.5 / 0.5, abs=1e-6)


def test_held_laminations_are_not_setters():
    """A lamination the pricing run holds is not free to move, so it is no setter; the next eligible offer up is."""
    p = Problem(hours=1.0)
    p.add_area("A")
    p.add_node(Node("n", "A", load=170.0))
    p.add_offer(Offer("g", "n", Curve.blocks([(100, 20.0), (100, 60.0)], eligibility=("yes", "no"))))
    p.add_offer(Offer("h", "n", Curve.blocks([(50, 40.0)])))
    p.add_offer(Offer("k", "n", Curve.blocks([(200, 80.0)])))
    s = Lookahead([p]).solve(SolveOptions())
    assert s.info["pricing_run"] and s.binding.lmp("n") == pytest.approx(80.0, abs=1e-6)
    assert [x.resource for x in s.setters(0)] == ["k"]


def test_exclusive_storage_refuses_the_lp_trick():
    """At a negative price a lossy storage could charge and discharge at once and waste energy; the binary forbids it,
    and prices are the fixed-integer LP's."""
    def steps(exclusive):
        out = []
        for load in (10.0, 10.0):
            p = Problem(hours=1.0)
            p.add_area("A")
            p.add_node(Node("n", "A", load=load))
            p.add_offer(Offer("g", "n", Curve.blocks([(100, -50.0)])))
            p.add_offer(Offer("bat:d", "n", Curve.blocks([(50, -60.0)])))
            p.add_bid(Bid("bat:c", "n", Curve.blocks([(50, -30.0)], side="bid")))
            out.append(p)
        return Lookahead(out, storage=[Storage("bat", 0.0, 500.0, "bat:d", "bat:c", eta_charge=0.5, eta_discharge=0.5,
                                               exclusive=exclusive)], initial=State(soc={"bat": 100.0}))

    both = steps(False).solve()
    assert both.ok and both.binding.dispatch["bat:d"] > 1 and both.binding.bids["bat:c"] > 1
    excl = steps("auto").solve()
    assert excl.ok and excl.info["storage_exclusive"]
    for t, s in enumerate(excl.steps):
        assert min(s.dispatch["bat:d"], s.bids["bat:c"]) < 1e-6, f"interval {t} charges and discharges at once"
    assert excl.objective >= both.objective - 1e-6  # the LP trick is the relaxation


# ---- terminal conditions --------------------------------------------------------------------------------------------
def test_terminal_conditions_on_a_storage():
    base = battery_steps
    free = base().solve()
    assert free.soc[("bat", 1)] == pytest.approx(0.0)
    held = battery_steps()
    held.terminal = (Terminal("bat", lo=15.0),)
    s = held.solve()
    assert s.soc[("bat", 1)] == pytest.approx(15.0, abs=1e-6)
    assert s.steps[1].dispatch["g2"] == pytest.approx(25.0, abs=1e-6)
    # the end-of-horizon energy has a value of its own: above $70 the battery should save its energy, below it spends it
    worth = battery_steps(energy=30.0)
    worth.terminal = (Terminal("bat", value=80.0),)
    s = worth.solve()
    assert s.soc[("bat", 1)] == pytest.approx(20.0, abs=1e-6)  # what is left once interval 0's 10 MW is covered
    assert s.steps[1].dispatch["g2"] == pytest.approx(30.0, abs=1e-6)
    assert s.objective == pytest.approx(20.0 * 100 + 5.0 * 10 + 20.0 * 100 + 70.0 * 30 - 80.0 * 20, abs=1e-6)
    soft = battery_steps()
    soft.terminal = (Terminal("bat", lo=35.0, penalty=500.0),)
    s = soft.solve()
    assert s.ok and s.terminal_mu["storage:bat"] == pytest.approx(-500.0, abs=1e-6)  # the lower side binds
    assert s.penalty_priced[("terminal", "storage:bat")] is True


def test_terminal_condition_on_a_dispatch():
    steps = []
    for load in (10.0, 40.0):
        p = Problem(hours=1.0)
        p.add_area("A")
        p.add_node(Node("n", "A", load=load))
        p.add_offer(Offer("g", "n", Curve.blocks([(100, 10.0)])))
        p.add_offer(Offer("h", "n", Curve.blocks([(100, 90.0)])))
        steps.append(p)
    s = Lookahead(steps, terminal=[Terminal("g", hi=25.0, kind="offer")]).solve()
    assert s.steps[1].dispatch["g"] == pytest.approx(25.0)
    assert s.steps[1].lmp("n") == pytest.approx(90.0)
    assert s.terminal_mu["offer:g"] == pytest.approx(80.0, abs=1e-6)
    assert s.rent("g", 1)[("terminal", "offer:g", 1)] == pytest.approx(80.0, abs=1e-6)


# ---- the single-interval gate: the clearing core's prices, exactly -------------------------------------------------
def network() -> tuple[Problem, SolveOptions]:
    p = Problem(hours=5 / 60)
    p.add_area("E")
    p.add_area("W")
    p.add_node(Node("e1", "E", loss=0.02, load=300.0))
    p.add_node(Node("e2", "E", loss=-0.01, load=50.0))
    p.add_node(Node("w1", "W", load=120.0))
    p.add_offer(Offer("c1", "e1", Curve(((0, 18.0), (400, 31.0)))))
    p.add_offer(Offer("c2", "e2", Curve.blocks([(100, 12.0), (100, 44.0)])))
    p.add_offer(Offer("w", "w1", Curve.blocks([(80, 25.0), (200, 60.0)])))
    p.add_link(LinkSpec("dc", "dc", "E", "W", 200, 150, loss=((0, 0), (100, 2), (200, 7)), at_a="e2", at_b="w1"))
    p.add_row(Row("line", {"e1": 0.5, "e2": -0.2}, 90.0, cls="base", kv=345))
    p.add_row(Row("tie", {"e2": 0.3}, 40.0, links={"dc": 0.4}, kind="aggregate", cls="inj", component="congestion"))
    return p, SolveOptions(penalties=PenaltyTable("t", (PenaltyRule("*", "*", "pen"),)),
                           classes=[PenaltyClass("pen", ((0, 2000.0),), "margin_mw")])


def three_part() -> tuple[Problem, SolveOptions]:
    p = Problem(hours=1.0)
    p.add_area("A")
    p.add_node(Node("n", "A", load=120.0))
    p.add_offer(Offer("base", "n", Curve.blocks([(80, 20.0)])))
    p.add_offer(Offer("big", "n", Curve.blocks([(100, 35.0)]), three_part=ThreePart(startup=300.0, no_load=50.0,
                                                                                   min_mw=30.0)))
    p.add_offer(Offer("peak", "n", Curve.blocks([(100, 90.0)])))
    return p, SolveOptions()


def reserves() -> tuple[Problem, SolveOptions]:
    p = Problem(hours=5 / 60)
    p.add_area("A")
    p.add_node(Node("n", "A", load=100.0))
    p.add_product(Product("spin", "up", 10.0, True, False))
    p.add_offer(Offer("g1", "n", Curve.blocks([(90, 25.0)])))
    p.add_offer(Offer("g2", "n", Curve.blocks([(90, 40.0)])))
    p.add_reserve_offer(ReserveOffer("g1", "spin", mw=30.0, price=3.0))
    p.add_reserve_offer(ReserveOffer("g2", "spin", mw=30.0, price=1.0))
    p.add_requirement(ReserveRequirement("r", {"spin"}, "min", 20.0, DemandCurve(((math.inf, 2500.0),))))
    return p, SolveOptions()


def laminated() -> tuple[Problem, SolveOptions]:
    p = Problem(hours=1.0)
    p.add_area("A")
    p.add_node(Node("n", "A", load=80.0))
    p.add_offer(Offer("g", "n", Curve.blocks([(100, 20.0), (100, 60.0)], eligibility=("yes", "no"))))
    p.add_offer(Offer("h", "n", Curve.blocks([(50, 40.0)])))
    p.add_bid(Bid("d", "n", Curve.blocks([(30, 55.0)], side="bid")))
    return p, SolveOptions()


@pytest.mark.parametrize("build", [network, three_part, reserves, laminated], ids=lambda f: f.__name__)
def test_one_interval_reproduces_the_core_exactly(build):
    p, opts = build()
    one = p.solve(opts)
    assert one.ok
    h = Lookahead([p.copy()]).solve(opts)
    assert h.ok
    b = h.binding
    for attr in ("lam", "mu", "eta", "link_mu", "node_price", "sigma", "dispatch", "bids", "flows", "commitment", "injection",
                 "shortage", "violation"):
        got, want = getattr(b, attr), getattr(one, attr)
        assert got.keys() == want.keys(), attr
        for k in want:
            assert got[k] == pytest.approx(want[k], abs=1e-9), f"{attr}[{k}]"
    assert b.objective == pytest.approx(one.objective, abs=1e-9)
    assert b.penalty_priced == one.penalty_priced
    got, want = assemble(b), assemble(one)
    assert got.keys() == want.keys()
    for n in want:
        assert got[n] == pytest.approx(want[n], abs=1e-9), n
    assert h.objective == pytest.approx(one.objective, abs=1e-9)
    assert b.commitment_level == one.commitment_level
    assert (one.info["pricing_run"], one.info["exclusive_links"]) == (b.info["pricing_run"], b.info["exclusive_links"])


def test_one_interval_pricing_run_on_a_source_matches_the_core():
    p, opts = laminated()
    disp_opts = SolveOptions(apply_eligibility=False)
    d = p.solve(disp_opts)
    src = p.copy().solve(opts, source=d)
    horizon = Lookahead([p.copy()])
    hsrc = horizon.solve(disp_opts)
    run = horizon.copy().solve(opts, source=hsrc)
    assert run.ok and run.binding.info["priced_on_source"]
    assert run.binding.lmp("n") == pytest.approx(src.lmp("n"), abs=1e-9)


# ---- the rolling gate ----------------------------------------------------------------------------------------------
LOADS = (40.0, 55.0, 60.0, 80.0, 50.0, 30.0)
PLAN_MIN = 5


def rolling_step(load: float, minutes: float = PLAN_MIN) -> Problem:
    p = Problem(hours=minutes / 60)
    p.add_area("A")
    p.add_node(Node("n", "A", load=load))
    p.add_offer(Offer("slow", "n", Curve.blocks([(100, 20.0)])))
    p.add_offer(Offer("peak", "n", Curve.blocks([(100, 70.0)])))
    p.add_offer(Offer("b:d", "n", Curve.blocks([(30, 5.0)])))
    p.add_bid(Bid("b:c", "n", Curve.blocks([(30, 4.0)], side="bid")))
    return p


RAMPS = [Ramp("slow", up=3.0)]
STORE = [Storage("b", 0.0, 30.0, "b:d", "b:c", eta_charge=0.9, eta_discharge=0.95)]
START = State(dispatch={"slow": 30.0}, soc={"b": 15.0})


def windows(horizon: int):
    def window(k: int, state: State, intervals):
        return Lookahead([rolling_step(LOADS[k + t]) for t in range(min(horizon, len(LOADS) - k))],
                         ramps=RAMPS, storage=STORE, initial=state)
    return window


def test_rolling_carries_dispatch_and_state_of_charge_forward():
    res = roll(windows(3), len(LOADS), START)
    assert res.ok and len(res) == len(LOADS)
    h = PLAN_MIN / 60
    soc, slow = 15.0, 30.0
    for k, run in enumerate(res.runs):
        assert run.state_in.soc["b"] == pytest.approx(soc, abs=1e-6), f"run {k} started from the wrong energy"
        assert run.state_in.dispatch["slow"] == pytest.approx(slow, abs=1e-6)
        s = run.solution.binding
        assert abs(s.dispatch["slow"] - slow) <= 3.0 * PLAN_MIN + 1e-6, "a ramp was broken across runs"
        soc += 0.9 * h * s.bids["b:c"] - h * s.dispatch["b:d"] / 0.95
        assert run.solution.soc[("b", 0)] == pytest.approx(soc, abs=1e-6)
        slow = s.dispatch["slow"]
        assert run.state_out.dispatch["slow"] == pytest.approx(slow, abs=1e-6)
        assert run.state_out.soc["b"] == pytest.approx(soc, abs=1e-6)
    assert all(0.0 - 1e-6 <= r.solution.soc[("b", 0)] <= 30.0 + 1e-6 for r in res.runs)


def test_rolling_over_the_whole_remaining_horizon_equals_one_shot():
    """With perfect foresight of the end, each run sees the rest of the horizon: the binding path is the one-shot
    optimum (Bellman's principle), so rolling reproduces it, dispatch and cost."""
    one = Lookahead([rolling_step(x) for x in LOADS], ramps=RAMPS, storage=STORE, initial=START).solve()
    res = roll(windows(len(LOADS)), len(LOADS), START)
    assert res.ok
    for t, b in enumerate(res.binding):
        for key in ("slow", "peak"):
            assert b.dispatch[key] == pytest.approx(one.steps[t].dispatch[key], abs=1e-6)
    assert sum(b.objective for b in res.binding) == pytest.approx(one.objective, abs=1e-6)


def test_advisory_intervals_do_not_bind_the_next_run():
    """Run 0 plans for interval 1's advisory load; run 1 sees a different load there and clears it."""
    def window(k, state, ivs):
        loads = [(40.0, 90.0), (20.0, 10.0)][k]
        return Lookahead([rolling_step(x) for x in loads], ramps=RAMPS, storage=STORE, initial=state)
    res = roll(window, 2, START)
    assert res.ok and res.runs[1].solution.binding.lmp("n") <= 70.0 + 1e-6
    assert res.runs[1].state_in.dispatch["slow"] == pytest.approx(res.runs[0].solution.binding.dispatch["slow"], abs=1e-6)


def test_a_window_must_match_its_plan():
    pl = WindowPlan("rtd", (5.0, 15.0), 5.0)
    first = datetime(2026, 7, 1, 12, 5, tzinfo=timezone.utc)
    with pytest.raises(LookaheadError, match="plan"):
        roll(lambda k, st, iv: Lookahead([rolling_step(20.0), rolling_step(20.0)], ramps=RAMPS, storage=STORE), 1, START,
             plan=pl, first_end=first)


def test_rolling_with_a_plan_hands_each_window_its_intervals():
    pl = WindowPlan("rtd", (5.0, 5.0, 15.0), 5.0)
    first = datetime(2026, 7, 1, 12, 5, tzinfo=timezone.utc)
    seen = []

    def window(k, state, ivs):
        seen.append(ivs)
        return Lookahead([rolling_step(20.0, m) for m in pl.minutes], ramps=RAMPS, storage=STORE, initial=state)

    res = roll(window, 3, START, plan=pl, first_end=first)
    assert res.ok
    assert [iv.end for iv in seen[1]] == [first + timedelta(minutes=5), first + timedelta(minutes=10),
                                          first + timedelta(minutes=25)]
    assert [iv.seconds for iv in seen[2]] == [300, 300, 900]


# ---- market interval structures, as data -----------------------------------------------------------------------------
VALUES = {
    "timeline.rtc.interval_min": 15.0, "timeline.rtc.cadence_min": 15.0, "timeline.rtc.points": 10.0,
    "timeline.rtd.interval_min": 5.0, "timeline.rtd.cadence_min": 5.0, "timeline.rtd.steps_min": [5, 5, 15, 15, 15],
    "rtm.fmm.interval_min": 15.0, "rtm.fmm.cadence_min": 15.0, "rtm.fmm.horizon_min": 75.0,
    "rtm.rtd.interval_min": 5.0, "rtm.rtd.cadence_min": 5.0, "rtm.rtd.horizon_max_min": 65.0,
    "timeline.rt.interval_min": 5.0, "timeline.rt.lookahead_intervals": 11.0,
    "clock.it_sced.interval_min": 15.0, "clock.it_sced.cadence_min": 15.0, "clock.it_sced_horizon": 2.0,
}

MARKETS = {
    "nyiso": dict(
        passes=[Pass("rtc", "forecast_avg", "free", None, ("rtc_run",), None, False, process="rtc"),
                Pass("rtd", "forecast_avg", "carry", "rtc", ("rtd_run",), None, True, process="rtd")],
        runs=[Run("rtc_run", "dispatch", (), "t", "fixed", None, frozenset({"lmp"}),
                  horizon=Horizon("timeline.rtc.points")),
              Run("rtd_run", "dispatch", (), "t", "fixed", None, frozenset({"lmp"}),
                  horizon=Horizon("timeline.rtd.steps_min", "steps"))],
        clocks=[ProcessClock("rtc", "timeline.rtc.interval_min", "timeline.rtc.cadence_min"),
                ProcessClock("rtd", "timeline.rtd.interval_min", "timeline.rtd.cadence_min")],
        want=[("rtc", None, (15.0,) * 10, 15.0), ("rtd", "rtc", (5.0, 5.0, 15.0, 15.0, 15.0), 5.0)]),
    "caiso": dict(
        passes=[Pass("fmm", "forecast_avg", "free", None, ("fmm_run",), None, False, process="fmm"),
                Pass("rtd", "forecast_avg", "carry", "fmm", ("rtd_run",), None, True, process="rtd")],
        runs=[Run("fmm_run", "dispatch", (), "t", "fixed", None, frozenset({"lmp"}),
                  horizon=Horizon("rtm.fmm.horizon_min", "min")),
              Run("rtd_run", "dispatch", (), "t", "fixed", None, frozenset({"lmp"}),
                  horizon=Horizon("rtm.rtd.horizon_max_min", "min"))],
        clocks=[ProcessClock("fmm", "rtm.fmm.interval_min", "rtm.fmm.cadence_min"),
                ProcessClock("rtd", "rtm.rtd.interval_min", "rtm.rtd.cadence_min")],
        want=[("fmm", None, (15.0,) * 5, 15.0), ("rtd", "fmm", (5.0,) * 13, 5.0)]),
    "ieso": dict(
        passes=[Pass("rt", "forecast_avg", "free", None, ("rt_run",), None, True, process="rt")],
        runs=[Run("rt_run", "dispatch", (), "t", "fixed", None, frozenset({"lmp"}),
                  horizon=Horizon("timeline.rt.lookahead_intervals"))],
        clocks=[ProcessClock("rt", "timeline.rt.interval_min")],
        want=[("rt", None, (5.0,) * 11, 5.0)]),
    "pjm": dict(
        passes=[Pass("it_sced", "forecast_avg", "free", None, ("it_sced_run",), None, False, process="it_sced")],
        runs=[Run("it_sced_run", "dispatch", (), "t", "fixed", None, frozenset({"lmp"}),
                  horizon=Horizon("clock.it_sced_horizon", "h"))],
        clocks=[ProcessClock("it_sced", "clock.it_sced.interval_min", "clock.it_sced.cadence_min")],
        want=[("it_sced", None, (15.0,) * 8, 15.0)]),
}


@pytest.mark.parametrize("market", MARKETS)
def test_market_interval_structures_are_data(market):
    """NYISO's RTC to RTD, CAISO's FMM to RTD, IESO's look-ahead and PJM's IT SCED, through `Run.horizon` and
    `ProcessClock` only; the numbers here are synthetic stand-ins for each market's parameter tables."""
    m = MARKETS[market]
    got = stages(m["passes"], {r.id: r for r in m["runs"]}, {c.process: c for c in m["clocks"]}, VALUES.__getitem__)
    assert [(s.pass_id, s.carries_from, s.plan.minutes, s.plan.advance_min) for s in got] == m["want"]


def test_a_plan_turns_into_timeline_intervals():
    run = Run("rtd", "dispatch", (), "t", "fixed", None, frozenset({"lmp"}),
              horizon=Horizon("timeline.rtd.steps_min", "steps"))
    p = plan(run, ProcessClock("rtd", "timeline.rtd.interval_min"), VALUES.__getitem__)
    assert p.minutes == (5.0, 5.0, 15.0, 15.0, 15.0) and p.advance_min == 5.0  # no cadence key: the interval length
    ivs = p.intervals(datetime(2026, 7, 1, 12, 5, tzinfo=timezone.utc))
    assert [(iv.seconds, iv.start.minute, iv.end.minute) for iv in ivs] == [(300, 0, 5), (300, 5, 10), (900, 10, 25),
                                                                             (900, 25, 40), (900, 40, 55)]


def test_step_minutes_reads_every_unit_and_refuses_what_does_not_fit():
    v = {"n": 4, "h": 1, "m": 30, "s": [5, 10]}.__getitem__
    assert step_minutes(Horizon("n"), v, 5.0) == (5.0,) * 4
    assert step_minutes(Horizon("h", "h"), v, 15.0) == (15.0,) * 4
    assert step_minutes(Horizon("m", "min"), v, 5.0) == (5.0,) * 6
    assert step_minutes(Horizon("s", "steps"), v, 5.0) == (5.0, 10.0)
    assert step_minutes(None, v, 5.0) == (5.0,)
    with pytest.raises(LookaheadError, match="whole number"):
        step_minutes(Horizon("m", "min"), v, 7.0)
    with pytest.raises(LookaheadError, match="list of minutes"):
        step_minutes(Horizon("n", "steps"), v, 5.0)
    with pytest.raises(ModelError, match="unit"):
        Horizon("k", "days")
    with pytest.raises(LookaheadError, match="positive"):
        WindowPlan("r", (0.0,), 5.0)


# ---- a chain of runs over a horizon ----------------------------------------------------------------------------------
def chain_step(load: float) -> Problem:
    p = Problem(hours=1.0)
    p.add_area("A")
    p.add_node(Node("n1", "A"))
    p.add_node(Node("n2", "A", load=load))
    p.add_offer(Offer("g1", "n1", Curve.blocks([(200, 10.0)])))
    p.add_offer(Offer("g2", "n2", Curve.blocks([(5, 50.0)])))
    p.add_row(Row("line", {"n2": -1.0}, 50.0))
    return p


def test_a_chain_runs_over_the_horizon():
    """A CAISO-shaped pair on a look-ahead: the scheduling run relaxes the line at its $5,000 penalty, the pricing run
    keeps the relaxation as bounded slack and prices it at $1,000, in every interval."""
    runs = [Run("sched", "dispatch", (), "s", "free", None, frozenset()),
            Run("price", "pricing", ("rel",), "p", "fixed", "sched", frozenset({"lmp"}))]
    sched = PenaltyTable("s", (PenaltyRule("*", "*", "sc"),))
    prc = PenaltyTable("p", (PenaltyRule("*", "*", "pc"),))
    chain = Chain(runs, transforms={"rel": Relaxation("bounded_slack", delta=1.0)}, tables={"s": sched, "p": prc},
                  options=SolveOptions(classes=[PenaltyClass("sc", ((0, 5000.0),), "margin_mw"),
                                                PenaltyClass("pc", ((0, 1000.0),), "margin_mw")]))
    h = Lookahead([chain_step(70.0), chain_step(60.0)], ramps=[Ramp("g1", up=1000.0)], initial=State(dispatch={"g1": 50.0}))
    res = solve_chain(chain, h)
    assert res.ok
    b = res.binding
    assert b.quantities.dispatch["g1"] == pytest.approx(65.0, abs=1e-6)  # the line relaxed by 15 MW in the dispatch run
    assert res["price"].binding.mu["line"] == pytest.approx(1000.0, abs=1e-6)
    prices = b.prices()
    assert identity_residual({n: {k: v for k, v in c.items() if k != "total"} for n, c in prices.items()}) < 1e-6
    assert prices["n2"]["lmp"] == pytest.approx(1010.0, abs=1e-6)
    assert res.step(1).prices()["n2"]["lmp"] == pytest.approx(1010.0, abs=1e-6)
    assert res["price"].info["priced_on_source"] and res["price"].info["run"] == "price"


def test_a_failed_run_stops_the_chain_cleanly():
    p = chain_step(10.0)
    p.add_row(Row("impossible", {"n2": 1.0}, -1e9, hard=True, cls="x"))
    runs = [Run("sched", "dispatch", (), "n", "free", None, frozenset()),
            Run("price", "pricing", (), "n", "fixed", "sched", frozenset({"lmp"}))]
    chain = Chain(runs, tables={"n": None}, options=SolveOptions())
    res = solve_chain(chain, Lookahead([p]))
    assert not res.ok and res["price"].status.startswith("not run:")
    assert res.binding["sched"].status == res["sched"].status


# ---- refusals and small semantics ------------------------------------------------------------------------------------
def p_one(status="free", startup=100.0) -> Problem:
    p = Problem(hours=1.0)
    p.add_area("A")
    p.add_node(Node("n", "A", load=10.0))
    p.add_offer(Offer("g", "n", Curve.blocks([(50, 5.0)]), three_part=ThreePart(startup=startup, min_mw=10.0, status=status)))
    return p


def test_free_commitment_in_a_real_horizon_is_refused():
    with pytest.raises(LookaheadError, match="free commitment"):
        Lookahead([p_one(), p_one()]).solve()
    assert Lookahead([p_one()]).solve().ok  # one interval is the core's own MIP
    with pytest.raises(LookaheadError, match="start-up"):
        Lookahead([p_one("relaxed"), p_one("relaxed")]).solve()


@pytest.mark.parametrize("args,match", [
    (dict(ramps=[Ramp("nope", up=1.0)]), "not in interval"),
    (dict(storage=[Storage("s", 0, 1, "nope")]), "not in interval"),
    (dict(storage=[Storage("s", 0, 1, charge="nope")], initial=State(soc={"s": 0.5})), "bid"),
    (dict(terminal=[Terminal("s", lo=1.0)]), "unknown storage"),
    (dict(terminal=[Terminal("nope", lo=1.0, kind="offer")]), "not in the last"),
    (dict(ramps=[Ramp("g", up=1.0), Ramp("g", up=2.0)]), "two ramps"),
])
def test_bad_look_aheads_are_refused(args, match):
    q = Problem(hours=1.0)
    q.add_area("A")
    q.add_node(Node("n", "A", load=1.0))
    q.add_offer(Offer("g", "n", Curve.blocks([(10, 1.0)])))
    with pytest.raises(LookaheadError, match=match):
        Lookahead([q], **args).solve()


def test_storage_needs_a_starting_energy():
    q = Problem(hours=1.0)
    q.add_area("A")
    q.add_node(Node("n", "A", load=1.0))
    q.add_offer(Offer("g", "n", Curve.blocks([(10, 1.0)])))
    with pytest.raises(LookaheadError, match="no state of charge"):
        Lookahead([q], storage=[Storage("s", 0, 1, "g")]).solve()


def test_records_check_their_numbers():
    with pytest.raises(LookaheadError, match="efficiencies"):
        Storage("s", 0, 1, "d", eta_discharge=1.5)
    with pytest.raises(LookaheadError, match="soc_max"):
        Storage("s", 5, 1, "d")
    with pytest.raises(LookaheadError, match="neither"):
        Storage("s", 0, 1)
    with pytest.raises(LookaheadError, match="magnitudes"):
        Ramp("g", up=-1.0)
    with pytest.raises(LookaheadError, match="hi is below"):
        Terminal("s", lo=2.0, hi=1.0)
    with pytest.raises(LookaheadError, match="no value"):
        Terminal("g", value=1.0, kind="offer")


def test_a_pricing_source_must_be_solved_and_of_the_same_horizon():
    q = Problem(hours=1.0)
    q.add_area("A")
    q.add_node(Node("n", "A", load=1.0))
    q.add_offer(Offer("g", "n", Curve.blocks([(10, 1.0)])))
    one = Lookahead([q.copy()]).solve()
    with pytest.raises(LookaheadError, match="intervals"):
        Lookahead([q.copy(), q.copy()]).solve(source=one)
    bad = Lookahead([q.copy()], ramps=[Ramp("g", up=0.01)], initial=State(dispatch={"g": 100.0})).solve()
    assert not bad.ok
    with pytest.raises(LookaheadError, match="solved source"):
        Lookahead([q.copy()]).solve(source=bad)


def test_lossy_links_stay_efficient_inside_a_horizon():
    """The core's `"auto"` link repair runs per interval inside the stack: at a negative price a lossy LP would flow
    both ways at once; the fixed-integer re-solve stops it."""
    def step():
        p = Problem(hours=1.0)
        p.add_area("A"), p.add_area("B")
        p.add_node(Node("a", "A", load=10.0)), p.add_node(Node("b", "B", load=10.0))
        p.add_offer(Offer("ga", "a", Curve.blocks([(200, -20.0)])))
        p.add_offer(Offer("gb", "b", Curve.blocks([(200, -20.0)])))
        p.add_link(LinkSpec("l", "dc", "A", "B", 100, 100, loss=((0, 0), (100, 10.0))))
        return p
    s = Lookahead([step(), step()]).solve()
    assert s.ok
    for t, st in enumerate(s.steps):
        assert st.info["circulation_resolved"] == ["l"], f"interval {t}"
