"""MISO's runs and passes on the clearing core (`rules/runs.py`): the toy problems are small enough to check by hand."""
from __future__ import annotations

from datetime import date, datetime, timezone

import pytest

from chatlmp_markets.clearing import (AreaSpec, Chain, Curve, Demand, FastStartUnit, Node, Offer, Problem, Row,
                                      ThreePart, injection_rows_from_market)
from chatlmp_markets.model.dated import resolve
from chatlmp_miso import market as M
from chatlmp_miso.rules import elmp, runs
from chatlmp_miso.tables import table, value

DAY = date(2026, 3, 2)
WHEN = datetime(2026, 3, 2, 22, tzinfo=timezone.utc)
MKT = M.market_on(DAY)


def test_every_transform_a_run_names_is_given_on_the_clearing_core():
    for p in (*MKT.da_passes, *MKT.rt_chain):
        assert isinstance(runs.chain(MKT, p.id, DAY), Chain)
    for r in MKT.runs:
        for process in ("da", "rt"):
            assert set(r.transforms) <= set(runs.transforms(DAY, process))
    assert runs.graph(MKT, "da", DAY).setter == "da_market"
    assert runs.graph(MKT, "rt", DAY).setter == "rt"


def test_the_penalty_table_prices_schedule_28a_by_class_and_voltage():
    t = runs.penalty_table()
    assert t.lookup("group1", 345.0) == "tcdc_group1_ge_161kv"
    assert t.lookup("group2", 115.0) == "tcdc_group2_100_161kv"
    assert t.lookup("group1", 69.0) == "tcdc_group1_le_100kv"
    assert t.lookup("irol", 345.0) == "tcdc_group1_irol"
    assert t.lookup("tlr", None) == "tcdc_tlr"
    assert t.lookup("base", 345.0) is None  # an unclassified row stays hard


def _fast_start_problem(load: float) -> Problem:
    p = Problem()
    p.add_area(AreaSpec("MISO"))
    p.add_node(Node("n", "MISO"))
    p.add_offer(Offer("base", "n", Curve.blocks([(100, 30.0)])))
    # a fast-start CT: 20-100 MW at $40, no-load $500/h, start-up $1,000, minimum run 1 h
    p.add_offer(Offer("ct", "n", Curve.blocks([(100, 40.0)]),
                      three_part=ThreePart(startup=1000.0, no_load=500.0, min_mw=20.0)))
    return p


def test_the_pricing_run_prices_the_fast_start_unit_at_its_amortized_cost():
    """ELMP: the CT dispatches at $40 and is needed for 30 MW; the pricing run relaxes its commitment and adds
    start-up / N + no-load, so it sets the price at $40 + ($1,000 + $500) / 100 MW = $55."""
    unit = FastStartUnit("ct", start_min=10, min_run_min=60)
    res = runs.graph(MKT, "da", DAY, fast_start_units=[unit]).solve(
        _fast_start_problem(130.0), {"bids": Demand(fixed={"n": 130.0}), "forecast_avg": Demand(fixed={"n": 130.0})})
    assert res.setter == "da_market"
    r = res["da_market"].result
    assert r["da_sced"].lam["MISO"] == pytest.approx(40.0)
    assert res.prices()["n"]["lmp"] == pytest.approx(55.0)
    assert r["da_sced_pricing"].commitment_level["ct"] == pytest.approx(0.3)
    assert r.notes["da_scuc"]["not_applied"]["average_price_steps"]


def test_offline_fast_start_stays_out_per_the_dated_rule():
    transform = runs.fast_start(DAY, [], "da")
    assert transform.offline is False and value("fast_start.offline.price_setting", DAY) is False
    assert runs.fast_start(date(2021, 1, 4), [], "da").offline is True


def test_the_pricing_run_and_the_rule_module_share_one_eligibility_rule():
    """The eligibility half: the pricing run's eligibility is `elmp.eligibility`, which `elmp.eligible` reads,
    so the ELMP rule tests in test_rules.py exercise what the pricing run does."""
    for day in (DAY, date(2021, 1, 4)):
        for process in ("da", "rt"):
            assert runs.fast_start(day, [], process).eligibility == elmp.eligibility(day)


def test_lac_honours_the_day_ahead_commitment():
    unit = FastStartUnit("ct", start_min=10, min_run_min=60)
    graph = runs.graph(MKT, "rt", DAY, fast_start_units=[unit])
    p = Problem()
    p.add_area(AreaSpec("MISO"))
    p.add_node(Node("n", "MISO"))
    p.add_offer(Offer("base", "n", Curve.blocks([(200, 30.0)])))
    p.add_offer(Offer("ct", "n", Curve.blocks([(100, 40.0)]), three_part=ThreePart(startup=1000.0, min_mw=20.0)))
    res = graph.solve(p, {"forecast_avg": Demand(fixed={"n": 50.0})}, prior={"da_market": {"ct": 1}, "da_rac": {}})
    assert res["lac"].commitments["ct"] == 1  # 50 MW is cheap to serve without it: the carry-over keeps it on


def test_the_rdt_dual_enters_every_nodes_congestion():
    """Loads 200, 100 and 3,400 MW; North at $10, South at $40. North/Central export 3,000 MW to the limit: South
    prices at $40 and North at $10, so the $30 dual (below the Schedule 28B step) is in every node's congestion."""
    m = resolve(MKT, table(), DAY)
    p = Problem()
    p.add_area(AreaSpec("MISO"))
    for node, load in (("n", 200.0), ("c", 100.0), ("s", 3400.0)):
        p.add_node(Node(node, "MISO", load=load))
    p.add_offer(Offer("gen_n", "n", Curve.blocks([(4000, 10.0)])))
    p.add_offer(Offer("gen_s", "s", Curve.blocks([(600, 40.0)])))
    rows = injection_rows_from_market(m, table(), WHEN, "EST", members={"north_central": ["n", "c"]})
    assert [(r.id, r.upper, r.lower) for r in rows] == [("rdt", 3000.0, -2500.0)]
    for r in rows:
        p.add_row(r)
    sol = p.solve(runs.options(m, DAY))
    assert sol.eta["rdt"] == pytest.approx(30.0)
    from chatlmp_markets.clearing import assemble

    prices = assemble(sol)
    assert prices["s"]["lmp"] == pytest.approx(40.0) and prices["n"]["lmp"] == pytest.approx(10.0)
    assert prices["n"]["congestion"] == pytest.approx(-30.0)


# ---- the relaxation step leaves transmission demand curves (TCDC) priced -----------------------------------------
# BPM-002 r25 Att. B 6.3 (pp. 249-250) and Att. D 5.3 (pp. 161-162): relaxation re-runs SCED only for violated rows
# whose penalty is not a Tariff demand curve. The rows it may relax are the generation-based and per-resource reserve
# rows and the self-schedules (neither is a network row on the clearing core), plus, in real time only, activated M2M
# rows; "relaxation of transmission constraints in the Day-Ahead ... Market is a manual process". A Schedule 28A row
# (group 1 or 2, IROL, TLR) therefore keeps its demand-curve price in both processes.
# Steps (params/penalties.csv, Schedule 28A as in the Welch 2015 FERC slides 6-7): group 1 >= 161 kV $1,000 to 102%
# then $2,000; group 2 >= 161 kV $2,000 then $3,000; IROL $3,000 then $4,000; TLR $1,000 to 10 MW over, then $2,000.
def _line_problem(g2: float | None = None, cls: str = "group1") -> Problem:
    """g1 at $20 (300 MW) at n1, 150 MW of load at n2, one 345 kV row limiting n1's injection to 100 MW."""
    p = Problem()
    p.add_area(AreaSpec("A"))
    p.add_node(Node("n1", "A"))
    p.add_node(Node("n2", "A", load=150.0))
    p.add_offer(Offer("g1", "n1", Curve(((300.0, 20.0),), "block")))
    if g2 is not None:
        p.add_offer(Offer("g2", "n2", Curve(((300.0, g2),), "block")))
    p.add_row(Row("l", {"n1": 1.0}, 100.0, lower=-100.0, cls=cls, kv=345.0))
    return p


@pytest.mark.parametrize("pass_id", ["da_market", "rt"])
@pytest.mark.parametrize("cls, top", [("group1", 2000.0), ("group2", 3000.0), ("irol", 4000.0), ("tlr", 2000.0)])
def test_a_violated_tcdc_row_keeps_its_demand_curve_price(pass_id, cls, top):
    """No unit at n2: the row is 50 MW over (150 against 100), past the first step, so its shadow price is the top
    step and LMP(n2) = $20 + top. Before the fix real time over-relaxed the row and published $20."""
    res = runs.chain(MKT, pass_id, DAY).solve(_line_problem(cls=cls))
    assert res.quantities.dispatch["g1"] == pytest.approx(150.0)
    assert res.prices()["n1"]["total"] == pytest.approx(20.0)
    assert res.prices()["n2"]["total"] == pytest.approx(20.0 + top)


@pytest.mark.parametrize("pass_id", ["da_market", "rt"])
def test_redispatch_dearer_than_the_first_step_violates_only_that_step(pass_id):
    """g2 at $1,500 at n2: relieving the line costs $1,480/MW, above step 1 ($1,000) and below step 2 ($2,000). By
    hand: flow 102 MW (2 MW on step 1), g1 = 102, g2 = 48, g2 marginal, LMP(n2) = 1,500. Before the fix the day-ahead
    SCED's over-relaxation moved the limit and dispatched g1 = 105.02."""
    res = runs.chain(MKT, pass_id, DAY).solve(_line_problem(g2=1500.0))
    q = res.quantities.dispatch
    assert q["g1"] == pytest.approx(102.0, abs=1e-6) and q["g2"] == pytest.approx(48.0, abs=1e-6)
    assert res.prices()["n2"]["total"] == pytest.approx(1500.0)


@pytest.mark.parametrize("pass_id", ["da_market", "rt"])
def test_redispatch_dearer_than_every_step_is_priced_at_the_top_step(pass_id):
    """g2 at $5,000: every step is cheaper than redispatch. By hand: g1 = 150, g2 = 0, LMP(n2) = 20 + 2,000."""
    res = runs.chain(MKT, pass_id, DAY).solve(_line_problem(g2=5000.0))
    assert res.quantities.dispatch["g2"] == pytest.approx(0.0, abs=1e-6)
    assert res.prices()["n2"]["total"] == pytest.approx(2020.0)


def test_relaxation_names_only_the_rows_the_bpm_relaxes():
    assert runs.transforms(DAY, "da")["relax_and_resolve"].classes == frozenset()
    assert runs.transforms(DAY, "rt")["relax_and_resolve"].classes == frozenset({"m2m"})
    for c in ("group1", "group2", "irol", "tlr", "rpe"):
        assert not runs.transforms(DAY, "rt")["relax_and_resolve"].applies(Row("x", {"n": 1.0}, 1.0, cls=c))


# ---- Proxy Offers take the Emergency Offer Floor in force ----------------------------------------------------------
# BPM-002 r25 section 5.2 (p. 201): a Proxy Offer is "the maximum of the Emergency Offer Floor and the resource's offer
# up to a maximum of the Energy Offer Hard Price Cap ($2,000)". Tier I floor (from the emergency procedure's start):
# the highest available economic offer, at least $500, at most $2,000. Tier II (from a Maximum Generation Emergency
# Event Step 2): the highest available economic or emergency offer, at least $1,000, at most $2,000, and never below
# Tier I. Case: g1 $20 (100 MW), g2 $900 (100 MW), p1 an emergency range offered at $50 (50 MW), named for proxy
# pricing from 0 MW; one node. The highest economic offer is g2's $900.
def _proxy_problem(load: float, p1_price: float = 50.0) -> Problem:
    p = Problem()
    p.add_area(AreaSpec("MISO"))
    p.add_node(Node("n", "MISO", load=load))
    p.add_offer(Offer("g1", "n", Curve(((100.0, 20.0),), "block")))
    p.add_offer(Offer("g2", "n", Curve(((100.0, 900.0),), "block")))
    p.add_offer(Offer("p1", "n", Curve(((50.0, p1_price),), "block")))
    return p


@pytest.mark.parametrize("pass_id", ["da_market", "rt"])
def test_a_tier_one_proxy_offer_takes_the_highest_economic_offer_as_its_floor(pass_id):
    """Load 140: Tier I floor = max($500, $900) = $900, so p1 prices at $900 and g2 or p1 sets LMP = 900. A fixed
    $500 floor would let p1 set LMP = 500."""
    res = runs.chain(MKT, pass_id, DAY, proxy_offers={"p1": 0.0}).solve(_proxy_problem(140.0))
    assert res.prices()["n"]["total"] == pytest.approx(900.0)


@pytest.mark.parametrize("pass_id", ["da_market", "rt"])
def test_a_tier_two_proxy_offer_takes_at_least_the_tier_two_minimum(pass_id):
    """Load 230: the economic 200 MW is used up and p1 is marginal. Tier II floor = max($1,000, $900, p1's $50) =
    $1,000, so LMP = 1,000. Before the fix Tier II could not be named at all."""
    emergency = runs.Emergency(tier=2)
    res = runs.chain(MKT, pass_id, DAY, proxy_offers={"p1": 0.0}, emergency=emergency).solve(_proxy_problem(230.0))
    assert res.prices()["n"]["total"] == pytest.approx(1000.0)


def test_the_floor_set_at_the_emergency_start_and_the_hard_cap():
    """The Tier I floor is fixed when the procedure starts, so a caller may give it: highest economic offer $1,200 at
    load 230 prices p1 at $1,200. A proxy offered above the $2,000 hard cap is cut to it: p1 at $2,500 gives 2,000."""
    given = runs.Emergency(tier=1, highest_economic_offer=1200.0)
    res = runs.chain(MKT, "da_market", DAY, proxy_offers={"p1": 0.0}, emergency=given).solve(_proxy_problem(230.0))
    assert res.prices()["n"]["total"] == pytest.approx(1200.0)
    res = runs.chain(MKT, "da_market", DAY, proxy_offers={"p1": 0.0}).solve(_proxy_problem(230.0, p1_price=2500.0))
    assert res.prices()["n"]["total"] == pytest.approx(2000.0)
    notes = res.notes["da_sced_pricing"]["proxy_floor"]
    assert notes["tier"] == 1 and notes["floor"] == pytest.approx(900.0) and notes["cap"] == pytest.approx(2000.0)


@pytest.mark.parametrize("pass_id", ["da_market", "rt"])
def test_an_offline_unit_is_not_an_available_economic_offer(pass_id):
    """The floor is the highest *available* economic offer: a $1,500 unit committed off does not raise it. Load 230,
    plus pk at $1,500 with status off: the floor stays max($500, $900) = $900 and LMP = 900, not 1,500."""
    p = _proxy_problem(230.0)
    p.add_offer(Offer("pk", "n", Curve(((100.0, 1500.0),), "block"), three_part=ThreePart(status="off")))
    res = runs.chain(MKT, pass_id, DAY, proxy_offers={"p1": 0.0}).solve(p)
    assert res.quantities.dispatch["pk"] == pytest.approx(0.0, abs=1e-9)
    assert res.prices()["n"]["total"] == pytest.approx(900.0)


# ---- the start-up cost is spread over the unit's own minimum run time ----------------------------------------------
# Real time, BPM-002 r25 Att. D 6.1.2.1 (pp. 167-168): StartUpCost / (N x 12) per five-minute interval, N the minimum
# run time "in hours rounded up to the nearest five (5) minutes". Day ahead (Att. B 7.1.2.1, p. 257) N stays rounded
# up to the hour, an open reading (elmp.amortization): the 30-minute row pins that, and would read 44 with an
# unrounded N. Case: g1 $20 (50 MW); ct at $30, 0-100 MW, start-up $600, no-load $200/h; load 80. ct runs 30 MW with
# its commitment relaxed to 0.3, so its price is 30 + (600 / N + 200) / 100.
def _ct_problem(status: str) -> Problem:
    p = Problem()
    p.add_area(AreaSpec("A"))
    p.add_node(Node("n1", "A", load=80.0))
    p.add_offer(Offer("g1", "n1", Curve(((50.0, 20.0),), "block")))
    p.add_offer(Offer("ct", "n1", Curve(((100.0, 30.0),), "block"),
                      three_part=ThreePart(startup=600.0, no_load=200.0, status=status)))
    return p


@pytest.mark.parametrize("pass_id, status, min_run, lmp", [
    ("da_market", "free", 60.0, 38.0),  # N = 1 h: 30 + (600 + 200) / 100
    ("da_market", "free", 30.0, 38.0),  # N rounded up to 1 h (an open reading; unrounded N = 0.5 h would give 44)
    ("da_market", "free", 0.0, 38.0),   # a zero minimum run still prices day ahead (N = 1 h)
    ("rt", "on", 60.0, 38.0),
    ("rt", "on", 15.0, 56.0),           # N = 0.25 h: 30 + (2,400 + 200) / 100; a whole hour gave 38
    ("rt", "on", 13.0, 56.0),           # 13 minutes rounds up to 15
])
def test_elmp_spreads_start_up_over_the_minimum_run_time(pass_id, status, min_run, lmp):
    unit = FastStartUnit("ct", start_min=10.0, min_run_min=min_run)
    res = runs.chain(MKT, pass_id, DAY, fast_start_units=(unit,)).solve(_ct_problem(status))
    assert res.prices()["n1"]["total"] == pytest.approx(lmp)
