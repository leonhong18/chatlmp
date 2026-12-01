"""The back-cast harness and the HourModel protocol: stamps, plans, resumption, DST days and pools."""
from __future__ import annotations

import datetime as dt
import multiprocessing as mp
import os
import signal
import subprocess
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import pandas as pd
import pytest

import toy_hours as TH
from chatlmp_markets.backcast import (Harness, HarnessError, HourModel, ResultStore, check_model, merge, sample_days,
                                      select, source_hash, stamp)
from conftest import sandbox_env


def harness(tmp_path, **kw):
    TH.setup(tmp_path / "m")
    model = TH.ToyModel(str(tmp_path / "m"), TH.DAYS, **kw)
    return Harness(model, ResultStore(tmp_path / "store")), model


def test_the_toy_model_conforms():
    m = TH.ToyModel("x", TH.DAYS)
    assert isinstance(m, HourModel) and check_model(m) == []
    assert any("default_variant" in p for p in check_model(TH.ToyModel("x", default_variant="nope")))
    probs = check_model(object())
    assert "missing attribute 'market'" in probs and "missing method run_hours()" in probs
    with pytest.raises(HarnessError, match="is not an HourModel"):
        Harness(object(), ResultStore("x"))


def test_run_clears_once_then_reads_back(tmp_path):
    h, m = harness(tmp_path)
    plan = {TH.DAYS[0]: [1, 2, 3, 4, 5]}
    df = h.run(plan)
    assert len(df) == 5 and set(df.columns) >= {"day", "hour", "stamp", "variant", "price", "prev_mean"}
    assert len(TH.calls(m.folder)) == 5
    h.run(plan)
    assert len(TH.calls(m.folder)) == 5  # nothing re-cleared
    h.run({TH.DAYS[0]: [5, 6]})
    assert len(TH.calls(m.folder)) == 6  # only the new hour
    h.run(plan, force=True)
    assert len(TH.calls(m.folder)) == 11


def test_a_change_to_engine_options_or_inputs_restamps(tmp_path):
    h, m = harness(tmp_path)
    d = TH.DAYS[0]
    s0 = h.stamp("base", d)
    assert h.stamp("plus", d) != s0  # options
    (Path(m.folder) / "inputs.txt").write_text("v2")
    s1 = h.stamp("base", d)
    assert s1 != s0  # inputs
    h.run({d: [1]})
    (Path(m.folder) / "engine.py").write_text("ENGINE = 2\n")
    h2 = Harness(m, h.store)  # a new process sees the new engine
    assert h2.stamp("base", d) != s1
    assert len(h2.load(current=True)) == 0 and len(h2.load(current=False)) == 1  # stale, not lost
    h2.run({d: [1]})
    assert len(TH.calls(m.folder)) == 2


def test_days_without_inputs_and_missing_hours(tmp_path):
    h, m = harness(tmp_path, no_inputs=(TH.DAYS[2].isoformat(),))
    todo = h.todo({TH.DAYS[1]: [1, 2, 3, 4], TH.DAYS[2]: [1]}, "base")
    assert todo == {TH.DAYS[1]: [1, 2, 4]}  # spring forward: no hour 3; no inputs: skipped
    assert h.stamp("base", TH.DAYS[2]) is None
    with pytest.raises(HarnessError, match="no variant"):
        h.run({TH.DAYS[0]: [1]}, "nope")


def test_rows_must_carry_their_hours(tmp_path):
    h, m = harness(tmp_path)

    class Bad(TH.ToyModel):
        def run_hours(self, variant, day, hours):
            return [{"price": 1.0} for _ in hours]

    with pytest.raises(HarnessError, match="one row per hour asked"):
        Harness(Bad(m.folder, TH.DAYS), h.store).run({TH.DAYS[0]: [1]})


def test_finalize_gets_the_previous_days_current_rows(tmp_path):
    h, m = harness(tmp_path)
    h.run({TH.DAYS[1]: [1, 2]})
    assert h.load(days=[TH.DAYS[1]]).prev_mean.isna().all()
    h.run({TH.DAYS[0]: [1, 2]})  # the next day is refreshed with this one as its previous day
    prev = h.load(days=[TH.DAYS[0]]).price.mean()
    assert (h.load(days=[TH.DAYS[1]]).prev_mean == prev).all()


def test_history_writes_progress_and_is_resumable(tmp_path):
    h, m = harness(tmp_path)
    df = h.history()
    assert len(df) == 24 + 23 + 24
    prog = h.store.progress_path("base")
    assert prog.is_file() and '"tasks_done": 12' in prog.read_text()
    n = len(TH.calls(m.folder))
    h.history()
    assert len(TH.calls(m.folder)) == n


def test_a_process_pool_gives_the_same_rows(tmp_path):
    h, m = harness(tmp_path)
    with ProcessPoolExecutor(max_workers=2, mp_context=mp.get_context("spawn")) as ex:
        hp = Harness(m, ResultStore(tmp_path / "pool"), map=ex.map)
        a = hp.run({TH.DAYS[0]: list(range(1, 25))})
    b = h.run({TH.DAYS[0]: list(range(1, 25))})
    cols = ["day", "hour", "price", "stamp"]
    pd.testing.assert_frame_equal(a[cols].reset_index(drop=True), b[cols].reset_index(drop=True))


CHILD = r"""
import sys, datetime as dt
sys.path.insert(0, sys.argv[3])
import toy_hours as TH
from chatlmp_markets.backcast import Harness, ResultStore
m = TH.ToyModel(sys.argv[1], TH.DAYS, hang_on=TH.DAYS[1].isoformat())
Harness(m, ResultStore(sys.argv[2]), chunks=1).run({d: [1, 2] for d in TH.DAYS})
"""


def test_a_run_killed_midway_keeps_finished_days_and_resumes(tmp_path):
    TH.setup(tmp_path / "m")
    folder, store = tmp_path / "m", tmp_path / "store"
    proc = subprocess.Popen([sys.executable, "-c", CHILD, str(folder), str(store), str(Path(TH.__file__).parent)],
                            env=sandbox_env())
    try:
        end = time.monotonic() + 60
        while not (folder / "hanging").exists():
            assert proc.poll() is None and time.monotonic() < end
            time.sleep(0.02)
        os.kill(proc.pid, signal.SIGKILL)
        proc.wait(timeout=30)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    st = ResultStore(store)
    assert st.days("base") == [TH.DAYS[0]]  # the finished day is stored whole
    m = TH.ToyModel(str(folder), TH.DAYS)
    df = Harness(m, st).run({d: [1, 2] for d in TH.DAYS})
    assert len(df) == 6
    c = TH.calls(folder)
    assert sum(1 for _, d, _ in c if d == TH.DAYS[0].isoformat()) == 2  # day 1 was never cleared again


def test_plans():
    days = [dt.date(2026, 1, 1) + dt.timedelta(days=i) for i in range(90)]
    s = sample_days(days)
    assert s[:2] == [dt.date(2026, 1, 8), dt.date(2026, 1, 9)] and s[2:4] == [dt.date(2026, 2, 13),
                                                                             dt.date(2026, 2, 14)]
    assert merge({days[0]: [3, 1]}, {days[0]: [2], days[1]: [5]}) == {days[0]: [1, 2, 3], days[1]: [5]}
    assert select([(days[1], 4), (days[1], 2)]) == {days[1]: [2, 4]}



def test_stamp_encoding_is_stable():
    assert stamp("abc", {"x": 1}, {"package": "p"}) == stamp("abc", {"x": 1}, {"package": "p"})
    assert stamp("abc", {"x": frozenset({"b", "a"})}) == stamp("abc", {"x": ["a", "b"]})
    with pytest.raises(ValueError, match="reserved"):
        stamp("abc", {}, {"engine": "x"})
    with pytest.raises(FileNotFoundError):
        source_hash({"gone.py": "/nonexistent/gone.py"})


def test_harness_rows_reach_the_scoreboard_by_rung_and_class(tmp_path):
    from chatlmp_markets.backcast import Bar, from_rows, score

    h, m = harness(tmp_path)
    df = h.run({TH.DAYS[0]: list(range(1, 25))}).assign(published=lambda x: x.price + 0.01 * (x.hour % 3))
    rows = from_rows(df, "E2", {"lambda": ("price", "published")}, hour_class=m.hour_class)
    assert len(rows) == 24 and set(rows.hour_class) == {"normal"}
    sb = score(rows, "toy", [Bar("E2", "lambda", "median", 0.01, min_n=24), Bar("E2", "lambda", "max", 0.015)])
    assert sb.stat("E2", "lambda", "normal", "max") == pytest.approx(0.02)  # errors are 0, -0.01 and -0.02
    assert [b.ok for b in sb.bars] == [True, False] and "max 0.0200 > bar 0.015" in sb.reasons[0]
    bad = score(rows, "toy", [Bar("E2", "lambda", "median", 0.01, min_n=100)])
    assert not bad.ok and "fewer than the 100" in bad.reasons[0]
    with pytest.raises(ValueError, match="rung"):
        from_rows(df, "E9", {"x": "price"})
