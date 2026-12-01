"""CAISO's rule modules: the implemented rules on synthetic inputs, at effective-date boundaries, and the stubs."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

from chatlmp_markets.params import MissingParam

from chatlmp_caiso.market import MARKET
from chatlmp_caiso.tables import table
from chatlmp_caiso.rules import (NeedsEngine, aggregates, caps, fast_start, ghg, imbalance, interchange, mitigation,
                                 penalties, reserves, rt_chain, settlement)

D = date(2026, 11, 2)


def test_footprint_by_date():
    assert interchange.edam_members(date(2026, 4, 30)) == []
    assert interchange.edam_members(date(2026, 5, 1)) == ["CISO", "PACE", "PACW"]
    assert interchange.edam_members(date(2026, 10, 1)) == ["CISO", "PACE", "PACW", "PGE"]
    assert "BHBA" not in interchange.weim_members(date(2026, 4, 30)) and "BHBA" in interchange.weim_members(D)
    assert interchange.weim_members(date(2014, 10, 31)) == []
    rt = interchange.market_area(D, "rtd")
    assert rt[0] == "CISO" and len(rt) == 25 and set(rt) == {a.id for a in MARKET.areas}
    assert interchange.market_area(D, "da") == ["CISO", "PACE", "PACW", "PGE"]
    assert interchange.priced_in_dam("PGE", D) and not interchange.priced_in_dam("AZPS", D)


def test_area_active_keeps_step_with_the_membership_rows():
    """`area.active.<BAA>` (one row per BAA, for `Area.active`) says the same as `weim.member.*` and `edam.member.*`,
    on every date a row starts or ends."""
    t = table()
    keys = [k for k in t.keys() if k.startswith(("weim.member.", "edam.member.", "area.active."))]
    days = sorted({p.effective_from for k in keys for p in t.history(k)})
    days += [p.effective_to for k in keys for p in t.history(k) if p.effective_to]
    assert len(days) > 10
    for day in sorted(set(days)):
        assert interchange.market_area(day, "da") == (
            ["CISO", *(b for b in interchange.edam_members(day) if b != "CISO")]), day
        if interchange.weim_members(day):
            rt = {"CISO", *interchange.weim_members(day), *interchange.edam_members(day)}
            assert set(interchange.market_area(day, "rtd")) == rt, day


def test_ghg_regions_and_the_dam_switch():
    assert ghg.regions_active(date(2026, 4, 30), "da") == []
    assert ghg.regions_active(date(2026, 4, 30), "rtd") == ["CA"]
    assert ghg.regions_active(D, "da") == ["CA"]
    assert ghg.regions_active(date(2027, 1, 1), "fmm") == ["CA", "WA"]
    assert not ghg.dam_component_possible(date(2026, 4, 30)) and ghg.dam_component_possible(date(2026, 5, 1))
    assert not ghg.dam_component_possible(date(2026, 4, 1))  # before the first row: no data, so no claim


def test_the_day_ahead_ghg_area_starts_on_the_edam_go_live_day_itself():
    """Tests that looked on 2026-04-30 and on a November day only would let `ghg.region.CA.dam_active` move from
    2026-05-01 to 2026-08-15 unseen. The day-ahead GHG area starts with the EDAM (Tariff Section 33, 33.32, as of
    2026-09-11; params/ghg.csv): active on 2026-05-01 and every day after, inactive the day before."""
    assert ghg.regions_active(date(2026, 4, 30), "da") == []
    for day in (date(2026, 5, 1), date(2026, 5, 2), date(2026, 8, 14), date(2026, 8, 15)):
        assert ghg.regions_active(day, "da") == ["CA"], day


def test_scarcity_curves_scale_with_the_regime():
    assert reserves.scarcity_curve("scarcity.reg_up", D, "soft") == ((None, 200.0),)
    assert reserves.scarcity_curve("scarcity.spin", D, "hard") == ((None, 200.0),)
    assert reserves.scarcity_curve("scarcity.non_spin", D, "soft") == ((70.0, 500.0), (210.0, 600.0), (None, 700.0))
    assert reserves.scarcity_curve("scarcity.reg_down", D, "hard") == ((32.0, 1000.0), (84.0, 1200.0), (None, 1400.0))
    assert reserves.scarcity_curve("scarcity.upward_sum", D, "soft") == ((None, 1000.0),)
    with pytest.raises(MissingParam):
        reserves.scarcity_curve("scarcity.reg_up", date(2026, 4, 30), "soft")  # no row before 2026-05-01


def test_cascade_and_asmp():
    assert reserves.cascade(D) == ("reg_up", "spin", "non_spin")
    assert reserves.served_by("non_spin", D) == ("reg_up", "spin", "non_spin")
    assert reserves.served_by("reg_down", D) == ("reg_down",)
    duals = {"reg_up.min.as_expanded_system": 5.0, "spin.min.as_expanded_system": 3.0,
             "non_spin.min.as_expanded_system": 1.0, "spin.min.as_sub_region": 2.0}
    # a resource in a Sub-Region (inside the System and Expanded System Regions) is paid all four; the region is named
    sub = "as_sub_region"
    assert reserves.asmp(MARKET, "reg_up", duals, region=sub) == 11.0
    assert reserves.asmp(MARKET, "non_spin", duals, region=sub) == 1.0
    assert reserves.asmp(MARKET, "spin", duals, region=sub, short_in_both=True) == 3.0


def test_regime_and_penalties():
    assert penalties.regime(D) == "soft"
    assert penalties.regime(D, max_cost_verified_bid=1000) == "soft"
    assert penalties.regime(D, max_cost_verified_bid=1000.01) == "hard"
    assert penalties.regime(D, max_import_bid_price=1200) == "hard"
    c = "transmission_branch_corridor_nomogram"
    assert penalties.penalty("ifm", c, "scheduling", "soft", D) == 5000
    assert penalties.penalty("ifm", c, "scheduling", "hard", D) == 10000
    assert penalties.penalty("rtm", c, "pricing", "soft", D) == 1000
    assert penalties.key("ruc", "intertie_scheduling", "scheduling", "hard") == "penalty.ruc.intertie_scheduling.scheduling"
    assert penalties.class_id("ifm.pricing", c, "hard") in {p.id for p in MARKET.penalty_classes}
    t = penalties.table("rtm.scheduling", "soft", D)
    assert t[c] == 1500 and t["intertie_scheduling"] == 2900 and len(t) > 30
    with pytest.raises(MissingParam):
        penalties.key("ifm", "no_such_constraint", "pricing", "soft")


def test_energy_shortage_price():
    # the market is named: the threshold rule below is the RTM's (27.4.3.3.4); the IFM's is test_rule_corrections.py
    assert penalties.energy_shortage_price(D, "soft", market="rtm") == 1000
    assert penalties.energy_shortage_price(D, "hard", market="rtm") == 2000
    assert penalties.relaxation_threshold("CISO", D) == 233.7
    assert penalties.energy_shortage_price(D, "hard", 850, 100, "CISO", market="rtm") == 1000
    assert penalties.energy_shortage_price(D, "hard", 1500, 100, "CISO", market="rtm") == 1500
    assert penalties.energy_shortage_price(D, "hard", 1500, 300, "CISO", market="rtm") == 2000
    with pytest.raises(MissingParam):
        penalties.relaxation_threshold("TPWR", D)  # not published (open item H13)


def test_imbalance_reserves_and_reliability_capacity():
    assert imbalance.deployment_factor(D) == 0.45 and imbalance.procurement_cap(D) == 55
    assert imbalance.rc_requirement(1000, 950) == (50, 0) and imbalance.rc_requirement(900, 950) == (0, 50)
    assert imbalance.price_parts("iru", D) == ("IR_marginal_cost", "MCC")
    assert imbalance.price_parts("rcd", D) == ("MEC", "MCC", "MCL")


def test_mitigation():
    supply = {"a": 100, "b": 80, "c": 60, "d": 30, "e": 25}
    assert mitigation.dcpa_competitive(supply, 55, D, process="da")  # fringe after the 3 largest: 55
    assert not mitigation.dcpa_competitive(supply, 56, D, process="da")
    assert mitigation.deb_variable_cost(50, D) == pytest.approx(55)
    assert mitigation.deb_variable_cost(1900, D) == 2000  # never above the hard cap
    assert mitigation.deb_lmp_option([10, 20, 30, 40, 50, 60, 70, 80], D) == 15
    assert mitigation.deb_lmp_option([10, 20, 30, 40], D, weights=[1, 1, 1, 1]) == 10


def test_aggregates():
    assert aggregates.threshold("hub", D) == pytest.approx(0.002)
    assert aggregates.threshold("node", D) == pytest.approx(0.02)
    assert aggregates.effective({"k1": 0.003, "k2": -0.0019, "k3": 0.05}, "dlap", D) == {"k1", "k3"}
    assert aggregates.effective({"k1": 0.003, "k3": 0.05}, "dlap", D, ir_deployment=True) == {"k3"}
    t = aggregates.threshold("hub", D)  # a constraint exactly at the threshold reaches it ('>=', not '>')
    assert aggregates.effective({"at": t, "below": t * (1 - 1e-9)}, "hub", D) == {"at"}
    assert aggregates.oasis_node_id("TH_SYN_GEN") == "TH_SYN_GEN-APND"  # invented ids
    assert aggregates.oasis_node_id("DLAP_SYN-APND") == "DLAP_SYN-APND"


def test_rt_chain_time():
    assert rt_chain.interval_seconds("rtd", D) == 300 and rt_chain.interval_seconds("fmm", D) == 900
    assert rt_chain.interval_seconds("da", D) == 3600 and rt_chain.rtd_lookahead(D) == (13, 65)
    fall = date(2026, 11, 1)  # the fall-back day: 25 hours, HE25 the last
    assert rt_chain.hour_end_utc(fall, 1) == datetime(2026, 11, 1, 8, tzinfo=timezone.utc)  # midnight PDT = 07:00Z
    assert rt_chain.hour_end_utc(fall, 25) == datetime(2026, 11, 1, 10, tzinfo=timezone.utc)  # the repeated 01:00 PST
    assert rt_chain.hour_end_utc(fall, 3) == datetime(2026, 11, 1, 11, tzinfo=timezone.utc)  # 02:00 PST
    with pytest.raises(ValueError, match="OPR_HR 25 does not exist"):
        rt_chain.hour_end_utc(D, 25)
    start = datetime(2026, 11, 2, 8, tzinfo=timezone.utc)
    iv = rt_chain.intervals("fmm", start, start + timedelta(hours=1), D)
    assert len(iv) == 4 and iv[0].end == start + timedelta(minutes=15)


def test_settlement():
    assert settlement.virtual_rt_leg([40, 42, 44, 46], D) == 43
    with pytest.raises(ValueError):
        settlement.virtual_rt_leg([40, 42, 44], D)
    fmm, rtd = [40.0] * 4, [50.0] * 12
    assert settlement.hourly_lap_price(fmm, rtd, [1] * 4, [1] * 12, D) == pytest.approx(47.5)
    assert settlement.hourly_lap_price(fmm, rtd, [1, 0, 0, 0], [0] * 12, D) == 40
    assert settlement.hourly_lap_components(D) == ("MEC", "MCC", "MCL")


def test_caps_and_fast_start():
    assert caps.bounds("energy", D) == (-150, 1000) and caps.bounds("energy_cost_verified", D) == (-150, 2000)
    assert caps.clip(-500, "energy", D) == -150 and caps.clip(80, "ir", D) == 55
    assert caps.bounds("ir", D) == (None, 55)
    assert fast_start.enabled(D) is False


@pytest.mark.parametrize("call", [
    lambda: interchange.transfer_links(None),
    lambda: ghg.allocation_rows(D, "da"),
    lambda: imbalance.deployment_scenario_rows(D, None),
    lambda: imbalance.procurement_curve("CISO", D),
    lambda: reserves.frp_surplus_curve("CISO", None, "soft"),
    lambda: reserves.mileage_requirement("reg_up", D),
    lambda: mitigation.mitigated_bid(100, 50, 40, D),
    lambda: rt_chain.look_ahead_dispatch(D, None),
    lambda: settlement.hourly_lap_weights(D, None, None),
])
def test_stubs_name_the_feature_they_wait_for(call):
    with pytest.raises(NeedsEngine, match="needs F|needs a parameter"):
        call()
