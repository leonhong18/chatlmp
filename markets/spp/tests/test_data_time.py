"""SPP's time adapters across DST. The time base is the GMT columns (UTC); the CPT columns are display, checked
against them. Property tests walk every five-minute interval of both 2026 transition days and their neighbours."""
from __future__ import annotations

import random
from datetime import date, datetime, timedelta, timezone

import pytest

from chatlmp_markets import timeline
from chatlmp_spp.data import _read as R

UTC = timezone.utc
FALL, SPRING = date(2026, 11, 1), date(2026, 3, 8)


def test_gmt_spellings_are_utc():
    want = datetime(2026, 11, 7, 7, tzinfo=UTC)
    for s in ("11/07/2026 07:00:00", "2026-11-07T07:00:00Z", "11/07/2026 07:00:00.000000", "11/07/2026 07:00",
              "11/07/2026 07:00:00 AM", ' "11/07/2026 07:00:00" '):
        t = R.gmt(s)
        assert t == want and t.utcoffset() == timedelta(0)
    with pytest.raises(R.FormatError):
        R.wall("07/11/2026T07")


def test_day_grid_has_23_24_and_25_hours():
    assert len(R.day_grid(SPRING, 3600)) == 23 and len(R.day_grid(FALL, 3600)) == 25
    assert len(R.day_grid(date(2026, 11, 7), 3600)) == 24
    assert len(R.day_grid(SPRING, 300)) == 276 and len(R.day_grid(FALL, 300)) == 300
    g = R.day_grid(FALL, 3600)
    assert g[0] == datetime(2026, 11, 1, 6, tzinfo=UTC) and g[-1] == datetime(2026, 11, 2, 6, tzinfo=UTC)
    # the same grid the shared timeline gives
    shared = timeline.grid(timeline.day_start(FALL, timeline.CPT), timeline.day_start(FALL + timedelta(days=1),
                                                                                      timeline.CPT), timeline.HOURLY)
    assert [i.end for i in shared] == g


def test_fall_back_repeated_hour_both_passes_agree_with_gmt():
    first, second = datetime(2026, 11, 1, 6, tzinfo=UTC), datetime(2026, 11, 1, 7, tzinfo=UTC)
    assert R.check_local("11/01/2026 01:00:00", first) and R.check_local("11/01/2026 01:00:00", second)
    assert not R.check_local("11/01/2026 02:00:00", first)
    with pytest.raises(timeline.AmbiguousTime):
        R.cpt("11/01/2026 01:30:00")
    assert R.cpt("11/01/2026 01:30:00", repeated=False) == datetime(2026, 11, 1, 6, 30, tzinfo=UTC)
    assert R.cpt("11/01/2026 01:30:00", repeated=True) == datetime(2026, 11, 1, 7, 30, tzinfo=UTC)


def test_spring_forward_gap():
    with pytest.raises(timeline.NonexistentTime):
        R.cpt("03/08/2026 02:30:00")
    assert R.cpt("03/08/2026 03:00:00") == datetime(2026, 3, 8, 8, tzinfo=UTC)
    assert R.cpt("03/08/2026 01:55:00") == datetime(2026, 3, 8, 7, 55, tzinfo=UTC)


def test_row_order_settles_local_only_stamps():
    stamps = ["11/01/2026 00:30:00", "11/01/2026 01:30:00", "11/01/2026 01:30:00", "11/01/2026 02:30:00"]
    assert R.cpt_rows(stamps) == [datetime(2026, 11, 1, h, 30, tzinfo=UTC) for h in (5, 6, 7, 8)]
    # per key: two series interleaved, each with its own two passes
    two = ["11/01/2026 01:00:00"] * 4
    out = R.cpt_rows(two, keys=["a", "b", "a", "b"])
    assert out == [datetime(2026, 11, 1, 6, tzinfo=UTC)] * 2 + [datetime(2026, 11, 1, 7, tzinfo=UTC)] * 2


def _days():
    for d in (SPRING, FALL):
        for k in (-1, 0, 1):
            yield d + timedelta(days=k)


@pytest.mark.parametrize("day", list(_days()), ids=str)
def test_property_local_column_round_trips_every_interval(day):
    """For every 5-minute end of the day: the CPT wall time SPP writes beside a GMT stamp passes the check, the
    stamp one hour off fails it (except where both are the repeated hour), and the end's operating day is `day`."""
    for end in R.day_grid(day, 300):
        w, rep = timeline.from_utc(end, timeline.CPT)
        local = w.strftime("%m/%d/%Y %H:%M:%S")
        assert R.check_local(local, end)
        assert R.cpt(local, repeated=rep) == end
        assert timeline.operating_day(end, timeline.CPT) == day
        off, _ = timeline.from_utc(end + timedelta(hours=1), timeline.CPT)
        if off.replace(tzinfo=None) != w.replace(tzinfo=None):
            assert not R.check_local(off.strftime("%m/%d/%Y %H:%M:%S"), end)


def test_property_series_issues_on_random_damage():
    """Random drops and repeats on DST days: the series check counts exactly what was done."""
    rng = random.Random(20261101)
    for day in (SPRING, FALL, date(2026, 11, 7)):
        grid = R.day_grid(day, 3600)
        for _ in range(25):
            drop = set(rng.sample(range(len(grid)), rng.randrange(0, 3)))
            rep = rng.sample([i for i in range(len(grid)) if i not in drop], rng.randrange(0, 3))
            rows = [("x", t, i) for i, t in enumerate(grid) if i not in drop] + [("x", grid[i], 100 + i) for i in rep]
            iss = R.series_issues(rows, 3600, day)
            assert len([i for i in iss if i.kind == "duplicate"]) == len(rep)
            gaps = [i for i in iss if i.kind == "gap"]
            assert (len(gaps) == 1 and gaps[0].detail.startswith(f"{len(drop)} of {len(grid)}")) if drop else not gaps


def test_misaligned_stamps():
    iss = R.series_issues([("x", datetime(2026, 11, 7, 7, 3, tzinfo=UTC), 2)], 300)
    assert [i.kind for i in iss] == ["misaligned"]
