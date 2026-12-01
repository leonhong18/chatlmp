"""The schematic-layout disk cache (model/layout.py): concurrent readers must never see a torn write.

Every upload load without geographic coordinates calls `schematic_layout` (`importers/placement.py`), so N-1
pool workers and concurrent loads of one upload (`test_pypsa_io.py::test_concurrent_loads_of_one_upload`) all
race on the same cache path. A non-atomic `write_text` on the final path lets a reader land on a half-written
file and raise `JSONDecodeError`."""
from __future__ import annotations

import json
import os
import tempfile
import threading
import time
from pathlib import Path

import numpy as np

from chatlmp.model import layout as L
from chatlmp.model.case import Case, F_BUS, T_BUS


def _ring_case(nb: int, cid: str = "ring-test") -> Case:
    """A bus ring: enough topology for a real layout solve, cheap to build and deterministic."""
    bus = np.zeros((nb, 13))
    bus[:, 0] = np.arange(1, nb + 1)
    bus[:, 1] = 1
    branch = np.zeros((nb, 13))
    branch[:, F_BUS] = np.arange(1, nb + 1)
    branch[:, T_BUS] = np.r_[np.arange(2, nb + 1), 1]  # wrap the last bus back to the first
    branch[:, 10] = 1  # status
    return Case(id=cid, name="ring", base_mva=100.0, bus=bus, gen=np.zeros((0, 21)), branch=branch)


def _cache_path(tmp_path: Path, case: Case) -> Path:
    return tmp_path / f"layout-{case.id}-{case.nb}-{case.nl}.json"


def test_schematic_layout_tolerates_a_torn_cache_file(tmp_path, monkeypatch):
    """A cache file a concurrent writer left half-written (or any other corruption) is recomputed, not raised."""
    monkeypatch.setattr(L, "CACHE_DIR", tmp_path)
    case = _ring_case(12)
    cache = _cache_path(tmp_path, case)
    cache.write_text('{"lon": [1.0, 2.0')  # truncated, as a reader mid-write would observe

    lon, lat = L.schematic_layout(case)

    assert len(lon) == case.nb and len(lat) == case.nb
    assert json.loads(cache.read_text())  # the cache is whole again after the recompute


def test_schematic_layout_write_never_exposes_a_torn_file_to_a_reader(tmp_path, monkeypatch):
    """A writer and a reader race on one cache path: the reader only ever sees the finished file or no file,
    never a partial one. The write is slowed down (split in two, with a pause between) to widen the race
    window; since it lands on a uniquely-named temp file and only `os.replace` ever touches the final path,
    the probe must never read a torn file there."""
    monkeypatch.setattr(L, "CACHE_DIR", tmp_path)
    case = _ring_case(12)
    cache = _cache_path(tmp_path, case)

    real_fdopen = os.fdopen
    mid_write = threading.Event()

    def slow_fdopen(fd, mode="r", *a, **kw):
        fh = real_fdopen(fd, mode, *a, **kw)
        if "w" in mode:
            real_write = fh.write

            def slow_write(text):
                half = len(text) // 2
                real_write(text[:half])
                fh.flush()
                mid_write.set()
                time.sleep(0.2)
                real_write(text[half:])
                return len(text)

            fh.write = slow_write
        return fh

    monkeypatch.setattr(L.os, "fdopen", slow_fdopen)

    torn = []

    def probe():
        mid_write.wait(2)
        time.sleep(0.02)
        if cache.is_file():
            try:
                json.loads(cache.read_text())
            except json.JSONDecodeError:
                torn.append(True)

    t = threading.Thread(target=probe)
    t.start()
    lon, lat = L.schematic_layout(case)
    t.join(2)

    assert not torn, "a concurrent reader observed a torn cache file"
    assert len(lon) == case.nb and len(lat) == case.nb


def test_schematic_layout_temp_file_name_is_unique_per_call(tmp_path, monkeypatch):
    """The cache's temp file name must not be derived from the pid alone: two calls in the same process (as two
    threads in one API process, or two N-1 pool-worker calls, would do) must never share a name, or one call's
    cleanup can unlink another's in-progress file, or a rename can move a file the other is still writing."""
    monkeypatch.setattr(L, "CACHE_DIR", tmp_path)
    case = _ring_case(12)
    cache = _cache_path(tmp_path, case)

    names = []
    real_mkstemp = tempfile.mkstemp

    def recording_mkstemp(*a, **kw):
        fd, name = real_mkstemp(*a, **kw)
        names.append(name)
        return fd, name

    monkeypatch.setattr(L.tempfile, "mkstemp", recording_mkstemp)

    cache.unlink(missing_ok=True)
    L.schematic_layout(case)
    cache.unlink(missing_ok=True)
    L.schematic_layout(case)

    assert len(names) == 2
    assert names[0] != names[1], "two calls in the same process must not reuse the same temp file name"


def test_concurrent_readers_and_writers_on_one_cache_path_agree(tmp_path, monkeypatch):
    """Many threads computing the same layout at once, with the cache deleted between rounds to force fresh
    writer/writer and writer/reader races, always succeed and agree on the result."""
    monkeypatch.setattr(L, "CACHE_DIR", tmp_path)
    case = _ring_case(20)
    cache = _cache_path(tmp_path, case)

    results: list[tuple] = []
    errors: list[BaseException] = []
    lock = threading.Lock()

    def worker():
        try:
            lon, lat = L.schematic_layout(case)
            with lock:
                results.append((tuple(lon.round(6)), tuple(lat.round(6))))
        except BaseException as e:  # noqa: BLE001 - a bare failure here is the regression
            with lock:
                errors.append(e)

    for _ in range(15):
        cache.unlink(missing_ok=True)
        threads = [threading.Thread(target=worker) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(10)

    assert not errors, errors
    assert len(results) == 15 * 8
    assert len(set(results)) == 1, "every call must agree on the same deterministic layout"


def test_an_upload_deleted_while_its_layout_computes_is_not_brought_back(tmp_path, monkeypatch):
    """`cache_path` finds the upload's folder, the layout takes seconds, the upload is deleted meanwhile: the layout
    is returned but not cached, and the deleted folder stays deleted (a derived file of a deleted model would outlive
    it)."""
    import shutil

    from chatlmp.cases import uploads as U

    monkeypatch.setattr(U, "UPLOADS", tmp_path / "uploads")
    uid = "abcdef0123"
    (tmp_path / "uploads" / uid).mkdir(parents=True)
    case = _ring_case(12, cid=U.PREFIX + uid)
    assert L.cache_path(case) == tmp_path / "uploads" / uid / "work" / "layout-12-12.json"
    real = L.nx.kamada_kawai_layout

    def deleted_meanwhile(*a, **k):
        shutil.rmtree(tmp_path / "uploads" / uid)
        return real(*a, **k)

    monkeypatch.setattr(L.nx, "kamada_kawai_layout", deleted_meanwhile)
    lon, lat = L.schematic_layout(case)
    assert len(lon) == case.nb and not (tmp_path / "uploads" / uid).exists()
