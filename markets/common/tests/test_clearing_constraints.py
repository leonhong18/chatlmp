"""Soft constraints and penalty tables: banded steps, kV tiers, per-run tables, collective application per
facility, rows priced at an external shadow price, the three relaxation strategies, and the penalty-priced flag on
every dual."""
from __future__ import annotations

import math

import pytest

from chatlmp_markets.clearing import (KV_TIERS_ERCOT, AreaSpec, ConstraintError, Curve, KvTiers, Node, Offer,
                                      PenaltyRule, PenaltyTable, Problem, Relaxation, Row, SolveOptions, bands,
                                      branch_rows, price_output)
from chatlmp_markets.model import ModelError, PenaltyClass


def test_ercot_kv_tiers_equal_the_core_kv_band():
    from chatlmp.engine.scopf import kv_band

    for kv in (0, 1, 1.99, 2, 12.5, 69, 99.9, 100, 115, 138, 199.9, 200, 345, 500, 765):
        assert KV_TIERS_ERCOT.tier(kv) == kv_band(kv)
    with pytest.raises(ModelError):
        KvTiers(((100, "a"), (50, "b")))


def test_penalty_table_first_match_with_wildcards():
    t = PenaltyTable("pen.da", (PenaltyRule("base", "345 kV", "p345"), PenaltyRule("base", "*", "pbase"),
                                PenaltyRule("*", "*", "pdefault")), KV_TIERS_ERCOT)
    assert t.lookup("base", 345) == "p345"
    assert t.lookup("base", 138) == "pbase"
    assert t.lookup("ctg", 345) == "pdefault"
    assert PenaltyTable("x", (PenaltyRule("ctg", "*", "p"),)).lookup("base", 100) is None


def test_bands_in_percent_and_margin_mw_and_their_checks():
    pct = PenaltyClass("miso", ((0, 500), (2, 1000), (4, 2000)), "pct")
    assert bands(pct, 250.0) == [(5.0, 500.0), (5.0, 1000.0), (math.inf, 2000.0)]
    nyiso = PenaltyClass("tsc", ((0, 200), (5, 350), (10, 600)), "margin_mw")
    assert bands(nyiso, 999.0) == [(5.0, 200.0), (5.0, 350.0), (math.inf, 600.0)]
    with pytest.raises(ConstraintError):
        bands(PenaltyClass("late", ((1, 100),), "pct"), 100)
    with pytest.raises(ConstraintError):
        bands(PenaltyClass("down", ((0, 100), (1, 50)), "margin_mw"), 100)
    ext = PenaltyClass("m2m", (), "margin_mw", external="m2m.fg1")
    assert bands(ext, 100, {"m2m.fg1": 37.5}) == [(math.inf, 37.5)]
    with pytest.raises(ConstraintError):
        bands(ext, 100, {})


def two_node(limit=50.0, load=100.0, cheap=10.0, dear=2000.0, **row):
    """Cheap supply at n1 (the reference), dear supply and the load at n2; one row on the n1→n2 path. A withdrawal
    at n2 flows over it, so its shift factor at n2 is −1."""
    p = Problem()
    p.add_area(AreaSpec("A"))
    p.add_node(Node("n1", "A"))
    p.add_node(Node("n2", "A", load=load))
    p.add_offer(Offer("g1", "n1", Curve.blocks([(300, cheap)])))
    p.add_offer(Offer("g2", "n2", Curve.blocks([(300, dear)])))
    p.add_row(Row("line", {"n2": -1.0}, limit, **row))
    return p


VRL = PenaltyClass("vrl", ((0, 1500.0),), "margin_mw")
STEPS = PenaltyClass("steps", ((0, 200.0), (10, 600.0), (30, 2500.0)), "margin_mw")


def test_hard_row_is_priced_by_redispatch_and_not_flagged():
    s = two_node().solve()
    assert s.mu["line"] == pytest.approx(1990.0)
    assert s.lmp("n2") == pytest.approx(2000.0)
    assert s.violation["line"] == 0.0
    assert s.penalty_priced[("constraint", "line")] is False


def test_banded_steps_price_the_band_the_violation_reaches():
    p = two_node(penalty="steps")
    s = p.solve(SolveOptions(classes=[STEPS]))
    # 50 MW over: 10 at $200, 20 at $600, 20 at $2500 — but $2500 > the $1990 redispatch, so it stops at 30 MW over
    assert s.violation["line"] == pytest.approx(30.0)
    assert s.mu["line"] == pytest.approx(1990.0)  # the redispatch prices it: band 3 is not reached
    assert s.penalty_priced[("constraint", "line")] is True  # the slack is in use
    s2 = two_node(penalty="steps", load=75.0).solve(SolveOptions(classes=[STEPS]))
    assert s2.violation["line"] == pytest.approx(25.0)
    assert s2.mu["line"] == pytest.approx(600.0)  # inside band 2
    assert s2.lmp("n2") == pytest.approx(610.0)
    assert s2.objective == pytest.approx(75 * 10 + 10 * 200 + 15 * 600)


def test_penalty_table_per_run_with_kv_tiers():
    tbl = PenaltyTable("pen.dispatch", (PenaltyRule("base", "345 kV", "vrl"), PenaltyRule("base", "*", "steps")),
                       KV_TIERS_ERCOT)
    s = two_node(kv=345).solve(SolveOptions(penalties=tbl, classes=[VRL, STEPS]))
    assert s.mu["line"] == pytest.approx(1500.0) and s.violation["line"] == pytest.approx(50.0)
    s = two_node(kv=138).solve(SolveOptions(penalties=tbl, classes=[VRL, STEPS]))
    assert s.violation["line"] == pytest.approx(30.0)
    # a pricing run with its own table: dispatch at the scheduling penalties, prices at the pricing ones
    pricing = PenaltyTable("pen.pricing", (PenaltyRule("*", "*", "cheap"),))
    cheap = PenaltyClass("cheap", ((0, 400.0),), "margin_mw")
    s = two_node(kv=345).solve(SolveOptions(penalties=tbl, pricing_penalties=pricing, classes=[VRL, STEPS, cheap]))
    assert s.info["pricing_run"]
    assert s.violation["line"] == pytest.approx(50.0) and s.mu["line"] == pytest.approx(400.0)
    with pytest.raises(ConstraintError):
        two_node(kv=345).solve(SolveOptions(penalties=tbl, classes=[STEPS]))


def test_collective_penalty_applies_once_per_facility():
    """NYISO: the curve applies collectively to every contingency row of one facility. Two rows on one facility
    share one slack: the facility pays for its largest violation once."""
    def build(collective):
        pc = PenaltyClass("tsc", ((0, 300.0),), "margin_mw", collective=collective)
        p = Problem()
        p.add_area("A")
        p.add_node("n1", "A")
        p.add_node("n2", "A", load=100.0)
        p.add_offer(Offer("g1", "n1", Curve.blocks([(300, 10.0)])))
        p.add_offer(Offer("g2", "n2", Curve.blocks([(300, 500.0)])))
        p.add_row(Row("fac|base", {"n2": -1.0}, 60.0, facility="FAC", penalty="tsc"))
        p.add_row(Row("fac|ctg1", {"n2": -0.9}, 50.0, facility="FAC", penalty="tsc"))
        return p.solve(SolveOptions(classes=[pc]))
    one = build(True)
    two = build(False)
    # collective: the shared slack covers both rows (base needs 40, ctg 40); paid once at $300
    assert one.violation["fac|base"] == pytest.approx(40.0) and one.violation["fac|ctg1"] == pytest.approx(40.0)
    assert one.objective == pytest.approx(100 * 10 + 40 * 300)
    assert one.mu["fac|base"] + one.mu["fac|ctg1"] == pytest.approx(300.0)  # the shared slack caps their sum
    # separately, each row pays for its own violation: a MW of g2 ($490 dearer) then saves $300 + 0.9 × $300, so g2
    # runs until the base row clears (40 MW) and the contingency row keeps 4 MW of slack
    assert two.objective == pytest.approx(60 * 10 + 40 * 500 + 4 * 300)
    assert two.lmp("n2") == pytest.approx(500.0)
    assert two.violation["fac|base"] == pytest.approx(0.0) and two.violation["fac|ctg1"] == pytest.approx(4.0)
    assert all(one.penalty_priced[("constraint", r)] for r in ("fac|base", "fac|ctg1"))


def test_row_priced_at_an_external_shadow_price():
    m2m = PenaltyClass("m2m", (), "margin_mw", external="miso.sp.fg7")
    s = two_node(penalty="m2m").solve(SolveOptions(classes=[m2m], external={"miso.sp.fg7": 85.25}))
    assert s.mu["line"] == pytest.approx(85.25)
    assert s.lmp("n2") == pytest.approx(10 + 85.25)
    assert s.penalty_priced[("constraint", "line")]
    with pytest.raises(ConstraintError):
        two_node(penalty="m2m").solve(SolveOptions(classes=[m2m]))


def test_relaxation_raise_to_flow_prices_the_row_at_its_penalty():
    """SPP: the limit is raised to the solved flow; the row binds there priced at about its VRL."""
    s = two_node(penalty="vrl").solve(SolveOptions(classes=[VRL], relaxation=Relaxation("raise_to_flow")))
    assert s.relaxed == {"line": "raise_to_flow"}
    assert s.violation["line"] == pytest.approx(50.0)  # the dispatch run's violation
    assert s.mu["line"] == pytest.approx(1500.0)
    assert s.penalty_priced[("constraint", "line")]
    # banded: the dispatch violation reaches band 2, the raised row is priced at band 1
    s = two_node(penalty="steps", load=75.0).solve(SolveOptions(classes=[STEPS],
                                                                relaxation=Relaxation("raise_to_flow")))
    assert s.violation["line"] == pytest.approx(25.0) and s.mu["line"] == pytest.approx(200.0)


def test_relaxation_over_relax_keeps_the_penalty_out_of_prices():
    """MISO: the limit is raised past the solved flow (+1%), so the row no longer binds."""
    s = two_node(penalty="vrl").solve(SolveOptions(classes=[VRL], relaxation=Relaxation("over_relax", over=0.01)))
    assert s.relaxed == {"line": "over_relax"}
    assert s.mu["line"] == pytest.approx(0.0, abs=1e-9)
    assert s.lmp("n2") == pytest.approx(10.0)
    assert s.penalty_priced[("constraint", "line")] is False
    # rows of other classes are left alone
    s2 = two_node(penalty="vrl").solve(SolveOptions(classes=[VRL],
                                                    relaxation=Relaxation("over_relax", classes={"ctg"})))
    assert s2.relaxed == {} and s2.mu["line"] == pytest.approx(1500.0)


def test_relaxation_bounded_slack_prices_at_the_pricing_parameter():
    """CAISO: the pricing run keeps the scheduling run's relaxation as a slack bounded a little beyond it,
    priced at the pricing table's parameter."""
    sched = PenaltyTable("sched", (PenaltyRule("*", "*", "vrl"),))
    prc = PenaltyTable("prc", (PenaltyRule("*", "*", "param"),))
    param = PenaltyClass("param", ((0, 1000.0),), "margin_mw")
    s = two_node().solve(SolveOptions(penalties=sched, pricing_penalties=prc, classes=[VRL, param],
                                      relaxation=Relaxation("bounded_slack", delta=1.0)))
    assert s.relaxed == {"line": "bounded_slack"}
    assert s.violation["line"] == pytest.approx(50.0)
    assert s.mu["line"] == pytest.approx(1000.0)
    assert s.lmp("n2") == pytest.approx(1010.0)
    assert s.penalty_priced[("constraint", "line")]


def test_balance_shortage_and_surplus_prices_are_flagged():
    p = Problem()
    p.add_area(AreaSpec("A", price_cap=9000.0, price_floor=-250.0))
    p.add_node("n", "A", load=500.0)
    p.add_offer(Offer("g", "n", Curve.blocks([(400, 30.0)])))
    s = p.solve()
    assert s.lam["A"] == pytest.approx(9000.0) and s.shortage["A"] == pytest.approx(100.0)
    assert s.penalty_priced[("balance", "A")]
    q = Problem()
    q.add_area(AreaSpec("A", price_floor=-250.0))
    q.add_node("n", "A", load=50.0)
    q.add_offer(Offer("g", "n", Curve.blocks([(400, 30.0)]), min_mw=80))
    s = q.solve()
    assert s.lam["A"] == pytest.approx(-250.0) and s.shortage["A"] == pytest.approx(-30.0)
    assert s.penalty_priced[("balance", "A")]
    r = Problem()
    r.add_area(AreaSpec("A"))
    r.add_node("n", "A", load=500.0)
    r.add_offer(Offer("g", "n", Curve.blocks([(400, 30.0)])))
    assert r.solve().status == "Infeasible"


def test_every_dual_carries_its_flag_into_the_price_output():
    from datetime import date, datetime, timezone

    s = two_node(penalty="vrl").solve(SolveOptions(classes=[VRL]))
    out = price_output(s, market="toy", run="dispatch", interval_end=datetime(2026, 1, 9, 6, tzinfo=timezone.utc),
                       stamp="m1-test", params_as_of=date(2026, 1, 9), aggregates={"hub": {"n1": 1, "n2": 1}})
    flags = out.penalty_priced
    assert flags[("constraint", "line")] is True and flags[("balance", "A")] is False
    assert out.prices["n2"]["lmp"] == pytest.approx(1510.0)
    assert out.prices["hub"]["lmp"] == pytest.approx((10 + 1510) / 2)
    assert {d.kind for d in out.duals} == {"balance", "constraint"}


def test_branch_rows_are_both_directions_of_one_facility():
    up, dn = branch_rows("L1", {"n2": -1.0}, 50.0, kv=345, cls="ctg")
    assert (up.id, dn.id) == ("L1:+", "L1:-") and up.facility == dn.facility == "L1"
    assert dn.nodes == {"n2": 1.0} and dn.upper == 50.0 and up.kv == 345 and dn.cls == "ctg"
    p = two_node(limit=1e9)
    p.add_rows(branch_rows("L1", {"n2": -1.0}, 50.0))
    s = p.solve()
    assert s.mu["L1:+"] == pytest.approx(1990.0) and s.mu["L1:-"] == pytest.approx(0.0)
    with pytest.raises(ModelError):
        Row("bad", {"n": 1.0}, None)
    with pytest.raises(ModelError):
        Row("bad", {"n": 1.0}, 10.0, lower=20.0)
