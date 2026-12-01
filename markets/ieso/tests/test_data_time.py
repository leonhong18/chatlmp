"""The time adapters across daylight saving: IESO's hours are EST hour-ending 1 to 24 all year, so every day has 24
hours, no gap and no repeat, and the canonical UTC ends run on without a break across every DST change of Ontario's
prevailing time. Property-style: every day of three years, every hour and every interval, with a fixed seed."""
from __future__ import annotations

import random
from datetime import date, datetime, timedelta, timezone

import pytest
from chatlmp_markets import timeline

from chatlmp_ieso.data import files as F

UTC = timezone.utc
DAYS = [date(2024, 1, 1) + timedelta(days=i) for i in range((date(2027, 1, 1) - date(2024, 1, 1)).days)]
DST_DAYS = (date(2024, 3, 10), date(2024, 11, 3), date(2025, 3, 9), date(2025, 11, 2), date(2026, 3, 8),
            date(2026, 11, 1))


def test_every_day_has_24_contiguous_hours_ending_at_05z_plus_he():
    prev = None
    for d in DAYS:
        ends = [F.hour_end(d, h) for h in range(1, 25)]
        midnight = datetime(d.year, d.month, d.day, 5, tzinfo=UTC)  # 00:00 EST
        assert ends == [midnight + timedelta(hours=h) for h in range(1, 25)]
        if prev is not None:
            assert ends[0] - prev == timedelta(hours=1)
        prev = ends[-1]
        assert timeline.hours_in_day(d, F.BASE) == 24


@pytest.mark.parametrize("d", DST_DAYS)
def test_dst_days_differ_from_prevailing_time(d):
    """On the days Ontario's clocks change, EST hour-ending still runs 1..24; in EPT one hour would be missing or
    repeated. IESO's HE3 of the spring day exists, and HE2 of the fall day is not repeated."""
    assert timeline.hours_in_day(d, "EPT") in (23, 25)
    ends = [F.hour_end(d, h) for h in range(1, 25)]
    assert len(set(ends)) == 24
    assert all(b - a == timedelta(hours=1) for a, b in zip(ends, ends[1:]))
    if d.month == 3:
        with pytest.raises(timeline.NonexistentTime):
            timeline.hour_ending_to_utc(d, 3, "EPT")
    assert F.hour_end(d, 3) == datetime(d.year, d.month, d.day, 8, tzinfo=UTC)


def test_hour_round_trip_and_operating_day():
    rng = random.Random(20261108)
    for _ in range(3000):
        d, h = rng.choice(DAYS), rng.randint(1, 24)
        end = F.hour_end(d, h)
        assert F.delivery_hour(end) == (d, h)
        assert timeline.operating_day(end, F.BASE) == d  # HE24 ends at midnight and still belongs to d


def test_interval_ends_and_round_trip():
    for d in (date(2026, 11, 6), *DST_DAYS):
        ends = [F.interval_end(d, h, k) for h in range(1, 25) for k in range(1, 13)]
        assert len(ends) == 288 and len(set(ends)) == 288
        assert all(b - a == timedelta(minutes=5) for a, b in zip(ends, ends[1:]))
        assert ends[0] == F.hour_end(d, 1) - timedelta(minutes=55) and ends[-1] == F.hour_end(d, 24)
        for h in (1, 2, 3, 24):
            for k in (1, 6, 12):
                assert F.delivery_interval(F.interval_end(d, h, k)) == (d, h, k)
        assert F.interval_end(d, 5, 12) == F.hour_end(d, 5)


@pytest.mark.parametrize("he", [0, 25, -1, 1.0, True, "3"])
def test_hours_outside_1_to_24_are_refused(he):
    with pytest.raises(F.ParseError):
        F.hour_end(date(2026, 11, 6), he)


@pytest.mark.parametrize("k", [0, 13])
def test_intervals_outside_1_to_12_are_refused(k):
    with pytest.raises(F.ParseError):
        F.interval_end(date(2026, 11, 6), 1, k)


def test_file_names():
    n = F.parse_name("PUB_RealtimeEnergyLMP_2026110124_v12.csv")
    assert (n.report, n.day, n.hour, n.version, n.ext, n.label) == ("RealtimeEnergyLMP", date(2026, 11, 1), 24, 12,
                                                                    "csv", "v12")
    assert F.parse_name("PUB_GlobalAdjustment_202611.xml").month == date(2026, 11, 1)
    yearly = F.parse_name("PUB_HourlyUpliftSettlChargesLTD_2025_v1.csv")  # the life-to-date reports: one file per year
    assert (yearly.year, yearly.version, yearly.day, yearly.month) == (2025, 1, None, None)
    assert F.file_name(yearly.report, yearly.ext, version=yearly.version, year=yearly.year) == yearly.name
    assert F.parse_name("PUB_GlobalAdjustment_202611.xml").year is None
    alias = F.parse_name("PUB_HourlyUpliftSettlChargesLTD.csv")
    assert alias.day is None and alias.version is None and alias.label is None
    for name in ("PUB_DATotals_20261106.xml", "PUB_RealtimeTotals_2026110607_v3.xml",
                 "PUB_TRAMonthlyFinancial_202611_v1.xml"):
        p = F.parse_name(name)
        assert F.file_name(p.report, p.ext, p.day, p.hour, p.month, p.version) == name
    for bad in ("DAHourlyEnergyLMP_20261106.csv", "PUB_X_20261106.txt", "PUB_X_2026110625.csv",
                "PUB_X_20261341.csv", "PUB_X_20261106_vx.csv"):
        with pytest.raises(F.ParseError):
            F.parse_name(bad)


@pytest.mark.parametrize("zone", ["UTC", "Pacific/Auckland", "America/Chicago"])
def test_hour_ending_of_a_naive_instant_is_the_same_on_every_machine(zone, monkeypatch):
    """A naive interval end (a frame value, numpy's datetime64) is a canonical UTC end, as every time here is;
    it gave HE 1, 13 or 6 for 06:00 by the machine's zone. 06:00 UTC is 01:00 EST, the end of HE 1."""
    import time

    import numpy as np

    from chatlmp_ieso.data.market_data import IesoData

    monkeypatch.setenv("TZ", zone)
    time.tzset()
    try:
        naive = np.datetime64("2026-07-15T06:00")
        assert IesoData.hour_ending(naive) == 1
        assert IesoData.hour_ending(datetime(2026, 7, 15, 6)) == 1
        assert IesoData.hour_ending(datetime(2026, 7, 15, 6, tzinfo=UTC)) == 1
    finally:
        monkeypatch.undo()
        time.tzset()
