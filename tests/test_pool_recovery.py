"""The worker pool after one of its workers dies (`engine/parallel.pool`): a killed worker (the OOM killer, a crash)
breaks a `ProcessPoolExecutor` for good, so the job it was running fails, but the next parallel job in the same
long-lived process (an API or MCP server) must get a fresh pool rather than the broken one."""
import os
from concurrent.futures.process import BrokenProcessPool

import pytest

from chatlmp.engine import parallel as par


@pytest.fixture
def own_pool(monkeypatch):
    """A pool of this test's own, so a broken one never reaches another test; the module's pool is put back after."""
    monkeypatch.setattr(par, "_POOL", None)
    monkeypatch.setattr(par, "FALLBACK", None)
    monkeypatch.setenv("CHATLMP_WORKERS", "1")
    p = par.pool()
    if par.FALLBACK is not None:
        pytest.skip(f"no process pool here ({par.FALLBACK})")
    yield p
    if par._POOL is not None:
        par._POOL.shutdown(wait=False, cancel_futures=True)


def test_a_dead_worker_fails_its_own_task_and_the_next_job_gets_a_fresh_pool(own_pool):
    assert own_pool.submit(abs, -2).result(timeout=120) == 2
    with pytest.raises(BrokenProcessPool):
        own_pool.submit(os._exit, 3).result(timeout=120)  # the worker exits as a killed one would
    fresh = par.pool()
    assert fresh is not own_pool
    assert fresh.submit(abs, -5).result(timeout=120) == 5
    assert par.pool() is fresh  # a healthy pool is kept
