"""SPP's rule modules against the tables and the published worked examples (synthetic inputs only)."""
from __future__ import annotations

import math
from datetime import date

import pytest

from chatlmp_spp import market as M
from chatlmp_spp.rules import (NotYetSupported, caps, demand_curves, fast_start, ilc, interchange, mitigation, offers,
                               products, settlement, vrl)
from chatlmp_spp.tables import Reader

R = Reader(date(2026, 11, 7))


def test_composite_offer_matches_the_protocols_worked_example():
    """IMP §3.1.1: start-up $100, no-load $50, Max Economic 10 MW, offer $15, minimum run 26 min."""
    ex = dict(startup=100, noload=50, max_econ=10, min_run_min=26)
    da = fast_start.composite_offer([15], interval_min=fast_start.interval_min(R, "da"), **ex)
    rt = fast_start.composite_offer([15], interval_min=fast_start.interval_min(R, "rt"), **ex)
    assert da == (R.number("fast_start.composite_example_da"),)
    assert rt == (R.number("fast_start.composite_example_rt"),)


def test_fast_start_eligibility_and_transforms():
    assert fast_start.eligible(R, 10, 60, "spp") and not fast_start.eligible(R, 10, 60, "self")
    assert not fast_start.eligible(R, 11, 60, "spp")
    for process in ("da", "rt"):
        assert fast_start.pricing_transforms(Reader(date(2022, 5, 17)), process) == ()
        assert fast_start.pricing_transforms(Reader(date(2022, 5, 18)), process) == (fast_start.FAST_START,)
    # The load-shed offset (from 2025-04-15) is real time only (AE §6.2.5, IMP §4.4.2.3.5)
    assert fast_start.pricing_transforms(R, "da") == (fast_start.FAST_START,)
    assert fast_start.pricing_transforms(R, "rt") == (fast_start.FAST_START, fast_start.LOAD_SHED_OFFSET)


def test_contingency_curve_prices_its_steps_at_the_protocol_factors():
    """IMP §4.1.5.2(1): the Contingency Reserve curve's steps are 0.25, 0.5 and 1.0 times its base price ($1,100: the
    safety-net energy offer cap plus the contingency offer cap)."""
    curve = demand_curves.contingency(R)
    base = R.number("curve.contingency.base_price")
    assert [p for _, p in curve.steps] == [0.25 * base, 0.5 * base, base] == [275, 550, 1100]
    assert curve.steps[-1][0] == math.inf and curve.price(0.75) == 550


def test_regulation_ramp_and_uncertainty_curves():
    assert [p for _, p in demand_curves.reg_up(R, reg_base_price=100).steps] == [100, 200, 300, 400, 500, 600]
    assert [p for _, p in demand_curves.reg_dn(R, reg_base_price=200).steps] == [200, 400, 600, 600, 600, 600]
    up = [p for _, p in demand_curves.ramp_up(R, ramp_max_price=30).steps]
    assert up == pytest.approx([10, 10, 15, 20, 25, 30])  # floored at curve.ramp.min_price_up
    dn = [p for _, p in demand_curves.ramp_dn(R, ramp_max_price=30).steps]
    assert dn == pytest.approx([5, 10, 15, 20, 25, 30])
    ur = [p for _, p in demand_curves.uncertainty(R, reg_base_price=100).steps]
    assert ur == pytest.approx([10, 35, 55, 70, 95])
    assert demand_curves.regup_spin(R).steps == ((math.inf, 250),)
    with pytest.raises(NotYetSupported, match="portal adapter"):
        demand_curves.parse_posted_curve("x.csv")


def test_ramp_curve_prices_are_rounded_to_the_nearest_dollar():
    """IMP Rev 121 §4.1.5(1)(d)(iii) and (e)(iii) (pp. 77-78): each Ramp Capability Up and Down level "will equal, to
    the nearest dollar", 1/6, 1/3, 1/2, 2/3, 5/6 and 1 times the maximum scarcity price; (d)(iv) floors Up at $10, (e)(iv)
    Down at $0. Hand case, an invented maximum of $232: 232/6 = 38.67 -> 39; 232/3 = 77.33 -> 77; 232/2 = 116;
    2 x 232/3 = 154.67 -> 155; 5 x 232/6 = 193.33 -> 193; 232. All above the $10 floor."""
    hand = [39, 77, 116, 155, 193, 232]
    assert [p for _, p in demand_curves.ramp_up(R, ramp_max_price=232).steps] == hand
    assert [p for _, p in demand_curves.ramp_dn(R, ramp_max_price=232).steps] == hand
    # Floor after rounding: maximum $50 -> 50/6 = 8.33 -> 8, below Up's $10 floor (Down's is $0): Up 10, Down 8.
    assert [p for _, p in demand_curves.ramp_up(R, ramp_max_price=50).steps][0] == 10
    assert [p for _, p in demand_curves.ramp_dn(R, ramp_max_price=50).steps] == [8, 17, 25, 33, 42, 50]


def test_uncertainty_curve_prices_are_rounded_to_the_nearest_dollar():
    """IMP Rev 121 §4.1.5(1)(f)(ii)-(iii) (p. 79): each Uncertainty Reserve level "will equal, to the nearest dollar",
    0.05, 0.35, 0.55, 0.70 and 0.95 times the Regulation Base Demand Price, with a $10 minimum. Hand case, an invented
    base of $167: 8.35 -> 8, floored to 10; 58.45 -> 58; 91.85 -> 92; 116.9 -> 117; 158.65 -> 159."""
    assert [p for _, p in demand_curves.uncertainty(R, reg_base_price=167).steps] == [10, 58, 92, 117, 159]


def test_vrl_classification():
    assert vrl.classify(1495.2, R) == "vrl" and vrl.classify(-1500, R) == "vrl"
    assert vrl.classify(312.0, R) == "redispatch"
    assert vrl.classify(9999, R, m2m=True) == "external"
    assert vrl.classify(1000, Reader(date(2022, 6, 1))) == "vrl"  # the graduated 102-103% band


def test_price_cascading():
    m = M.build(date(2026, 11, 7))
    duals = {"or.swpp": 1.0, "regup_spin.swpp": 2.0, "regup.swpp": 4.0, "or.swpw": 100.0}
    assert products.mcp(m, "regup", "SWPP", duals) == 1 + 2 + 4
    assert products.mcp(m, "spin", "SWPP", duals) == 1 + 2
    assert products.mcp(m, "supp", "SWPP", duals) == 1
    assert products.mcp(m, "supp", "SWPW", duals) == 100
    assert products.mcp(m, "supp", "SWPP", duals) <= products.mcp(m, "spin", "SWPP", duals) <= products.mcp(
        m, "regup", "SWPP", duals)
    with pytest.raises(ValueError, match="neither an area nor a Reserve Zone"):
        products.mcp(m, "supp", "1", duals)  # the tables define no Reserve Zone: zone ids come from your files


def test_caps_and_offer_curves():
    assert caps.clamp(R, "energy", 1500) == 1000 and caps.clamp(R, "energy", -900) == -500
    assert caps.clamp(R, "energy_verified", 2500) == 2000 and caps.clamp(R, "virtual", 2500) == 2000
    assert caps.limits(R, "uncertainty") == (1000, 0)
    mw, price = [10, 20, 40], [5, 15, 25]
    assert offers.price_at(R, mw, price, 15, slope=False) == 15
    assert offers.price_at(R, mw, price, 15, slope=True) == 10
    assert offers.price_at(R, mw, price, 5, slope=True) == 5
    with pytest.raises(ValueError):
        offers.check_curve(R, list(range(11)), list(range(11)))  # more than clearing.offer.max_pairs


def test_mitigation_conduct():
    assert mitigation.applies_in(R) == "pricing_solution"
    assert mitigation.conduct_fails(R, 120, 100, in_fca=True)
    assert not mitigation.conduct_fails(R, 120, 100, in_fca=False)
    assert not mitigation.conduct_fails(R, 24, 1, in_fca=True)  # below the tested price
    for stub in (mitigation.impact_test, mitigation.local_market_power):
        with pytest.raises(NotYetSupported):
            stub()


def test_settlement_interchange_and_ilc():
    assert settlement.interval_seconds(R, "rt") == 300 and settlement.interval_seconds(R, "da") == 3600
    assert settlement.rt_mwh(R, 120) == 10
    hub = settlement.aggregate({"a": 1, "b": 1, "c": 1}, {"a": {"lmp": 10, "loss": 1}, "b": {"lmp": 20, "loss": 3}})
    assert hub == {"lmp": 15, "loss": 2}  # "c" has no price this interval
    assert interchange.transaction_types(R) == ("fixed", "dispatchable", "up_to_tuc")
    assert ilc.applies(R, "da") and not ilc.applies(R, "rt") and ilc.da_share(R) == 1.0
    for stub in (interchange.up_to_tuc_rows, interchange.parallel_flows, fast_start.load_shed_offset):
        with pytest.raises(NotYetSupported):
            stub()
    rows = ilc.ilc_rows(R)
    assert [(g.id, g.kind, g.floor) for g in rows] == [("ilc.swpp", "capacity", "series:ilc.requirement.swpp"),
                                                       ("ilc.swpw", "capacity", "series:ilc.requirement.swpw")]
