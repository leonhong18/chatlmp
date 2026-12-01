"""CAISO's scheduling and pricing parameters on the shared clearing core: hand-solved cases, each with its arithmetic
and its public source.

Sources: BPM for Market Operations V107 (revised 2026-09-29), Market Parameter Values tables (`params/penalties.csv`
cites each row); CAISO Tariff Section 27 as of 2026-05-01, 27.4.3.2 to 27.4.3.3.4 (pp. 14-17 of the section) and
27.1.2.3.5 (Scarcity Demand Curve Value Tables); Section 30 as of 2026-05-01, 30.7.12 (bid validation).
"""
from __future__ import annotations

from datetime import date

import pytest

import synthetic_caiso as W
from chatlmp_markets.clearing import AreaSpec, Demand, Node, Offer, Problem
from chatlmp_markets.clearing.curves import Curve
from chatlmp_markets.clearing.reserves import ReserveOffer, ReserveRequirement
from chatlmp_markets.model.dated import resolve
from chatlmp_markets.params import MissingParam

from chatlmp_caiso.backcast import clearing
from chatlmp_caiso.backcast.provider import CaisoData
from chatlmp_caiso.market import build_on
from chatlmp_caiso.rules import penalties
from chatlmp_caiso.tables import table

DAY = W.DAY  # 2026-10-01, inside the V107 tables (from 2026-09-29)
JULY = date(2026, 7, 15)  # before the energy-balance penalty's first row


def _market(day=DAY):
    return resolve(build_on(day), table(), day)


def _one_node(load: float, *offers: Offer) -> Problem:
    p = Problem()
    p.add_area(AreaSpec("CISO"))
    p.add_node(Node("n1", "CISO", load=load))
    for o in offers:
        p.add_offer(o)
    return p


# ---- a day before a penalty's first row fails, naming the key -----------------------------------------------------
def test_the_scheduling_energy_balance_penalty_before_its_first_row_fails_loudly():
    """`penalty.ifm.energy_balance.scheduling.cap1000` ($4,900) is first verified on 2026-09-29; the tariff in force on
    2026-07-15 (Section 31.4, Section 27.4.3) does not state it. AGENTS.md: a lookup earlier than a key's first row must
    fail loudly. The scheduling run must not drop the cap silently and relax the balance at the area's $1,000."""
    with pytest.raises(MissingParam, match=r"penalty\.ifm\.energy_balance\.scheduling\.cap1000.*2026-07-15"):
        clearing.energy_prices(JULY, "ifm", "scheduling", "soft")


def test_a_july_ifm_chain_refuses_instead_of_clearing_on_partial_tables():
    with pytest.raises(MissingParam, match=r"penalty\.ifm\..*has no value on 2026-07-15"):
        clearing.chain(_market(JULY), "ifm", JULY)


def test_e2_refuses_a_july_day_instead_of_pricing_a_1500_offer_at_1000(tmp_path, monkeypatch):
    """205 MW of demand, 200 MW at $40 and 50 MW at $1,500. On 2026-10-15 the $1,500 offer is marginal and MEC =
    $1,500; on 2026-07-15 there is no energy-balance penalty row, and a run that relaxed at the $1,000 area cap would
    leave the offer undispatched (MEC $1,000, silently). The day fails with the key named instead."""
    monkeypatch.setattr(W, "RES", ())
    day = JULY
    hours = {he: {"demand": {"CISO": 205.0, "PACE": 0.0, "PACW": 0.0, "PGE": 0.0}, "total": 205.0, "lam": 1500.0,
                  "generation": {"CISO": 205.0, "PACE": 0.0, "PACW": 0.0, "PGE": 0.0}} for he, _ in W.MO.hours(day)}
    W.write_market(tmp_path, {"day": day, "hours": hours},
                   extra=(("910001", "B", "GENERATOR", "EN", ((0.0, 40.0), (200.0, 40.0)), None),
                          ("910001", "D", "GENERATOR", "EN", ((0.0, 1500.0), (50.0, 1500.0)), None)))
    model = CaisoData(tmp_path).hour_model()
    with pytest.raises(MissingParam, match=r"penalty\.ifm\..*has no value on 2026-07-15"):
        model.run_hours("all_on", day, [1])


def test_a_penalty_table_before_its_rows_fails_instead_of_coming_back_partial():
    """`penalties.table` must not skip every constraint with no value on the day: a July table would hold only the rows
    the tariff dates from 2026-05-01 and the rest would go hard without a word."""
    with pytest.raises(MissingParam, match="penalty.ifm"):
        penalties.table("ifm.scheduling", "soft", JULY)
    assert penalties.table("ifm.scheduling", "soft", DAY)["energy_balance"] == 4900.0


# ---- RUC's energy balance ---------------------------------------------------------------------------------------
def test_ruc_sheds_under_procurement_at_1600_and_prices_it_at_250():
    """Hand-solved (BPM-MO V107, RUC table, 'RUC energy balance under-procurement': scheduling $1,600, pricing $250;
    `penalties.csv` rows `penalty.ruc.energy_balance_under_procurement.*`): g1 offers 100 MW at $20 against a RUC
    requirement of 150 MW. The scheduling run takes all 100 MW and leaves 50 MW short at $1,600; the pricing run prices
    the shortage at $250. RUC must not look up `penalty.ruc.energy_balance.*`, which does not exist (no cap, Infeasible)."""
    p = _one_node(150.0, Offer("g1", "n1", Curve(((100.0, 20.0),), "block")))
    res = clearing.chain(_market(), "ruc", DAY).solve(p)
    sched, price = res["ruc.scheduling"], res["ruc.pricing"]
    assert sched.ok and sched.dispatch["g1"] == pytest.approx(100.0) and sched.shortage["CISO"] == pytest.approx(50.0)
    assert sched.lam["CISO"] == pytest.approx(1600.0)
    assert price.ok and price.lam["CISO"] == pytest.approx(250.0)


def test_ruc_prices_over_procurement_at_its_own_parameter():
    """Hand-solved ('RUC energy balance over-procurement': scheduling $259, pricing $250): a 200 MW must-run minimum
    against a 150 MW requirement leaves 50 MW over; the balance absorbs it at -$259 in the scheduling run and the
    pricing run prices it at -$250 (a surplus penalty is a negative price)."""
    p = _one_node(150.0, Offer("must", "n1", Curve(((300.0, 20.0),), "block"), min_mw=200.0, max_mw=300.0))
    res = clearing.chain(_market(), "ruc", DAY).solve(p)
    assert res["ruc.scheduling"].shortage["CISO"] == pytest.approx(-50.0)
    assert res["ruc.scheduling"].lam["CISO"] == pytest.approx(-259.0)
    assert res["ruc.pricing"].lam["CISO"] == pytest.approx(-250.0)


# ---- one regime per trading day, from both triggers -------------------------------------------------------------
def _hard_day_world(tmp_path, monkeypatch, *, dear_hours):
    """The synthetic E2 world (`W.market_world`: HE19 needs 1,700 MW against a 1,400 MW stack) plus 50 MW offered at
    $1,500 in `dear_hours` only. Under the hard regime HE19's shortage prices at the Hard Energy Bid Cap, $2,000
    (Tariff 27.4.3.3.3: IFM shortage of self-scheduled demand at the hard cap); the stack is short by 300 MW (250 MW
    with the dear offer)."""
    w = W.market_world()
    w["hours"][W.SCARCE_HE]["lam"] = 2000.0
    W.write_market(tmp_path, w, extra=(("910001", "D", "GENERATOR", "EN", W.published(((50.0, 1500.0),)), dear_hours),))
    return CaisoData(tmp_path).hour_model()


def test_a_bid_above_the_soft_cap_in_one_hour_makes_the_whole_ifm_day_hard(tmp_path, monkeypatch):
    """Tariff 27.4.3.3(a): the hard-cap parameters "apply for all Trading Hours of the IFM and Real-Time Market for the
    same Trading Day if the CAISO has accepted a Bid with an Energy Bid price that exceeds the Soft Energy Bid Cap
    pursuant to Section 30.7.12" (bid validation). The $1,500 bid is offered in HE2 only; HE19 is short. The day is
    hard, so HE19 prices at $2,000. Decided per hour, HE19 stayed soft and priced at $1,000."""
    model = _hard_day_world(tmp_path, monkeypatch, dear_hours={2})
    rows = model.run_hours("all_on", DAY, [2, 3, W.SCARCE_HE])
    by = {r["hour"]: r for r in rows}
    assert by[W.SCARCE_HE]["lam:CISO"] == pytest.approx(2000.0)
    assert {r["cap_regime"] for r in rows} == {"hard"}
    assert by[3]["lam:CISO"] == pytest.approx(W.merit(sum(W.load_mw(3).values())), abs=1e-6)  # not short: unchanged


def test_a_day_with_no_trigger_stays_soft(tmp_path, monkeypatch):
    model = _hard_day_world(tmp_path, monkeypatch, dear_hours=set())
    rows = model.run_hours("all_on", DAY, [W.SCARCE_HE])
    assert rows[0]["lam:CISO"] == pytest.approx(1000.0) and rows[0]["cap_regime"] == "soft"


def test_the_maximum_import_bid_price_trigger_reaches_the_runs(tmp_path, monkeypatch):
    """Tariff 27.4.3.3(a), the second trigger: "or the Maximum Import Bid Price exceeds the Soft Energy Bid Cap for
    any Trading Hour of the IFM". No bid above $1,000; a MIBP of $1,200 in one hour makes the day hard, so HE19's
    shortage prices at $2,000. The trigger must reach the runs."""
    model = _hard_day_world(tmp_path, monkeypatch, dear_hours=set())
    monkeypatch.setattr(type(model.source), "max_import_bid_price", lambda self, day: 1200.0)
    rows = model.run_hours("all_on", DAY, [W.SCARCE_HE])
    assert rows[0]["lam:CISO"] == pytest.approx(2000.0) and rows[0]["cap_regime"] == "hard"


def test_the_day_regime_comes_from_both_triggers_through_one_function():
    trig = penalties.regime
    assert trig(DAY, None, None) == "soft" and trig(DAY, 1000.0, 1000.0) == "soft"
    assert trig(DAY, 1000.01, None) == "hard" and trig(DAY, None, 1000.01) == "hard"
    offers = [Curve(((100.0, 30.0),), "block"), Curve(((50.0, 900.0), (60.0, 1500.0)), "block")]
    assert clearing.day_regime(DAY, offers) == "hard"
    assert clearing.day_regime(DAY, offers[:1]) == "soft" and clearing.day_regime(DAY, offers[:1], 1200.0) == "hard"


def test_an_ifm_trigger_carries_into_real_time():
    """27.4.3.3(a): once the IFM is hard, every RTM run of the trading day is hard, whatever its own bids. An RTD run
    with 150 MW of load and 100 MW at $20 (no bid above $1,000) is short; with the day's IFM regime carried it prices
    at the hard parameter ($2,000; Tariff 27.4.3.3.4(b) with the infeasibility unknown), not at $1,000."""
    m = _market()

    def price(g):
        p = _one_node(150.0, Offer("g1", "n1", Curve(((100.0, 20.0),), "block")))
        res = g.backcast(p, {g.passes[g.setter].demand: Demand()}, {}, provenance="inferred")
        return res[g.setter].result[g.chains[g.setter].price_run()].lam["CISO"]

    assert price(clearing.graph(m, "rtd", DAY, regime="hard")) == pytest.approx(2000.0)
    assert price(clearing.graph(m, "rtd", DAY)) == pytest.approx(1000.0)  # no trigger anywhere: soft


def test_an_rtm_run_turns_hard_on_a_bid_above_the_cap_it_accepted_not_one_merely_submitted():
    """The RTM runs' `CapRegime` basis must be `accepted`, not `submitted` (the regime tests alone do not tell). 27.4.3.3(b)
    turns an RTM run hard when it *accepts* a bid above the soft cap: here RTD has 50 MW of load and g1 offers 100 MW at
    $20 then 20 MW at $1,500. The scheduling run takes 50 MW at $20, so the $1,500 piece was submitted, never accepted,
    and the pricing run stays soft; on the submitted basis it would be hard."""
    import dataclasses

    m = _market()
    g = clearing.graph(m, "rtd", DAY)
    p = _one_node(50.0, Offer("g1", "n1", Curve(((100.0, 20.0), (120.0, 1500.0)), "block")))
    out = g.backcast(p, {g.passes[g.setter].demand: Demand()}, {}, provenance="inferred")[g.setter].result
    price = g.chains[g.setter].price_run()
    sched = next(k for k in out.solutions if k != price)
    assert out[sched].dispatch["g1"] == pytest.approx(50.0) and out[price].lam["CISO"] == pytest.approx(20.0)
    assert out.notes[price]["regime"] == "soft"  # the pricing run, after a scheduling run that accepted no $1,500 MW
    reg = clearing.tables(DAY)["rtm.pricing"]
    assert reg.basis == "accepted" and reg.is_hard(p, out[sched]) is False
    assert dataclasses.replace(reg, basis="submitted").is_hard(p, out[sched]) is True  # what the mutant would read


def test_a_soft_ifm_day_leaves_each_rtm_run_its_own_trigger():
    """27.4.3.3(b): with no IFM trigger, an RTM run is hard when it accepts a bid above the soft cap. RTD: 150 MW of
    load, g1 100 MW at $20 then 20 MW at $1,500: the run is short and takes the $1,500 MW, so it is hard and its
    shortage prices at $2,000 (27.4.3.3.4(b), the infeasibility unknown). The day's soft regime must not hold it soft."""
    m = _market()
    for regime in ("soft", None):
        g = clearing.graph(m, "rtd", DAY, regime=regime)
        p = _one_node(150.0, Offer("g1", "n1", Curve(((100.0, 20.0), (120.0, 1500.0)), "block")))
        res = g.backcast(p, {g.passes[g.setter].demand: Demand()}, {}, provenance="inferred")
        assert res[g.setter].result[g.chains[g.setter].price_run()].lam["CISO"] == pytest.approx(2000.0), regime


# ---- the maximum upward capacity requirement is priced by its own curve -----------------------------------------
def test_the_regional_maximum_on_upward_reserves_relaxes_at_its_penalty():
    """BPM-MO V107, IFM table, 'AS region maximum limit on upward' ($1,500 scheduling, `penalty.ifm.as_max_upward.
    scheduling.cap1000`) against 'AS minimum spin' ($2,250). Hand-solved: spin minimum 80 MW, the region's upward
    maximum 50 MW, g offers 200 MW of spin at $5. Exceeding the maximum by 30 MW costs $1,500/MW, short spin
    $2,250/MW, so the scheduling run awards 80 MW of spin and relaxes the maximum by 30. Looked up from the id's first
    part (`as_max_upward`, no such product) the maximum had no curve and stayed hard: 50 MW awarded, spin 30 short."""
    m = _market()
    p = _one_node(100.0, Offer("g", "n1", Curve(((300.0, 20.0),), "block")))
    for pid in ("reg_up", "spin", "non_spin"):
        p.add_product(m.product(pid))
    p.add_reserve_offer(ReserveOffer("g", "spin", 200.0, 5.0))
    region = "as_expanded_system"
    p.add_requirement(ReserveRequirement(f"spin.min.{region}", frozenset({"reg_up", "spin"}), "min", 80.0, None,
                                         frozenset({"n1"}), region))
    p.add_requirement(ReserveRequirement(f"as_max_upward.{region}", frozenset({"reg_up", "spin", "non_spin"}), "max",
                                         50.0, None, frozenset({"n1"}), region))
    res = clearing.chain(m, "ifm", DAY).solve(p)
    sched = res["ifm.scheduling"]
    assert sched.ok
    assert sched.reserve[("g", "spin")] == pytest.approx(80.0)
    assert sched.reserve_shortfall.get(f"as_max_upward.{region}", 0.0) == pytest.approx(30.0)
    assert sched.reserve_shortfall.get(f"spin.min.{region}", 0.0) == pytest.approx(0.0)
