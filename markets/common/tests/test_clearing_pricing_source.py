"""The problem builder's support for run chains: a pricing run on another problem's solution
(`Problem.solve(source=...)`), problem copies and offer replacement, the `relaxed` commitment status, and bounded
slack on the balance and on reserve requirements. Synthetic toys only."""
from __future__ import annotations

import math

import pytest

from chatlmp_markets.clearing import (AreaSpec, ClearingError, Curve, CurveError, DemandCurve, Node, Offer,
                                      PenaltyRule, PenaltyTable, Problem, Relaxation, ReserveOffer,
                                      ReserveRequirement, Row, Solution, SolveOptions, ThreePart)
from chatlmp_markets.clearing.runs import Chain, RequirementCurves
from chatlmp_markets.model import ModelError, PenaltyClass, Product, Run

SCHED = PenaltyClass("sched", ((0, 5000.0),), "margin_mw")
PRICE = PenaltyClass("price", ((0, 1000.0),), "margin_mw")


def two_node(g2_max=20.0) -> Problem:
    p = Problem()
    p.add_area("A")
    p.add_node(Node("n1", "A"))
    p.add_node(Node("n2", "A", load=100.0))
    p.add_offer(Offer("g1", "n1", Curve(((0, 10.0), (200, 30.0)))))   # sloped: the cut is reused by name
    p.add_offer(Offer("g2", "n2", Curve.blocks([(g2_max, 50.0)])))
    p.add_row(Row("line", {"n2": -1.0}, 50.0, penalty="sched"))
    return p


def test_pricing_on_a_source_equals_the_one_problem_pricing_run():
    """A pricing run inside one solve and a pricing run on a separate problem (`solve(source=...)`) give the same prices
    when the problem is the same."""
    sched = PenaltyTable("s", (PenaltyRule("*", "*", "sched"),))
    prc = PenaltyTable("p", (PenaltyRule("*", "*", "price"),))
    p = two_node()
    p.rows["line"] = Row("line", {"n2": -1.0}, 50.0)
    rel = Relaxation("bounded_slack", delta=1.0)
    one = p.solve(SolveOptions(penalties=sched, pricing_penalties=prc, classes=[SCHED, PRICE], relaxation=rel))
    disp = p.solve(SolveOptions(penalties=sched, classes=[SCHED, PRICE]))
    two = p.copy().solve(SolveOptions(penalties=prc, classes=[SCHED, PRICE], relaxation=rel), source=disp)
    assert two.info["priced_on_source"] and two.ok
    for n in ("n1", "n2"):
        assert two.lmp(n) == pytest.approx(one.lmp(n), abs=1e-6)
    assert two.mu["line"] == pytest.approx(1000.0)
    assert two.dispatch == pytest.approx(disp.dispatch, abs=1e-6)


def test_a_source_must_be_solved():
    with pytest.raises(ClearingError, match="solved source"):
        two_node().solve(source=Solution("Infeasible"))


def test_copy_and_replace_leave_the_original_alone():
    p = two_node()
    p.add_product(Product("SR", "up", 10, True, False))
    p.add_reserve_offer(ReserveOffer("g2", "SR", 10, 1.0))
    q = p.copy()
    q.replace_offer(Offer("g2", "n2", Curve.blocks([(20, 99.0)])))
    assert p.offers["g2"].curve.points == ((20, 50.0),)
    with pytest.raises(CurveError):  # replace_offer checks as add_offer does, and keeps the old offer on refusal
        q.replace_offer(Offer("g2", "n2", Curve(((0, 50.0), (10, 40.0)))))
    assert q.offers["g2"].curve.points == ((20, 99.0),)
    with pytest.raises(ClearingError):
        q.replace_offer(Offer("nope", "n2", Curve.blocks([(1, 1.0)])))
    q.remove_offer("g2")
    assert "g2" not in q.offers and ("g2", "SR") not in q.reserves.offers
    assert ("g2", "SR") in p.reserves.offers and "g2" in p.offers


def test_relaxed_commitment_is_continuous():
    """`ThreePart.status="relaxed"`: the commitment is a continuous variable on [0, 1] (fast-start integer
    relaxation); `commitment_level` holds it and `commitment` says whether the unit runs."""
    p = Problem()
    p.add_area("A")
    p.add_node(Node("n", "A", load=130.0))
    p.add_offer(Offer("base", "n", Curve.blocks([(100, 30.0)])))
    p.add_offer(Offer("ct", "n", Curve.blocks([(100, 40.0)]),
                      three_part=ThreePart(startup=0.0, no_load=1000.0, min_mw=20.0, status="relaxed")))
    s = p.solve()
    assert s.info["mip_objective"] is None                    # no integers: an LP
    assert s.commitment_level["ct"] == pytest.approx(0.3) and s.commitment["ct"] == 1
    assert s.dispatch["ct"] == pytest.approx(30.0)
    assert s.lam["A"] == pytest.approx(50.0)
    with pytest.raises(ModelError):
        ThreePart(status="maybe")


def test_free_unit_not_committed_by_the_source_is_refused():
    p = two_node()
    p.rows["line"] = Row("line", {"n2": -1.0}, 500.0)
    s = p.solve()
    q = p.copy()
    q.add_offer(Offer("new", "n1", Curve.blocks([(10, 5.0)]), three_part=ThreePart(min_mw=1.0)))
    with pytest.raises(ClearingError, match="did not commit"):
        q.solve(source=s)


def test_bounded_slack_on_balance_and_requirements():
    """CAISO, beyond the rows (`Relaxation.also`): a reserve requirement short in the scheduling run at its
    $2,500 scheduling penalty is priced at the $250 pricing parameter, the shortfall held at the scheduling run's MW
    (+ delta)."""
    p = Problem()
    p.add_area(AreaSpec("A", price_cap=4900.0))
    p.add_node(Node("n", "A", load=100.0))
    p.add_offer(Offer("g", "n", Curve.blocks([(110, 20.0)])))
    p.add_product(Product("SPIN", "up", 10, True, False))
    p.add_reserve_offer(ReserveOffer("g", "SPIN", 30, 0.0))
    p.add_requirement(ReserveRequirement("spin", {"SPIN"}, "min", 30.0, DemandCurve(((math.inf, 2500.0),))))
    runs = [Run("sched", "dispatch", (), "t", "free", None, set()),
            Run("price", "pricing", ("curves", "retain"), "t", "fixed", "sched", {"lmp", "SPIN"})]
    tr = {"curves": RequirementCurves({"spin": DemandCurve(((math.inf, 250.0),))}),
          "retain": Relaxation("bounded_slack", delta=1.0, also={"balance", "requirement"})}
    res = Chain(runs, transforms=tr, tables={"t": None}).solve(p)
    s, q = res["sched"], res["price"]
    assert s.reserve_shortfall["spin"] == pytest.approx(20.0)            # 10 MW of headroom for 30 MW of SPIN
    assert s.sigma["spin"] == pytest.approx(2500.0)
    assert q.reserve_shortfall["spin"] == pytest.approx(20.0)
    assert q.sigma["spin"] == pytest.approx(250.0)
    assert res.mcp("SPIN", "g") == pytest.approx(250.0)
    assert q.info["bounded"] == {("requirement", "spin"): "bounded_slack"}
    # without `also` only rows are bounded (the original meaning of bounded_slack is unchanged)
    tr["retain"] = Relaxation("bounded_slack", delta=1.0)
    res = Chain(runs, transforms=tr, tables={"t": None}).solve(p)
    assert "bounded" not in res["price"].info
