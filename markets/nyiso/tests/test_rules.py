"""NYISO rule modules: dated curves, penalties, quantities and the cascade, at effective-date boundaries."""
from __future__ import annotations

from datetime import date

import pytest

from chatlmp_nyiso import tables
from chatlmp_nyiso.market import MARKET as M
from chatlmp_nyiso.rules import EngineNeeded, builders, fast_start_pricing, losses, proxy_external, regulation
from chatlmp_nyiso.rules import reserve_curves as rc
from chatlmp_nyiso.rules import reserves_nested as rn
from chatlmp_nyiso.rules import tsc_graduated as tsc

T = tables.table()
NOW = date(2026, 11, 7)


def test_nyca_30_minute_staircase_2021_shape():
    c = rc.curve(T, "nyiso.curve.t30.nyca", NOW)
    # exactly at target the quantity is "less than or equal to the target level" (MST 15.4.7(k)): the first step
    assert [c.price(s) for s in (-1, 0, 100, 250, 350, 610, 700)] == [0, 40, 40, 100, 175, 625, 750]


def test_uncertainty_band_shifts_the_staircase():
    c = rc.curve(T, "nyiso.curve.t30.nyca", NOW, urr_mw=50, process="da")
    # 250 = 200 + URR and 705 = 655 + URR are breakpoints: they take the deeper step (MST 15.4.7(k))
    assert [c.price(s) for s in (30, 249, 250, 704, 705)] == [20, 40, 100, 625, 750]
    before = rc.curve(T, "nyiso.curve.t30.nyca", date(2026, 9, 1), urr_mw=50, process="da")
    assert before.price(30) == 40  # no URR band before 2026-09-02


def test_legacy_staircase_before_the_2021_revision():
    c = rc.curve(T, "nyiso.curve.t30.nyca", date(2020, 1, 1))
    assert [c.price(s) for s in (100, 400, 800, 1000)] == [25, 100, 200, 750]


def test_regional_curves_change_on_their_dates():
    assert rc.curve(T, "nyiso.curve.spin10.east", date(2021, 7, 12)).price(1) == 25
    assert rc.curve(T, "nyiso.curve.spin10.east", date(2021, 7, 13)).price(1) == 40
    # the 10-minute URR band is real time only (MST 15.4.7)
    assert rc.curve(T, "nyiso.curve.t10.nyca", NOW, urr_mw=100, process="rt").steps == ((100.0, 40.0), (None, 750.0))


def test_every_requirement_curve_resolves_today():
    for r in M.requirements:
        # the SENY 30-minute curve needs the unpublished SENY incremental target (MST 15.4.7(m))
        assert rc.curve(T, r.curve, NOW, seny_incr_mw=0.0).steps


def test_regulation_curve():
    c = regulation.curve(T, NOW)
    assert [c.price(s) for s in (10, 50, 100)] == [25, 525, 775]
    assert regulation.movement_multiplier(T, date(2022, 1, 1)) == 8 and regulation.movement_multiplier(T, NOW) == 13


def test_shortage_curve_regimes():
    assert tsc.class_for(T, date(2023, 11, 13)).id == "tsc_legacy"
    six = tsc.class_for(T, date(2023, 11, 14))
    assert six.bands == ((0, 200), (4, 350), (8, 600), (12, 1500), (16, 2500), (20, 4000)) and six.collective
    assert tsc.class_for(T, NOW, crm_mw=5).bands == ((0, 200), (1, 350), (2, 600), (3, 1500), (4, 2500), (5, 4000))
    assert tsc.class_for(T, NOW, "identified").bands == ((0, 100), (5, 250))
    assert tsc.class_for(T, NOW, "zero").bands == ((0, 4000),)
    assert tsc.relaxed_limit(100.0, T, NOW) == pytest.approx(100.2)


def test_requirement_quantities():
    req = {r.id: r for r in M.requirements}
    assert rn.requirement_mw(T, req["t10.nyca"], NOW, 12) == 1310
    assert rn.requirement_mw(T, req["spin10.nyca"], NOW, 12) == 655
    assert rn.requirement_mw(T, req["t30.nyca"], NOW, 12) == 2620
    assert rn.requirement_mw(T, req["t30.seny"], NOW, 8) == 1800
    assert rn.requirement_mw(T, req["t30.seny"], NOW, 6) == 1550
    assert rn.requirement_mw(T, req["t10.east"], NOW, 12) == 1200
    assert rn.requirement_mw(T, req["t10.nyca"], NOW, 12, "rt", urr_mw=100) == 1410  # URR in RT 10-minute
    assert rn.requirement_mw(T, req["t10.nyca"], NOW, 12, "da", urr_mw=100) == 1310  # not in DA 10-minute
    assert rn.requirement_mw(T, req["t30.nyc"], NOW, 12, "da", urr_mw=100) == 1350
    with pytest.raises(ValueError, match="ISO-set"):
        rn.requirement_mw(T, req["t30.li"], NOW, 12)
    assert rn.requirement_mw(T, req["t30.li"], NOW, 12, li_t30_mw=300) == 300


def test_cascade_prices_are_sums_of_nested_duals_and_monotone():
    duals = {r.id: 1.0 for r in M.requirements}
    for region in ("NYCA", "EAST", "SENY", "NYC", "LI"):
        spin, nsr, res = (rn.clearing_price(M, duals, p, region) for p in ("spin10", "nsr10", "res30"))
        assert spin >= nsr >= res > 0
    assert rn.clearing_price(M, duals, "res30", "NYC") == 4  # t30 of NYC, SENY, EAST, NYCA
    assert rn.clearing_price(M, duals, "spin10", "NYCA") == 3  # West: the three NYCA requirements
    assert rn.ancestors(M, "LI") == ("LI", "SENY", "EAST", "NYCA")


def test_fast_start_dates():
    assert not fast_start_pricing.active(T, "rt", date(2020, 12, 14))
    assert fast_start_pricing.active(T, "rt", date(2020, 12, 15))
    assert not fast_start_pricing.active(T, "da", date(2025, 3, 17))
    assert fast_start_pricing.active(T, "da", date(2025, 3, 18))
    assert fast_start_pricing.eligible(T, NOW, 10, 1) and not fast_start_pricing.eligible(T, NOW, 45, 1)


def test_proxy_pricing_and_cts():
    # unconstrained, a non-competitive bus prices at the RTD LBMP: no floor and no cap (MST 17.1.6.3 rule 1)
    assert proxy_external.rt_proxy_price(-5.0, False, T, NOW) == -5
    assert proxy_external.rt_proxy_price(5.0, False, T, NOW) == 5
    assert proxy_external.rt_proxy_price(-5.0, True, T, NOW) == -5
    assert not proxy_external.cts_enabled(T, "PJM", date(2014, 11, 3))
    assert proxy_external.cts_enabled(T, "PJM", date(2014, 11, 4))
    assert proxy_external.cts_enabled(T, "ISONE", NOW) and not proxy_external.cts_enabled(T, "IESO", NOW)
    assert proxy_external.cts_scheduled(40.0, 35.0, 5.0) and not proxy_external.cts_scheduled(40.0, 36.0, 5.0)


def test_losses_from_components():
    assert losses.delivery_factor(1.29, 30.08) == pytest.approx(1.0429, abs=1e-4)
    assert losses.loss_factor(1.29, 30.08) == pytest.approx(-0.0429, abs=1e-4)


def test_stubs_name_the_engine_package():
    stubs = [b for b in builders().values() if not b.implemented]
    assert {b.id for b in stubs} == {"nyiso.amp.dam", "nyiso.amp.rt"}
    with pytest.raises(EngineNeeded, match="automated mitigation loop from the shared market engine"):
        stubs[0].fn()
    with pytest.raises(EngineNeeded, match="collective banded penalties per facility from the shared market engine"):
        tsc.collective_slack()
