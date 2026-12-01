"""The result store: atomic writes, locks, merge rules, and surviving a writer killed mid-write."""
from __future__ import annotations

import datetime as dt
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pandas as pd
import pytest

from chatlmp_markets.backcast import ResultStore, StoreError, locked, write_atomic
from conftest import sandbox_env

DAY = dt.date(2026, 11, 6)


def rows(hours, stamp="s1", base=10.0):
    return pd.DataFrame({"hour": list(hours), "price": [base + h for h in hours], "stamp": stamp})


def test_save_merges_by_key_and_drops_stale_stamps(tmp_path):
    st = ResultStore(tmp_path)
    st.save("v", DAY, rows([1, 2, 3]))
    st.save("v", DAY, rows([3, 4], base=100.0))
    df = st.read("v", DAY)
    assert list(df.hour) == [1, 2, 3, 4] and df.set_index("hour").price[3] == 103.0
    st.save("v", DAY, rows([5], stamp="s2"))  # a new stamp: every s1 row is stale and goes
    assert list(st.read("v", DAY).hour) == [5]
    assert st.days("v") == [DAY]
    assert len(st.load("v", stamp=lambda d: "s2")) == 1 and len(st.load("v", stamp=lambda d: "s1")) == 0
    assert len(st.load("v", stamp=lambda d: None)) == 0  # a day without inputs has no current rows


def test_save_refuses_rows_without_key_or_stamp(tmp_path):
    st = ResultStore(tmp_path)
    with pytest.raises(StoreError, match="columns"):
        st.save("v", DAY, pd.DataFrame({"price": [1.0], "stamp": ["s"]}))
    with pytest.raises(StoreError, match="need a stamp"):
        st.save("v", DAY, pd.DataFrame({"hour": [1], "stamp": [None]}))
    with pytest.raises(StoreError, match="variant name"):
        st.path("../escape", DAY)


def test_finalize_sees_the_previous_day_and_refreshes_the_next(tmp_path):
    st = ResultStore(tmp_path)

    def fin(day, df, prev):
        return df.assign(prev_n=0 if prev is None else len(prev))

    nxt = DAY + dt.timedelta(days=1)
    st.save("v", nxt, rows([1, 2]), fin)
    assert set(st.read("v", nxt).prev_n) == {0}
    st.save("v", DAY, rows([1, 2, 3]), fin)
    assert set(st.read("v", nxt).prev_n) == {3}  # the next day's control is recomputed


def test_custom_day_column_and_key(tmp_path):
    st = ResultStore(tmp_path, day_col="date", key="he")
    st.save("inferred", DAY, pd.DataFrame({"date": [DAY.isoformat()], "he": [1], "stamp": ["x"]}))
    assert (tmp_path / "inferred" / "2026-11-06.parquet").is_file()


def test_write_atomic_leaves_no_temp_file_on_error(tmp_path):
    p = tmp_path / "f.txt"
    p.write_text("old")

    def boom(t):
        t.write_text("half")
        raise RuntimeError("disk full")

    with pytest.raises(RuntimeError):
        write_atomic(p, boom)
    assert p.read_text() == "old" and [x.name for x in tmp_path.iterdir()] == ["f.txt"]


def test_lock_timeout(tmp_path):
    import fcntl

    (tmp_path / "v").mkdir()
    with open(tmp_path / "v" / ".lock", "a") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        with pytest.raises(StoreError, match="could not lock"):
            with locked(tmp_path / "v", timeout=0.1):
                pass
        fcntl.flock(fh, fcntl.LOCK_UN)
    with locked(tmp_path / "v", timeout=0.1):
        pass


# ---- a writer killed mid-write ------------------------------------------------------------------------------------
CHILD = r"""
import datetime as dt, os, sys, time
from pathlib import Path
import pandas as pd
from chatlmp_markets.backcast import ResultStore

root, ready, day = sys.argv[1], Path(sys.argv[2]), dt.date.fromisoformat(sys.argv[3])
real = pd.DataFrame.to_parquet

def torn(self, path, *a, **k):
    real(self, path, *a, **k)
    data = Path(path).read_bytes()
    Path(path).write_bytes(data[: len(data) // 2])   # half a Parquet file on disk, then the writer dies
    ready.write_text(str(os.getpid()))
    time.sleep(120)

pd.DataFrame.to_parquet = torn
st = ResultStore(root)
st.save("v", day, pd.DataFrame({"hour": list(range(1, 25)), "price": [99.0] * 24, "stamp": "s1"}))
"""


def _kill_mid_write(tmp_path: Path, day: dt.date) -> None:
    ready = tmp_path / "ready"
    proc = subprocess.Popen([sys.executable, "-c", CHILD, str(tmp_path / "store"), str(ready), day.isoformat()],
                            env=sandbox_env())
    try:
        end = time.monotonic() + 60
        while not ready.exists():
            assert proc.poll() is None, "the writer exited before reaching the write"
            assert time.monotonic() < end, "the writer never reached the write"
            time.sleep(0.02)
        os.kill(proc.pid, signal.SIGKILL)
        proc.wait(timeout=30)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    assert proc.returncode == -signal.SIGKILL


def test_store_survives_a_kill_mid_write(tmp_path):
    st = ResultStore(tmp_path / "store", lock_timeout=5)
    st.save("v", DAY, rows([1, 2, 3]))
    before = st.read("v", DAY)

    _kill_mid_write(tmp_path, DAY)

    folder = tmp_path / "store" / "v"
    orphans = [p for p in folder.iterdir() if p.name.endswith(".tmp")]
    assert len(orphans) == 1                                     # the torn file is the temporary one
    pd.testing.assert_frame_equal(st.read("v", DAY), before)     # readers see the old day, whole
    assert st.days("v") == [DAY]
    with locked(folder, timeout=2):                              # the dead writer's lock is released
        pass
    assert st.sweep("v") == orphans and not orphans[0].exists()
    st.save("v", DAY, rows([4]))                                 # and the next writer proceeds
    assert list(st.read("v", DAY).hour) == [1, 2, 3, 4]


def test_a_first_write_killed_leaves_no_day(tmp_path):
    other = DAY + dt.timedelta(days=3)
    _kill_mid_write(tmp_path, other)
    st = ResultStore(tmp_path / "store")
    assert st.days("v") == [] and len(st.load("v")) == 0
    assert len(st.sweep()) == 1
