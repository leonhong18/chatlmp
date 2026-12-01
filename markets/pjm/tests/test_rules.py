"""The rule modules: each reads only the keys it declares, every declared key exists, and the rules give the values
the cited documents state. Synthetic inputs only."""
from __future__ import annotations

import importlib
from datetime import date, datetime, timedelta, timezone

import pytest

from chatlmp_markets.model import Resolver

from chatlmp_pjm.rules import MODULES, NeedsEngine
from chatlmp_pjm.rules import (caps, fast_start, interchange, penalties, reserves, settlement, stability, subzones, tps,
                               virtuals)
from chatlmp_pjm.tables import Reads, table

D = date(2026, 11, 7)


@pytest.mark.parametrize("name", MODULES)
def test_each_module_declares_existing_keys_and_says_what_it_needs(name):
    mod = importlib.import_module(f"chatlmp_pjm.rules.{name}")
    t = table()
    assert mod.READS and all(k in t for k in mod.READS), [k for k in mod.READS if k not in t]
    assert not [k for k in mod.READS if "pending_" in k]
    doc = mod.__doc__ or ""
    assert "Source:" in doc and "shared engine must provide" in doc


def _reads(mod, fn, *args, **kw):
    r = Reads()
    out = fn(r, D, *args, **kw)
    assert r.keys_read <= set(mod.READS), r.keys_read - set(mod.READS)
    return out


def test_caps():
    assert _reads(caps, caps.market_offer_cap, 400) == 1000
    assert _reads(caps, caps.market_offer_cap, 1450) == 1450
    assert _reads(caps, caps.market_offer_cap, 2600) == 2000
    assert _reads(caps, caps.price_setting, 2600) == 2000 and caps.price_setting(None, D, 900) == 900
    assert _reads(caps, caps.price_sensitive_demand_cap) == 3700
    assert caps.demand_reduction_cap(None, D) == 1000 and caps.demand_reduction_cap(None, D, True) == 2000
    assert caps.energy_floor(None, D) is None and caps.virtual_cap(None, D) == 2000


def test_reserve_requirements_use_the_dated_adder():
    assert _reads(reserves, reserves.synchronized, mssc_mw=1500) == pytest.approx(1800)  # 1.2 since 2026-01-09
    assert reserves.synchronized(None, date(2025, 6, 1), mssc_mw=1500) == pytest.approx(1950)  # 1.3 before
    assert reserves.primary(None, D, mssc_mw=1500) == pytest.approx(2700)
    assert _reads(reserves, reserves.thirty_minute, mssc_mw=1500, gas_contingency_mw=2000) == 3000  # the floor
    assert reserves.thirty_minute(None, D, mssc_mw=1500, gas_contingency_mw=3400) == 3400
    assert reserves.quantity("builder:pjm.reserves.primary", None, D, mssc_mw=1000) == pytest.approx(1800)
    assert _reads(reserves, reserves.two_step, 1800, extended_mw=50) == ((1800, 850), (240, 300))


def test_reserve_clearing_prices_cascade_and_cap():
    p = _reads(reserves, reserves.clearing_prices, {"synchronized.rto": 10, "primary.rto": 5, "30min.rto": 2})
    assert p == {"synchronized": 17, "nonsynchronized": 7, "secondary": 2}
    assert p["synchronized"] >= p["nonsynchronized"] >= p["secondary"]
    sub = reserves.clearing_prices(None, D, {"synchronized.rto": 10, "synchronized.subzone": 4, "primary.rto": 5})
    assert sub["synchronized"] == 19 and sub["nonsynchronized"] == 5
    capped = reserves.clearing_prices(None, D, {"synchronized.rto": 850, "primary.rto": 850, "30min.rto": 850})
    assert capped == {"synchronized": 1700, "nonsynchronized": 1275, "secondary": 850}


def test_penalties():
    assert _reads(penalties, penalties.da_pair) == (30000, 2000)
    assert penalties.factor(None, D, "rt", "internal") == 2000
    assert penalties.factor(None, D, "rt", "m2m") == 1000
    assert penalties.factor(None, D, "rt", "m2m", m2m_reading="manual11") == 2000  # the OA and Manual 11 disagree
    with pytest.raises(LookupError, match="rac"):
        penalties.factor(None, D, "rac")
    assert penalties.penalty_priced(None, D, 2000.0, 2000) and not penalties.penalty_priced(None, D, 150.0, 2000)
    assert penalties.revised_factor_base(40, 1, 9, 30, 0.5) == 40


def test_fast_start():
    assert _reads(fast_start, fast_start.eligible, 1.0, 1.0)
    assert not fast_start.eligible(None, D, 1.5, 1.0)
    assert not fast_start.eligible(None, D, 0.5, 0.5, {"self_scheduled"})
    assert fast_start.amortization_hours(None, D, 0.95) == pytest.approx(1.0)  # rounded up to twelfths
    assert fast_start.amortization_hours(None, D, 0.30) == pytest.approx(4 / 12)
    # 50 $/MWh + 1,200 $ / (100 MW x 1 h) + 300 $/h / 100 MW = 65 $/MWh
    assert _reads(fast_start, fast_start.composite_offer, 50, 1200, 300, 100, 1.0) == pytest.approx(65)
    assert fast_start.composite_offer(None, D, 50, 1200, 300, 100, 1.0, within_min_run=False) == pytest.approx(53)
    assert fast_start.screened(None, D, 1001) and not fast_start.screened(None, D, 999)
    start, noload, comp = fast_start.capped(None, D, 1500, 500_000, 10_000, 100, 1.0)
    assert comp == pytest.approx(2000) and start == pytest.approx(40_000) and noload == 10_000
    start, noload, comp = fast_start.capped(None, D, 1950, 1000, 20_000, 100, 1.0)
    assert comp == pytest.approx(2000) and start == 0 and noload == pytest.approx(5000)


def test_tps():
    supply = {"A": 500, "B": 300, "C": 200, "D": 100, "E": 100}
    # A, B or C with the two largest others removed leaves 200 MW; D or E with A and B removed leaves 300 MW
    assert _reads(tps, tps.failing_suppliers, supply, 250) == {"A", "B", "C"}
    assert tps.failing_suppliers(None, D, supply, 150) == set()
    assert tps.mitigated_schedule(None, D, 900.0, 1200.0) == "cost"
    with pytest.raises(NeedsEngine):
        tps.relevant_supply(None, D, "c1", [])


def test_virtuals():
    assert _reads(virtuals, virtuals.utc_clears, 5.0, 20.0, 24.0)
    assert not virtuals.utc_clears(None, D, 3.0, 20.0, 24.0)
    with pytest.raises(ValueError, match="outside"):
        virtuals.check_utc_bid(None, D, 60)
    with pytest.raises(ValueError, match="cap"):
        virtuals.check_inc_dec(None, D, 2500)
    assert virtuals.types(None, D) == ("increment", "decrement", "up_to_congestion")


def test_settlement():
    end = datetime(2026, 11, 7, 15, 5, tzinfo=timezone.utc)
    iv = _reads(settlement, settlement.lpc_price_interval, end)
    assert iv.end == end and iv.seconds == 300
    assert settlement.interval_seconds(None, D, "da") == 3600
    assert settlement.loss_surplus_shares(None, D, {"a": 30, "b": 10}, 100) == {"a": 75, "b": 25}
    assert settlement.loss_deration_factor(2, 100) == 0.02
    assert end - timedelta(seconds=iv.seconds) == datetime(2026, 11, 7, 15, 0, tzinfo=timezone.utc)


def test_interchange():
    assert _reads(interchange, interchange.cts_cleared_mw, 300, 120) == 120
    assert interchange.cts_cadence_min(None, D) == (15, 25)
    assert interchange.net_interchange_cap(None, D, 5000) == 5700


def test_stubs_name_the_missing_engine_feature():
    assert stability.in_lmp(None, D) is False
    with pytest.raises(NeedsEngine, match="unit-cap"):
        stability.generator_caps(100, {"u": 50})
    assert subzones.max_active(None, D) == 1
    res = Resolver(table())
    with pytest.raises(LookupError, match="no adapter"):
        subzones.members(res, D)
    with pytest.raises(NeedsEngine, match="unit-cap"):
        stability.generator_caps(100, {"u": 50})
    dual = stability.cap_dual("STAB-1", 12.5)
    assert (dual.kind, dual.in_lmp, dual.value) == ("unit_cap", False, 12.5)
