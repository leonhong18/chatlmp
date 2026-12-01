"""The N-1 job's view (`tools/builtin.job_payload`, GET .../contingency/jobs/current) never says "done" over a partial
ranking. It reads the job's state before its results: a job that finishes between the two reads then shows as still
running with every result so far, and the next poll sees "done" with them all. Read the other way round, a busy machine
showed a finished job holding 338 of its 342 AC results."""
import time

from chatlmp.session import Session
from chatlmp.tools.builtin import job_payload


def test_a_job_that_finishes_between_the_reads_is_not_shown_done_and_partial(ieee118, monkeypatch):
    s = Session("ieee118")
    job = s.start_contingency(None)
    deadline = time.time() + 120
    while job.state not in ("done", "failed", "cancelled") and time.time() < deadline:
        time.sleep(0.05)
    assert job.state == "done" and job.total > 1

    # Replay the race: the results are read while the last outage is still being solved, and the job finishes just
    # after that read.
    job.state = "running"
    result = job.result

    def racing_result():
        out = result()
        out["ac_confirmed"] = job.total - 1
        job.state = "done"
        return out

    monkeypatch.setattr(job, "result", racing_result)
    p = job_payload(s, 10)
    assert p["job"]["state"] != "done" or p["ac_confirmed"] == p["screened"], (p["job"]["state"], p["ac_confirmed"])
    assert p["job"]["state"] == "running"

    monkeypatch.undo()  # the next poll: the finished job, whole
    p = job_payload(s, 10)
    assert p["job"]["state"] == "done" and p["ac_confirmed"] == p["screened"]
