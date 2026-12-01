"""PJM's time base (EPT) through the adapters, across DST, as property tests: every instant written the way PJM
writes it (the UTC and EPT columns of an interval's beginning, `M/D/YYYY h:mm:ss AM`) reads back as the same
canonical UTC interval end, with or without the UTC column."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from chatlmp_markets import timeline as tl
from chatlmp_pjm import data
from chatlmp_pjm.data.common import AdapterError, operating_day, stamp, utc_from_columns

UTC = timezone.utc
# DST-heavy instants: the transition days of 2020-2030 and the hours around them, plus anything in between.
TRANSITIONS = [d for y in range(2020, 2031) for d in (tl.day_start(date(y, 3, 8 + (6 - date(y, 3, 8).weekday()) % 7),
                                                                    "EPT"),
                                                       tl.day_start(date(y, 11, 1 + (6 - date(y, 11, 1).weekday()) % 7),
                                                                    "EPT"))]


def us(t: datetime) -> str:
    h = t.hour % 12 or 12
    return f"{t.month}/{t.day}/{t.year} {h}:{t.minute:02d}:{t.second:02d} {'AM' if t.hour < 12 else 'PM'}"


near_dst = st.builds(lambda base, m: base + timedelta(minutes=5 * m), st.sampled_from(TRANSITIONS),
                     st.integers(min_value=-36, max_value=12 * 30))
anywhere = st.builds(lambda m: datetime(2020, 1, 1, tzinfo=UTC) + timedelta(minutes=5 * m),
                     st.integers(min_value=0, max_value=12 * 24 * 366 * 10))
instants = st.one_of(near_dst, anywhere)


def test_transition_days_are_the_dst_days():
    for t in TRANSITIONS:
        assert tl.hours_in_day(operating_day(t + timedelta(hours=1)), "EPT") in (23, 25)


@settings(max_examples=400, deadline=None)
@given(instants)
def test_utc_and_ept_columns_read_back(t):
    wall, rep = tl.from_utc(t, "EPT")
    u = stamp(us(t.replace(tzinfo=None)), "u")
    e = stamp(us(wall), "e")
    assert utc_from_columns(u, e, "x") == t
    assert utc_from_columns(None, e, "x", repeated=rep) == t
    assert utc_from_columns(u, None, "x") == t


@settings(max_examples=200, deadline=None)
@given(instants)
def test_a_wrong_ept_column_is_refused(t):
    wall, _ = tl.from_utc(t, "EPT")
    u = stamp(us(t.replace(tzinfo=None)), "u")
    with pytest.raises(AdapterError):
        utc_from_columns(u, wall + timedelta(hours=1), "x")


@settings(max_examples=200, deadline=None)
@given(instants)
def test_iso_and_us_formats_agree(t):
    n = t.replace(tzinfo=None)
    assert stamp(us(n), "x") == stamp(n.isoformat(), "x") == stamp(n.strftime("%Y-%m-%d %H:%M:%S"), "x") == \
        stamp(n.isoformat() + "Z", "x")


@settings(max_examples=200, deadline=None)
@given(instants, st.sampled_from([300, 3600]))
def test_interval_end_and_operating_day(t, seconds):
    """An interval beginning at `t` ends `seconds` later; its operating day is the EPT day it begins in, so the
    interval ending at local midnight belongs to the day before."""
    t = t.replace(minute=0) if seconds == 3600 else t
    end = t + timedelta(seconds=seconds)
    line = f"datetime_beginning_utc,datetime_beginning_ept,pnode_id,total_lmp_da,system_energy_price_da," \
           f"congestion_price_da,marginal_loss_price_da\n{us(t.replace(tzinfo=None))}," \
           f"{us(tl.from_utc(t, 'EPT')[0])},1,1.00,1.00,0.00,0.00\n"
    feed = "da_hrl_lmps" if seconds == 3600 else "rt_fivemin_hrl_lmps"
    if feed == "rt_fivemin_hrl_lmps":
        line = line.replace("_da", "_rt")
    r = data.parse(feed, line).records[0]
    assert r.interval_end == end and r.seconds == seconds
    assert operating_day(r.interval_end) == tl.from_utc(t, "EPT")[0].date()


@settings(max_examples=60, deadline=None)
@given(st.dates(min_value=date(2020, 1, 1), max_value=date(2030, 12, 31)))
def test_a_day_of_hourly_rows_has_hours_in_day_intervals(day):
    start, stop = tl.day_start(day, "EPT"), tl.day_start(day + timedelta(days=1), "EPT")
    head = "datetime_beginning_utc,datetime_beginning_ept,pnode_id,total_lmp_da,system_energy_price_da," \
           "congestion_price_da,marginal_loss_price_da\n"
    rows, t = [], start
    while t < stop:
        rows.append(f"{us(t.replace(tzinfo=None))},{us(tl.from_utc(t, 'EPT')[0])},7,2.00,1.50,0.25,0.25")
        t += timedelta(hours=1)
    p = data.parse("da_hrl_lmps", head + "\n".join(rows) + "\n")
    assert len(p) == tl.hours_in_day(day, "EPT")
    assert not p.issues
    assert {operating_day(r.interval_end) for r in p.records} == {day}
    # And with only the EPT column, by row order:
    ept_only = "datetime_beginning_ept," + head.split(",", 2)[2] + "\n".join(r.split(",", 1)[1] for r in rows) + "\n"
    assert data.parse("da_hrl_lmps", ept_only).records == p.records
