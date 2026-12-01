"""Seeded fuzz of the parameter-registry loader (bad dates, overlapping effective ranges, missing citations) and of the
time adapters (DST days, repeated and missing hours), through `chatlmp_markets.testing`."""
from __future__ import annotations

import datetime as dt
import random
from pathlib import Path

import pytest

from chatlmp_markets import testing as kit
from chatlmp_markets.params import ParamError, load, validate
from chatlmp_markets.timeline import (TimeError, base, from_utc, hour_ending_to_utc, hours_in_day, operating_day, to_utc,
                                      utc_to_hour_ending)

pytestmark = pytest.mark.hardening

SEED = 20261108
BASES = ("UTC", "CPT", "EPT", "EST", "PT")


def write(folder: Path, text: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "p.csv").write_text(text, encoding="utf-8")
    return folder


@pytest.mark.parametrize("name,rows,want", kit.param_mutations(kit.good_param_rows()),
                         ids=[m[0] for m in kit.param_mutations(kit.good_param_rows())])
def test_each_edge_of_the_loader(tmp_path, name, rows, want):
    d = write(tmp_path, kit.param_csv(rows))
    levels = {i.level for i in validate(d, "toy")}
    if want == "error":
        assert "error" in levels, name
        with pytest.raises(ParamError) as e:
            load(d, "toy")
        assert all(i.path and str(i) for i in e.value.issues), name
    else:
        assert "error" not in levels, (name, [str(i) for i in validate(d, "toy")])
        assert ("warning" in levels) == (want == "warning"), name
        assert load(d, "toy").keys()


def test_malformed_files_load_or_are_refused_with_issues(tmp_path):
    def parse(text: str):
        return load(write(tmp_path / "x", text), "toy")

    bad = kit.fuzz_parser(parse, [kit.param_csv(kit.good_param_rows())], allowed=(ParamError,), seed=SEED, n=400)
    assert not bad, bad[:5]


def test_random_non_overlapping_tables_look_up_correctly(tmp_path):
    r = random.Random(SEED)
    rows, truth = [], {}
    day = dt.date(2025, 1, 1)
    for i in range(40):
        n = r.randint(1, 30)
        last = day + dt.timedelta(days=n - 1)
        rows.append(dict(kit.good_param_rows()[0], value=str(i), effective_from=day.isoformat(), effective_to=last.isoformat()))
        for k in range(n):
            truth[day + dt.timedelta(days=k)] = i
        day = last + dt.timedelta(days=1)
    r.shuffle(rows)
    table = load(write(tmp_path, kit.param_csv(rows)), "toy")
    for d, v in truth.items():
        assert table.value("reserves.spin", d) == v, d
    assert not table.warnings


@pytest.mark.parametrize("b", BASES)
def test_every_wall_time_round_trips_or_is_refused_as_a_time_error(b):
    r = random.Random(SEED)
    for _ in range(3000):
        wall = kit.wall_stamp(r, b)
        repeated = r.choice((None, True, False))
        try:
            t = to_utc(wall, b, repeated=repeated)
        except TimeError:
            continue
        assert t.tzinfo == dt.timezone.utc
        back, flag = from_utc(t, b)
        assert back == wall and isinstance(flag, bool), (wall, t, back)
        if repeated is not None and flag is not None and base(b).tz.utcoffset(wall.replace(fold=0)) != base(b).tz.utcoffset(wall.replace(fold=1)):
            assert flag == repeated, wall


@pytest.mark.parametrize("b", BASES)
@pytest.mark.parametrize("numbering", ["clock", "sequential"])
def test_hour_labels_cover_each_day_once_in_order(b, numbering):
    days = [*kit.dst_days(2026, b), dt.date(2026, 7, 1), dt.date(2026, 1, 1)]
    for day in days:
        ends, labels = [], range(1, 26)
        for he in labels:
            for repeated in ((False, True) if numbering == "clock" else (False,)):
                try:
                    ends.append(hour_ending_to_utc(day, he, b, numbering=numbering, repeated=repeated))
                except TimeError:
                    continue
        ends = sorted(set(ends))
        assert len(ends) == hours_in_day(day, b), (day, b, numbering, len(ends))
        assert all(b2 - a == dt.timedelta(hours=1) for a, b2 in zip(ends, ends[1:])), (day, b, numbering)
        assert all(operating_day(e, b) == day for e in ends), (day, b)
        for e in ends:
            d2, he, _ = utc_to_hour_ending(e, b, numbering=numbering)
            assert d2 == day and 1 <= he <= 25


@pytest.mark.parametrize("he", [0, -1, 26, 1.5, "1", True, None])
@pytest.mark.parametrize("b", ["EPT", "PT"])
def test_a_bad_hour_label_is_refused_as_a_time_error(b, he):
    with pytest.raises((TimeError, TypeError)):
        hour_ending_to_utc(dt.date(2026, 7, 1), he, b)
