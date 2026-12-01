"""MISO's time adapters across the daylight-saving days: EST all year, so every day has HE 1..24 and 288 five-minute
intervals, each ending at a fixed UTC-5 offset. Property tests over 2023-2030."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest
from hypothesis import given
from hypothesis import strategies as st

from chatlmp_markets import testing as kit
from chatlmp_markets.timeline import hours_in_day, to_utc_array

from chatlmp_miso.data import FormatError
from chatlmp_miso.data._time import BASE, day_bounds, day_of, he_end, stamp_end, to_he
from chatlmp_miso.market import MARKET

UTC = timezone.utc
DST_DAYS = [day for year in range(2023, 2027) for day in kit.dst_days(year, "EPT")]
days = st.dates(date(2023, 1, 1), date(2030, 12, 31))


def test_base_is_the_tables_time_base():
    assert BASE == MARKET.time_base == "EST"


@pytest.mark.parametrize("day", DST_DAYS)
def test_dst_days_have_24_hours_at_a_fixed_offset(day):
    assert hours_in_day(day, BASE) == 24
    assert hours_in_day(day, "EPT") in (23, 25)  # prevailing Eastern time would not
    ends = [he_end(day, he) for he in range(1, 25)]
    start = datetime(day.year, day.month, day.day, 5, tzinfo=UTC)
    assert ends == [start + timedelta(hours=h) for h in range(1, 25)]
    assert day_bounds(day) == (start, start + timedelta(days=1))
    fives = [stamp_end(datetime(day.year, day.month, day.day) + timedelta(minutes=5 * k), 300, "begin")
             for k in range(288)]
    assert len(set(fives)) == 288 and fives == sorted(fives)
    assert fives[0] == start + timedelta(minutes=5) and fives[-1] == start + timedelta(days=1)
    assert all(day_of(e) == day for e in fives)


@given(days, st.integers(1, 24))
def test_hour_ending_round_trip(day, he):
    end = he_end(day, he)
    assert end.tzinfo is not None and end.utcoffset() == timedelta(0)
    assert to_he(end) == (day, he)
    assert day_of(end) == day
    assert end - datetime(day.year, day.month, day.day, tzinfo=UTC) == timedelta(hours=he + 5)


@given(days, st.integers(0, 287))
def test_begin_and_end_stamps(day, k):
    wall = datetime(day.year, day.month, day.day) + timedelta(minutes=5 * k)
    begin = stamp_end(wall, 300, "begin")
    end = stamp_end(wall, 300, "end")
    assert begin - end == timedelta(minutes=5)
    assert end == wall.replace(tzinfo=UTC) + timedelta(hours=5)
    assert day_of(begin) == day  # a begin stamp's interval always belongs to its own day


@given(st.lists(st.datetimes(datetime(2023, 1, 1), datetime(2030, 12, 31)), min_size=1, max_size=50))
def test_vectorized_adapter_agrees(walls):
    walls = [w.replace(microsecond=0) for w in walls]
    arr = to_utc_array(walls, BASE)
    assert [datetime.fromtimestamp(int(s), UTC) for s in arr] == [stamp_end(w, 300, "end") for w in walls]


@pytest.mark.parametrize("he", [0, 25, -1, 1.0, True])
def test_hour_ending_outside_1_24_is_refused(he):
    with pytest.raises(FormatError):
        he_end(date(2026, 11, 1), he, "x.csv")
