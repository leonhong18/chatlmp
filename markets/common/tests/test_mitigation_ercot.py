"""The mitigation gate for ERCOT's two-step mitigation (NP §3.19.4, §6.5.7.3(14)): a synthetic operating hour of twelve
SCEDs, against a reference worked independently of the clearing core.

The world, two zones and one line W→H limited to 100 MW (SF: w 0, h −1, so generation at h relieves it):

    zone W  wind  30 MW at −$200 (floor −$100)   W1 370 MW at $20
    zone H  G 10 at $25    B 60 at $35 (MOC 55)  C 50 at $40 (MOC 60)  D 50 at $42 (MOC 60)
            E 40 at $44 (MOC 43)                 F 40 at $500 (MOC 65)

Load at W is 160 MW. Load at H is 272 MW (intervals 0–3), 315 MW (4–5) and 272 MW again (6–11).

Worked by hand:
- **ECI.** Every pocket unit has |SF| = 1, so effective capacity is MW: shares 60, 50, 50, 40, 40, 10 of 250, so
  ECI = 24² + 20² + 20² + 16² + 16² + 4² = 576 + 400 + 400 + 256 + 256 + 16 = 1904, below 2,300 in every interval.
- **Pivotal.** The pocket must make load − 100 MW. At 272 it needs 172: the smallest pocket left without one entity is
  250 − 60 = 190, so nobody is pivotal and the row is competitive. At 315 it needs 215: without B 190, without C or D
  200, without E or F 210 are all short (pivotal); without G 240 is enough. So the row is non-competitive in 4 and 5,
  and stays so for the rest of the hour (sticky), and B to F are flagged while G (4% share, not pivotal) never is.
- **Intervals 0–3.** Step 1 has the row. Pocket merit G 10, B 60, C 50, D 50 = 170, then E 2 of 40: LMP_H = $44.
  LMP_W = $20 (W1). No offer is flagged, so step 2 repeats it.
- **Intervals 4–5.** Step 1 has no row: 475 MW over wind 30, W1 370, G 10, B 60 = 470, then C 5 of 50: Reference
  LMP = $40 at both nodes. Step 2: E is capped at max(40 + 0.01·43, 43) = $43, F at max(40.65, 65) = $65. The pocket
  needs 215: G, B, C, D = 170, E 40 (at $43) = 210, F 5 at $65: LMP_H = $65 (it was $500 as offered). LMP_W = $20.
- **Intervals 6–11.** Load back at 272, row and flags sticky. Step 1 has no row: 432 MW over wind 30, W1 370, G 10, then
  B 22 of 60: Reference LMP = $35. Step 2: E is capped at max(35.43, 43) = $43. The pocket needs 172: G, B, C, D = 170,
  E 2 at $43: LMP_H = $43, a dollar below intervals 0–3, which is stickiness biting on the price.
- **Floor.** The wind offer rises to min(reference, −100) = −$100 in every interval.
"""
from __future__ import annotations

import pytest

from chatlmp_markets.clearing import AreaSpec, Curve, Node, Offer, Problem, Row, Solution, SolveOptions, assemble
from chatlmp_markets.clearing.mitigation import (WHAT_IF_ONLY, CCTParams, HourState, MitigationError, MitigationStep,
                                                 TwoStepSCED, WhatIfCase)

PARAMS = CCTParams(eci_threshold=2300, sf_share=1 / 3, sf_floor=0.02, relief_sf=0.02, dme_share=0.10, mitigate_sf=0.02,
                   epsilon=0.01)
OWNERS = {"wind": "A", "W1": "A", "G": "G", "B": "B", "C": "C", "D": "D", "E": "E", "F": "F"}
MOC = {"G": 30.0, "B": 55.0, "C": 60.0, "D": 60.0, "E": 43.0, "F": 65.0, "W1": 30.0, "wind": 0.0}
FLOORS = {o: -20.0 for o in OWNERS} | {"wind": -100.0}
LOAD_W = 160.0
LOAD_H = [272.0] * 4 + [315.0] * 2 + [272.0] * 6
OFFERS_W = [("wind", 30.0, -200.0), ("W1", 370.0, 20.0)]
OFFERS_H = [("G", 10.0, 25.0), ("B", 60.0, 35.0), ("C", 50.0, 40.0), ("D", 50.0, 42.0), ("E", 40.0, 44.0),
            ("F", 40.0, 500.0)]
LIMIT = 100.0


def problem(load_h: float) -> Problem:
    p = Problem(hours=1 / 12)
    p.add_area(AreaSpec("sys"))
    p.add_node(Node("w", "sys", load=LOAD_W))
    p.add_node(Node("h", "sys", load=load_h))
    for oid, mw, price in OFFERS_W:
        p.add_offer(Offer(oid, "w", Curve.blocks([(mw, price)])))
    for oid, mw, price in OFFERS_H:
        p.add_offer(Offer(oid, "h", Curve.blocks([(mw, price)])))
    p.add_row(Row("WH", {"h": -1.0}, LIMIT))
    return p


def step(**kw) -> TwoStepSCED:
    return TwoStepSCED(PARAMS, OWNERS, MOC, FLOORS, **kw)


# ---- the independent reference: merit order by hand, no solver -------------------------------------------------------
def walk(offers: list[tuple[str, float, float]], need: float) -> float:
    """The price of the block that serves the last of `need` MW, cheapest first."""
    got = 0.0
    for _, mw, price in sorted(offers, key=lambda o: o[2]):
        got += mw
        if got >= need - 1e-9:
            return price
    raise AssertionError("not enough supply")


def zone_prices(load_h: float, capped: dict[str, float]) -> tuple[float, float]:
    """(LMP_W, LMP_H) with the row in force and offers capped as given."""
    pocket = [(o, mw, min(p, capped.get(o, p))) for o, mw, p in OFFERS_H]
    return walk(OFFERS_W, LOAD_W + LIMIT), walk(pocket, load_h - LIMIT)


def reference_price(load_h: float) -> float:
    """The copper-plate price, the row removed (step 1 of a non-competitive interval)."""
    return walk(OFFERS_W + OFFERS_H, LOAD_W + load_h)


def worked_interval(k: int) -> tuple[float, float, float, float]:
    """(Reference LMP at W, at H, final LMP at W, at H) of interval k, by the module docstring's reading of the rule."""
    load = LOAD_H[k]
    noncompetitive = k >= 4
    if not noncompetitive:
        lw, lh = zone_prices(load, {})
        return lw, lh, lw, lh
    ref = reference_price(load)
    caps = {o: max(ref + 0.01 * MOC[o], MOC[o]) for o in "BCDEF"}
    lw, lh = zone_prices(load, caps)
    return ref, ref, lw, lh


HAND = {0: (20, 44, 20, 44), 4: (40, 40, 20, 65), 6: (35, 35, 20, 43)}


def test_the_oracle_agrees_with_the_hand_worked_numbers():
    for k, want in HAND.items():
        assert worked_interval(k) == want


# ---- the hour ---------------------------------------------------------------------------------------------------------
@pytest.fixture(scope="module")
def hour():
    state, out = HourState(), []
    for load in LOAD_H:
        r = step().run(problem(load), state=state)
        state = r.state
        out.append(r)
    return out


def lmp(sol: Solution, node: str) -> float:
    return assemble(sol)[node]["lmp"]


@pytest.mark.parametrize("k", range(12))
def test_every_interval_reproduces_the_worked_reference(hour, k):
    rw, rh, fw, fh = worked_interval(k)
    r = hour[k]
    assert lmp(r.reference, "w") == pytest.approx(rw, abs=1e-4)
    assert lmp(r.reference, "h") == pytest.approx(rh, abs=1e-4)
    assert lmp(r.final, "w") == pytest.approx(fw, abs=1e-4)
    assert lmp(r.final, "h") == pytest.approx(fh, abs=1e-4)


def test_step_one_drops_only_the_noncompetitive_row(hour):
    assert "WH" in hour[0].reference.problem.rows
    assert "WH" not in hour[4].reference.problem.rows
    assert "WH" not in hour[7].reference.problem.rows
    assert "WH" in hour[7].final.problem.rows


def test_eci_matches_the_worked_value(hour):
    t = hour[0].tests[0]
    assert t.metrics["eci"] == pytest.approx(1904.0)
    assert t.passed and t.metrics["pivotal"] == ()


def test_pivotal_entities_match_the_worked_ones(hour):
    t = hour[4].tests[0]
    assert not t.passed
    assert set(t.metrics["pivotal"]) == {"B", "C", "D", "E", "F"}


def test_stickiness_keeps_the_row_noncompetitive_at_low_load(hour):
    t = hour[6].tests[0]
    assert not t.passed and t.metrics["pivotal"] == ()
    assert t.reasons == ("non-competitive earlier in this operating hour",)
    assert hour[11].state.noncompetitive == {"WH"}


def test_flags_stick_and_the_small_entity_is_never_flagged(hour):
    for k in (4, 5, 6, 11):
        assert {m.offer for m in hour[k].mitigated} == {"B", "C", "D", "E", "F"}
    assert hour[0].mitigated == ()
    assert hour[11].state.mitigated == {"B", "C", "D", "E", "F"}


def test_the_offers_are_rewritten_by_the_rule(hour):
    e = hour[4].offers["E"].pieces()
    assert [(s.width, s.price) for s in e] == [(40.0, 43.0)]
    f = hour[4].offers["F"].pieces()
    assert [(s.width, s.price) for s in f] == [(40.0, 65.0)]
    assert "B" not in hour[4].offers and "G" not in hour[4].offers  # already under their caps
    assert hour[0].offers.keys() == {"wind"}


def test_every_offer_is_floored_even_without_a_competitiveness_failure(hour):
    for k in (0, 4, 6):
        assert [(s.width, s.price) for s in hour[k].offers["wind"].pieces()] == [(30.0, -100.0)]


def test_the_as_offered_price_shows_what_mitigation_removed():
    sol = problem(315.0).solve(SolveOptions())
    assert lmp(sol, "h") == pytest.approx(500.0, abs=1e-4)


# ---- the rule's edges ---------------------------------------------------------------------------------------------------
def one_unit(ref_offer: float, offer: float, cap, *, lo: float = 0.0, floor: float = -20.0) -> tuple[Problem, TwoStepSCED]:
    """A cheap unit in zone W sets a Reference LMP of `ref_offer`; unit U sits in a pocket the 0 MW line closes, so the
    row is always non-competitive (the single entity is pivotal) and U is flagged."""
    p = Problem()
    p.add_area(AreaSpec("sys"))
    p.add_node(Node("w", "sys", load=50.0))
    p.add_node(Node("h", "sys", load=50.0))
    p.add_offer(Offer("W1", "w", Curve.blocks([(500.0, ref_offer)])))
    p.add_offer(Offer("U", "h", Curve(((0.0, offer), (100.0, offer)), "slope"), min_mw=lo))
    p.add_row(Row("r", {"h": -1.0}, 0.0))
    return p, TwoStepSCED(PARAMS, {"W1": "A", "U": "U"}, {"U": cap, "W1": 1000.0}, {"U": floor, "W1": -20.0})


def test_a_reference_above_the_moc_lifts_the_cap_to_reference_plus_epsilon():
    p, s = one_unit(70.0, 900.0, 55.0)
    r = s.run(p)
    assert lmp(r.reference, "h") == pytest.approx(70.0, abs=1e-6)
    assert r.offers["U"].pieces()[0].price == pytest.approx(70.0 + 0.01 * 55.0)
    assert lmp(r.final, "h") == pytest.approx(70.55, abs=1e-4)


def test_a_curved_cap_intersecting_the_offer_is_cut_at_the_crossing():
    # the cap rises 40 -> 100 over 100 MW; the offer is flat at 70, so it is capped by the cap only below the crossing
    p, s = one_unit(20.0, 70.0, Curve(((0.0, 40.0), (100.0, 100.0)), "slope"))
    r = s.run(p)
    pieces = [(round(x.width, 6), round(x.price, 6), round(x.slope, 6)) for x in r.offers["U"].pieces()]
    assert pieces == [(50.0, 40.0, 0.6), (50.0, 70.0, 0.0)]  # min(offer, max(cap, 20.4)): crossing at 50 MW, $70
    assert lmp(r.final, "h") == pytest.approx(40.0 + 0.6 * 50.0, abs=0.02)


def test_the_cap_uses_the_moc_at_the_low_limit_for_epsilon():
    cap = Curve(((0.0, 40.0), (100.0, 80.0)), "slope")
    p, s = one_unit(90.0, 300.0, cap, lo=25.0)
    r = s.run(p)
    # ref 90 is above the whole MOC, so the cap is flat at 90 + 0.01 * MOC(LSL = 25 MW) = 90 + 0.01 * 50
    assert r.offers["U"].pieces()[0].price == pytest.approx(90.5)


def test_a_floor_above_a_low_reference_does_not_lift_the_offer():
    p, s = one_unit(-30.0, -25.0, 100.0, floor=-20.0)
    r = s.run(p)
    assert lmp(r.reference, "h") == pytest.approx(-30.0, abs=1e-6)
    # the floor is min(reference, MOF) = min(-30, -20) = -30: an offer at -25, below the -20 MOF, is left alone
    assert "U" not in r.offers


def test_a_bid_is_never_mitigated():
    from chatlmp_markets.clearing import Bid

    p, s = one_unit(20.0, 900.0, 55.0)
    p.add_bid(Bid("clr", "h", Curve.blocks([(5.0, 3000.0)], "bid")))
    r = s.run(p)
    assert r.problem.bids["clr"] is p.bids["clr"]


def test_a_two_sided_row_is_tested_on_its_binding_side():
    p = Problem()
    p.add_area(AreaSpec("sys"))
    p.add_node(Node("w", "sys", load=50.0))
    p.add_node(Node("h", "sys", load=0.0))
    p.add_offer(Offer("W1", "w", Curve.blocks([(500.0, 100.0)])))
    p.add_offer(Offer("U", "h", Curve.blocks([(200.0, 10.0)])))  # floods W across the lower limit
    p.add_row(Row("r", {"h": -1.0}, 50.0, lower=-20.0))
    t = TwoStepSCED(PARAMS, {"W1": "A", "U": "U"}, {"U": 50.0, "W1": 100.0}, {"U": -20.0, "W1": -20.0}).run(p).tests[0]
    # lower binding: relieving means less generation at h, so raising W1 (SF 0) cannot help and U (SF −1) hurts
    assert t.side == -1 and t.metrics["max_sf"] == 0.0 and not t.passed
    assert any("no relieving" in r for r in t.reasons)


def test_shortage_of_the_whole_system_is_not_a_pivotal_entity():
    p = Problem()
    p.add_area(AreaSpec("sys"))
    p.add_node(Node("w", "sys", load=0.0))
    p.add_node(Node("h", "sys", load=90.0))
    p.add_offer(Offer("A1", "h", Curve.blocks([(60.0, 30.0)])))
    p.add_offer(Offer("B1", "h", Curve.blocks([(60.0, 30.0)])))
    p.add_row(Row("r", {"h": -1.0}, 0.0))
    # without either entity the row needs 90 MW and only 60 remain: load cannot be met, row or no row
    t = TwoStepSCED(PARAMS, {"A1": "A", "B1": "B"}, {"A1": 50.0, "B1": 50.0},
                    {"A1": -20.0, "B1": -20.0}).run(p, clear=False).tests[0]
    assert t.metrics["pivotal"] == ()


def test_kept_minimum_energy_stays_on_when_an_entity_is_removed():
    p, s = one_unit(20.0, 900.0, 55.0)
    # 50 MW of the unit's output is nuclear minimum energy: removing the entity keeps it on and the row still resolves
    q = TwoStepSCED(PARAMS, s.owners, s.moc, s.floors, keep_mw={"U": 50.0})
    assert q.run(p, clear=False).tests[0].metrics["pivotal"] == ()
    assert s.run(p, clear=False).tests[0].metrics["pivotal"] == ("U",)


# ---- what the interface promises --------------------------------------------------------------------------------------
def test_a_replay_is_refused_with_the_reason():
    with pytest.raises(MitigationError, match="forward what-if runs only"):
        step().run(problem(272.0), mode="replay")
    assert "published prices" in WHAT_IF_ONLY


def test_the_input_problem_is_left_alone(hour):
    p = problem(315.0)
    before = dict(p.offers), dict(p.rows)
    step().run(p)
    assert (dict(p.offers), dict(p.rows)) == before


def test_it_is_a_step_and_a_transform():
    from chatlmp_markets.clearing import Chain
    from chatlmp_markets.model import Run

    s = step()
    assert isinstance(s, MitigationStep) and s.shape == "cct_two_step"
    runs = [Run("dispatch", "dispatch", ("mitigate",), "hard", "free", None, {"lmp"})]
    res = Chain(runs, transforms={"mitigate": s}, tables={"hard": None}).solve(problem(315.0))
    assert res.prices()["h"]["lmp"] == pytest.approx(65.0, abs=1e-4)
    assert res.notes["dispatch"]["mitigation"]["shape"] == "cct_two_step"
    assert res.notes["dispatch"]["mitigation"]["notice"] == WHAT_IF_ONLY


def test_missing_market_data_is_refused_by_name():
    with pytest.raises(MitigationError, match="Mitigated Offer Floor"):
        TwoStepSCED(PARAMS, OWNERS, MOC, {}).run(problem(272.0))
    with pytest.raises(MitigationError, match="no owner"):
        TwoStepSCED(PARAMS, {"W1": "A"}, MOC, FLOORS).run(problem(272.0))
    with pytest.raises(MitigationError, match="Mitigated Offer Cap"):
        TwoStepSCED(PARAMS, OWNERS, {}, FLOORS).run(problem(315.0))


def test_a_what_if_case_holds_a_step_and_its_problem():
    c = WhatIfCase("c", "A case", step(), problem(272.0))
    assert c.step.run(c.problem).shape == "cct_two_step"
