"""Parser and rule mutations that once survived every test, each now killed by a boundary, sign or real-shape case.
Each test's docstring says what the mutant changed. Every file here is invented, in PJM's columns.
"""
from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

import pytest

from chatlmp_pjm.data import contingencies, model_files, offers, prices, reserves
from chatlmp_pjm.data.common import AdapterError
from chatlmp_pjm.rules import caps, penalties, tps, virtuals
from chatlmp_pjm.rules import reserves as reserve_rules

FIXTURES = Path(__file__).parent / "fixtures"
DAY = date(2026, 8, 4)


# ---- prices: which version of a row is kept ------------------------------------------------------------------------------
_LMP = ("datetime_beginning_utc,datetime_beginning_ept,pnode_id,pnode_name,voltage,equipment,type,zone,"
        "system_energy_price_da,total_lmp_da,congestion_price_da,marginal_loss_price_da,row_is_current,version_nbr\n")


def _lmp(*rows: tuple[float, str, int]) -> str:
    """One pnode-hour (2026-08-04 14:00 EPT) at each (price, row_is_current, version_nbr)."""
    return _LMP + "".join(f"8/4/2026 6:00:00 PM,8/4/2026 2:00:00 PM,5000001,N1,,,LOAD,AECO,{p},{p},0,0,{c},{v}\n"
                          for p, c, v in rows)


def test_the_current_row_wins_over_a_higher_superseded_version():
    """`_rank` is (row_is_current, version_nbr): a superseded row with a higher version number must not
    win over the current one. Swapping the order, or dropping the current flag, kept 31 here."""
    got = prices.parse("da_hrl_lmps", _lmp((30.0, "TRUE", 1), (31.0, "FALSE", 2)))
    assert [r.lmp for r in got.records] == [30.0]


def test_among_rows_with_the_same_flag_the_highest_version_wins():
    """With the version left out of the rank, the first of two current rows was kept."""
    got = prices.parse("da_hrl_lmps", _lmp((30.0, "TRUE", 1), (32.0, "TRUE", 2)))
    assert [r.lmp for r in got.records] == [32.0]


# ---- reserves ---------------------------------------------------------------------------------------------------------
_RES = "datetime_beginning_utc,datetime_beginning_ept,locale,service,mcp,mcp_capped,as_req_mw,total_mw\n"
_HOUR = "8/4/2026 6:00:00 PM,8/4/2026 2:00:00 PM"


def test_equal_prices_down_the_cascade_are_no_violation():
    """M11 §4.4.5.3: a higher-quality product's price is at least the lower one's. Equal prices meet it; the
    mutant (tolerance subtracted, not added) called SR 3.00 against PR 3.00 a violation."""
    body = _RES + f"{_HOUR},PJM_RTO,SR,3,3,1500,1600\n{_HOUR},PJM_RTO,PR,3,3,2200,2300\n"
    assert reserves.cascade_violations(reserves.parse("da_reserve_market_results", body)) == []
    body = _RES + f"{_HOUR},PJM_RTO,SR,2.99,2.99,1500,1600\n{_HOUR},PJM_RTO,PR,3,3,2200,2300\n"
    assert len(reserves.cascade_violations(reserves.parse("da_reserve_market_results", body))) == 1


def test_each_column_is_read_from_its_own_field_and_each_locale_kept():
    """The requirement is `as_req_mw` (not `total_mw`); the capped price is `mcp_capped` (not `mcp`); and
    one service at one interval in two locales is two rows (the RTO and a sub-zone), not a duplicate."""
    body = _RES + f"{_HOUR},PJM_RTO,SR,900,850,1500,1600\n{_HOUR},MAD,SR,900,850,700,720\n"
    got = reserves.parse("da_reserve_market_results", body)
    by = {r.locale: r for r in got.records}
    assert set(by) == {"PJM_RTO", "MAD"}
    assert by["PJM_RTO"].requirement_mw == 1500.0 and by["PJM_RTO"].quantity("total_mw") == 1600.0
    assert by["PJM_RTO"].mcp == 900.0 and by["PJM_RTO"].mcp_capped == 850.0


# ---- offers -----------------------------------------------------------------------------------------------------------
def test_hot_and_cold_start_costs_are_their_own_columns():
    """E2 carries the hot start cost (`backcast/e2.py`); swapping the hot and cold columns' names went unseen."""
    head = "bid_datetime_beginning_utc,bid_datetime_beginning_ept,unit_code,mw1,bid1,cold_start_cost,hot_start_cost\n"
    got = offers.parse(head + "8/4/2026 6:00:00 PM,8/4/2026 2:00:00 PM,M10001,100,25,3000,1000\n")
    o = got.records[0]
    assert o.term("hot_start_cost") == 1000.0 and o.term("cold_start_cost") == 3000.0


# ---- contingencies and model files ------------------------------------------------------------------------------------
def test_the_default_flag_is_its_own_element():
    """`DefaultFlag` was read from `ActiveFlag` and nothing noticed: contingency 30 of the fixture is active and
    not a default."""
    got = contingencies.parse(FIXTURES / "pjm" / "pjm-contingency-list.xml")
    c = {x.seq: x for x in got.records}[30]
    assert c.active is True and c.default is False


def _xlsx(path: Path, sheet: str, rows: list[list]) -> Path:
    sys.path.insert(0, str(FIXTURES))
    import xlsx_writer

    xlsx_writer.write(path, sheet, rows)
    return path


def test_a_sheet_named_for_its_day_reads_month_then_day(tmp_path):
    """With no dated title, the as-of day comes from the sheet name `<file>_MMDDYYYY`. A day of the month at most 12
    reads either way, so the swap (2026-04-03 for 03042026) passed every file with a dated title."""
    rows = [["Synthetic hub list"], [None],
            ["Hub\nPnode ID", "Hub", "Hub Type", "Bus Pnode ID", "Station", "Voltage", "Equipment", "Factor", "Bus Type"],
            [3000001, "ALPHA HUB", "HUB", 1000001, "ALDERTON", "230 KV", "T1", 1.0, "LOAD"]]
    got = model_files.parse_definitions("hub_definitions", _xlsx(tmp_path / "h.xlsx", "Hub_Definitions_03042026", rows))
    assert got.meta["as_of"] == date(2026, 3, 4)


def test_a_pnode_listed_twice_in_the_bus_model_is_refused(tmp_path):
    """The bus model's duplicate-pnode check could be removed with every test green."""
    rows = [["Synthetic bus list, as of September 16, 2026"], [None],
            ["Pnode ID", "Transmission Zone", "Substation", "Voltage", "Equipment", "Type"],
            ["1000001", "AECO", "ALDERTON", "230 KV", "T1", "LOAD"], ["1000001", "AECO", "ALDERTON", "230 KV", "T2", "LOAD"]]
    with pytest.raises(AdapterError, match="appears twice"):
        model_files.parse_bus_model(_xlsx(tmp_path / "b.xlsx", "Sheet1", rows))


# ---- rules ------------------------------------------------------------------------------------------------------------
def test_the_price_sensitive_demand_cap_never_exceeds_its_maximum(monkeypatch):
    """M11 Rev 137 §2.3.2.1: the cap is the base plus the first-step synchronized and primary penalty factors, never
    above the maximum. Today's rows give 2,000 + 2 x 850 = 3,700, exactly the maximum, so a `max` in place of the `min`
    passed. Hand case: base 2,000, step 1 at 1,000: 2,000 + 2,000 = 4,000, capped at 3,700; step 1 at 500: 3,000."""
    for step1, want in ((1000.0, 3700.0), (500.0, 3000.0)):
        vals = {"reserve_curve.step1_penalty_factor": step1, "offer.price_sensitive_demand_cap_base": 2000.0,
                "offer.price_sensitive_demand_cap_max": 3700.0}
        monkeypatch.setattr(caps, "get", lambda t, key, day, v=vals: v[key])
        assert caps.price_sensitive_demand_cap(None, DAY) == want


def test_the_implied_contingency_is_the_requirement_over_the_multiplier():
    """The most severe single contingency implied by a published synchronized requirement: requirement / multiplier
    (the inverse of the synchronized builder). On 2026-08-04 the multiplier is 1.2 (PJM's notice, from 2026-01-09):
    1,500 MW / 1.2 = 1,250 MW; the inverted mutant gave 1,800."""
    assert reserve_rules.mssc_from_published(None, DAY, 1500.0) == pytest.approx(1250.0)


def test_a_negative_shadow_price_at_the_penalty_is_penalty_priced():
    """OA Sch.1 §5.6.2: a constraint that cannot be controlled binds at its penalty factor. The rule compares the
    marginal value's size with the penalty (`abs`), whatever sign the file posts it with (no real file has been read,
    so the sign is not settled; AGENTS.md). -2,000 at the 2,000 pricing-run penalty is penalty-priced; -1,999 is not."""
    assert penalties.penalty_priced(None, DAY, -2000.0, 2000.0) is True
    assert penalties.penalty_priced(None, DAY, -1999.0, 2000.0) is False


def test_a_failing_unit_runs_on_the_cheaper_schedule():
    """OA Sch.1 §6.4.1(f): a unit that fails the test is capped at the lesser of its cost-based and price-based
    schedules. Cost 100 against price 80: the price-based schedule; 80 against 100: cost; a tie: cost."""
    assert tps.mitigated_schedule(None, DAY, 100.0, 80.0) == "price"
    assert tps.mitigated_schedule(None, DAY, 80.0, 100.0) == "cost"
    assert tps.mitigated_schedule(None, DAY, 90.0, 90.0) == "cost"


def test_an_up_to_congestion_bid_below_minus_the_limit_is_refused():
    """M11 Rev 137 §2.3.2.3: an up-to-congestion bid is within plus or minus $50/MWh. -60 is outside; -50 is not; the
    mutant (no `abs`) let any negative bid through."""
    with pytest.raises(ValueError, match="outside plus or minus"):
        virtuals.check_utc_bid(None, DAY, -60.0)
    virtuals.check_utc_bid(None, DAY, -50.0)
