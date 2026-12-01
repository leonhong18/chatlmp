"""Jobs: runner liveness, ids, interrupted runs and the job directory (docs/agents.md, "Jobs")."""
import json
import os
import signal
import subprocess
import sys
import time

import pytest

from chatlmp.agent import jobs
from chatlmp.agent.errors import AgentError


HOLDER = """
import fcntl, os, sys, time
fd = os.open(sys.argv[1], os.O_RDWR | os.O_CREAT)
fcntl.flock(fd, fcntl.LOCK_EX)
print("held", flush=True)
time.sleep(600)
"""


def _runner(d):
    """A stand-in runner: a process holding the job's run lock, as `jobs.execute` does for the whole run."""
    p = subprocess.Popen([sys.executable, "-c", HOLDER, str(d / ".run.lock")], stdout=subprocess.PIPE, text=True)
    assert p.stdout.readline().strip() == "held"
    return p


def test_a_runner_that_died_is_not_alive_even_before_it_is_reaped(tmp_path):
    """A long-lived MCP server starts detached runners and never waits on them: one killed by SIGKILL or the OOM killer
    stays a zombie, which `kill(pid, 0)` still finds, so its job read `running` forever."""
    p = _runner(tmp_path)
    try:
        assert jobs._alive(tmp_path)
        os.kill(p.pid, signal.SIGKILL)  # a zombie from here: nobody waits on it
        end = time.time() + 30
        while jobs._alive(tmp_path) and time.time() < end:
            time.sleep(0.01)
        assert not jobs._alive(tmp_path)
    finally:
        p.kill()
        p.wait()


def _killed_job(op_name: str, inputs: dict) -> tuple:
    """A lost job whose pid was reused: the job's runner died by SIGKILL without writing its state, and its pid now belongs to another
    live process (this one), with job.json written just now."""
    from chatlmp.agent import store
    from chatlmp.agent.ops import get, validate

    op = get(op_name)
    inp = validate(op, inputs)
    d = store.runs_dir(jobs.case_of(op, inp)) / jobs.job_id(op, inp)
    d.mkdir(parents=True, exist_ok=True)
    p = _runner(d)
    jobs.write(d, {"id": d.name, "command": op.name, "inputs": inp.model_dump(mode="json"), "state": "running",
                   "created": time.time(), "progress": {"done": 1, "total": 9}, "pid": p.pid, "error": None})
    os.kill(p.pid, signal.SIGKILL)
    p.wait()
    doc = jobs.read(d)
    doc["pid"] = os.getpid()  # PID reuse: another process has the dead runner's pid
    jobs.write(d, doc)
    return d, inputs


@pytest.mark.cases("ieee118")
def test_a_killed_runner_whose_pid_is_reused_is_lost_at_once():
    """Liveness used to be `kill(pid, 0)`, so once another process took a dead runner's pid its job read `running`
    forever: re-submit, resume and cancel all waited on it. The run lock is released by the kernel whatever kills the
    runner, so the job reads `lost` at once, with no grace period."""
    d, inputs = _killed_job("n1", {"case": "ieee118", "ac_top_k": 1, "no_cache": True})
    assert jobs.status(d)["state"] == "lost"
    h = jobs.cancel(d)
    assert h["state"] == "lost" and not (d / "cancel").exists()
    out, done = jobs.submit("n1", inputs, wait_s=60)  # re-submit: a new runner, not an await on the dead one
    assert done and out["job"]["state"] == "done"
    assert jobs.status(d)["state"] == "done" and not jobs._alive(d)


@pytest.mark.cases("ieee118")
def test_a_killed_runner_whose_pid_is_reused_resumes():
    d, _ = _killed_job("n1", {"case": "ieee118", "ac_top_k": 2})
    out, done = jobs.resume(d, detach=False)
    assert done and out["job"]["state"] == "done"


@pytest.mark.cases("ieee118")
def test_a_live_runner_holds_its_job_through_the_hand_over(tmp_path, monkeypatch):
    """The submitter takes the run lock before the job reads `queued` and the detached runner inherits it, so there is
    no moment, however slow the runner is to start, when a live job reads `lost`."""
    import threading

    from chatlmp.agent.ops import get, validate

    starting, go = threading.Event(), threading.Event()
    real = jobs.subprocess.Popen

    def slow_start(*a, **k):  # the runner is slow to start: the job must read alive throughout
        assert jobs._alive(d) and jobs.status(d)["state"] == "queued"
        starting.set()
        go.wait(120)
        return real(*a, **k)

    monkeypatch.setattr(jobs.subprocess, "Popen", slow_start)
    op = get("n1")
    inp = validate(op, {"case": "ieee118", "ac_top_k": 1})
    d = tmp_path / "n1-x"
    d.mkdir()
    t = threading.Thread(target=jobs._submit, args=(op, inp, d.name, d, True, None, False))
    t.start()
    assert starting.wait(120), "the submitter never reached the runner's start"
    assert jobs.status(d)["state"] == "queued"
    go.set()
    t.join(120)
    end = time.time() + 120
    while jobs.status(d)["state"] in jobs.ACTIVE and time.time() < end:
        time.sleep(0.2)
    assert jobs.status(d)["state"] == "done"


def test_two_checkers_never_take_each_other_for_the_runner(tmp_path):
    """A checker used to take the run lock exclusively, so a second checker at the same instant saw a runner where
    there was none, and a re-submit then awaited a dead job. A checker's lock is shared: only a runner refuses it."""
    import fcntl

    other = os.open(tmp_path / ".run.lock", os.O_RDWR | os.O_CREAT)
    try:
        fcntl.flock(other, fcntl.LOCK_SH | fcntl.LOCK_NB)  # another checker, mid-check
        assert not jobs._alive(tmp_path)
    finally:
        os.close(other)
    p = _runner(tmp_path)
    try:
        assert jobs._alive(tmp_path)  # the runner's exclusive lock still refuses a checker
    finally:
        p.kill()
        p.wait()


def test_a_job_from_before_the_run_lock_falls_back_to_its_pid(tmp_path):
    """A job directory written before the run lock existed has no `.run.lock`; its runner, if one is still
    going, is judged by its pid as before, rather than read `lost` beside a live runner."""
    d = _job_dir(tmp_path, "running")
    doc = json.loads((d / "job.json").read_text())
    (d / "job.json").write_text(json.dumps({**doc, "pid": os.getpid()}))
    assert jobs.status(d)["state"] == "running"
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    (d / "job.json").write_text(json.dumps({**doc, "pid": p.pid}))
    assert jobs.status(d)["state"] == "lost"


@pytest.mark.cases("ieee118")
def test_a_failed_hand_over_closes_the_run_lock_once(tmp_path, monkeypatch):
    """When naming the runner failed after the submitter closed its copy of the run lock, the error
    handler closed the same descriptor number again. In a threaded server that number may by then be another
    thread's file (another job's run lock): it was closed under it. The error propagates and nothing else closes."""
    from chatlmp.agent.ops import get, validate

    held, closes, victim = [], [], []
    real_hold, real_close = jobs._hold, os.close

    def hold(d):
        held.append(real_hold(d))
        return held[-1]

    def close(fd):
        real_close(fd)
        if held and fd == held[0]:
            closes.append(fd)
            if len(closes) == 1:  # another thread opens a file at once, and gets the freed number
                victim.append(os.open(os.devnull, os.O_RDONLY))

    class P:
        pid = 4242

    def unreadable(d):
        raise RuntimeError("job.json unreadable after the runner started")

    monkeypatch.setattr(jobs, "_hold", hold)
    monkeypatch.setattr(jobs.os, "close", close)
    monkeypatch.setattr(jobs.subprocess, "Popen", lambda *a, **k: P())
    op = get("n1")
    inp = validate(op, {"case": "ieee118", "ac_top_k": 1})
    d = tmp_path / "n1-x"
    d.mkdir()
    monkeypatch.setattr(jobs, "read", unreadable)  # inside the hand-over's `_locked` block
    with pytest.raises(RuntimeError, match="unreadable"):
        jobs._submit(op, inp, d.name, d, detach=True, wait_s=None, restart=False)
    monkeypatch.undo()
    try:
        assert closes == held[:1], f"run lock {held[0]} closed {len(closes)} times"
        os.fstat(victim[0])  # still open: nobody closed it under its owner
    finally:
        for fd in victim:
            os.close(fd)

POOL_OWNER = """
import os, sys
os.environ["CHATLMP_WORKERS"] = "2"
from chatlmp.engine import parallel
p = parallel.pool()
[f.result() for f in [p.submit(os.getpid) for _ in range(8)]]
pids = sorted(getattr(p, "_processes", {}) or {})  # every worker the pool started
open(sys.argv[1], "w").write(" ".join(map(str, pids)))
os.kill(os.getpid(), 9)  # the owner dies without shutting the pool down (SIGKILL, the OOM killer)
"""


def _running(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def test_pool_workers_exit_when_their_owner_dies(tmp_path):
    """Each worker holds both ends of its call-queue pipe, so it never sees EOF: without a watchdog the workers of a
    killed job runner lived on under PID 1 indefinitely."""
    f, err = tmp_path / "pids", tmp_path / "stderr"
    with open(err, "w") as fh:  # files, not pipes: an orphaned worker would hold a pipe open
        subprocess.run([sys.executable, "-c", POOL_OWNER, str(f)], stdin=subprocess.DEVNULL, stdout=fh, stderr=fh,
                       timeout=120)
    pids = [int(x) for x in f.read_text().split()] if f.is_file() else []
    if not pids:
        pytest.skip(f"no process pool here: {err.read_text()[-300:]}")
    end = time.time() + 20
    while time.time() < end and any(map(_running, pids)):
        time.sleep(0.25)
    left = [p for p in pids if _running(p)]
    for p in left:  # never leave them behind, whatever the result
        os.kill(p, signal.SIGKILL)
    assert not left, f"workers still running after their owner died: {left}"


def _job_dir(tmp_path, state, files=()):
    d = tmp_path / "n1-0123456789ab"
    d.mkdir()
    (d / "job.json").write_text(json.dumps({"id": d.name, "command": "n1", "state": state, "created": 0, "updated": 0,
                                            "inputs": {"case": "ieee118"}, "pid": None, "error": None}))
    for f in files:
        (d / f).write_text("{}")
    return d


def test_a_job_interrupted_before_any_result_says_so(tmp_path):
    """Ctrl-C on a foreground job leaves it cancelled with no result: `jobs results` said "build or fetch the data
    first" (unavailable), and the handle offered results it does not have."""
    d = _job_dir(tmp_path, "cancelled")
    h = jobs.handle(jobs.status(d), d)
    assert h["next"] == [f"{jobs.brand.COMMAND} jobs resume {d.name}"]
    with pytest.raises(AgentError) as e:
        jobs.results(d)
    assert e.value.code == "not_found" and "before any result" in e.value.message and "resume" in e.value.fix


@pytest.mark.parametrize("bad", ["../x", "n1-0123456789ab/../../etc", "/etc", "a/b", ""])
def test_a_run_id_is_never_a_path(bad):
    from chatlmp.agent import store

    with pytest.raises(AgentError) as e:
        store.find_run(bad)
    assert e.value.code in ("invalid_input", "not_found")
    assert e.value.code == "invalid_input" or bad == ""


@pytest.mark.cases("ieee118")
def test_the_submitter_never_overwrites_what_its_runner_wrote(tmp_path, monkeypatch):
    """The parent wrote job.json again after starting the runner, so a runner that finished first (a cached job) was
    reset to queued and then read lost."""
    from chatlmp.agent.ops import get, validate

    written = []
    real = jobs.write
    monkeypatch.setattr(jobs, "write", lambda d, doc: written.append(dict(doc)) or real(d, doc))

    class P:
        pid = 4242

    monkeypatch.setattr(jobs.subprocess, "Popen", lambda *a, **k: P())
    op = get("n1")
    inp = validate(op, {"case": "ieee118", "ac_top_k": 1})
    d = tmp_path / "n1-x"
    d.mkdir()
    jobs._submit(op, inp, d.name, d, detach=True, wait_s=None, restart=False)
    assert len(written) == 1


def test_the_serial_pool_note_names_only_the_work_that_ran_serially(ieee118, monkeypatch):
    """In a sandbox the pool's tasks run on a thread of this process, and results say so. The note compared a
    process-wide count, so in the MCP server (a thread per call) another call's tasks tagged an unrelated result,
    and the note was cached with the frame: a later cache hit said `serial` though nothing ran."""
    import threading

    from chatlmp.agent.ops import run_op
    from chatlmp.engine import parallel

    monkeypatch.setattr(parallel, "_POOL", parallel._Serial())
    monkeypatch.setattr(parallel, "FALLBACK", "PermissionError: a test")
    go, stop = threading.Event(), threading.Event()

    def busy():  # another call (an MCP server runs a thread per call) whose pool work runs while the dc solves
        go.set()
        while not stop.is_set():
            run_op("n1", {"case": "ieee118", "no_cache": True})

    t = threading.Thread(target=busy, daemon=True)
    t.start()
    go.wait(5)
    try:
        out = run_op("dc", {"case": "ieee118", "no_cache": True})
    finally:
        stop.set()
        t.join(5)
    assert "pool" not in out["provenance"]
    first = run_op("n1", {"case": "ieee118", "no_cache": True})  # full AC N-1: the pool runs it
    assert first["provenance"]["pool"]["mode"] == "serial"
    again = run_op("n1", {"case": "ieee118"})
    assert again["provenance"]["cached"] and "pool" not in again["provenance"]


def test_an_agent_session_follows_the_session_defaults(ieee118, monkeypatch):
    """A long-lived server kept a session built under the old defaults after a lab re-run changed them, while its
    results were cached under the new run hash."""
    from chatlmp.agent import ops, target

    r = target.resolve({"case": "ieee118"})
    a = target.session_for(r)
    assert target.session_for(r) is a
    monkeypatch.setattr(ops, "approx_key", lambda: {"defaults": "changed by a lab re-run"})
    assert target.session_for(r) is not a


@pytest.mark.cases("ieee118")
def test_an_interrupted_re_run_never_serves_the_previous_runs_frame(monkeypatch):
    """A job that is not a sweep: `--no-cache` kept the finished run's frame.npz, so a re-run interrupted at once was
    answered with the old result under "these are the results so far"."""
    from chatlmp.agent.ops import get

    inputs = {"case": "ieee118", "ac_top_k": 2, "limit": 3}
    first, done = jobs.submit("n1", inputs)
    d = jobs.store.find_run(first["job"]["id"])
    assert done and first["job"]["state"] == "done" and (d / "frame.npz").is_file()

    def interrupted(inp, ctx):
        raise KeyboardInterrupt

    monkeypatch.setattr(get("n1"), "fn", interrupted)
    with pytest.raises(KeyboardInterrupt):
        jobs.submit("n1", {**inputs, "no_cache": True})
    assert jobs.status(d)["state"] == "cancelled" and not (d / "frame.npz").is_file()
    with pytest.raises(AgentError) as e:
        jobs.results(d)
    assert e.value.code == "not_found" and "before any result" in e.value.message
