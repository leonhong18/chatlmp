"""A job that finishes between `jobs.status`'s two steps (read job.json, then test the run lock) is done, not lost.

The runner writes its final state and only then releases the run lock (`jobs.execute`), so a free lock after a
`running` read means the runner either died or finished in between; only job.json read again can tell which."""
import json
import os

from chatlmp.agent import jobs


def _job_dir(tmp_path, state: str):
    d = tmp_path / "sw-race"
    d.mkdir()
    (d / "job.json").write_text(json.dumps({"id": "sw-race", "command": "sweep.run", "state": state,
                                            "pid": os.getpid(), "created": 0, "updated": 0}))
    os.close(os.open(d / ".run.lock", os.O_RDWR | os.O_CREAT, 0o644))  # a lock file nobody holds
    return d


def test_a_job_that_finishes_between_the_read_and_the_lock_test_is_done(tmp_path, monkeypatch):
    d = _job_dir(tmp_path, "running")
    real = jobs._alive

    def finished_meanwhile(path, pid=None):  # the runner writes `done`, then exits, releasing its lock
        doc = jobs.read(path)
        doc["state"] = "done"
        jobs.write(path, doc)
        return real(path, pid)

    monkeypatch.setattr(jobs, "_alive", finished_meanwhile)
    assert jobs.status(d)["state"] == "done"


def test_a_running_job_with_no_runner_is_still_lost(tmp_path):
    assert jobs.status(_job_dir(tmp_path, "running"))["state"] == "lost"
