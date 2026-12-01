"""The Data Miner reader's time base (`data/dataminer.py`): the repeated fall-back hour in a file with only the EPT
column, and the interval length of a feed whose length is assumed. Hand-made CSVs in PJM's columns, invented values;
each test says the defect it guards against.
"""
from __future__ import annotations

import pytest

from chatlmp_pjm.data import prices as P
from chatlmp_pjm.data import reserves, series
from chatlmp_pjm.data.common import AdapterError

_LMP_HEAD = ("datetime_beginning_ept,pnode_id,pnode_name,voltage,equipment,type,zone,system_energy_price_da,total_lmp_da,"
             "congestion_price_da,marginal_loss_price_da,row_is_current,version_nbr")
# 2025-11-02: 01:00 EPT happens twice, at 05:00Z (EDT) then 06:00Z (EST). Hours 00:00, 01:00, 01:00, 02:00 EPT at
# 10, 20, 30, 40: begins 04:00Z, 05:00Z, 06:00Z, 07:00Z, so interval ends 05:00Z 10, 06:00Z 20, 07:00Z 30, 08:00Z 40.
_FALL = [("11/2/2025 12:00:00 AM", 10.0), ("11/2/2025 1:00:00 AM", 20.0), ("11/2/2025 1:00:00 AM", 30.0),
         ("11/2/2025 2:00:00 AM", 40.0)]
_HAND = {"2025-11-02T05:00:00+00:00": 10.0, "2025-11-02T06:00:00+00:00": 20.0, "2025-11-02T07:00:00+00:00": 30.0,
         "2025-11-02T08:00:00+00:00": 40.0}


def _ept_file(rows) -> bytes:
    """Rows (EPT wall time, price[, row_is_current, version_nbr]) of `da_hrl_lmps` with no UTC column."""
    lines = [_LMP_HEAD] + [f"{r[0]},5000001,ALVORIX 138 KV T1,138 KV,T1,LOAD,AECO,{r[1]:.2f},{r[1]:.2f},0.00,0.00,"
                           f"{r[2] if len(r) > 2 else 'TRUE'},{r[3] if len(r) > 3 else '1'}" for r in rows]
    return ("\n".join(lines) + "\n").encode()


def test_an_ascending_ept_only_file_reads_the_hand_values():
    got = P.parse("da_hrl_lmps", _ept_file(_FALL))
    assert {r.interval_end.isoformat(): r.lmp for r in got.records} == _HAND


def test_a_newest_first_ept_only_file_is_refused_not_swapped():
    """Row order alone told the two 1 AM passes apart, so a newest-first file gave 06:00Z 30 and
    07:00Z 20 (hand: 20 and 30) under the same issue line as a correct read. Such a file is now refused, naming why."""
    with pytest.raises(AdapterError, match="not in ascending time order"):
        P.parse("da_hrl_lmps", _ept_file(_FALL[::-1]))


def test_the_repeated_hour_alone_is_left_out_not_guessed():
    """Two 1 AM rows and nothing else: newest first or a row listed twice reads the same, so
    which is which cannot be told from the file; it was read as two hours by row order. They are left out, with an
    issue, and nothing is guessed."""
    for rows in ([_FALL[2], _FALL[1]], [_FALL[1], _FALL[1]]):
        got = P.parse("da_hrl_lmps", _ept_file(rows))
        assert got.records == () or list(got.records) == []
        assert any("could not be placed in one pass" in i for i in got.issues), got.issues


def test_a_series_with_one_pass_of_the_repeated_hour_is_left_out_and_the_rest_read():
    """One series holding one 1 AM row refused the whole file. Its row is left out
    (which pass it is cannot be told), and every other series is read."""
    one = [(t, v + 100) for t, v in (_FALL[0], _FALL[1], _FALL[3])]
    lines = _ept_file(_FALL).decode().splitlines() + [
        f"{t},5000002,BETA 138 KV T1,138 KV,T1,LOAD,AECO,{v:.2f},{v:.2f},0.00,0.00,TRUE,1" for t, v in one]
    got = P.parse("da_hrl_lmps", ("\n".join(lines) + "\n").encode())
    first = {r.interval_end.isoformat(): r.lmp for r in got.records if r.pnode_id == 5000001}
    second = {r.interval_end.isoformat(): r.lmp for r in got.records if r.pnode_id == 5000002}
    assert first == _HAND
    assert second == {"2025-11-02T05:00:00+00:00": 110.0, "2025-11-02T08:00:00+00:00": 140.0}
    assert any("1 row(s) at the repeated fall-back hour" in i for i in got.issues), got.issues


def test_a_constraint_binding_in_one_pass_is_placed_by_its_own_end():
    """`da_marginal_value` posts a constraint only in the hours it binds. A row
    01:00 to 02:00 EPT is the standard hour (06:00Z to 07:00Z); 01:00 to 01:00 is the daylight one (05:00Z to 06:00Z).
    Read by order, the lone standard-hour row became a two-hour daylight interval under ", checked ascending"."""
    from chatlmp_pjm.data import constraints

    head = "datetime_beginning_ept,datetime_ending_ept,monitored_facility,contingency_facility,shadow_price\n"
    body = head + ("11/2/2025 1:00:00 AM,11/2/2025 2:00:00 AM,LINE A,BASE,-10\n"
                   "11/2/2025 2:00:00 AM,11/2/2025 3:00:00 AM,LINE A,BASE,-12\n"
                   "11/2/2025 1:00:00 AM,11/2/2025 1:00:00 AM,LINE B,BASE,-7\n")
    got = constraints.parse_shadow("da_marginal_value", body)
    ends = sorted((r.monitored, r.interval_end.isoformat(), r.shadow_price) for r in got.records)
    assert ends == [("LINE A", "2025-11-02T07:00:00+00:00", -10.0), ("LINE A", "2025-11-02T08:00:00+00:00", -12.0),
                    ("LINE B", "2025-11-02T06:00:00+00:00", -7.0)], (ends, got.issues)
    assert all(r.seconds == 3600 for r in got.records)
    assert not any("checked ascending" in i for i in got.issues), got.issues


def test_telling_the_passes_apart_grows_linearly():
    """The order check once rescanned every row for each series (series x rows), so
    4,000 pnodes took 18.6 s and a full system's day minutes. The pass assignment alone, on 8,000 pnodes over the
    fall-back hours (32,000 rows), now takes well under a few seconds (the rescan took over ten)."""
    import time

    from chatlmp_pjm.data import dataminer as D

    spec = D.FEEDS["da_hrl_lmps"]
    raw = [(n, {"datetime_beginning_ept": t, "pnode_id": str(5000000 + p)})
           for n, (p, (t, _v)) in enumerate(((p, x) for p in range(8000) for x in _FALL), start=2)]
    issues: list[str] = []
    t0 = time.perf_counter()
    kept, flags = D._ept_passes(raw, spec, "test", "da_hrl_lmps", issues)
    took = time.perf_counter() - t0
    assert len(kept) == 32000 and sum(flags.values()) == 8000
    assert took < 3.0, f"{took:.1f} s for 32,000 rows"


def test_a_corrected_repost_of_the_first_pass_is_read_after_version_selection():
    """A superseded first-pass row beside its correction made the 1 AM hour appear three
    times, and the file was refused. A non-current row at a repeated EPT-only hour is set aside before the passes are
    told apart (an issue says so), so the corrected value is the first pass's."""
    rows = [_FALL[0], (*_FALL[1], "FALSE", "1"), ("11/2/2025 1:00:00 AM", 21.0, "TRUE", "2"), _FALL[2], _FALL[3]]
    got = P.parse("da_hrl_lmps", _ept_file(rows))
    assert {r.interval_end.isoformat(): r.lmp for r in got.records} == {**_HAND, "2025-11-02T06:00:00+00:00": 21.0}
    assert any("set aside before" in i for i in got.issues), got.issues


def test_a_five_minute_ept_only_file_through_the_fall_back_reads_in_order():
    """The wall clock steps back at the fall-back in a five-minute file (01:55 EDT, then 01:00 EST): ascending order is
    the UTC order after the passes are told apart, not the wall clock's."""
    head = "datetime_beginning_ept,pnode_id,total_lmp_rt,system_energy_price_rt,congestion_price_rt,marginal_loss_price_rt"
    walls = [f"11/2/2025 1:{m:02d}:00 AM" for m in range(0, 60, 5)] * 2
    body = [head] + [f"{w},1,{i},{i},0,0" for i, w in enumerate(walls)]
    got = P.parse("rt_fivemin_hrl_lmps", ("\n".join(body) + "\n").encode())
    ends = [r.interval_end for r in sorted(got.records, key=lambda r: r.lmp)]
    assert ends == sorted(ends) and len(set(ends)) == 24
    assert ends[0].isoformat() == "2025-11-02T05:05:00+00:00" and ends[-1].isoformat() == "2025-11-02T07:00:00+00:00"


_RES_HEAD = "datetime_beginning_utc,datetime_beginning_ept,locale,service,mcp,mcp_capped,as_req_mw,total_mw\n"


def test_one_interval_per_series_says_the_assumed_length_is_unverified():
    """`reserve_market_results` has no stated length (assumed five minutes): with one row per
    locale and service no spacing can be measured, and the rows were stamped five minutes long with no issue."""
    body = _RES_HEAD + "6/1/2021 4:00:00 AM,6/1/2021 12:00:00 AM,PJM_RTO,SR,5,5,1500,1600\n" + \
        "6/1/2021 4:00:00 AM,6/1/2021 12:00:00 AM,PJM_RTO,PR,3,3,2200,2300\n"
    got = reserves.parse("reserve_market_results", body)
    assert any("cannot be measured" in i and "300 s" in i for i in got.issues), got.issues


def test_a_sparse_file_keeps_the_assumed_length_and_says_the_rows_between_are_missing():
    """`reg_market_results` (assumed hourly) with rows at 00:00 and 05:00 was stored as
    two five-hour intervals: the smallest gap replaced the length. A gap that is no interval length PJM uses, or that
    most gaps do not share, keeps the assumed length, and the issue says the rows between are missing."""
    head = "datetime_beginning_utc,datetime_beginning_ept,requirement,total_mw\n"
    body = head + "6/1/2026 4:00:00 AM,6/1/2026 12:00:00 AM,800,810\n6/1/2026 9:00:00 AM,6/1/2026 5:00:00 AM,800,805\n"
    got = series.parse("reg_market_results", body)
    assert {r.seconds for r in got.records} == {3600}, [(r.interval_end, r.seconds) for r in got.records]
    assert any("kept the assumed 3600 s" in i for i in got.issues), got.issues


def test_an_hourly_file_under_a_five_minute_assumption_is_still_measured():
    """The measurement the reader exists for still holds: hourly rows of `reserve_market_results` (assumed 300 s) are
    read as hour-long, with an issue."""
    body = _RES_HEAD + "".join(f"6/1/2021 {h}:00:00 AM,6/1/2021 {e}:00:00 AM,PJM_RTO,SR,5,5,1500,1600\n"
                               for h, e in ((4, 12), (5, 1), (6, 2)))
    got = reserves.parse("reserve_market_results", body)
    assert {r.seconds for r in got.records} == {3600}
    assert any("using 3600 s" in i for i in got.issues), got.issues


def test_an_hourly_file_with_one_missing_hour_is_still_hourly():
    """Hourly rows at 00:00, 01:00 and 03:00 (gaps 3600 and 7200, tied) were
    kept at the assumed 300 s. A gap that is a whole number of the smallest is a hole: the length is 3600 s."""
    body = _RES_HEAD + "".join(f"6/1/2021 {h}:00:00 AM,6/1/2021 {e}:00:00 AM,PJM_RTO,SR,5,5,1500,1600\n"
                               for h, e in ((4, 12), (5, 1), (7, 3)))
    got = reserves.parse("reserve_market_results", body)
    assert {r.seconds for r in got.records} == {3600}, got.issues
    assert any("using 3600 s" in i for i in got.issues), got.issues
