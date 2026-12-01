"""Jobs and the MCP server's lifecycle: reaped runners, a re-submitted cancelled job, caller errors that a resume would
repeat, cancel replies, final progress, the wait's fix for a job that did not finish, and the server's usage errors."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from chatlmp import brand
from chatlmp.agent import jobs
from chatlmp.agent.errors import AgentError, default_fix
from chatlmp.agent.ops import JobHandle

C = brand.COMMAND

HOLDER = """
import fcntl, os, sys, time
fd = os.open(sys.argv[1], os.O_RDWR | os.O_CREAT)
fcntl.flock(fd, fcntl.LOCK_EX)
print("held", flush=True)
time.sleep(600)
"""


def _job(root, state: str, *, error=None, progress=None, files=(), name="n1-0123456789ab"):
    """A job directory as a runner leaves it (no runner holds it: an active state reads `lost`)."""
    d = root / "runs" / name
    d.mkdir(parents=True)
    (d / "job.json").write_text(json.dumps({"id": d.name, "command": "n1", "state": state, "created": 0, "updated": 0,
                                            "inputs": {"case": "ieee118"}, "pid": None, "error": error,
                                            "progress": progress}))
    for f in files:
        (d / f).write_text("{}")
    return d


@pytest.fixture
def store_at(tmp_path, monkeypatch):
    monkeypatch.setenv("CHATLMP_AGENT_DATA", str(tmp_path))
    return tmp_path


# ---- M5: reaping, the server says jobs are durable, and a re-submitted cancelled job -----------------------------
@pytest.mark.cases("ieee118")
def test_m5_a_finished_runner_is_not_left_a_zombie_of_the_mcp_server(env):
    """A long-lived MCP server started detached runners and never waited on them: each one that ended stayed a zombie
    child of the server until the server exited (or happened to start another process)."""
    from test_agent_mcp import Client

    c = Client(env)
    try:
        c.request("initialize", {"protocolVersion": "2025-06-18"})
        # a first handle: whatever the server starts once (and so reaps its earlier children by chance) happens now
        h = c.call("n1", {"case": "ieee118", "ac_top_k": 1, "no_cache": True, "wait_s": 0})["structuredContent"]
        d = Path(h["dir"])
        end = time.time() + 240
        while c.call("jobs_status", {"id": h["job"]})["structuredContent"]["state"] in jobs.ACTIVE:
            assert time.time() < end, "the N-1 did not finish"
            time.sleep(0.2)
        pid = jobs.read(d)["pid"]
        assert pid and pid != c.p.pid
        end, stat = time.time() + 15, "?"
        while stat and time.time() < end:  # the runner exits, then the server reaps it: no process by that pid
            stat = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
            time.sleep(0.2)
        assert not stat, f"runner {pid} is still there, a child of the server: {stat}"
        assert c.request("ping")["result"] == {}
    finally:
        c.close()


def test_m5_the_server_says_jobs_outlive_it():
    from chatlmp.agent.mcp import INSTRUCTIONS

    line = next(s for s in INSTRUCTIONS.splitlines() if "outlive" in s)
    assert "jobs list" in line or "jobs_list" in line


def _cancelled(inputs: dict):
    """The job of `n1 inputs`, finished, then marked cancelled as a cancel that landed leaves it."""
    out, done = jobs.submit("n1", inputs)
    d = Path(out["job"]["dir"])
    doc = jobs.read(d)
    doc["state"] = "cancelled"
    jobs.write(d, doc)
    return d


def _settle(d, timeout=180):
    end = time.time() + timeout
    while jobs.status(d)["state"] in jobs.ACTIVE and time.time() < end:
        time.sleep(0.2)
    return jobs.status(d)


@pytest.mark.cases("ieee118")
def test_m5_a_re_submitted_cancelled_job_says_it_resumed():
    """Calling n1 again after cancelling it ran the cancelled job again under the same id, and the reply said nothing."""
    inputs = {"case": "ieee118", "ac_top_k": 1, "limit": 2, "edits": [{"op": "load_scale", "area": 1, "factor": 1.0011}]}
    d = _cancelled(inputs)
    out, done = jobs.submit("n1", inputs, wait_s=120)  # as MCP calls it
    assert done and out["job"]["id"] == d.name and out["job"]["state"] == "done"
    assert "resumed" in out["job"]["note"] and "cancelled" in out["job"]["note"] and "no_cache" in out["job"]["note"]


@pytest.mark.cases("ieee118")
@pytest.mark.parametrize("no_cache", [False, True])
def test_m5_a_detached_re_submit_of_a_cancelled_job_runs_it(no_cache):
    """`--detach` handed a cancelled job back as it was, even with --no-cache: nothing ran. Every path now runs it again,
    a no_cache one fresh, and says which."""
    inputs = {"case": "ieee118", "ac_top_k": 1, "limit": 2, "edits": [{"op": "load_scale", "area": 1, "factor": 1.0013}]}
    d = _cancelled(inputs)
    h, done = jobs.submit("n1", {**inputs, "no_cache": no_cache}, detach=True)
    assert not done and h["job"] == d.name and h["state"] in jobs.ACTIVE, h
    assert ("started it fresh" in h["note"]) == no_cache and ("resumed it" in h["note"]) != no_cache
    Draft202012Validator(JobHandle.model_json_schema()).validate(h)
    assert _settle(d)["state"] == "done"


@pytest.mark.cases("ieee118")
def test_m5_a_resume_carries_no_resumed_note():
    inputs = {"case": "ieee118", "ac_top_k": 1, "limit": 2, "edits": [{"op": "load_scale", "area": 1, "factor": 1.0017}]}
    d = _cancelled(inputs)
    out, done = jobs.resume(d, detach=False)
    assert done and "note" not in out["job"]


# ---- M11 (D): a job that failed on its inputs ---------------------------------------------------------------------
@pytest.mark.parametrize("code", ["invalid_input", "not_found"])
def test_m11_a_job_failed_on_its_inputs_offers_its_fix_not_resume(store_at, code):
    err = {"code": code, "message": "atc needs a sink", "fix": "pass --sink <bus>"}
    d = _job(store_at, "failed", error=err)
    h = jobs.handle(jobs.status(d), d)
    assert h["next"] == ["pass --sink <bus>"]
    with pytest.raises(AgentError) as e:
        jobs.resume(d)
    assert e.value.code == code and e.value.fix == "pass --sink <bus>" and "atc needs a sink" in e.value.message
    assert jobs.status(d)["state"] == "failed"  # nothing ran


def test_m11_a_job_that_failed_otherwise_still_offers_resume(store_at):
    d = _job(store_at, "failed", error={"code": "unavailable", "message": "no data yet", "fix": "build it"})
    assert jobs.handle(jobs.status(d), d)["next"] == [f"{C} jobs resume {d.name}"]


# ---- cancel replies -----------------------------------------------------------------------------------------
def test_a_cancel_says_it_was_requested_and_points_at_wait(store_at):
    d = _job(store_at, "running")
    p = subprocess.Popen([sys.executable, "-c", HOLDER, str(d / ".run.lock")], stdout=subprocess.PIPE, text=True)
    try:
        assert p.stdout.readline().strip() == "held"
        h = jobs.cancel(d)
        assert h["state"] == "running" and h["cancel_requested"] is True and (d / "cancel").exists()
        assert h["next"][0] == f"{C} jobs wait {d.name}" and not any(" cancel " in n for n in h["next"])
        Draft202012Validator(JobHandle.model_json_schema()).validate(h)
    finally:
        p.kill()
        p.wait()


@pytest.mark.parametrize("state", ["done", "failed", "cancelled", "lost"])
def test_cancelling_a_finished_job_says_there_is_nothing_to_cancel(store_at, state):
    d = _job(store_at, "running" if state == "lost" else state, files=("result.json",) if state == "done" else ())
    h = jobs.cancel(d)
    assert h["cancel_requested"] is False and h["note"] == f"already {state}: nothing to cancel"
    assert not (d / "cancel").exists()
    Draft202012Validator(JobHandle.model_json_schema()).validate(h)


# ---- final progress -----------------------------------------------------------------------------------------
@pytest.mark.parametrize("state", ["cancelled", "lost", "failed"])
def test_a_job_that_stopped_shows_no_eta(store_at, state):
    d = _job(store_at, "running" if state == "lost" else state, progress={"done": 3, "total": 40, "eta_s": 74.2})
    p = jobs.handle(jobs.status(d), d)["progress"]
    assert "eta_s" not in p and p["done"] == 3


@pytest.mark.cases("ieee118")
@pytest.mark.parametrize("partial", [False, True])
def test_a_runner_writes_its_final_progress(tmp_path, monkeypatch, partial):
    """A SCOPF that converged early read `done` with {done: 2, total: 40} and an ETA; a cancelled one kept its ETA."""
    d = tmp_path / "n1-0123456789ab"
    d.mkdir()
    jobs.write(d, {"id": d.name, "command": "n1", "inputs": {"case": "ieee118"}, "state": "queued", "created": time.time(),
                   "progress": None, "pid": os.getpid(), "error": None})

    def evaluate(op, inp, ctx):
        ctx.progress(2, 40)
        time.sleep(0.05)
        ctx.progress(2, 40)
        if partial:
            (d / "cancel").touch()
        return {"partial": partial}, {"run": "r"}

    monkeypatch.setattr(jobs, "evaluate", evaluate)
    monkeypatch.setattr(jobs, "present", lambda op, frame, inp, meta: {"command": "n1"})
    jobs.execute(d)
    doc = jobs.read(d)
    assert doc["state"] == ("cancelled" if partial else "done") and "eta_s" not in doc["progress"]
    assert (doc["progress"]["done"], doc["progress"]["total"]) == ((2, 40) if partial else (40, 40))


# ---- the wait's fix for a job that did not finish -----------------------------------------------------------
def _wait_error(d) -> AgentError:
    from chatlmp.agent.commands import jobs as CJ

    with pytest.raises(AgentError) as e:
        CJ.run_wait(CJ.WaitIn(id=d.name, timeout_s=0), None)
    assert e.value.code == "cancelled"
    return e.value


@pytest.mark.parametrize("state,files,offers_results", [("running", (), False), ("cancelled", (), False),
                                                        ("cancelled", ("result.json",), True)])
def test_the_wait_offers_results_only_when_there_are_some(store_at, state, files, offers_results):
    d = _job(store_at, state, files=files)
    e = _wait_error(d)
    assert ("jobs results" in e.fix) == offers_results and f"jobs resume {d.name}` runs it again" in e.fix
    if not offers_results:  # what the wait says is what `jobs results` then finds
        with pytest.raises(AgentError):
            jobs.results(d)


def test_the_default_cancelled_fix_promises_no_results():
    fix = default_fix("cancelled")
    assert "has what finished" not in fix and "runs it again" in fix


# ---- `mcp --bogus` --------------------------------------------------------------------------------------------
@pytest.mark.parametrize("args,message", [(["--bogus"], "unrecognized arguments: --bogus"),
                                          (["--max-bytes", "10"], "--max-bytes")])
def test_an_mcp_usage_error_is_a_json_error(env, args, message):
    p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", "mcp", *args], capture_output=True, text=True,
                       env=env, timeout=60, stdin=subprocess.DEVNULL)
    assert p.returncode == 2, (p.stdout, p.stderr)
    err = json.loads(p.stdout)["error"]
    assert err["code"] == "usage" and message in err["message"] and "mcp --help" in err["fix"]
