"""The rule modules, on the tables' values (no market data)."""
from __future__ import annotations

from datetime import date

import pytest

from chatlmp_ieso.rules import NotYet, caps, clipping, components, eligibility, interchange, losses, mitigation, passes
from chatlmp_ieso.rules import reserves, settlement

DAY = date(2026, 11, 8)


def test_formula_signs():
    assert components.lmp_signs("LMP=PRef+PLoss+PCong; PLoss=MglLoss*PRef") == {"energy": 1, "loss": 1,
                                                                                 "congestion": 1}
    assert components.signs("A-B+C") == {"A": 1, "B": -1, "C": 1}
    with pytest.raises(ValueError):
        components.signs("A*B")


def test_caps(table):
    b = caps.bounds(table, DAY)
    assert (b.floor, b.cap, b.orp_floor) == (-100.0, 2000.0, 0.0) and b.morp == 2000.0  # MORP, from the training text
    assert caps.offer_floor(table, DAY, "wind_last10pct") == -15.0


class TestClipping:
    def test_no_clip_leaves_components(self, table):
        c = clipping.clip_at(table, DAY, 40.0, 2.0, -3.0, 0.05)
        assert (c.pref, c.loss, c.congestion, c.lmp, c.clipped) == (40.0, 2.0, -3.0, 39.0, False)

    def test_reference_clipped_rescales_loss(self, table):
        c = clipping.clip_at(table, DAY, 2500.0, 250.0, 100.0, 0.1)  # PRef and LMP above MMCP
        assert c.pref == 2000.0 and c.lmp == 2000.0
        # PLoss = 0.1 x 2000 = 200; residual -200 has the opposite sign of +100: congestion 0, loss takes the rest
        assert (c.congestion, c.loss) == (0.0, 0.0) and c.clipped

    def test_lmp_clipped_keeps_congestion_sign(self, table):
        c = clipping.clip_at(table, DAY, -90.0, 4.5, -30.0, -0.05)  # LMP -115.5 -> -100; PRef unchanged
        assert c.lmp == -100.0 and c.pref == -90.0 and c.loss == 4.5 and c.congestion == pytest.approx(-14.5)

    def test_a_changed_rule_refuses(self, table, monkeypatch):
        monkeypatch.setitem(clipping.RULES, "losses.clip.lmp_bounds", "something else")
        with pytest.raises(clipping.RuleChanged):
            clipping.check_rules(table, DAY)


def test_mlf():
    assert losses.mlf(1.56, 31.2) == pytest.approx(0.05) and losses.mlf(0.1, 0.5) is None
    assert losses.reference_price(30.66, 1.56, -2.10) == pytest.approx(31.2)


def test_demand_curve_and_cascade(table):
    assert reserves.cumulative_ok(table, DAY) == []
    lams = reserves.laminations("or_10s", table, DAY)
    assert [lam.price for lam in lams] == [600.0, 400.0]
    steps = reserves.curve("or_10s", "pric", table, DAY, requirement_mw=474.0)  # twice the nominal 237 MW
    assert steps == ((236.0, 600.0), (474.0, 400.0))
    assert reserves.curve("or_10s", "sched", table, DAY) == ((None, 12000.0),)
    assert reserves.curve("area_or_min", "pric", table, DAY) == ((None, 350.0),)
    with pytest.raises(ValueError):
        reserves.curve("or_30t", "pric", table, DAY)
    assert reserves.quantity_series("or_30t", table, DAY) == ("TOT10R", "TOT30R")
    p = reserves.reserve_prices_at(table, DAY, 5.0, 3.0, 2.0)
    assert p == {"30R": 2.0, "10N": 5.0, "10S": 10.0} and p["10S"] >= p["10N"] >= p["30R"]
    assert reserves.reserve_prices(-5.0, 1.0, 1.0)["10S"] == 0.0  # floor ORPrcFlr when given
    specs = reserves.product_specs(table, DAY)
    assert [(s.id, s.response_min) for s in specs] == [("10S", 10.0), ("10N", 10.0), ("30R", 30.0)]


def test_interchange(table):
    # invented intertie pricing locations, as a DAHourlyIntertieLMP file names them (with the `:LMP` suffix)
    zs = {z.id: z for z in interchange.zones(["XA.ALPHAPORT_XASI:LMP", "YB.WHEELPORT_XASI:LMP", "XB.BRAVOPORT_XBSI"])}
    assert set(zs) == {"XASI", "XBSI"}
    assert zs["XASI"].reference == "XA.ALPHAPORT_XASI" and "YB.WHEELPORT_XASI" in zs["XASI"].locations
    assert interchange.link_limit_refs(zs["XASI"]) == ("builder:ieso.interchange.limit.xasi.export",
                                                       "builder:ieso.interchange.limit.xasi.import")
    with pytest.raises(ValueError, match="BADNAME"):
        interchange.zones(["BADNAME"])
    # the tables hold no published limit: a link limit comes from your own file or a stated assumption
    assert interchange.nominal_limit(table, "interchange.limit.xasi.import", DAY) is None
    assert interchange.nominal_limit(table, "interchange.limit.xasi.import", DAY, "winter") is None
    assert interchange.limit_of(table, DAY, "xasi.import", hourly={"xasi.import": 321.0}) == 321.0
    with pytest.raises(interchange.MissingLimit, match="DAIntertieSchedLimits2"):
        interchange.limit_of(table, DAY, "xasi.import")
    assert interchange.icp(7.5, 0.5) == 8.0
    assert not interchange.nisl_applies(table, DAY, 1) and interchange.nisl_applies(table, DAY, 2)


def test_horizons(table):
    h = passes.rt_horizon(table, DAY)
    assert (h.interval_min, h.intervals, h.minutes) == (5, 11, 55)
    assert passes.dam_pass_demands(table, DAY) == ("forecast_avg", "forecast_peak", "forecast_avg")


def test_mitigation_thresholds(table):
    assert mitigation.conduct_threshold(table, DAY, "energy", "nca") == (50.0, 25.0)
    assert mitigation.conduct_threshold(table, DAY, "startup", "bca") == (100.0, None)
    assert mitigation.impact_threshold(table, DAY, "energy", "bca") == (100.0, 50.0)


def test_settlement(table):
    out = settlement.all_in(table, DAY, da_ozp=30.0, lfda=1.5, global_adjustment=60.0)
    assert out["oemp"] == 31.5 and out["total"] == 91.5 and out["out_of_market"] == ("global_adjustment",)


@pytest.mark.parametrize("fn", [eligibility.may_set_price, mitigation.conduct_test, settlement.lfda])
def test_stubs_say_what_they_wait_for(fn):
    with pytest.raises(NotYet, match=r"F\d|M\d|not public"):
        fn()
