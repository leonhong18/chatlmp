"""Malformed-file fuzzing of the adapters: truncated files, reordered columns, repeated and missing hours,
and the DST days. A bad file is refused with `AdapterError`, never another exception and never silently misread."""
from __future__ import annotations

import csv
import io
from datetime import date, datetime, timedelta, timezone

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from chatlmp_markets import timeline as tl
from chatlmp_pjm import data
from chatlmp_pjm.data.common import AdapterError

from test_adapters import FIX, FIXTURES

UTC = timezone.utc
CSVS = sorted(n for n in FIXTURES if n.endswith(".csv"))
BINARY = sorted(n for n in FIXTURES if n.endswith((".xlsx", ".xml")))
FUZZ = settings(max_examples=40, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])


def rows_of(text: str) -> list[list[str]]:
    return list(csv.reader(io.StringIO(text, newline="")))


def to_csv(rows: list[list[str]]) -> str:
    buf = io.StringIO()
    csv.writer(buf, lineterminator="\r\n").writerows(rows)
    return buf.getvalue()


def dm_csvs():
    return [n for n in CSVS if FIXTURES[n] in data.FEEDS]


# ---- truncated files -------------------------------------------------------------------------------------------
@pytest.mark.parametrize("name", CSVS)
@FUZZ
@given(cut=st.floats(min_value=0.0, max_value=0.999))
def test_truncated_csv_is_refused_or_a_flagged_prefix(name, cut):
    body = (FIX / name).read_bytes()
    full = data.parse(FIXTURES[name], body)
    n = int(len(body) * cut)
    try:
        p = data.parse(FIXTURES[name], body[:n])
    except AdapterError:
        return
    except UnicodeDecodeError:  # a cut inside a multi-byte character; the fixtures are ASCII, so never
        pytest.fail("a cut fixture raised UnicodeDecodeError")
    k = len(p)
    assert k <= len(full)
    # Every row but the last is exactly a row of the full file. The last may be cut inside its final cell; the file
    # is then flagged as not ending with a line break.
    assert list(p.records[:k - 1]) == list(full.records[:max(0, k - 1)])
    if k and p.records[-1] != full.records[k - 1]:
        assert any("line break" in i for i in p.issues)


@pytest.mark.parametrize("name", BINARY)
@FUZZ
@given(cut=st.floats(min_value=0.05, max_value=0.95))
def test_truncated_workbook_or_xml_is_refused(name, cut):
    body = (FIX / name).read_bytes()
    with pytest.raises(AdapterError):
        data.parse(FIXTURES[name], body[:int(len(body) * cut)])


# ---- reordered columns -----------------------------------------------------------------------------------------
@pytest.mark.parametrize("name", dm_csvs())
@FUZZ
@given(seed=st.randoms(use_true_random=False))
def test_reordered_columns_read_the_same(name, seed):
    rows = rows_of((FIX / name).read_text())
    perm = list(range(len(rows[0])))
    seed.shuffle(perm)
    shuffled = to_csv([[r[i] for i in perm] for r in rows])
    assert data.parse(FIXTURES[name], shuffled).records == data.parse(FIXTURES[name], FIX / name).records


def test_a_missing_required_column_is_refused():
    rows = rows_of((FIX / "da_hrl_lmps.csv").read_text())
    j = rows[0].index("congestion_price_da")
    with pytest.raises(AdapterError, match="congestion_price_da"):
        data.parse("da_hrl_lmps", to_csv([r[:j] + r[j + 1:] for r in rows]))


def test_a_duplicated_column_is_refused():
    rows = rows_of((FIX / "da_hrl_lmps.csv").read_text())
    with pytest.raises(AdapterError, match="twice"):
        data.parse("da_hrl_lmps", to_csv([r + [r[2]] for r in rows]))


def test_a_bad_number_or_time_is_refused():
    t = (FIX / "da_hrl_lmps.csv").read_text()
    with pytest.raises(AdapterError, match="not a number"):
        data.parse("da_hrl_lmps", t.replace(",25.07,", ",25.O7,", 1))
    with pytest.raises(AdapterError, match="date-time"):
        data.parse("da_hrl_lmps", t.replace("7/14/2026 4:00:00 AM", "14.7.2026 04:00", 1))


# ---- repeated and missing hours --------------------------------------------------------------------------------
@pytest.mark.parametrize("name", dm_csvs())
def test_an_exact_repeated_row_is_dropped_and_reported(name):
    rows = rows_of((FIX / name).read_text())
    full = data.parse(FIXTURES[name], FIX / name)
    p = data.parse(FIXTURES[name], to_csv(rows[:2] + [rows[1]] + rows[2:]))
    assert p.records == full.records
    assert p.issues and any("duplicate" in i for i in p.issues)


@pytest.mark.parametrize("feed", ["da_hrl_lmps", "da_marginal_value", "da_reserve_market_results",
                                  "energy_market_offers", "hrl_load_metered", "five_min_tie_flows"])
def test_a_conflicting_repeated_hour_is_refused(feed):
    rows = rows_of((FIX / f"{feed}.csv").read_text())
    clash = list(rows[1])
    j = next(i for i in range(len(clash) - 1, -1, -1) if _is_value(rows[0][i], clash[i]))
    clash[j] = "7777.77"
    with pytest.raises(AdapterError, match="twice"):
        data.parse(feed, to_csv(rows[:2] + [clash] + rows[2:]))


def _is_value(col: str, cell: str) -> bool:
    try:
        float(cell)
    except ValueError:
        return False
    return not col.endswith(("_id", "version_nbr")) and col not in ("price_point", "mw1")


def test_a_missing_hour_is_reported_as_a_gap():
    rows = rows_of((FIX / "da_hrl_lmps_20260308.csv").read_text())
    drop = [i for i, r in enumerate(rows) if r[2] == "1000001"][5]
    p = data.parse("da_hrl_lmps", to_csv(rows[:drop] + rows[drop + 1:]))
    gaps = [i for i in p.issues if "gap" in i]
    assert len(gaps) == 1 and "1000001" in gaps[0]


# ---- the DST days ----------------------------------------------------------------------------------------------
@pytest.mark.parametrize("name, day, hours", [("da_hrl_lmps_20251102.csv", date(2025, 11, 2), 25),
                                              ("da_hrl_lmps_20260308.csv", date(2026, 3, 8), 23)])
def test_dst_days_have_their_hours_in_utc(name, day, hours):
    p = data.parse("da_hrl_lmps", FIX / name)
    assert not p.issues
    for pid in (1000001, 1000002):
        ends = [r.interval_end for r in p.records if r.pnode_id == pid]
        assert len(ends) == len(set(ends)) == hours == tl.hours_in_day(day, "EPT")
        assert ends[0] == tl.day_start(day, "EPT") + timedelta(hours=1)
        assert ends[-1] == tl.day_start(day + timedelta(days=1), "EPT")
        assert all(b - a == timedelta(hours=1) for a, b in zip(ends, ends[1:]))
        assert {data.common.operating_day(e) for e in ends} == {day}


def test_five_minute_fall_back_day():
    p = data.parse("rt_fivemin_hrl_lmps", FIX / "rt_fivemin_hrl_lmps_20251102.csv")
    ends = [r.interval_end for r in p.records]
    assert len(set(ends)) == 300 == 25 * 12
    walls = [data.common.ept_wall(e - timedelta(minutes=5)) for e in ends]
    assert sum(1 for w in walls if w.hour == 1) == 24  # the repeated 1 AM hour, both passes


def _drop_utc(text: str, stem: str = "datetime_beginning") -> str:
    rows = rows_of(text)
    j = rows[0].index(f"{stem}_utc")
    return to_csv([r[:j] + r[j + 1:] for r in rows])


@pytest.mark.parametrize("name", ["da_hrl_lmps_20251102.csv", "da_hrl_lmps_20260308.csv",
                                  "rt_fivemin_hrl_lmps_20251102.csv"])
def test_ept_only_files_read_the_same_by_row_order(name):
    feed = name.rsplit("_", 1)[0]
    full = data.parse(feed, FIX / name)
    ept = data.parse(feed, _drop_utc((FIX / name).read_text()))
    assert ept.records == full.records
    assert any("only the EPT time" in i for i in ept.issues)


def test_ept_only_spring_forward_hour_that_does_not_exist_is_refused():
    rows = rows_of(_drop_utc((FIX / "da_hrl_lmps_20260308.csv").read_text()))
    rows[3][0] = "3/8/2026 2:00:00 AM"
    with pytest.raises(AdapterError, match="does not exist"):
        data.parse("da_hrl_lmps", to_csv(rows))


def test_ept_only_third_pass_of_the_repeated_hour_is_refused():
    rows = rows_of(_drop_utc((FIX / "da_hrl_lmps_20251102.csv").read_text()))
    one_am = [r for r in rows[1:] if r[0] == "11/2/2025 1:00:00 AM" and r[1] == "1000001"]
    assert len(one_am) == 2
    third = list(one_am[1])
    third[-1] = "3"
    with pytest.raises(AdapterError, match="appears 3 times"):
        data.parse("da_hrl_lmps", to_csv(rows + [third]))


def test_utc_and_ept_columns_that_disagree_are_refused():
    t = (FIX / "da_hrl_lmps_20251102.csv").read_text()
    # The second pass of 1 AM EST begins at 06:00 UTC; claim it began at 05:00 UTC (the first pass).
    bad = t.replace("11/2/2025 6:00:00 AM,11/2/2025 1:00:00 AM", "11/2/2025 6:00:00 AM,11/2/2025 2:00:00 AM", 1)
    assert bad != t
    with pytest.raises(AdapterError, match="EPT column says"):
        data.parse("da_hrl_lmps", bad)
