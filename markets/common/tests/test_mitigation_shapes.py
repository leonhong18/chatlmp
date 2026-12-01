"""The mitigation gate for the other three mitigation shapes: a PJM-shaped pivotal-supplier toy, a conduct-and-impact
toy with a failed and a passed conduct test, and a CAISO-shaped path-assessment toy. Every expected number is worked by hand in
the test's comment. Each world has two nodes and one line (SF: w 0, h −1), and W1 at $20 with room to spare.
"""
from __future__ import annotations

import pytest

from chatlmp_markets.clearing import AreaSpec, Curve, Node, Offer, Problem, Row, SolveOptions, ThreePart, assemble
from chatlmp_markets.clearing.mitigation import (WHAT_IF_ONLY, ConductImpact, DCPAParams, DynamicPathAssessment,
                                                 MitigationError, MitigationStep, ThreePivotalSupplier, Threshold,
                                                 TPSParams)

LIMIT = 100.0


def world(load_h: float, pocket: dict[str, tuple[float, float]], *, load_w: float = 50.0) -> Problem:
    """`pocket` {unit: (MW, $/MWh)} at node h, behind a 100 MW line from w."""
    p = Problem()
    p.add_area(AreaSpec("sys"))
    p.add_node(Node("w", "sys", load=load_w))
    p.add_node(Node("h", "sys", load=load_h))
    p.add_offer(Offer("W1", "w", Curve.blocks([(2000.0, 20.0)])))
    for oid, (mw, price) in pocket.items():
        p.add_offer(Offer(oid, "h", Curve.blocks([(mw, price)])))
    p.add_row(Row("WH", {"h": -1.0}, LIMIT))
    return p


def lmp(sol, node: str) -> float:
    return assemble(sol)[node]["lmp"]


def schedule(oid: str, mw: float, price: float) -> Offer:
    return Offer(oid, "h", Curve.blocks([(mw, price)]))


# ---- PJM: three pivotal suppliers ------------------------------------------------------------------------------------
#   Load 170 at h, so 70 MW of relief is needed (unconstrained LMP $20).
#   Cost schedules: X 60 at $30, Y 50 at $32, Z 40 at $34, V 36 at $36, U 20 at $38. Relief prices are cost − 20.
#   The relief curve: X 60 at $10, then Y at $12 reaches 70, so the clearing price is $12 and the 150% screen $18.
#   Every unit is at or under $18 (U exactly), so supply is X 60, Y 50, Z 40, V 36, U 20 = 206.
#   Left after a supplier and the two largest others:
#     X, Y or Z: 206 − 60 − 50 − 40 = 56 < 70, fails.  V: 206 − 36 − 60 − 50 = 60 < 70, fails.
#     U: 206 − 20 − 60 − 50 = 76 ≥ 70, passes.
#   Price schedules: X $120, Y $90, Z $150, V $25, U $200. As offered: V 36 at $25, then Y (Z costs more): LMP_h = $90.
#   Mitigated: X, Y and Z go to cost; V keeps $25 (its price schedule is cheaper); U passed and stays at $200.
#   Merit: V 36 at $25, X 34 of 60 at $30: LMP_h = $30.
PRICES = {"X": (60.0, 120.0), "Y": (50.0, 90.0), "Z": (40.0, 150.0), "V": (36.0, 25.0), "U": (20.0, 200.0)}
COSTS = {k: schedule(k, *v) for k, v in {"X": (60.0, 30.0), "Y": (50.0, 32.0), "Z": (40.0, 34.0), "V": (36.0, 36.0),
                                         "U": (20.0, 38.0)}.items()}
TPS = TPSParams(n_pivotal=3, price_screen=1.5, min_sf=0.0, committed_hours=1.0)
TPS_OWNERS = {"W1": "W", "X": "X", "Y": "Y", "Z": "Z", "V": "V", "U": "U"}


@pytest.fixture(scope="module")
def tps():
    return ThreePivotalSupplier(TPS, TPS_OWNERS, COSTS).run(world(170.0, PRICES))


def test_the_relief_market_matches_the_worked_numbers(tps):
    m = tps.tests[0].metrics
    assert m["relief_needed"] == pytest.approx(70.0)
    assert m["clearing"] == pytest.approx(12.0)
    assert m["screen"] == pytest.approx(18.0)
    assert m["supply"] == pytest.approx(206.0)


def test_each_supplier_jointly_with_the_two_largest_others(tps):
    t = tps.tests[0]
    assert not t.passed and set(t.metrics["failing"]) == {"X", "Y", "Z", "V"}
    assert t.metrics["lowest_remaining"] == pytest.approx(56.0)


def test_the_failing_units_take_the_cheaper_schedule(tps):
    rules = {m.offer: m.rule for m in tps.mitigated}
    assert rules == {"X": "cost_schedule", "Y": "cost_schedule", "Z": "cost_schedule", "V": "price_schedule_kept"}
    assert set(tps.offers) == {"X", "Y", "Z"} and tps.offers["X"].pieces()[0].price == 30.0


def test_the_passing_supplier_keeps_its_offer(tps):
    assert tps.problem.offers["U"].pieces()[0].price == 200.0


def test_the_price_before_and_after(tps):
    assert lmp(tps.reference, "h") == pytest.approx(90.0, abs=1e-4)
    assert lmp(tps.final, "h") == pytest.approx(30.0, abs=1e-4)
    assert lmp(tps.final, "w") == pytest.approx(20.0, abs=1e-4)


def test_a_row_that_does_not_overflow_passes():
    t = ThreePivotalSupplier(TPS, TPS_OWNERS, COSTS).run(world(90.0, PRICES)).tests[0]
    assert t.passed and t.metrics["relief_needed"] < 0


def test_a_given_relief_requirement_replaces_the_overflow():
    # 206 − 20 − 60 − 50 = 76 < 80, so U now fails as well
    r = ThreePivotalSupplier(TPS, TPS_OWNERS, COSTS, required={"WH": 80.0}).run(world(170.0, PRICES))
    assert set(r.tests[0].metrics["failing"]) == {"X", "Y", "Z", "V", "U"}


def test_more_competition_passes_the_test():
    # five extra suppliers of 40 MW at cost $30: supply 406, and 406 − 60 − 50 − 40 = 256 ≥ 70 for every supplier
    extra = {f"N{k}": (40.0, 30.0) for k in range(5)}
    owners = dict(TPS_OWNERS) | {k: k for k in extra}
    r = ThreePivotalSupplier(TPS, owners, COSTS | {k: schedule(k, *v) for k, v in extra.items()}).run(
        world(170.0, PRICES | extra))
    assert r.tests[0].passed and r.mitigated == ()


def test_affiliates_are_aggregated_into_one_supplier():
    owners = dict(TPS_OWNERS) | {"Z": "X", "V": "X"}  # X 136 alone: without X and the next two (Y, U) nothing is left
    r = ThreePivotalSupplier(TPS, owners, COSTS).run(world(170.0, PRICES))
    assert "X" in r.tests[0].metrics["failing"]
    assert r.tests[0].metrics["lowest_remaining"] == pytest.approx(0.0)


def test_the_screen_excludes_supply_above_it():
    # a screen of 1.25: $15, so V ($16) and U ($18) leave the market: supply X 60, Y 50, Z 40 = 150 and everyone fails
    r = ThreePivotalSupplier(TPSParams(3, 1.25, 0.0, 1.0), TPS_OWNERS, COSTS).run(world(170.0, PRICES))
    assert r.tests[0].metrics["supply"] == pytest.approx(150.0)
    assert set(r.tests[0].metrics["failing"]) == {"X", "Y", "Z"}  # V and U hold no supply inside the screen


def test_the_committed_period_decides_the_schedule_with_start_up_and_no_load():
    # the price schedule's energy is cheaper ($35 against $40), but its no-load is $500/h. At 60 MW over 4 h:
    #   price: (500 + 60·35)·4 = 10400; cost: (0 + 60·40)·4 = 9600, so the cost schedule is the cheaper one.
    p = Problem()
    p.add_area(AreaSpec("sys"))
    p.add_node(Node("w", "sys", load=50.0))
    p.add_node(Node("h", "sys", load=160.0))
    p.add_offer(Offer("W1", "w", Curve.blocks([(500.0, 20.0)])))
    p.add_offer(Offer("A", "h", Curve.blocks([(60.0, 35.0)]), three_part=ThreePart(no_load=500.0, status="on")))
    p.add_row(Row("r", {"h": -1.0}, 100.0))
    cost = {"A": Offer("A", "h", Curve.blocks([(60.0, 40.0)]), three_part=ThreePart(status="on"))}
    long = ThreePivotalSupplier(TPSParams(3, 1.5, 0.0, 4.0), {"W1": "W", "A": "A"}, cost).run(p)
    assert [m.rule for m in long.mitigated] == ["cost_schedule"]
    assert long.offers["A"].three_part.no_load == 0.0


def test_a_price_schedule_cheaper_for_the_period_is_kept():
    # no no-load this time: $35 against $40, so the price schedule stays
    p = Problem()
    p.add_area(AreaSpec("sys"))
    p.add_node(Node("w", "sys", load=50.0))
    p.add_node(Node("h", "sys", load=160.0))
    p.add_offer(Offer("W1", "w", Curve.blocks([(500.0, 20.0)])))
    p.add_offer(Offer("A", "h", Curve.blocks([(60.0, 35.0)])))
    p.add_row(Row("r", {"h": -1.0}, 100.0))
    r = ThreePivotalSupplier(TPSParams(3, 1.5, 0.0, 4.0), {"W1": "W", "A": "A"}, {"A": schedule("A", 60.0, 40.0)}).run(p)
    assert [m.rule for m in r.mitigated] == ["price_schedule_kept"] and r.offers == {}


def test_a_failing_unit_without_a_cost_schedule_is_refused():
    with pytest.raises(MitigationError, match="cost schedule"):
        ThreePivotalSupplier(TPS, TPS_OWNERS, {}).run(world(170.0, PRICES))


# ---- conduct and impact -----------------------------------------------------------------------------------------------
#   A single node, load L. C 100 at $20, B 50 at $40 (reference $30), A 50 at $150 (reference $30).
#   Conduct, the lower of 300% (= $120) and $100 above reference (= $130): B at $40 passes; A at $150 fails.
#   Load 170: A is marginal at $150. At A's reference: C 100, A 50 at $30, B 20 at $40, LMP $40.
#   Impact, lower of 200% of $40 above (= $120) and $100 above (= $140): $150 ≥ $120, so A is mitigated, LMP $40.
#   Load 120: as offered C 100, B 20 at $40, LMP $40; at reference C 100, A 20 of 50 at $30, LMP $30.
#   Impact: $40 is below min(30 + 60, 130) = $90, so A's conduct fails but it passes impact and keeps its offer.
CONDUCT = Threshold(pct=3.0, adder=100.0)
IMPACT = Threshold(pct=2.0, adder=100.0)


def node(load: float) -> Problem:
    p = Problem()
    p.add_area(AreaSpec("sys"))
    p.add_node(Node("n", "sys", load=load))
    p.add_offer(Offer("C", "n", Curve.blocks([(100.0, 20.0)])))
    p.add_offer(Offer("B", "n", Curve.blocks([(50.0, 40.0)])))
    p.add_offer(Offer("A", "n", Curve.blocks([(50.0, 150.0)])))
    return p


def ci(**kw) -> ConductImpact:
    args = dict(conduct={"bca": CONDUCT}, impact={"bca": IMPACT}, groups={"A": "bca", "B": "bca"},
                references={"A": 30.0, "B": 30.0}, scope="own_node")
    return ConductImpact(**(args | kw))


def by(res, kind: str) -> dict:
    return {t.subject: t for t in res.tests if t.kind == kind}


def test_a_failed_and_a_passed_conduct_test():
    r = ci().run(node(170.0))
    c = by(r, "conduct")
    assert c["B"].passed and not c["A"].passed
    assert c["A"].metrics["limit"] == pytest.approx(120.0) and c["A"].metrics["offer"] == pytest.approx(150.0)


def test_conduct_and_impact_failed_mitigates_to_the_reference():
    r = ci().run(node(170.0))
    assert not by(r, "impact")["A"].passed
    assert lmp(r.reference, "n") == pytest.approx(150.0, abs=1e-4)
    assert lmp(r.final, "n") == pytest.approx(40.0, abs=1e-4)
    assert [m.offer for m in r.mitigated] == ["A"] and r.offers["A"].pieces()[0].price == 30.0


def test_conduct_failed_but_no_impact_leaves_the_offer():
    r = ci().run(node(120.0))
    assert not by(r, "conduct")["A"].passed and by(r, "impact")["A"].passed
    assert r.mitigated == () and r.offers == {}
    assert lmp(r.final, "n") == pytest.approx(40.0, abs=1e-4)


def test_an_offer_passing_conduct_is_not_impact_tested():
    assert "B" not in by(ci().run(node(170.0)), "impact")


def test_an_offer_out_of_scope_is_not_tested():
    r = ci(groups={"B": "bca"}).run(node(170.0))
    assert set(by(r, "conduct")) == {"B"} and r.mitigated == ()


def test_the_exemption_below_a_price():
    exempt = Threshold(pct=0.5, adder=5.0, exempt_below=25.0)
    r = ci(conduct={"bca": exempt}, groups={"C": "bca"}, references={"C": 5.0}).run(node(170.0))
    assert by(r, "conduct")["C"].passed  # $20 is above the $7.5 limit but below the $25 exemption


def test_the_higher_of_the_two_conduct_limits():
    # the higher of 50% ($45) and $5 ($35) is $45, so B at $40 passes; with "lower" its $35 limit fails it
    high = Threshold(pct=0.5, adder=5.0, combine="higher")
    assert by(ci(conduct={"bca": high}).run(node(170.0)), "conduct")["B"].passed
    low = Threshold(pct=0.5, adder=5.0)
    assert not by(ci(conduct={"bca": low}).run(node(170.0)), "conduct")["B"].passed


def test_a_reference_curve_is_compared_point_by_point():
    # B's offer is flat at $40; the reference falls short only over the first half (a $15 limit below 25 MW)
    ref = Curve(((0.0, 10.0), (25.0, 10.0), (25.0, 60.0), (50.0, 60.0)), "slope")
    c = by(ci(conduct={"bca": Threshold(pct=0.5)}, groups={"B": "bca"}, references={"B": ref}).run(node(170.0)), "conduct")
    assert not c["B"].passed and c["B"].metrics["limit"] == pytest.approx(15.0)


def test_lower_of_keeps_the_offer_where_it_is_already_below_the_reference():
    ref = Curve(((0.0, 30.0), (25.0, 30.0), (25.0, 200.0), (50.0, 200.0)), "slope")
    r = ci(groups={"A": "bca"}, references={"A": ref}, mitigate_to="lower_of").run(node(170.0))
    assert [(s.width, s.price) for s in r.offers["A"].pieces()] == [(25.0, 30.0), (25.0, 150.0)]


def test_lower_of_a_falling_reference_is_refused_not_cleared_out_of_order():
    """A reference whose price falls (here $200 then $30) makes the lower-of offer fall too, $150 then $30, which an LP
    fills cheapest first; the rewritten offer is refused where it enters the problem (pre-cut segments whose prices
    fall). The neighbouring test keeps its point with a reference that rises."""
    from chatlmp_markets.clearing.curves import CurveError

    ref = Curve(((0.0, 200.0), (25.0, 200.0), (25.0, 30.0), (50.0, 30.0)), "slope")
    with pytest.raises(CurveError, match="offer 'A'.*falls"):
        ci(groups={"A": "bca"}, references={"A": ref}, mitigate_to="lower_of").run(node(170.0))


def test_impact_at_any_node_of_the_area():
    # A is at node a, on the cheap side of the line: its own LMP moves $0, but the far node is impacted
    p = Problem()
    p.add_area(AreaSpec("sys"))
    p.add_node(Node("a", "sys", load=0.0))
    p.add_node(Node("b", "sys", load=100.0))
    p.add_offer(Offer("C", "a", Curve.blocks([(500.0, 20.0)])))
    p.add_offer(Offer("A", "b", Curve.blocks([(100.0, 150.0)])))
    p.add_row(Row("ab", {"b": -1.0}, 60.0))
    th = Threshold(adder=25.0)
    r = ConductImpact({"f": Threshold(adder=10.0)}, {"f": th}, {"A": "f"}, {"A": 30.0}, "area").run(p)
    assert by(r, "impact")["A"].metrics["node"] == "b" and [m.offer for m in r.mitigated] == ["A"]


def test_a_group_without_thresholds_is_refused():
    with pytest.raises(MitigationError, match="threshold"):
        ci(impact={}).run(node(170.0))


def test_a_threshold_needs_a_limit():
    with pytest.raises(MitigationError, match="pct, adder"):
        Threshold()


# ---- CAISO: dynamic competitive path assessment --------------------------------------------------------------------
#   Portfolios at h, each a counter-flow supplier with SF −1: P1 60 at $300, P2 50 at $250, P3 40 at $200, P4 30 at $35,
#   P5 25 at $30, P6 20 at $32. Total supply 225; the three largest removed leaves 75.
#   Non-competitive case, load 180: 80 MW of counter-flow is dispatched and 75 < 80. Merit: P5 25, P6 20, P4 30 = 75,
#   P3 5 at $200: LMP_h = $200, LMP_w = $20, μ = $180. The non-competitive component at h is +$180, so the competitive
#   LMP is $20, and bids go to min(bid, max(DEB, 20)). DEBs: P1 $50, P2 $48, P3 $45, P4 $40, P5 $33, P6 $34.
#   P1, P2 and P3 fall to their DEBs; P4, P5 and P6 are already below. Merit again: 75 MW, then P3 5 at $45: LMP_h = $45.
#   Competitive case, load 170: 70 MW dispatched, 75 ≥ 70, nothing is mitigated, P4 marginal (25 of 30): LMP_h = $35.
POCKET = {"P1": (60.0, 300.0), "P2": (50.0, 250.0), "P3": (40.0, 200.0), "P4": (30.0, 35.0), "P5": (25.0, 30.0),
          "P6": (20.0, 32.0)}
PORTFOLIOS = {k: k for k in POCKET} | {"W1": "W"}
DEBS = {"P1": 50.0, "P2": 48.0, "P3": 45.0, "P4": 40.0, "P5": 33.0, "P6": 34.0}
DCPA = DCPAParams(n_pivotal=3, min_sf=0.0)


@pytest.fixture(scope="module")
def dcpa():
    return DynamicPathAssessment(DCPA, PORTFOLIOS, DEBS).run(world(180.0, POCKET))


def test_the_path_assessment_matches_the_worked_numbers(dcpa):
    t = dcpa.tests[0]
    assert not t.passed
    assert t.metrics["supply"] == pytest.approx(225.0) and t.metrics["demand"] == pytest.approx(80.0)
    assert t.metrics["remaining"] == pytest.approx(75.0) and set(t.metrics["removed"]) == {"P1", "P2", "P3"}


def test_bids_go_to_the_higher_of_deb_and_the_competitive_lmp(dcpa):
    assert set(dcpa.offers) == {"P1", "P2", "P3"}
    assert dcpa.offers["P1"].pieces()[0].price == pytest.approx(50.0)
    assert dcpa.offers["P3"].pieces()[0].price == pytest.approx(45.0)
    assert lmp(dcpa.reference, "h") == pytest.approx(200.0, abs=1e-4)
    assert lmp(dcpa.final, "h") == pytest.approx(45.0, abs=1e-4)


def test_a_competitive_path_mitigates_nothing():
    r = DynamicPathAssessment(DCPA, PORTFOLIOS, DEBS).run(world(170.0, POCKET))
    assert r.tests[0].passed and r.offers == {}
    assert lmp(r.final, "h") == pytest.approx(35.0, abs=1e-4)


def test_only_net_sellers_can_be_removed():
    # P1 serves 1,000 MW of its own load, so it is not a net seller: the three removed are P2, P3 and P4, leaving 105 ≥ 80
    r = DynamicPathAssessment(DCPA, PORTFOLIOS, DEBS, net_load={"P1": 1000.0}).run(world(180.0, POCKET))
    assert r.tests[0].passed and set(r.tests[0].metrics["removed"]) == {"P2", "P3", "P4"}


def test_the_competitive_lmp_binds_where_it_is_above_the_deb():
    # W1 at $90 gives a competitive LMP of $90, above every DEB: P3 falls to $90, not $45, and sets LMP_h
    p = Problem()
    p.add_area(AreaSpec("sys"))
    p.add_node(Node("w", "sys", load=50.0))
    p.add_node(Node("h", "sys", load=180.0))
    p.add_offer(Offer("W1", "w", Curve.blocks([(2000.0, 90.0)])))
    for oid, (mw, price) in POCKET.items():
        p.add_offer(Offer(oid, "h", Curve.blocks([(mw, price)])))
    p.add_row(Row("WH", {"h": -1.0}, LIMIT))
    r = DynamicPathAssessment(DCPA, PORTFOLIOS, DEBS).run(p)
    assert r.offers["P3"].pieces()[0].price == pytest.approx(90.0)
    assert lmp(r.final, "h") == pytest.approx(90.0, abs=1e-4)


def test_a_row_that_does_not_bind_is_not_assessed():
    assert DynamicPathAssessment(DCPA, PORTFOLIOS, DEBS).run(world(90.0, POCKET)).tests == ()


def test_a_mitigated_bid_without_a_deb_is_refused():
    with pytest.raises(MitigationError, match="Default Energy Bid"):
        DynamicPathAssessment(DCPA, PORTFOLIOS, {}).run(world(180.0, POCKET))


# ---- the interface, across shapes ---------------------------------------------------------------------------------------
@pytest.mark.parametrize("step, world_", [
    (ThreePivotalSupplier(TPS, TPS_OWNERS, COSTS), world(170.0, PRICES)),
    (ci(), node(170.0)),
    (DynamicPathAssessment(DCPA, PORTFOLIOS, DEBS), world(180.0, POCKET)),
], ids=["tps", "conduct_impact", "dcpa"])
def test_each_shape_is_a_step_refuses_a_replay_and_leaves_its_input(step, world_):
    assert isinstance(step, MitigationStep) and step.shape
    with pytest.raises(MitigationError, match="forward what-if runs only"):
        step.run(world_, mode="replay")
    before = dict(world_.offers)
    r = step.run(world_)
    assert dict(world_.offers) == before and r.notice == WHAT_IF_ONLY
    assert r.summary()["notice"] == WHAT_IF_ONLY and r.final is not None and r.prices()


@pytest.mark.parametrize("step, world_", [
    (ThreePivotalSupplier(TPS, TPS_OWNERS, COSTS), world(170.0, PRICES)),
    (ci(), node(170.0)),
    (DynamicPathAssessment(DCPA, PORTFOLIOS, DEBS), world(180.0, POCKET)),
], ids=["tps", "conduct_impact", "dcpa"])
def test_clear_false_skips_the_re_clear(step, world_):
    assert step.run(world_, clear=False).final is None


def test_an_unknown_row_is_refused():
    with pytest.raises(MitigationError, match="not in the problem"):
        ThreePivotalSupplier(TPS, TPS_OWNERS, COSTS, rows=("nope",)).run(world(170.0, PRICES))
