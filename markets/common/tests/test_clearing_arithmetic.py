"""Regression tests of the clearing core's arithmetic: each test is a case solved by hand, its arithmetic in the
docstring, and failed on the code before its fix.

Covered: a pricing run on the dispatch run's cuts; `bounded_slack` and the pricing parameter; an exact tie; storage
exclusivity in a look-ahead; the incremental demand of a pricing run; a replay in a look-ahead chain; the raise-to-flow
flag; three reporting details; an exclusive link at a tie; prices derived through a binding row. The inputs now refused
are in `test_engine_inputs.py`."""
from __future__ import annotations

import itertools

import numpy as np
import pytest

from chatlmp_markets.clearing import (AreaSpec, Bid, Chain, Curve, Cutter, LinkSpec, Node, Offer, PenaltyRule,
                                      PenaltyTable, Problem, Relaxation, Row, SolveOptions)
from chatlmp_markets.clearing import prices
from chatlmp_markets.clearing.curves import steps
from chatlmp_markets.clearing.lookahead import Lookahead, State, Storage, solve_chain
from chatlmp_markets.clearing.reserves import DemandCurve, ReserveOffer, ReserveRequirement
from chatlmp_markets.model.records import PenaltyClass, Product, Run


def block(w: float, p: float, side: str = "offer") -> Curve:
    return Curve(((0.0, p), (float(w), p)), "block", side)


# ---- the pricing run's cuts ----------------------------------------------------------------------------------------
def _two_units(load: float, curve: Curve) -> Problem:
    p = Problem()
    p.add_area("A")
    p.add_node(Node("a", "A"))
    p.add_node(Node("b", "A", load=load))
    p.add_offer(Offer("G1", "a", curve))
    p.add_offer(Offer("G2", "b", curve))
    p.add_row(Row("AB", {"a": 1.0}, 100.0))
    return p


SCHED = PenaltyTable("sched", (PenaltyRule("*", "*", "s"),))
PRICE = PenaltyTable("price", (PenaltyRule("*", "*", "p"),))


@pytest.mark.parametrize("load", [1020.0, 1051.3, 1090.7])
def test_a_pricing_run_prices_on_the_true_curve_when_its_table_moves_the_price(load):
    """Two units at a and b on one curve, price 10 + 0.04·MW ($10 to $90 over 2,000 MW); load L at b; row inj_a ≤ 100,
    soft at $30/MW in the dispatch table and $20/MW in the pricing table.

    The pricing run, solved exactly: the row is violated, so μ = 20 (its slack is interior), and LMP_a = λ − μ:
        10 + 0.04·G1 = λ − 20,  10 + 0.04·G2 = λ   →  G2 − G1 = 20/0.04 = 500,  G1 + G2 = L
        G1 = (L − 500)/2,  LMP_a = 10 + 0.04·G1,  LMP_b = LMP_a + 20.
    L = 1020: G1 = 260, LMP_a = 20.40, LMP_b = 40.40. The dispatch run ($30) has G1 = (L − 750)/2 = 135, LMP_a = 15.40:
    the pricing run moves the price $5, out of the dispatch cut's $2 fine window, so a pricing run on those cuts prices
    on the coarse $0.50 steps (base: 20.80 / 40.80)."""
    classes = [PenaltyClass("s", ((0, 30.0),), "margin_mw"), PenaltyClass("p", ((0, 20.0),), "margin_mw")]
    s = _two_units(load, Curve(((0.0, 10.0), (2000.0, 90.0)))).solve(
        SolveOptions(penalties=SCHED, pricing_penalties=PRICE, classes=classes))
    assert s.ok and s.info["pricing_run"]
    a = 10 + 0.04 * (load - 500) / 2
    assert s.lmp("a") == pytest.approx(a, abs=0.01)
    assert s.lmp("b") == pytest.approx(a + 20.0, abs=0.01)
    assert s.mu["AB"] == pytest.approx(20.0, abs=1e-6)


def test_a_steep_curve_is_re_cut_in_the_pricing_run_too():
    """As above on a steep curve, 10 + 0.4·MW ($800 over 2,000 MW: the coarse step is $8, wider than the window, so the
    dispatch run makes a middle pass). Pricing: G2 − G1 = 20/0.4 = 50, G1 = (1020 − 50)/2 = 485,
    LMP_a = 10 + 0.4·485 = 204.00 (base: 202.00)."""
    classes = [PenaltyClass("s", ((0, 30.0),), "margin_mw"), PenaltyClass("p", ((0, 20.0),), "margin_mw")]
    s = _two_units(1020.0, Curve(((0.0, 10.0), (2000.0, 810.0)))).solve(
        SolveOptions(penalties=SCHED, pricing_penalties=PRICE, classes=classes))
    assert s.lmp("a") == pytest.approx(204.0, abs=0.01)
    assert s.lmp("b") == pytest.approx(224.0, abs=0.01)


# ---- bounded_slack prices a relaxed row at the pricing parameter ---------------------------------------------------
def test_a_relaxed_row_is_priced_at_the_pricing_parameter():
    """BPM-MO §6.6.5.4 (V107, p. 299): the pricing run keeps the scheduling run's relaxations "with slack variables
    with a small range beyond the solution of the scheduling run ... In the event uneconomic adjustments are made or
    constraints are relaxed, the relevant penalty prices are applied" (CAISO: transmission $5,000 scheduling, $1,000
    pricing). Here: two units at a and b, price 2·MW; load 600 at b; row inj_a ≤ 100; scheduling penalty $500,
    pricing parameter $100.

    Scheduling: μ = 500, 2·G2 − 2·G1 = 500, G1 + G2 = 600 → G1 = 175: the row is relaxed by 75 MW.
    Pricing at the parameter: μ = 100 → G2 − G1 = 50 → G1 = 275, G2 = 325, λ = LMP_b = 650, LMP_a = 550.
    The pricing run keeps the slack to 75 + 1 MW (the BPM's small range), which binds; its dual was then the redispatch
    that range holds back, μ = 488 (base). The duals are now read with that range lifted."""
    p = Problem()
    p.add_area("A")
    p.add_node(Node("a", "A"))
    p.add_node(Node("b", "A", load=600.0))
    c = Curve(((0, 0.0), (1000, 2000.0)))
    p.add_offer(Offer("G1", "a", c))
    p.add_offer(Offer("G2", "b", c))
    p.add_row(Row("AB", {"a": 1.0}, 100.0))
    classes = [PenaltyClass("s", ((0, 500.0),), "margin_mw"), PenaltyClass("p", ((0, 100.0),), "margin_mw")]
    s = p.solve(SolveOptions(penalties=SCHED, pricing_penalties=PRICE, classes=classes,
                             relaxation=Relaxation("bounded_slack", delta=1.0)))
    assert s.ok and s.violation["AB"] == pytest.approx(75.0, abs=0.01)  # the scheduling run's quantities stand
    assert s.mu["AB"] == pytest.approx(100.0, abs=1e-6)
    assert s.lmp("a") == pytest.approx(550.0, abs=0.01) and s.lmp("b") == pytest.approx(650.0, abs=0.01)
    assert s.penalty_priced[("constraint", "AB")] and s.relaxed == {"AB": "bounded_slack"}
    assert s.info["bounded_at_parameter"] == [("constraint", "AB")]


def _caiso_balance(dear: bool) -> tuple[Problem, object]:
    """A CAISO-shaped area: scheduling energy cap $4,900 and reserve curve $2,500; pricing parameters $1,000 and $250."""
    p = Problem()
    p.add_area(AreaSpec("A", price_cap=4900.0))
    p.add_node(Node("n", "A", load=150.0))
    p.add_offer(Offer("g", "n", Curve.blocks([(100.0, 50.0)])))
    if dear:
        p.add_offer(Offer("dear", "n", Curve(((0.0, 3000.0), (100.0, 5000.0)))))
    p.add_product(Product("spin", "up", 10, True, False))
    p.add_reserve_offer(ReserveOffer("g", "spin", 30.0, 1.0))
    p.add_requirement(ReserveRequirement("r", frozenset({"spin"}), "min", 80.0, DemandCurve(((80.0, 2500.0),))))
    sched = p.solve()
    q = p.copy()
    q.areas["A"] = AreaSpec("A", price_cap=1000.0)
    q.reserves.requirements["r"] = ReserveRequirement("r", frozenset({"spin"}), "min", 80.0,
                                                      DemandCurve(((80.0, 250.0),)))
    return q, sched


def test_a_short_balance_prices_at_its_parameter():
    """Supply exhausted: 100 MW at $50 against 150 MW of load, the reserve 80 MW short. Scheduling: λ = 4,900 (50 MW
    short), σ = 2,500. Pricing: λ = 1,000 and σ = 250, the parameters."""
    q, sched = _caiso_balance(dear=False)
    s = q.solve(SolveOptions(relaxation=Relaxation("bounded_slack", delta=1.0, also={"balance", "requirement"})),
                source=sched)
    assert sched.lam["A"] == pytest.approx(4900.0) and sched.shortage["A"] == pytest.approx(50.0)
    assert s.lam["A"] == pytest.approx(1000.0, abs=1e-6) and s.sigma["r"] == pytest.approx(250.0, abs=1e-6)
    assert s.info["bounded"] == {("balance", "A"): "bounded_slack", ("requirement", "r"): "bounded_slack"}
    assert not s.info.get("bounded_full")


def test_a_balance_not_relaxed_says_when_its_room_runs_out():
    """An offer priced above the parameter ($3,000 + 20·MW) clears 50 MW in the scheduling run, so the balance is not
    short there (λ = 3,000 + 20·50 = 4,000). The pricing run keeps that balance to `delta` = 1 MW of shortage, which it
    uses up: the offer runs 49 MW and sets λ = 3,000 + 20·49 = 3,980, above the $1,000 parameter (CAISO keeps the
    parameter at or above every bid, BPM-MO §6.6.5.4, so its own days never meet this). The result names the balance
    whose room ran out."""
    q, sched = _caiso_balance(dear=True)
    assert sched.lam["A"] == pytest.approx(4000.0, abs=0.01) and sched.shortage["A"] == pytest.approx(0.0)
    s = q.solve(SolveOptions(relaxation=Relaxation("bounded_slack", delta=1.0, also={"balance", "requirement"})),
                source=sched)
    assert s.lam["A"] == pytest.approx(3980.0, abs=0.01)
    assert s.info["bounded_full"] == [("balance", "A")]


# ---- an exact tie ------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("order,presolve", list(itertools.product([("cheap", "dear"), ("dear", "cheap")],
                                                                  [True, False])))
def test_an_exact_tie_is_priced_at_the_incremental_price_whatever_the_order(order, presolve):
    """Load 100 MW exactly fills the cheap block (100 MW at $20); the dear block (100 MW at $40) is empty. Every λ in
    [20, 40] is an optimal dual. The rule: the incremental price, the cost of one more MW: $40, whatever the order the
    offers were added in and whether presolve runs (base: 20 or 40 by order and presolve)."""
    p = Problem()
    p.add_area(AreaSpec("A"))
    p.add_node(Node("n1", "A", load=100.0))
    offers = {"cheap": Offer("cheap", "n1", block(100, 20.0)), "dear": Offer("dear", "n1", block(100, 40.0))}
    for k in order:
        p.add_offer(offers[k])
    s = p.solve(SolveOptions(presolve=presolve))
    assert s.ok and s.lam["A"] == pytest.approx(40.0)
    assert s.dispatch == {"cheap": pytest.approx(100.0), "dear": pytest.approx(0.0)}  # quantities do not move
    assert s.info["incremental_areas"] == ["A"]


def test_a_price_inside_a_block_is_left_alone():
    """Load 99.99995 MW sits inside the cheap block: λ = 20, unique; no incremental solve."""
    p = Problem()
    p.add_area(AreaSpec("A"))
    p.add_node(Node("n1", "A", load=99.99995))
    p.add_offer(Offer("cheap", "n1", block(100, 20.0)))
    p.add_offer(Offer("dear", "n1", block(100, 40.0)))
    s = p.solve()
    assert s.lam["A"] == pytest.approx(20.0) and s.info["incremental_areas"] == []


# ---- the incremental demand of a pricing run -----------------------------------------------------------------------
def _ontario(lamination: bool, export_limit: float) -> Problem:
    p = Problem()
    p.add_area(AreaSpec("ONT"))
    p.add_area(AreaSpec("ZONE"))
    p.add_node(Node("ont", "ONT", load=100.0))
    p.add_node(Node("zone", "ZONE"))
    held = Curve(((0.0, 20.0), (50.0, 20.0)), "block", eligibility=("no", "no")) if lamination else block(50, 20.0)
    p.add_offer(Offer("hydro", "ont", held))
    p.add_offer(Offer("gas", "ont", block(200, 60.0)))
    p.add_link(LinkSpec("tie", "radial_intertie", "ONT", "ZONE", export_limit, 100.0, at_a="ont"))
    return p


def test_an_intertie_zone_that_cannot_take_more_does_not_end_the_pricing_run():
    """A held hydro lamination (50 MW at $20, eligibility "no") and gas (200 MW at $60) serve 100 MW in Ontario; an
    intertie zone with no transactions sits behind a tie whose export limit is 0. Gas is marginal: λ_ONT = 60. The
    zone cannot take 1e-4 MW more; raising its demand made the pricing run infeasible (base: 'pricing run:
    Infeasible')."""
    s = _ontario(lamination=True, export_limit=0.0).solve()
    assert s.ok, s.status
    assert s.lam["ONT"] == pytest.approx(60.0) and s.dispatch == {"hydro": pytest.approx(50.0),
                                                                  "gas": pytest.approx(50.0)}


def test_a_lamination_never_dispatched_does_not_move_the_price():
    """Load 99.99995 MW inside the $20 block, and a $500 lamination ("no") that never runs. λ = 20: nothing is at a
    tie, so no demand is raised (base: 50, the 1e-4 MW increment carried the load past the block)."""
    p = Problem()
    p.add_area("A")
    p.add_node(Node("n", "A", load=99.99995))
    p.add_offer(Offer("C", "n", Curve.blocks([(100, 20.0)])))
    p.add_offer(Offer("D", "n", Curve.blocks([(100, 50.0)])))
    p.add_offer(Offer("H", "n", Curve.blocks([(10, 500.0)], eligibility=["no"])))
    s = p.solve()
    assert s.info["pricing_run"] and s.lam["A"] == pytest.approx(20.0)


def test_all_supply_held_and_full_still_prices():
    """All supply is a held lamination, exactly the load (100 MW at $20): no MW is left for one more MW of demand. The
    pricing run keeps its own solution and says so, rather than failing (base: 'pricing run: Infeasible')."""
    p = Problem()
    p.add_area("A")
    p.add_node(Node("n", "A", load=100.0))
    p.add_offer(Offer("hydro", "n", Curve(((0.0, 20.0), (100.0, 20.0)), "block", eligibility=("no", "no"))))
    s = p.solve()
    assert s.ok and s.dispatch["hydro"] == pytest.approx(100.0)
    assert s.info["incremental_areas"] == [] and s.info["incremental_infeasible"] == ["A"]


# ---- the raise-to-flow flag ----------------------------------------------------------------------------------------
def _flag_case() -> Problem:
    p = Problem()
    p.add_area("A")
    p.add_node(Node("a", "A"))
    p.add_node(Node("b", "A", load=600.0))
    c = Curve(((0, 0.0), (1000, 2000.0)))
    p.add_offer(Offer("G1", "a", c))
    p.add_offer(Offer("G2", "b", c))
    return p


def test_a_row_priced_by_redispatch_is_not_penalty_priced():
    """Dispatch at $100/MW, pricing at $500/MW: the row is relaxed in dispatch and raised to its flow, and the pricing
    run prices it at the redispatch cost, about $100, below its first pricing band ($500): not penalty-priced (base:
    True whatever the dual)."""
    p = _flag_case()
    p.add_row(Row("AB", {"a": 1.0}, 100.0))
    classes = [PenaltyClass("s", ((0, 500.0),), "margin_mw"), PenaltyClass("p", ((0, 100.0),), "margin_mw")]
    s = p.solve(SolveOptions(penalties=PRICE, pricing_penalties=SCHED, classes=classes,
                             relaxation=Relaxation("raise_to_flow")))
    assert s.mu["AB"] == pytest.approx(100.0, abs=0.05)
    assert s.penalty_priced[("constraint", "AB")] is False


def test_a_row_sharing_a_violated_facility_is_neither_relaxed_nor_flagged():
    """A collective facility F: AB1 (limit 100) is violated, AB2 (limit 5,000, flow 275) is not. AB2 shares the
    facility's slack columns but has no overload of its own: it is not relaxed and its zero dual is not penalty-priced
    (base: relaxed, flag True)."""
    p = _flag_case()
    pc = PenaltyClass("pcc", ((0, 100.0),), "margin_mw", collective=True)
    p.add_row(Row("AB1", {"a": 1.0}, 100.0, penalty="pcc", facility="F"))
    p.add_row(Row("AB2", {"a": 1.0}, 5000.0, penalty="pcc", facility="F"))
    s = p.solve(SolveOptions(classes=[pc], relaxation=Relaxation("raise_to_flow")))
    assert s.relaxed == {"AB1": "raise_to_flow"}
    assert s.penalty_priced[("constraint", "AB1")] is True and s.mu["AB1"] == pytest.approx(100.0, abs=0.02)
    assert s.penalty_priced[("constraint", "AB2")] is False and s.mu["AB2"] == pytest.approx(0.0, abs=1e-9)


# ---- three reporting details ---------------------------------------------------------------------------------------
def test_the_intertie_split_carries_the_hurdle():
    """Ontario: 100 MW of load, its own offer at $40; the zone's $10 offer comes in over a tie whose import hurdle
    (cost_ba) is $7: 100 MW are imported at 10 + 7 = $17, so the internal price is 17 and the zone's 10. Importing, the
    zone price is the internal price less the hurdle: zone = internal + ext_cong + nisl + hurdle, 10 = 17 + 0 + 0 − 7
    (base: no hurdle term, and 17 ≠ 10)."""
    p = Problem()
    p.add_area("ON")
    p.add_area("Z")
    p.add_node(Node("i", "ON", load=100.0))
    p.add_node(Node("z", "Z"))
    p.add_offer(Offer("G", "i", Curve.blocks([(500, 40.0)])))
    p.add_offer(Offer("IMP", "z", Curve.blocks([(500, 10.0)])))
    p.add_link(LinkSpec("T", "radial_intertie", "ON", "Z", 50.0, 500.0, at_a="i", cost_ba=7.0))
    s = p.solve()
    sp = prices.intertie_split(s, "T")
    assert s.flows["T"] == pytest.approx(-100.0)
    assert sp["hurdle"] == pytest.approx(-7.0)
    assert sp["internal"] + sp["ext_cong"] + sp["nisl"] + sp["hurdle"] == pytest.approx(sp["zone"])


def test_a_sending_loss_link_reports_the_mw_its_limits_bound_and_what_was_sent():
    """loss_at='sending', 10% loss: 100 MW of load at B comes in over the link; A's unit sends 110 MW. `flows` is the
    link's own MW (the MW its limits and rows bound, here 100), and what left A is flows + link_loss = 110."""
    p = Problem()
    p.add_area("A")
    p.add_area("B")
    p.add_node(Node("a", "A"))
    p.add_node(Node("b", "B", load=100.0))
    p.add_offer(Offer("G", "a", Curve.blocks([(500, 20.0)])))
    p.add_link(LinkSpec("L", "ac_transfer", "A", "B", 500.0, 500.0, loss_rate=0.1, loss_at="sending"))
    s = p.solve()
    assert s.flows["L"] == pytest.approx(100.0) and s.link_loss["L"] == pytest.approx(10.0)
    assert s.dispatch["G"] == pytest.approx(s.flows["L"] + s.link_loss["L"])
    from chatlmp_markets.clearing.problem import Solution
    assert "loss_at" in Solution.__doc__  # what `flows` is under each loss convention is stated where it is read


def test_steps_keeps_to_its_maximum():
    """Three sloped pieces of $33, $33.5 and $33.5 ($100 in all) at $0.10 need 1,000 steps; widened to fit 100, each
    piece's ceiling added one: 101 pieces (base)."""
    c = Curve(((0, 0.0), (10, 33.0), (20, 66.5), (30, 100.0)))
    out = steps(c, 0, 30)
    assert len(out) <= 100
    assert sum(s.width for s in out) == pytest.approx(30.0)
    assert sum(s.width * s.price for s in out) == pytest.approx(c.cost(0, 30))  # each step at its average price


# ---- an exclusive lossy link at a tie --------------------------------------------------------------------------------
LOSS = ((0.0, 0.0), (50.0, 1.0), (100.0, 4.0))  # 2% on 0-50 MW, 6% on 50-100 MW, taken at the receiving end


def _dc_case(n: int, lamination: bool = False, flip: bool = False) -> Problem:
    """An exclusive lossy DC link between two areas. `flip` writes the link B→A, so whichever way the MIP breaks a tie
    on the direction binary, one orientation meets it."""
    p = Problem()
    for x in ("A", "B"):
        p.add_area(AreaSpec(x))
    loads = {2: (0, 49), 3: (100, 0), 4: (0, 0)}[n]
    p.add_node(Node("nA", "A", load=loads[0]))
    p.add_node(Node("nB", "B", load=loads[1]))
    if n == 2:
        p.add_offer(Offer("gA", "nA", Curve.blocks([(1000.0, 10.0)])))
        p.add_offer(Offer("gB", "nB", Curve.blocks([(1000.0, 50.0)])))
    elif n == 3:
        p.add_offer(Offer("gA", "nA", Curve.blocks([(100.0, 10.0)])))
        p.add_offer(Offer("gA2", "nA", Curve.blocks([(100.0, 30.0)])))
        p.add_offer(Offer("gB", "nB", Curve.blocks([(1000.0, 20.0)])))
    else:
        p.add_offer(Offer("gA", "nA", Curve.blocks([(1000.0, 10.0)])))
    if lamination:
        p.add_node(Node("nL", "A"))
        p.add_offer(Offer("lam", "nL", Curve.blocks([(1.0, 1.0)], eligibility=["no"])))
    a, b = ("B", "A") if flip else ("A", "B")
    p.add_link(LinkSpec("L", "dc", a, b, 100.0, 100.0, loss=LOSS, exclusive=True))
    return p


def _a_to_b(s, flip: bool) -> float:
    return -s.flows["L"] if flip else s.flows["L"]


@pytest.mark.parametrize("flip", [False, True])
@pytest.mark.parametrize("excl", [False, True])
def test_an_exclusive_link_at_a_loss_kink_prices_the_next_mw_over_the_next_piece(excl, flip):
    """B's 49 MW of load comes from A's $10 unit over the link: 50 MW sent fill the 2% piece exactly (49 delivered); B's
    own unit is $50. One more MW at B comes over the 6% piece: λ_B = 10/0.94 = 10.6383. The exclusive link's order
    binary, fixed at 0 after the MIP, blocked that piece: λ_B = 50 (base). The convex link (exclusive=False) is the
    control."""
    p = _dc_case(2, flip=flip)
    if not excl:
        lk = p.links["L"]
        p.links["L"] = LinkSpec("L", "dc", lk.a, lk.b, 100.0, 100.0, loss=LOSS, exclusive=False)
    s = p.solve()
    assert s.ok and _a_to_b(s, flip) == pytest.approx(50.0)
    assert s.lam["A"] == pytest.approx(10.0) and s.lam["B"] == pytest.approx(10.0 / 0.94, abs=1e-4)


@pytest.mark.parametrize("flip", [False, True])
def test_an_exclusive_link_at_zero_flow_prices_inside_the_convex_range(flip):
    """A's 100 MW of load fills A's $10 unit (100 MW); A also has a $30 unit; B (no load) has a $20 unit. Flow 0, so
    the convex link's duals satisfy 0.98·λ_A ≤ λ_B ≤ λ_A/0.98 (2% loss each way). Both areas are at a tie: one more MW
    at A comes from B over the 2% piece, 20/0.98 = 20.41, cheaper than $30; one more MW at B from its own $20 unit:
    λ_A = 20.41, λ_B = 20, inside the range. The fixed direction binary priced B at 0 or 20 against λ_A = 10, outside
    it (base)."""
    s = _dc_case(3, flip=flip).solve()
    assert s.ok and abs(s.flows["L"]) < 1e-6
    la, lb = s.lam["A"], s.lam["B"]
    assert 0.98 * la - 1e-6 <= lb <= la / 0.98 + 1e-6, (la, lb)
    assert la == pytest.approx(20.0 / 0.98, abs=1e-4) and lb == pytest.approx(20.0)


@pytest.mark.parametrize("flip", [False, True])
def test_a_held_lamination_beside_an_empty_area_does_not_end_the_pricing_run(flip):
    """No load anywhere; a 1 MW lamination in A that may not set the price, and nothing in B. The pricing run raised
    every area's demand, B's too, which the fixed direction binary could not serve: 'pricing run: Infeasible' (base).
    A is at a tie (its $10 unit is empty): its incremental price is $10."""
    s = _dc_case(4, lamination=True, flip=flip).solve()
    assert s.ok, s.status
    assert s.lam["A"] == pytest.approx(10.0)


# ---- prices derived through a binding row ----------------------------------------------------------------------------
def test_a_price_derived_through_a_binding_row_is_within_the_cutter_step():
    """One area, reference n3 (load 300 MW, no unit); units at n1 (10 + 0.1·P, SF 0.55) and n2 (20 + 0.1·P, SF 0.50)
    on [0, 400] MW; line SF·P ≤ 157.123. The KKT system of the uncut problem:
        10 + 0.1·P1 = λ − 0.55·μ,  20 + 0.1·P2 = λ − 0.50·μ,  P1 + P2 = 300,  0.55·P1 + 0.50·P2 = 157.123
    gives P1 = 142.46, P2 = 157.54, μ = 230.16, λ = 150.834 (LMP_n1 = 24.246, LMP_n2 = 35.754, LMP_n3 = λ). The cut
    prices each unit within half a step ($0.005), but λ = LMP_n1 + 0.55·μ with μ = (LMP_n2 − LMP_n1)/0.05 multiplies
    that error by 1 + 2·0.55/0.05 = 23: λ came out 150.729, $0.105 low (base). Every node is held to the $0.01 step."""
    p = Problem()
    p.add_area(AreaSpec("A"))
    for nd in ("n1", "n2", "n3"):
        p.add_node(Node(nd, "A", load=300.0 if nd == "n3" else 0.0))
    p.add_offer(Offer("g1", "n1", Curve(((0.0, 10.0), (400.0, 50.0)))))
    p.add_offer(Offer("g2", "n2", Curve(((0.0, 20.0), (400.0, 60.0)))))
    p.add_row(Row("line", {"n1": 0.55, "n2": 0.5}, 157.123))
    s = p.solve()
    P = np.linalg.solve(np.array([[1.0, 1.0], [0.55, 0.5]]), np.array([300.0, 157.123]))
    l1, l2 = 10 + 0.1 * P[0], 20 + 0.1 * P[1]
    mu = (l2 - l1) / 0.05
    lam = l1 + 0.55 * mu
    assert (P[0], P[1], mu, lam) == (pytest.approx(142.46), pytest.approx(157.54), pytest.approx(230.16),
                                     pytest.approx(150.834))
    step = Cutter().step
    assert s.lmp("n1") == pytest.approx(l1, abs=step) and s.lmp("n2") == pytest.approx(l2, abs=step)
    assert s.lmp("n3") == pytest.approx(lam, abs=step)


def _three_nodes(s1, s2, a1, b1, a2, b2, load, lim, top=400.0):
    """Units at n1 (a1 + b1·P, SF s1) and n2 (a2 + b2·P, SF s2) on [0, top] MW, `load` at the reference n3, and the
    line s1·P1 + s2·P2 ≤ lim. Returns the solution and the KKT prices of the uncut problem (both units interior):
        a1 + b1·P1 = λ − s1·μ,  a2 + b2·P2 = λ − s2·μ,  P1 + P2 = load,  s1·P1 + s2·P2 = lim."""
    A = np.array([[b1, 0, -1, s1], [0, b2, -1, s2], [1, 1, 0, 0], [s1, s2, 0, 0]], float)
    P1, P2, lam, mu = np.linalg.solve(A, np.array([-a1, -a2, load, lim]))
    p = Problem()
    p.add_area(AreaSpec("A"))
    for nd in ("n1", "n2", "n3"):
        p.add_node(Node(nd, "A", load=load if nd == "n3" else 0.0))
    p.add_offer(Offer("g1", "n1", Curve(((0.0, a1), (top, a1 + top * b1)))))
    p.add_offer(Offer("g2", "n2", Curve(((0.0, a2), (top, a2 + top * b2)))))
    p.add_row(Row("line", {"n1": s1, "n2": s2}, lim))
    return p.solve(), {"n1": lam - s1 * mu, "n2": lam - s2 * mu, "n3": lam}, (P1, P2, mu)


def test_a_piece_on_a_cut_point_is_not_a_tie():
    """SF 0.80704 and 0.79704 (a gap of 0.01, so λ is about 160 times as sensitive as a unit's own price), slopes
    0.2731 and 0.1795, starts $10.09 and $11.74, load 567.56 MW, limit 452.91, curves to 800 MW (full precision below);
    the KKT system above gives λ = 6404.5823. Before its fix the polish left a unit exactly on a cut point, which the
    tie step read as an exact tie (incremental_areas ['A']) and re-priced with 1e-4 MW more load: λ 0.316 high (the
    base: 0.404 low). A sloped piece inside its curve is free wherever it sits along it."""
    s, hand, (P1, P2, mu) = _three_nodes(0.8070445925247318, 0.7970445925247318, 10.091098381632442, 0.2730967006948595,
                                         11.736222323891633, 0.1795213614005976, 567.557558135036, 452.9096121039459,
                                         top=800.0)
    assert 0 < P1 < 800 and 0 < P2 < 800 and mu > 0
    assert hand["n3"] == pytest.approx(6404.5823, abs=1e-3)
    assert s.info["incremental_areas"] == []
    for nd, v in hand.items():
        assert s.lmp(nd) == pytest.approx(v, abs=Cutter().step), nd


@pytest.mark.parametrize("gap", [0.05, 0.01, 0.002])
def test_prices_derived_through_a_near_collinear_row_stay_within_the_step(gap):
    """Forty seeded cases of the same shape at each shift-factor gap (λ's sensitivity to a unit's price error grows as
    1/gap). The polish centres a narrow sub-step on each marginal piece until its price is its curve's to a hundredth
    of a step; with the row pinning the units' MW that makes every price exact. Before its fix, a polish that
    stopped on how far prices moved left errors up to $0.04 at gap 0.01 and $4.70 at 0.002 with the tie step."""
    rng = np.random.default_rng(32)
    worst, done = 0.0, 0
    while done < 40:
        s1 = rng.uniform(0.3, 0.9)
        b1, b2, a1, a2 = rng.uniform(0.05, 0.4), rng.uniform(0.05, 0.4), rng.uniform(5, 30), rng.uniform(5, 30)
        load, P1 = rng.uniform(200, 700), rng.uniform(30, 370)
        if not 30 < load - P1 < 370:
            continue
        s, hand, (q1, q2, mu) = _three_nodes(s1, s1 - gap, a1, b1, a2, b2, load, s1 * P1 + (s1 - gap) * (load - P1))
        if not (1 < q1 < 399 and 1 < q2 < 399 and mu > 1e-3):
            continue
        done += 1
        worst = max(worst, max(abs(s.lmp(nd) - v) for nd, v in hand.items()))
    assert worst <= Cutter().step


def test_a_tie_only_a_shortage_could_follow_prices_the_last_mw_served():
    """One 100 MW block at $20 exactly meets 100 MW of load under a $1,000 price cap. One more MW could only be short,
    so the incremental price would be the cap with no shortage at all (as it was before its fix); the price is
    the last MW served instead, $20, and the area is named in `incremental_infeasible`."""
    p = Problem()
    p.add_area(AreaSpec("A", price_cap=1000.0))
    p.add_node(Node("n", "A", load=100.0))
    p.add_offer(Offer("g", "n", block(100, 20.0)))
    s = p.solve()
    assert s.lam["A"] == pytest.approx(20.0) and s.shortage["A"] == pytest.approx(0.0)
    assert s.info["incremental_areas"] == [] and s.info["incremental_infeasible"] == ["A"]


# ---- storage exclusivity in a look-ahead ---------------------------------------------------------------------------
def _storage_step(price: float) -> Problem:
    p = Problem(1.0)
    p.add_area("A")
    p.add_node(Node("n", "A", load=1000.0))
    p.add_offer(Offer("g", "n", Curve.blocks([(5000.0, price)])))
    p.add_offer(Offer("bat:d", "n", Curve.blocks([(100.0, 0.0)])))
    p.add_bid(Bid("bat:c", "n", Curve.blocks([(100.0, 0.0)], side="bid")))
    return p


def test_storage_auto_is_checked_until_no_interval_wastes():
    """Two 1-hour intervals at −$10 and −$9; storage 0-100 MWh from empty, 100 MW each way, efficiencies 0.9. Without
    waste: charge 100 MW at t=0 (SoC 90) and 11.11 MW at t=1 (SoC 100). With `"auto"` the first solve wasted at t=1
    only; the binary moved the waste to t=0 (charge 100, discharge 72; base), which was not checked again."""
    out = {}
    for excl in ("auto", True):
        la = Lookahead([_storage_step(-10.0), _storage_step(-9.0)],
                       storage=[Storage("bat", 0.0, 100.0, "bat:d", "bat:c", eta_charge=0.9, eta_discharge=0.9,
                                        exclusive=excl)], initial=State(soc={"bat": 0.0}))
        s = la.solve()
        assert s.ok
        out[excl] = [(st.bids["bat:c"], st.dispatch["bat:d"]) for st in s.steps]
    assert out["auto"][0] == (pytest.approx(100.0), pytest.approx(0.0))
    assert out["auto"][1] == (pytest.approx(100.0 / 9.0, abs=1e-3), pytest.approx(0.0))
    assert out["auto"] == out[True]


# ---- a replay in a look-ahead chain --------------------------------------------------------------------------------
def test_a_replay_reaches_every_run_of_a_lookahead_chain():
    """`solve_chain` built each interval's RunContext without `replay`, so a mitigation step in a look-ahead chain ran
    during a back-cast (base: no `replay` argument)."""
    seen = []

    def record(problem, ctx):
        seen.append(ctx.replay)
        return problem

    p = Problem()
    p.add_area("A")
    p.add_node(Node("n", "A", load=10.0))
    p.add_offer(Offer("g", "n", block(100, 20.0)))
    chain = Chain([Run("r", "dispatch", ("t",), "x", "free", None, frozenset({"lmp"}))], transforms={"t": record},
                  tables={"x": None})
    assert solve_chain(chain, Lookahead([p, p.copy()]), replay=True).ok
    assert seen == [True, True]
