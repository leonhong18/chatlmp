"""Job runners killed by SIGKILL at named points, then resumed (docs/testing.md, "The agent hardening suites"; docs/agents.md,
"Jobs"). It extends tests/test_agent_jobs.py, which pins liveness and the job directory, to a runner that dies
mid-sweep, between writing its result and recording the state, and while it updates an index (a sweep's merged
scenario table, job.json itself).

The runner is stopped at the point by the test-only hooks (`chatlmp.agent.testhooks`), so the kill always lands there.
Afterwards: no job reads `done` unless its result is complete; the dead runner is reported dead; resume finishes
exactly the missing work and its result equals an uninterrupted run's; and nothing the crash left (a lock, a temp file,
unmerged parts) wedges or corrupts a later call."""
from __future__ import annotations

import json
import time

import pyarrow.parquet as pq
import pytest

from agent_procs import Box, audit_store, check_cli, in_process, kill, reached

pytestmark = [pytest.mark.hardening, pytest.mark.cases("ieee118")]

N = 24
SPEC = {"name": "crash", "case": "ieee118", "command": "dc", "cache": False,
        "edits": [{"op": "load_scale", "area": 1, "factor": "$f"}], "parameters": {"f": {"range": [0.9, 1.1], "steps": N}},
        "metrics": ["branch.p[0]", "max(bus.va)"], "record": ["branch.p"]}
SWEEP = ("sweep", "run", "--input", json.dumps({"spec": SPEC}))
N1 = ("n1", "--case", "ieee118", "--ac-top-k", "3", "--limit", "5")
RUNNER = "chatlmp.agent.jobs"  # a detached runner (`python -m chatlmp.agent.jobs run <dir>`)
# (where it is killed, the hit at which, the process, the command, what the point is)
POINTS = [
    ("sweep.flushed", 1, RUNNER, SWEEP, "mid-sweep: the first part flushed, scenarios still to solve"),
    ("jobs.result-written", 1, RUNNER, SWEEP, "the result written, its state not yet recorded"),
    ("sweep.consolidating", 1, RUNNER, SWEEP, "the merged scenario table written beside its parts, not yet in place"),
    ("sweep.consolidated", 1, RUNNER, SWEEP, "the merged table in place, its parts not yet removed"),
    ("store.replace.job.json", 1, RUNNER, SWEEP, "job.json's first rewrite by the runner, written but not renamed"),
    ("jobs.result-written", 1, RUNNER, N1, "an N-1 job's result written, its state not yet recorded"),
    ("jobs.result-written", 1, "chatlmp.agent.cli", N1, "a foreground job: the CLI process itself is the runner"),
]


def _rows(call, run: str) -> list:
    """What a sweep found, as an agent reads it (`call`: a CLI call, a process or in this one): every scenario row (its
    timing aside) and each scenario's recorded flows, summed."""
    q = ("select * exclude (ms) from scenarios order by scenario",
         "select scenario, count(*) n, round(sum(value), 6) s from branch_p group by scenario order by scenario")
    return [check_cli(call("sweep", "results", run, "--sql", sql, "--limit", "1000"), {0})["rows"] for sql in q]


TIMING = {"ms", "dc_ms", "ac_ms", "total_ms", "timings", "elapsed_s"}


def _untimed(v):
    if isinstance(v, dict):
        return {k: _untimed(x) for k, x in v.items() if k not in TIMING}
    return [_untimed(x) for x in v] if isinstance(v, list) else v


def _n1(doc: dict) -> dict:
    return _untimed({k: doc[k] for k in ("screened", "ac_confirmed", "with_violations", "worst")})


@pytest.fixture(scope="module")
def reference(tmp_path_factory, env):
    """The uninterrupted runs, each in a store of its own."""
    box = Box(tmp_path_factory.mktemp("reference"), env)
    sweep = check_cli(box.cli(*SWEEP), {0})
    return {"sweep": (sweep, _rows(box.cli, sweep["job"]["id"])), "n1": _n1(check_cli(box.cli(*N1), {0}))}


def _solved(box: Box, jid: str) -> set[int]:
    """The scenarios a resume will skip: those on disk, merged or in parts, that did not fail."""
    d = box.store / "runs" / jid
    done = set()
    for p in [d / "scenarios.parquet", *sorted((d / "parts").glob("scenarios-*.parquet"))]:
        if p.is_file():
            t = pq.read_table(p, columns=["scenario", "status"]).to_pydict()
            done |= {i for i, s in zip(t["scenario"], t["status"]) if s not in ("failed", "cancelled")}
    return done


@pytest.mark.parametrize("point,hit,main,command,what", POINTS, ids=[f"{p[0]}-{p[3][0]}-{p[2].rsplit('.', 1)[1]}"
                                                                      for p in POINTS])
def test_a_runner_killed_at_a_point_resumes_to_the_uninterrupted_result(point, hit, main, command, what, tmp_path, env,
                                                                         reference, monkeypatch, capsys):
    """The runner and the resume are real processes; the reads between them run in this one, on the same store."""
    box = Box(tmp_path / "box", env)
    monkeypatch.setenv("CHATLMP_AGENT_DATA", str(box.store))
    monkeypatch.chdir(box.work)

    def here(*args):
        return in_process(capsys, *args)

    sweep = command is SWEEP
    # mid-sweep: each chunk's take waits a little, so the first periodic flush (every 2 s) comes before the last chunk
    hooks = box.hook({"main": main, "pause": {point: hit}, "delay": {"sweep.took": 0.4} if point == "sweep.flushed" else {}})
    if main == RUNNER:
        h = check_cli(box.cli(*command, "--detach"), {0})
        jid, proc = h["job"], None
    else:  # the foreground CLI runs the job itself
        proc = box.start(*command)
    pid = reached(hooks, point, proc=proc)
    if proc is not None:
        jid = next(d.name for d in box.run_dirs())
    solved = _solved(box, jid) if sweep else set()
    kill(pid)
    if proc is not None:
        proc.communicate(timeout=30)
    box.unhook()

    # the dead runner reads lost at once (its run lock went with it), and nothing reads done: no result is recorded
    st = check_cli(here("jobs", "status", jid), {0})
    assert st["state"] == "lost", f"{what}: the dead runner reads {st['state']}"
    r = here("jobs", "results", jid)
    assert r["code"] == 7 and check_cli(r)["error"]["code"] == "cancelled", r["stdout"][:500]  # no result, as wait says
    assert check_cli(here("jobs", "wait", jid, "--timeout-s", "0"))["error"]["code"] == "cancelled"
    audit_store(box, monkeypatch, temp_ok=True)  # whole files and an index that agrees, mid-crash
    if sweep:  # a dead sweep's partial tables read cleanly: each scenario once (a sweep killed before it began: none)
        show = check_cli(here("runs", "show", jid, "--limit", "1000"), {0}).get("sweep") or {}
        listed = [s["scenario"] for s in show.get("scenarios", [])]
        assert len(listed) == len(set(listed)) == show.get("scenarios_done", 0) == len(solved), show

    # resume finishes exactly the missing work, to the uninterrupted result
    out = check_cli(box.cli("jobs", "resume", jid, "--wait-s", "300"), {0})
    assert out["job"]["id"] == jid and out["job"]["state"] == "done"
    if sweep:
        ref, rows = reference["sweep"]
        assert out["resumed"] == len(solved) and out["done"] == out["ok"] == N and out["partial"] is False
        assert _rows(here, jid) == rows
        assert not (box.store / "runs" / jid / "parts").exists(), "parts left beside the merged tables"
    else:
        assert _n1(out) == reference["n1"]

    # nothing the crash left wedges or corrupts a later call: the same command answers from the finished job
    again = check_cli(box.cli(*command), {0})
    assert again["job"]["id"] == jid and again["provenance"]["cached"] is True
    check_cli(here("jobs", "list"), {0})
    check_cli(here("runs", "show", jid), {0})
    audit_store(box, monkeypatch, temp_ok=point == "store.replace.job.json")  # a rename that never ran: its temp


def test_a_killed_runner_reads_lost_at_once(tmp_path, env):
    """The runner died right after its last write of job.json: it is dead from that moment, so it reads `lost` at
    once, not after a grace period (nor never, should its pid be reused)."""
    from chatlmp.agent import jobs, store

    box = Box(tmp_path / "box", env)
    hooks = box.hook({"main": RUNNER, "pause": {"jobs.result-written": 1}})
    jid = check_cli(box.cli(*N1, "--detach"), {0})["job"]
    kill(reached(hooks, "jobs.result-written"))
    d = box.store / "runs" / jid
    doc = jobs.read(d)
    doc["updated"] = time.time()  # as if the kill came the moment after the runner's last write
    store.atomic_write(d / "job.json", json.dumps(doc))
    assert jobs.status(d)["state"] == "lost"


@pytest.mark.parametrize("state", ["lost", "failed"])
def test_a_dead_or_failed_jobs_results_exit_as_its_wait_does(state, tmp_path, monkeypatch, capsys):
    """`jobs results` said not_found (3, "no such case, snapshot, element, run or date") for a job whose
    runner died, where `jobs wait` says cancelled (7, "the job was cancelled or its process died"), and the job's
    own error for a failed one."""
    monkeypatch.setenv("CHATLMP_AGENT_DATA", str(tmp_path))
    d = tmp_path / "runs" / "n1-0123456789ab"
    d.mkdir(parents=True)
    err = {"code": "invalid_input", "message": "a failure", "fix": "a fix"}
    (d / "job.json").write_text(json.dumps({  # no runner: `running` reads lost
        "id": d.name, "command": "n1", "state": "running" if state == "lost" else "failed", "created": 0, "updated": 0,
        "inputs": {"case": "ieee118"}, "pid": None, "error": err if state == "failed" else None}))
    codes = []
    for args in (("jobs", "wait", d.name, "--timeout-s", "0"), ("jobs", "results", d.name)):
        rec = in_process(capsys, *args)
        codes.append((rec["code"], check_cli(rec)["error"]["code"]))
    assert codes[0] == codes[1] == ((7, "cancelled") if state == "lost" else (2, "invalid_input")), codes
