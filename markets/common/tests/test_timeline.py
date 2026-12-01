"""The timeline: time adapters across DST changes (property tests), parity with the core's ERCOT adapter,
interval kinds and roll-ups."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import numpy as np
import pytest
from hypothesis import assume, given, settings, strategies as st

from chatlmp_markets import timeline as T

U = timezone.utc
PREVAILING = [T.CPT, T.EPT, T.PT]
ALL = [T.UTC, T.CPT, T.EPT, T.EST, T.PT]

instants = st.datetimes(datetime(2015, 1, 1), datetime(2035, 12, 31)).map(
    lambda d: d.replace(microsecond=0, tzinfo=U))
days = st.dates(date(2015, 1, 1), date(2035, 12, 31))
# walls near the DST changes, so every property meets ambiguous and nonexistent times
near_dst = st.builds(lambda y, spring, h, m: datetime(y, 3, 8, 0, 0) + timedelta(days=_second_sunday(y, 3) - 8, hours=h,
                                                                             minutes=m) if spring else
                     datetime(y, 11, 1) + timedelta(days=_first_sunday(y, 11) - 1, hours=h, minutes=m),
                     st.integers(2015, 2035), st.booleans(), st.integers(0, 4), st.integers(0, 59))


def _first_sunday(y, m):
    d = date(y, m, 1)
    return 1 + (6 - d.weekday()) % 7


def _second_sunday(y, m):
    return _first_sunday(y, m) + 7


# ---- round trips -----------------------------------------------------------------------------------------------
@settings(max_examples=400, deadline=None)
@given(instants, st.sampled_from(ALL))
def test_utc_to_local_and_back(t, b):
    wall, rep = T.from_utc(t, b)
    assert T.to_utc(wall, b, repeated=rep) == t


@settings(max_examples=400, deadline=None)
@given(near_dst, st.sampled_from(PREVAILING), st.booleans())
def test_local_to_utc_and_back_near_dst(wall, b, rep):
    kind = T.classify(wall, b)
    if kind == "nonexistent":
        with pytest.raises(T.NonexistentTime):
            T.to_utc(wall, b)
        t = T.to_utc(wall, b, nonexistent="shift_forward")
        # the end of the gap: the first instant on the new offset; its wall time is past the skipped one
        assert T.from_utc(t, b)[0] > wall and T.from_utc(t - timedelta(seconds=1), b)[0] < wall
        return
    if kind == "ambiguous":
        with pytest.raises(T.AmbiguousTime):
            T.to_utc(wall, b)
        first, second = T.to_utc(wall, b, repeated=False), T.to_utc(wall, b, repeated=True)
        assert second - first == timedelta(hours=1)
    t = T.to_utc(wall, b, repeated=rep)
    back, brep = T.from_utc(t, b)
    assert back == wall and brep == (rep and kind == "ambiguous")


@settings(max_examples=200, deadline=None)
@given(st.datetimes(datetime(2015, 1, 1), datetime(2035, 12, 31)))
def test_est_all_year_has_no_dst(wall):
    wall = wall.replace(microsecond=0)
    assert T.classify(wall, T.EST) == "unique"
    assert T.to_utc(wall, T.EST) == (wall + timedelta(hours=5)).replace(tzinfo=U)
    assert T.hours_in_day(wall.date(), T.EST) == 24


# ---- hour ending -----------------------------------------------------------------------------------------------
@settings(max_examples=300, deadline=None)
@given(days, st.sampled_from(ALL))
def test_sequential_hours_cover_the_day(day, b):
    n = T.hours_in_day(day, b)
    assert n in (23, 24, 25)
    ends = [T.hour_ending_to_utc(day, h, b, numbering="sequential") for h in range(1, n + 1)]
    assert all(e2 - e1 == timedelta(hours=1) for e1, e2 in zip(ends, ends[1:]))
    assert ends[-1] == T.day_start(day + timedelta(days=1), b)
    assert [T.utc_to_hour_ending(e, b, numbering="sequential") for e in ends] == \
           [(day, h, False) for h in range(1, n + 1)]
    with pytest.raises(T.TimeError):
        T.hour_ending_to_utc(day, n + 1, b, numbering="sequential")


@settings(max_examples=300, deadline=None)
@given(days, st.sampled_from(ALL), st.integers(1, 24), st.booleans())
def test_clock_hours_round_trip(day, b, he, rep):
    start = datetime(day.year, day.month, day.day) + timedelta(hours=he - 1)
    kind = T.classify(start, b)
    assume(kind != "nonexistent")
    e = T.hour_ending_to_utc(day, he, b, repeated=rep)
    assert T.utc_to_hour_ending(e, b) == (day, he, rep and kind == "ambiguous")
    assert T.operating_day(e, b) == day


def test_the_long_and_short_days():
    assert T.hours_in_day(date(2025, 11, 2), T.PT) == 25 and T.hours_in_day(date(2025, 3, 9), T.PT) == 23
    # sequential numbering: the 25th hour of the fall-back day ends at local midnight (CAISO's HE25 is another hour)
    he25 = T.hour_ending_to_utc(date(2025, 11, 2), 25, T.PT, numbering="sequential")
    assert he25 == datetime(2025, 11, 3, 8, tzinfo=U)
    # clock numbering: HE02 of the fall-back day twice (ERCOT's DSTFlag), an hour apart
    a = T.hour_ending_to_utc(date(2025, 11, 2), 2, T.CPT, repeated=False)
    b = T.hour_ending_to_utc(date(2025, 11, 2), 2, T.CPT, repeated=True)
    assert (a, b) == (datetime(2025, 11, 2, 7, tzinfo=U), datetime(2025, 11, 2, 8, tzinfo=U))
    with pytest.raises(T.AmbiguousTime):
        T.hour_ending_to_utc(date(2025, 11, 2), 2, T.CPT)
    assert T.hour_ending_to_utc(date(2025, 11, 2), 3, T.CPT) == datetime(2025, 11, 2, 9, tzinfo=U)
    assert T.utc_to_hour_ending(b, T.CPT) == (date(2025, 11, 2), 2, True)
    # spring forward: HE02 ends at 03:00 CDT; HE03 would start in the skipped hour, so it is refused, or moved
    # to start at the gap's end, where it coincides with HE04
    assert T.hour_ending_to_utc(date(2025, 3, 9), 2, T.CPT) == datetime(2025, 3, 9, 8, tzinfo=U)
    with pytest.raises(T.NonexistentTime):
        T.hour_ending_to_utc(date(2025, 3, 9), 3, T.CPT)
    assert T.hour_ending_to_utc(date(2025, 3, 9), 3, T.CPT, nonexistent="shift_forward") == \
           T.hour_ending_to_utc(date(2025, 3, 9), 4, T.CPT)


def test_operating_day_of_an_interval_ending_at_midnight():
    end = datetime(2026, 1, 9, 5, tzinfo=U)  # 00:00 EST
    assert T.operating_day(end, T.EPT) == date(2026, 1, 8)
    assert T.operating_day(end + timedelta(minutes=5), T.EPT) == date(2026, 1, 9)
    assert T.utc_to_hour_ending(end, T.EPT) == (date(2026, 1, 8), 24, False)


# ---- NYISO's repeated 1 AM hour --------------------------------------------------------------------------------
def test_flags_by_order_for_the_repeated_hour():
    stamps = [datetime(2025, 11, 2, 0, 55), datetime(2025, 11, 2, 1, 0), datetime(2025, 11, 2, 1, 0),
              datetime(2025, 11, 2, 1, 30), datetime(2025, 11, 2, 1, 0), datetime(2025, 11, 2, 1, 0),
              datetime(2025, 11, 2, 1, 30), datetime(2025, 11, 2, 2, 0)]
    zones = ["N.Y.C.", "N.Y.C.", "WEST", "N.Y.C.", "N.Y.C.", "WEST", "N.Y.C.", "N.Y.C."]
    flags = T.flags_by_order(stamps, T.EPT, zones)
    assert flags == [False, False, False, False, True, True, True, False]
    ends = [T.epoch(T.to_utc(s, T.EPT, repeated=f)) for s, f in zip(stamps, flags)]
    assert ends[4] - ends[1] == 3600 and ends[5] - ends[2] == 3600
    with pytest.raises(T.AmbiguousTime, match="3 times"):
        T.flags_by_order([datetime(2025, 11, 2, 1, 0)] * 3, T.EPT)


def test_zone_abbreviations():
    w = datetime(2025, 11, 2, 1, 15)
    assert T.to_utc_abbrev(w, T.EPT, "EDT") == datetime(2025, 11, 2, 5, 15, tzinfo=U)
    assert T.to_utc_abbrev(w, T.EPT, "est") == datetime(2025, 11, 2, 6, 15, tzinfo=U)
    with pytest.raises(T.TimeError):
        T.to_utc_abbrev(datetime(2025, 7, 1, 1, 15), T.EPT, "EST")
    assert T.repeated_from_abbrev("EST") and not T.repeated_from_abbrev("CDT")
    with pytest.raises(T.TimeError):
        T.repeated_from_abbrev("GMT")


# ---- arrays and the core's model -------------------------------------------------------------------------------
@settings(max_examples=60, deadline=None)
@given(st.lists(st.tuples(near_dst, st.booleans()), min_size=1, max_size=50), st.sampled_from(PREVAILING + [T.EST]))
def test_array_matches_scalar(items, b):
    walls = [w for w, _ in items]
    flags = [f for _, f in items]
    got = T.to_utc_array(walls, b, flags, nonexistent="shift_forward")
    want = [T.epoch(T.to_utc(w, b, repeated=f, nonexistent="shift_forward")) for w, f in items]
    assert got.tolist() == want and got.dtype == np.int64


@settings(max_examples=100, deadline=None)
@given(days, st.integers(1, 24), st.booleans())
def test_clock_hours_match_the_hour_beginning_convention(day, he, flag):
    """An hour ending HE is keyed by its beginning (date + HE - 1 hours) with the repeated-hour flag; the end is an
    hour later. The oracle is the standard library's own zone (the repeated hour's second pass is `fold=1`)."""
    from zoneinfo import ZoneInfo

    start = datetime(day.year, day.month, day.day) + timedelta(hours=he - 1)
    assume(T.classify(start, T.CPT) != "nonexistent")
    want = int(start.replace(tzinfo=ZoneInfo("America/Chicago"), fold=int(flag)).timestamp()) + 3600
    assert T.epoch(T.hour_ending_to_utc(day, he, T.CPT, repeated=flag)) == want


def test_array_refuses_what_the_scalar_refuses():
    with pytest.raises(T.AmbiguousTime):
        T.to_utc_array([datetime(2025, 11, 2, 1, 30)], T.EPT)
    with pytest.raises(T.NonexistentTime):
        T.to_utc_array([datetime(2025, 3, 9, 2, 30)], T.EPT, [False])
    with pytest.raises(ValueError, match="flags"):
        T.to_utc_array([datetime(2025, 1, 1)], T.EPT, [False, True])


def test_bases_and_inputs():
    assert T.base("EST") is T.EST and str(T.PT) == "PT"
    with pytest.raises(KeyError, match="known"):
        T.base("AST")
    with pytest.raises(TypeError):
        T.to_utc(datetime(2025, 1, 1, tzinfo=U), T.EPT)
    with pytest.raises(TypeError):
        T.operating_day(datetime(2025, 1, 1), T.EPT)
    assert T.interval_end(datetime(2025, 11, 2, 1, 55), T.EPT, 300, stamp_is="begin", repeated=True) == \
           datetime(2025, 11, 2, 7, 0, tzinfo=U)


# ---- intervals and roll-ups ------------------------------------------------------------------------------------
def iv(end, seconds):
    return T.Interval(end, seconds)


def test_grid_and_series_checks():
    s, e = datetime(2025, 11, 2, 5, 2, tzinfo=U), datetime(2025, 11, 2, 6, 0, tzinfo=U)
    g = T.grid(s, e, T.FIVE_MIN)
    assert g[0].end == datetime(2025, 11, 2, 5, 5, tzinfo=U) and g[-1].end == e and len(g) == 12
    assert all(x.aligned("5min") for x in g) and T.check_series(g, "5min") == []
    bad = [g[0], g[0], g[2], iv(g[2].end + timedelta(minutes=1), 300)]
    kinds = [i.kind for i in T.check_series(bad, "5min")]
    assert kinds == ["misaligned", "duplicate", "gap", "overlap"]
    with pytest.raises(T.TimeError):
        T.Interval(e, 0)
    with pytest.raises(TypeError):
        T.Interval(datetime(2025, 1, 1), 300)


def test_hourly_grid_through_the_fall_back_day_has_25_hours():
    day = date(2025, 11, 2)
    g = T.grid(T.day_start(day, T.EPT), T.day_start(day + timedelta(days=1), T.EPT), T.HOURLY)
    assert len(g) == 25
    assert [T.utc_to_hour_ending(x.end, T.EPT, numbering="sequential")[1] for x in g] == list(range(1, 26))


def test_time_weighted_splits_straddling_intervals():
    h = datetime(2026, 1, 1, 6, tzinfo=U)
    # irregular SCED-like intervals: 10:00-14:00 min at 20, 14:00-15:20 at 50 (straddles 15:00), then 15:20-30:00 at 30
    pts = [(iv(h + timedelta(minutes=14), 240), 20.0), (iv(h + timedelta(minutes=15, seconds=20), 80), 50.0),
           (iv(h + timedelta(minutes=30), 880), 30.0)]
    r = T.time_weighted(pts, 900)
    assert [x.end for x in r] == [h + timedelta(minutes=15), h + timedelta(minutes=30)]
    assert r[0].value == pytest.approx((20 * 240 + 50 * 60) / 300) and r[0].covered == 300 and not r[0].complete
    assert r[1].value == pytest.approx((50 * 20 + 30 * 880) / 900) and r[1].complete
    with pytest.raises(T.TimeError, match="overlap"):
        T.time_weighted([(iv(h + timedelta(minutes=5), 300), 1.0), (iv(h + timedelta(minutes=6), 300), 1.0)])


@settings(max_examples=100, deadline=None)
@given(st.lists(st.floats(-1000, 1000, allow_nan=False), min_size=1, max_size=48), st.sampled_from([900, 3600]))
def test_time_weighted_regular_series_is_the_mean(values, period):
    h = datetime(2026, 3, 8, 6, tzinfo=U)  # across the spring-forward night: UTC buckets do not care
    pts = [(iv(h + timedelta(minutes=5 * (i + 1)), 300), v) for i, v in enumerate(values)]
    r = T.time_weighted(pts, period)
    k = period // 300
    for j, b in enumerate(r):
        chunk = values[j * k:(j + 1) * k]
        assert b.value == pytest.approx(sum(chunk) / len(chunk), abs=1e-9)
        assert b.count == len(chunk)


def test_fixed_divisor_counts_missing_intervals_as_zero():
    h = datetime(2026, 1, 1, 6, tzinfo=U)
    pts = [(iv(h + timedelta(minutes=5 * i), 300), 2000.0) for i in (1,)]  # one active 5-min shadow price
    r = T.fixed_divisor(pts, 3600)
    assert r[0].value == pytest.approx(166.6666667) and r[0].count == 1 and not r[0].complete
    full = T.fixed_divisor([(iv(h + timedelta(minutes=5 * i), 300), 12.0) for i in range(1, 13)], 3600)
    assert full[0].value == 12.0 and full[0].complete and full[0].end == h + timedelta(hours=1)
    with pytest.raises(T.TimeError, match="straddles"):
        T.fixed_divisor([(iv(h + timedelta(minutes=2), 300), 1.0)], 3600)
    with pytest.raises(T.TimeError, match="several lengths"):
        T.fixed_divisor([(iv(h + timedelta(minutes=5), 300), 1.0), (iv(h + timedelta(minutes=30), 900), 1.0)])
    assert T.fixed_divisor([(iv(h + timedelta(minutes=30), 900), 4.0)], 3600, divisor=4)[0].value == 1.0
