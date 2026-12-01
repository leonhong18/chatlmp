"""The rule modules on the dates where MISO's rules switch. Expected values are read from the tables, so a table
correction does not break a test; the dates and the shape of each rule are what is tested. Synthetic rows only."""
from __future__ import annotations

from datetime import date, timedelta

import pytest

from chatlmp_miso import tables
from chatlmp_miso.rules import aggregates, circuit_breakers as cb, decompose, elmp, interfaces, rdt, schedules

V = tables.value
SWITCH = tables.starts("voll.pricing")[-1]  # 2025-09-30: VOLL, ORDC, circuit breakers
BEFORE, ON = SWITCH - timedelta(days=1), SWITCH


# ---- Schedule 28: the ORDC switch -----------------------------------------------------------------------------
def test_ordc_switches_on_the_shortage_reform_date():
    old, new = schedules.ordc(BEFORE), schedules.ordc(ON)
    assert old.form == "steps" and old.open  # the legacy LOLP region's shape is not in the tables
    assert new.form == "points" and not new.open
    assert new.top == V("ordc.cap", ON) and min(p for _, p in new.points) == V("ordc.floor_economic", ON)
    # below the low cutoff the legacy price was VOLL minus the regulating curve price
    assert old.points[0][1] == V("voll.system", BEFORE) - schedules.regulating(BEFORE).points[0][1]
    assert schedules.ordc(ON).points == tables.pairs(V("ordc.market_wide.curve", ON))


def test_legacy_ordc_has_no_200_dollar_step():
    """The $200 step at 96-100% was removed in December 2021 (ER21-2797); BPM-002 r25 still lists it. The $1,100 step is
    the top step and the curve says its top edge is inferred."""
    old = schedules.ordc(BEFORE)
    assert [p for _, p in old.points] == [V("voll.system", BEFORE) - schedules.regulating(BEFORE).points[0][1],
                                          V("ordc.legacy.min_price_lolp_region", BEFORE),
                                          V("ordc.legacy.step1100_price", BEFORE)]
    assert 200 not in [p for _, p in old.points]
    assert any("inferred" in n and "$1,100" in n for n in old.open)


def test_ordc_switch_day_is_the_curve_rows_start():
    assert tables.starts("ordc.market_wide.curve")[0] == SWITCH


def test_regulating_curve_uses_the_monthly_price_when_one_is_given(monkeypatch):
    """No monthly price ships (MISO posts them: its data, not a rule), so reading the key refuses and every month shows
    the floor, flagged as a lower bound; given a monthly price (an invented one, in this test only) the curve takes
    max(floor, monthly)."""
    jan = date(2026, 1, 15)
    floor = V("regulating.demand_curve.price_floor", jan)
    with pytest.raises(tables.Unresolved):
        V("regulating.demand_curve.monthly_price", jan)
    without = schedules.regulating(jan)
    assert without.points == ((0.0, floor),) and without.open
    real = schedules.value
    invented = floor + 37.5  # an invented monthly price, above the floor

    def value(key, day, *a, **k):
        return invented if key == "regulating.demand_curve.monthly_price" else real(key, day, *a, **k)

    monkeypatch.setattr(schedules, "value", value)
    given = schedules.regulating(jan)
    assert given.points == ((0.0, invented),) and not given.open


def test_curves_refuse_rather_than_default():
    with pytest.raises(tables.Unresolved):
        schedules.str_post_deployment(ON)  # current Schedule 28C steps are an open item
    assert schedules.str_market_wide(date(2022, 1, 10)).points == (
        (0.0, V("str.demand_curve.original_market_wide_price", date(2022, 1, 10))),)
    assert schedules.str_market_wide(ON).open  # only an example curve


def test_every_requirement_curve_builds_or_refuses():
    for cid in schedules.CURVES:
        try:
            c = schedules.curve(cid, ON)
        except tables.Unresolved:
            continue
        assert c.id and c.points and set(c.keys) <= set(schedules.KEYS), cid


# ---- Schedules 28A and 28B -------------------------------------------------------------------------------------
def test_penalty_classes_from_the_tables():
    pcs = {p.id: p for p in schedules.penalty_classes(ON)}
    step2 = round((V("tcdc.step2_start_fraction", ON) - 1) * 100, 9)
    assert pcs["tcdc_group1_irol"].bands == ((0.0, V("tcdc.group1.gt_100_lt_102pct.irol", ON)),
                                             (step2, V("tcdc.group1.ge_102pct.irol", ON)))
    assert pcs["rdt"].bands[0][1] == V("tcdc.rdt.step1_price", ON)
    assert pcs["rdt"].bands[1][1] == V("tcdc.rdt.step2_price", ON)
    assert pcs["tcdc_tlr"].basis == "margin_mw"
    assert pcs["m2m"].external == schedules.M2M_EXTERNAL and pcs["m2m"].bands == ()
    assert "tcdc_group2_irol" not in pcs  # Group 2 has no IROL step in the tables


# ---- circuit breakers ------------------------------------------------------------------------------------------
def test_pricing_voll_switches_and_circuit_breakers_start_on_the_switch():
    assert cb.pricing_voll(BEFORE) == V("voll.pricing", BEFORE)
    assert cb.pricing_voll(ON) == V("voll.pricing", ON)
    assert V("voll.pricing", ON) > V("voll.pricing", BEFORE)
    assert not cb.has_circuit_breakers(BEFORE) and cb.has_circuit_breakers(ON)
    with pytest.raises(tables.Unresolved):
        cb.pricing_voll(BEFORE, cb.EmergencyState(rt_shed_hours=10))


def test_circuit_breaker_steps():
    hrs = V("voll.circuit_breaker.rt_trigger_hours", ON)
    assert cb.pricing_voll(ON, cb.EmergencyState(rt_shed_hours=hrs - 0.5)) == V("voll.pricing", ON)
    assert cb.pricing_voll(ON, cb.EmergencyState(rt_shed_hours=hrs)) == V("voll.circuit_breaker.rt_pricing_voll", ON)
    assert cb.pricing_voll(ON, cb.EmergencyState(rt_shed_hours=hrs), process="da") == V("voll.pricing", ON)
    assert cb.pricing_voll(ON, cb.EmergencyState(da_closes_in_shortage=1)) == \
        V("voll.circuit_breaker.da_close_pricing_voll", ON)
    assert cb.pricing_voll(ON, cb.EmergencyState(da_closes_in_shortage=3)) == \
        V("voll.circuit_breaker.extended_pricing_voll", ON)


@pytest.mark.parametrize("process", ["da", "rt"])
def test_the_second_day_ahead_close_in_shortage_takes_the_extended_pricing_voll(process):
    """BPM-002 r26 section 5.2.1.1 (params/shortage.csv voll.circuit_breaker.*): if the shortage persists
    when the day-ahead market closes, DA and RT Pricing VOLL are $5,000 for the next operating day; "at any additional
    Day-Ahead Market closing" while it continues they are $2,000. So by hand: one close $5,000, two closes $2,000, three
    $2,000. Moving the trigger from 2 to 3 closes would price the second close at $5,000 with no other test failing
    (the MCP-cap test computes its cap with the function under test)."""
    one, extended = V("voll.circuit_breaker.da_close_pricing_voll", ON), V("voll.circuit_breaker.extended_pricing_voll", ON)
    assert (one, extended) == (5000, 2000)  # the rows the hand values come from
    for closes, want in ((1, 5000.0), (2, 2000.0), (3, 2000.0)):
        assert cb.pricing_voll(ON, cb.EmergencyState(da_closes_in_shortage=closes), process=process) == want, closes


def test_an_offline_fuel_limited_unit_never_sets_the_price():
    """While offline fast-start units could set price (fast_start.offline.price_setting, until 2021-10-29),
    an offline unit had to start within 10 minutes, run at most an hour and not be fuel limited (BPM-002 Att. D r26
    section 6 and 6.1.2; params/fast_start.csv fast_start.offline.max_notify_minutes). The fuel-limited test survived a
    mutation that ignored the flag. The same offline unit is eligible when not fuel limited and not when it is, and an
    online unit is not judged on the flag; from 2021-10-30 no offline unit sets price."""
    early, late = date(2021, 6, 1), date(2025, 6, 1)
    assert V("fast_start.offline.price_setting", early) is True and V("fast_start.offline.price_setting", late) is False
    offline = dict(online=False, notify_minutes=5, min_run_hours=1)
    assert elmp.eligible(elmp.Unit(**offline), early) is True
    assert elmp.eligible(elmp.Unit(**offline, fuel_limited=True), early) is False
    assert elmp.eligible(elmp.Unit(online=True, notify_minutes=5, min_run_hours=1, fuel_limited=True), early) is True
    assert elmp.eligible(elmp.Unit(**offline), late) is False


def test_every_transmission_penalty_key_read_is_declared():
    """`schedules.KEYS` declares the keys the module reads, and the declaration check
    (tests/test_market.py::test_rule_modules_declare_real_keys_and_read_only_those) holds them to the tables; dropping
    every TCDC band key from KEYS survived it, because nothing compared the keys the penalty classes read with KEYS.
    Every band key of every Schedule 28A/28B class, on both sides of the switch, is declared."""
    for day in (BEFORE, ON):
        read = {k for p in schedules.keyed_penalty_classes(day) for _, k in p.band_keys}
        assert {k for k in read if k.startswith("tcdc.")} == read and len(read) >= 16, sorted(read)
        assert read <= set(schedules.KEYS), sorted(read - set(schedules.KEYS))


# ---- RDT ---------------------------------------------------------------------------------------------------------
def test_rdt_limits_and_names():
    lim = rdt.limits(ON)
    assert (lim.north_to_south_mw, lim.south_to_north_mw) == (V("rdt.limit.north_to_south", ON),
                                                              V("rdt.limit.south_to_north", ON))
    assert lim.names == tuple(V("rdt.published_constraint_names", ON).split(";"))
    assert rdt.mcc_term(0.5, 40.0) == -20.0


def test_rdt_is_an_injection_row_with_the_published_names():
    row = rdt.injection_row()
    assert row.kind == "transfer" and row.sets == {"north_central": 1.0} and row.penalty == "rdt"
    assert row.limit == "rdt.limit.north_to_south" and row.reverse_limit == "rdt.limit.south_to_north"
    assert row.published == tuple(V("rdt.published_constraint_names", ON).split(";"))


def test_regional_prices_from_the_published_mec_and_rdt_dual():
    # with no dual every region is MEC; the reference-weighted mean of the two sides is MEC when a limit binds
    assert rdt.regional_prices(30.0, 0.0, 0.0, 0.75) == {"north_central": 30.0, "south": 30.0}
    ns = rdt.regional_prices(30.0, 20.0, 0.0, 0.75)
    assert ns == {"north_central": 25.0, "south": 45.0}
    assert 0.75 * ns["north_central"] + 0.25 * ns["south"] == pytest.approx(30.0)
    sn = rdt.regional_prices(30.0, 0.0, 20.0, 0.75)
    assert sn == {"north_central": 35.0, "south": 15.0}
    with pytest.raises(ValueError, match="canonical"):
        rdt.regional_prices(30.0, -1.0, 0.0, 0.75)


# ---- ELMP --------------------------------------------------------------------------------------------------------
def test_offline_fast_start_price_setting_was_suspended():
    off = elmp.Unit(online=False, notify_minutes=5, min_run_hours=1)
    assert elmp.eligible(off, date(2021, 1, 4)) is True
    assert elmp.eligible(off, date(2022, 1, 4)) is False


def test_online_fast_start_window_widened():
    unit = elmp.Unit(online=True, notify_minutes=30, min_run_hours=1)
    assert elmp.eligible(unit, date(2016, 6, 1)) is False  # 10-minute window then
    assert elmp.eligible(unit, ON) is True
    assert elmp.eligible(elmp.Unit(True, 30, V("fast_start.max_min_run_hours", ON) + 1), ON) is False


def test_amortized_cost_and_offer_floors():
    # Day ahead N is rounded up to whole hours (elmp.amortization: an open reading of Att. B 7.1.2.1); in real time
    # it is rounded up to five minutes (BPM-002 r25 Att. D 6.1.2.1, pp. 167-168): 13 minutes counts as 15.
    assert elmp.amortized_cost(1200.0, 50.0, 2.5) == 1200.0 / 3 + 50.0
    assert elmp.amortized_cost(1200.0, 50.0, 13 / 60, process="rt") == pytest.approx(1200.0 / 0.25 + 50.0)
    assert elmp.emergency_offer_floor(1, ON) == V("emergency_offer_floor.tier1_min", ON)
    assert elmp.emergency_offer_floor(1, ON, highest_economic_offer=10_000) == V("emergency_offer_floor.tier1_max", ON)
    assert elmp.settles(ON) == "ex_post"


def test_the_tier_two_floor_follows_the_highest_offer_and_never_drops_below_tier_one():
    """BPM-002 r25 section 5.2 (p. 201): Tier II is the highest available economic or emergency offer, at least $1,000
    and at most $2,000, and never below the preceding Tier I floor."""
    assert elmp.emergency_offer_floor(2, ON) == V("emergency_offer_floor.tier2_min", ON)  # $1,000
    assert elmp.emergency_offer_floor(2, ON, highest_economic_offer=1500.0) == pytest.approx(1500.0)
    assert elmp.emergency_offer_floor(2, ON, highest_emergency_offer=1700.0) == pytest.approx(1700.0)
    assert elmp.emergency_offer_floor(2, ON, 900.0, 600.0) == V("emergency_offer_floor.tier2_min", ON)
    assert elmp.emergency_offer_floor(2, ON, 10_000.0) == V("emergency_offer_floor.tier2_max", ON)  # $2,000


# ---- aggregates and interfaces -----------------------------------------------------------------------------------
def test_hub_and_zone_weights():
    assert aggregates.hub_price([10.0, 20.0, 30.0], ON) == 20.0
    assert aggregates.zone_weight_day(ON) == ON - timedelta(days=V("load_zone.weight_lag_days", ON))
    assert aggregates.zone_price({"a": 10.0, "b": 40.0}, {"a": 3.0, "b": 1.0}) == 17.5


def test_interface_rules():
    assert interfaces.rule_for("pjm_common", ON) == V("interface.pjm.definition", ON)
    assert interfaces.rule_for("mheb", ON) == V("interface.mheb_rule", ON)
    assert interfaces.rule_for("external", ON) == V("interface.price_rule", ON)
    with pytest.raises(ValueError):
        interfaces.rule_for("TVA", ON)
    w = interfaces.pjm_common_weights(ON)
    assert abs(sum(w) - 1) < 1e-12
    assert interfaces.interface_price([10.0, 30.0], interfaces.capacity_weights({"x": 3, "y": 1}).values()) == 15.0


# ---- E0: derived MEC ---------------------------------------------------------------------------------------------
def _rows(mec_by_he, nodes, wobble=0.0):
    out = []
    for he, mec in mec_by_he.items():
        for i, n in enumerate(nodes):
            mlc, mcc = round(-0.03 * i * mec, 2), round(1.7 * i - 2.0, 2)
            lmp = round(mec + mlc + mcc + (wobble if (he, i) == (2, 1) else 0.0), 2)
            out.append({"HE": he, "Node": n, "LMP": lmp, "MLC": mlc, "MCC": mcc})
    return out


def test_loss_factors_from_published_prices():
    rows = [{"Node": "A", "LMP": 51.0, "MLC": -1.0, "MCC": 2.0}]  # MEC 50
    assert decompose.loss_factors(rows, "Node", "LMP", "MLC", "MCC") == {"A": [0.02]}
