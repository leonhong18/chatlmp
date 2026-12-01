"""CAISO's time base: OPR_DT/OPR_HR/OPR_INTERVAL against canonical UTC interval ends, on every day of five years
(property-style, exhaustively) and on the DST days specifically."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

from chatlmp_markets import timeline as tl

from chatlmp_caiso.data import clock

UTC = timezone.utc
FALL = date(2026, 11, 1)
SPRING = date(2026, 3, 8)


def days(a=date(2024, 1, 1), b=date(2028, 12, 31)):
    d = a
    while d <= b:
        yield d
        d += timedelta(days=1)


def test_every_day_tiles_its_pacific_day_with_hourly_ends():
    for d in days():
        labels = clock.hour_labels(d)
        assert len(labels) == tl.hours_in_day(d, "PT")
        ends = [clock.hour_end(d, h) for h in labels]
        start = tl.day_start(d, "PT")
        assert ends == [start + timedelta(hours=i + 1) for i in range(len(labels))], d
        assert ends[-1] == tl.day_start(d + timedelta(days=1), "PT")
        for h, e in zip(labels, ends):
            assert clock.hour_of(e) == (d, h)
            assert clock.operating_day(e) == d


@pytest.mark.parametrize("seconds", [300, 900])
def test_sub_hourly_intervals_round_trip_across_dst(seconds):
    for d in (SPRING, FALL, date(2027, 3, 14), date(2027, 11, 7), date(2026, 7, 4)):
        ends = []
        for h in clock.hour_labels(d):
            for i in range(1, 3600 // seconds + 1):
                e = clock.interval_end(d, h, i, seconds)
                assert clock.interval_of(e, seconds) == (d, h, i)
                ends.append(e)
        assert ends == sorted(ends) and len(set(ends)) == len(ends)
        span = (ends[-1] - ends[0]).total_seconds() + seconds
        assert span == tl.hours_in_day(d, "PT") * 3600
        assert not tl.check_series([tl.Interval(e, seconds) for e in ends], {300: "5min", 900: "15min"}[seconds])


def test_the_fall_back_day_as_oasis_numbers_it():
    """The published format of a fall-back day: HE2 is the daylight 01:00, HE25 the standard 01:00, listed last."""
    assert clock.hour_labels(FALL) == [1, 2, 25, *range(3, 25)]
    assert clock.hour_end(FALL, 1) == datetime(2026, 11, 1, 8, tzinfo=UTC)
    assert clock.hour_end(FALL, 2) == datetime(2026, 11, 1, 9, tzinfo=UTC)
    assert clock.hour_end(FALL, 25) == datetime(2026, 11, 1, 10, tzinfo=UTC)
    assert clock.hour_end(FALL, 3) == datetime(2026, 11, 1, 11, tzinfo=UTC)
    assert clock.hour_end(FALL, 24) == datetime(2026, 11, 2, 8, tzinfo=UTC)
    assert clock.interval_end(FALL, 25, 4, 900) == datetime(2026, 11, 1, 10, tzinfo=UTC)
    assert clock.interval_end(FALL, 25, 1, 300) == datetime(2026, 11, 1, 9, 5, tzinfo=UTC)


def test_caiso_numbering_is_not_the_timeline_sequential_numbering():
    """Pins the interface note in AGENTS.md: the timeline's `sequential` numbering, documented as CAISO's HE25,
    puts the fall-back day's hours elsewhere than OASIS does. This package uses its own clock."""
    seq3 = tl.hour_ending_to_utc(FALL, 3, "PT", numbering="sequential")
    assert seq3 == datetime(2026, 11, 1, 10, tzinfo=UTC) != clock.hour_end(FALL, 3)
    seq25 = tl.hour_ending_to_utc(FALL, 25, "PT", numbering="sequential")
    assert seq25 == datetime(2026, 11, 2, 8, tzinfo=UTC) != clock.hour_end(FALL, 25)


def test_the_spring_forward_day_has_no_he3():
    assert clock.hour_labels(SPRING) == [1, 2, *range(4, 25)]
    assert clock.hour_end(SPRING, 2) == datetime(2026, 3, 8, 10, tzinfo=UTC)
    assert clock.hour_end(SPRING, 4) == datetime(2026, 3, 8, 11, tzinfo=UTC)
    with pytest.raises(clock.ClockError):
        clock.hour_end(SPRING, 3)


@pytest.mark.parametrize("day,he", [(date(2026, 7, 1), 25), (date(2026, 7, 1), 0), (FALL, 26), (SPRING, 24 + 1)])
def test_labels_that_do_not_exist_are_refused(day, he):
    with pytest.raises(clock.ClockError):
        clock.hour_end(day, he)


def test_interval_numbers_must_fit_the_length():
    with pytest.raises(clock.ClockError):
        clock.interval_end(date(2026, 7, 1), 5, 5, 900)
    with pytest.raises(clock.ClockError):
        clock.interval_end(date(2026, 7, 1), 5, 13, 300)
    assert clock.interval_end(date(2026, 7, 1), 5, 0, 900) == clock.hour_end(date(2026, 7, 1), 5)


@pytest.mark.parametrize("text", ["2026-10-01T07:00:00-00:00", "2026-10-01T07:00:00Z", "2026-10-01T07:00:00+00:00",
                                  "2026-10-01T00:00:00-07:00"])
def test_gmt_stamps(text):
    assert clock.gmt(text) == datetime(2026, 10, 1, 7, tzinfo=UTC)


@pytest.mark.parametrize("text", ["", "2026-10-01T07:00:00", "2026-13-01T07:00:00-00:00", "yesterday"])
def test_bad_gmt_stamps_are_refused(text):
    with pytest.raises(clock.ClockError):
        clock.gmt(text)


def test_local_wall_stamps():
    assert clock.local_wall("2026-07-20 00:00:00.0") == datetime(2026, 7, 20)
    assert clock.local_wall("2030-12-31T23:59:59") == datetime(2030, 12, 31, 23, 59, 59)
    with pytest.raises(clock.ClockError):
        clock.local_wall("2026-07-20T00:00:00-07:00")
