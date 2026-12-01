"""Runners SIGKILLed at named points and resumed (the core's crash suite, reused through its `agent_procs` harness and
named test-hook points): `pjm.reserves`, `markets.backcast --market pjm`, the new agent write paths' hook points
(`pjm.reserves.day`, `pjm.e2.hour`) and the base's result-store point. A killed job reads lost, never done; `jobs resume`
ends at the uninterrupted result; what the crash left corrupts nothing later."""
from __future__ import annotations

import pandas as pd
import pytest

import core_suite

pytestmark = pytest.mark.hardening
procs = core_suite.load("agent_procs")
Box, audit_store, check_cli, kill, reached = procs.Box, procs.audit_store, procs.check_cli, procs.kill, procs.reached
DAY = "2026-08-04"
RES = ("pjm", "reserves", "--day", DAY, "--days", "3")
E2 = ("markets", "backcast", "--market", "pjm", "--rung", "E2", "--days", "3", "--start", DAY)
RUNNER = "chatlmp.agent.jobs"
# (point, hit, process, command, what)
POINTS = [("pjm.reserves.day", 2, RUNNER, RES, "mid-job: the second day about to be read"),
          ("store.replace.job.json", 1, RUNNER, RES, "the job's first state write, not renamed"),
          ("jobs.result-written", 1, RUNNER, RES, "the result written, its state not recorded"),
          ("jobs.result-written", 1, "chatlmp.agent.cli", RES, "a foreground job: the CLI process is the runner"),
          ("pjm.e2.hour", 27, RUNNER, E2, "mid-back-cast: the first day stored, the second under way")]


def _untimed(doc: dict) -> dict:
    return {k: doc[k] for k in ("days", "days_without_data", "requirement_sets", "cascade") if k in doc} | \
        {k: doc[k] for k in ("rung", "ok", "bars", "scores") if k in doc}


@pytest.fixture(scope="module")
def reference(tmp_path_factory, env):
    box = Box(tmp_path_factory.mktemp("reference"), {**env, "CHATLMP_PJM_RESULTS": str(tmp_path_factory.mktemp("res"))})
    return {"reserves": _untimed(check_cli(box.cli(*RES), {0})), "E2": _untimed(check_cli(box.cli(*E2), {0}))}


def _jid(box) -> str:
    return next(d.name for d in box.run_dirs())


def _key(command) -> str:
    return "E2" if command is E2 else "reserves"


@pytest.mark.parametrize("point,hit,main,command,what", POINTS, ids=[f"{p[0]}-{p[3][0]}-{p[2].rsplit('.', 1)[1]}" for p in POINTS])
def test_a_runner_killed_at_a_point_resumes_to_the_uninterrupted_result(point, hit, main, command, what, tmp_path, env,
                                                                         reference, monkeypatch):
    box = Box(tmp_path / "box", {**env, "CHATLMP_PJM_RESULTS": str(tmp_path / "res")})
    hooks = box.hook({"main": main, "pause": {point: hit}})
    if main == RUNNER:
        jid = check_cli(box.cli(*command, "--detach"), {0})["job"]
        proc = None
    else:
        proc = box.start(*command)
    pid = reached(hooks, point, timeout=240, proc=proc)
    if main != RUNNER:
        jid = _jid(box)
    kill(pid)
    if proc is not None:
        proc.communicate(timeout=30)
    box.unhook()

    status = check_cli(box.cli("jobs", "status", jid), {0})
    assert status["state"] == "lost", f"{what}: the dead runner reads {status['state']}"
    r = box.cli("jobs", "results", jid)
    assert r["code"] == 7 and check_cli(r)["error"]["code"] == "cancelled", r["stdout"][:500]
    audit_store(box, monkeypatch, temp_ok=True)

    done = _untimed(_resume(box, jid))
    assert done == reference[_key(command)], f"{what}: resumed result differs"
    audit_store(box, monkeypatch, temp_ok=True)


def _resume(box, jid: str) -> dict:
    """The recovery an agent has: `jobs resume`, then the job's result."""
    check_cli(box.cli("jobs", "resume", jid), {0})
    assert check_cli(box.cli("jobs", "wait", jid, "--timeout-s", "240"), {0})["state"] == "done"
    return check_cli(box.cli("jobs", "results", jid), {0})


def test_killed_while_writing_a_store_day_no_torn_file_and_a_clean_resume(tmp_path, env, reference, monkeypatch):
    """A kill between the second day's temporary file and its rename (the base's `markets.replace.<file>` point)."""
    res = tmp_path / "res"
    second = "2026-08-05.parquet"
    box = Box(tmp_path / "box", {**env, "CHATLMP_PJM_RESULTS": str(res)})
    hooks = box.hook({"pause": {f"markets.replace.{second}": 1}})
    p = box.start(*E2)
    pid = reached(hooks, f"markets.replace.{second}", timeout=240, proc=p)
    kill(pid)
    p.communicate(timeout=30)
    box.unhook()
    variant = res / "inferred"
    day_one = variant / f"{DAY}.parquet"
    assert day_one.is_file(), "the first day's rows should be stored before the second write"
    pd.read_parquet(day_one)  # whole
    assert not [f for f in variant.glob("*.parquet") if f.name > day_one.name], "a later day's file is torn or present"
    assert _untimed(_resume(box, _jid(box))) == reference["E2"]
    audit_store(box, monkeypatch, temp_ok=True)
