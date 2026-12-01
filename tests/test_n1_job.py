"""The N-1 job (`engine/contingency.N1Job`) on the worker pool against the same job run serially, outage by outage, and
a cancel that lands: the pool's chunking, its worst-DC-first feed and the edit patch the workers replay must lose,
reorder or change nothing, and a cancel must stop the sweep short, never let it finish."""
import numpy as np
import pytest

from chatlmp.engine import parallel as par
from chatlmp.session import Session

# IEEE 118 carries no ratings: rate five lines so that outages overload them (an edit the pool workers must replay)
RATINGS = [(6, 120.0), (7, 150.0), (35, 120.0), (40, 90.0), (95, 110.0)]


@pytest.fixture(scope="module")
def session(ieee118):
    s = Session("ieee118")
    for k, mva in RATINGS:
        s.apply({"op": "branch_rating", "branch": k, "mva": mva})
    return s


@pytest.fixture(scope="module", autouse=True)
def pool_workers():
    """At least two workers, in a real process pool: where none can start (a macOS agent sandbox), `parallel` runs the
    pool's tasks on one thread of this process, and a pool-against-serial comparison would compare serial with itself."""
    resized = par.workers() < 2
    with pytest.MonkeyPatch.context() as mp:
        if resized:
            par.shutdown()
            mp.setenv("CHATLMP_WORKERS", "2")
        par.pool()
        if par.FALLBACK is not None:
            pytest.skip(f"no process pool here ({par.FALLBACK})")
        yield
    if resized:
        par.shutdown()  # a two-worker pool would outlive the setting


def _job(s: Session):
    with s.lock:
        return s._n1_job(None)


def _same(a, b, path=""):
    if isinstance(a, float) or isinstance(b, float):
        assert a == pytest.approx(b, rel=1e-9, abs=1e-9), path
    elif isinstance(a, (list, tuple)):
        assert len(a) == len(b), path
        for i, (x, y) in enumerate(zip(a, b)):
            _same(x, y, f"{path}[{i}]")
    elif isinstance(a, dict):
        assert set(a) == set(b), path
        for k in a:
            if k != "ms":  # wall time
                _same(a[k], b[k], f"{path}.{k}")
    else:
        assert a == b, path


def test_pool_equals_serial_outage_by_outage(session):
    pool, serial = _job(session).run(parallel=True), _job(session).run(parallel=False)
    assert pool.state == serial.state == "done" and pool.done == serial.done == pool.total == len(pool.outages) == 186
    assert pool.mode == "full"
    by_index = {o.index: o for o in serial.outages}
    for o in pool.outages:
        s = by_index[o.index]
        assert o.opened == s.opened and o.ac is not None and s.ac is not None
        _same(o.ac, s.ac, f"outage {o.opened}")
    assert sum(bool(o.ac["overloads"]) for o in pool.outages) > 10  # the ratings reached the workers
    assert [o.opened for o in pool.ranked()] == [o.opened for o in serial.ranked()]


@pytest.mark.parametrize("parallel", [True, False], ids=["pool", "serial"])
def test_a_cancel_stops_the_sweep_short(session, parallel):
    """Cancelled from its first progress report, the job cannot have finished: the pool holds at most a few chunks in
    flight, and the serial loop checks before every outage."""
    job = _job(session)
    job.run(parallel=parallel, progress=lambda done, total: job.cancel())
    assert job.state == "cancelled" and 0 < job.done < job.total
    solved = [o for o in job.outages if o.ac is not None]
    assert len(solved) == job.done
    if parallel:  # one chunk landed, at most `workers + 4` more were in flight (`N1Job._run_pool`)
        size = int(np.clip(job.total // (par.workers() * 16), 4, 16))
        fed = (par.workers() + 5) * size
    else:  # the serial loop reports every fifth outage
        fed = 5
    assert job.done <= fed
    # fed worst DC outage first, so what was solved before the cancel is the worst of the sweep
    assert {o.index for o in solved} <= {o.index for o in job.targets[:fed]}
    assert job.result()["ac_confirmed"] == job.done


def test_new_violations_by_kv(session):
    """Each AC outage counts its new branch and bus violations by nominal kV in full (`new_kv`), where its listed
    overloads stop at `report_top`: the counts add up to `new` (IEEE 118 has no interfaces)."""
    job = _job(session).run(parallel=False)
    kv = set(np.unique(session.case.bus[:, 9]).tolist())
    hit = 0
    for o in job.outages:
        if o.ac is None or not o.ac["converged"]:
            continue
        assert sum(o.ac["new_kv"].values()) == o.ac["new"] and set(o.ac["new_kv"]) <= kv, o.opened
        hit += bool(o.ac["new_kv"])
    assert hit > 10
