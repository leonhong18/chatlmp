"""Job runners killed by SIGKILL at named points with CAISO's ops registered, then resumed (the core's
`tests/test_agent_crash.py`, its `Box` and helpers; points of ours: `caiso.prices`, `caiso.e2.hours`, `caiso.ghg.day`,
`caiso.ir.day`). The dead runner reads `lost` at once, resume finishes to the uninterrupted result, and nothing the crash
left corrupts a later call."""
from __future__ import annotations

import pytest

import caiso_world as CW
import hardening_support as H

pytestmark = pytest.mark.hardening

RUNNER = "chatlmp.agent.jobs"
BACKCAST_E1 = ("markets", "backcast", "--market", "caiso", "--rung", "E1", "--start", "2026-10-01", "--days", "3")
BACKCAST_E2 = ("markets", "backcast", "--market", "caiso", "--rung", "E2", "--start", "2026-10-01", "--days", "1")
GHG = ("caiso", "ghg", "--start", "2026-10-01", "--days", "3")
IR = ("caiso", "ir", "--start", "2026-11-01", "--days", "1")
POINTS = [
    ("caiso.prices", 2, BACKCAST_E1, "mid-window: the second day being read"),
    ("jobs.result-written", 1, BACKCAST_E1, "the result written, its state not yet recorded"),
    ("caiso.e2.hours", 1, BACKCAST_E2, "the re-clear's write path, before the day's rows reach the store"),
    ("jobs.result-written", 1, BACKCAST_E2, "the rows stored and the result written, the state not recorded"),
    ("caiso.ghg.day", 2, GHG, "between days"),
    ("jobs.result-written", 1, GHG, "the result written, its state not yet recorded"),
    ("caiso.ir.day", 1, IR, "before its one day"),
]


@pytest.fixture(scope="module")
def world():
    return CW.build_archive(H.fresh("crash-world") / "archive", e2=True)


@pytest.mark.parametrize("point,hit,command,what", POINTS, ids=[f"{p[0]}-{p[2][1]}" for p in POINTS])
def test_a_killed_runner_resumes_to_the_uninterrupted_result(point, hit, command, what, world, monkeypatch):
    H.core_tests()
    from agent_procs import Box, audit_store, check_cli, kill, reached

    root = H.fresh(f"crash-{point}-{command[1]}")
    reference = Box(root / "reference", H.environment(world, root / "res-ref"))
    want = check_cli(reference.cli(*command), {0})
    # the same results folder an interrupted re-clear wrote to; a stale half-written row must not survive
    box = Box(root / "box", H.environment(world, root / "res"))
    hooks = box.hook({"main": RUNNER, "pause": {point: hit}})
    jid = H.job_id(check_cli(box.cli(*command, "--detach"), {0}))
    kill(reached(hooks, point))
    box.unhook()
    st = check_cli(box.cli("jobs", "status", jid), {0})
    assert st["state"] == "lost", f"{what}: reads {st['state']}"
    r = box.cli("jobs", "results", jid)
    assert r["code"] == 7 and check_cli(r)["error"]["code"] == "cancelled", r["stdout"][:500]
    audit_store(box, monkeypatch, temp_ok=True)  # whole files and an index that agrees, mid-crash
    resumed = check_cli(box.cli("jobs", "resume", jid, "--wait-s", "300"), {0})
    assert resumed["job"]["id"] == jid and resumed["job"]["state"] == "done", resumed
    assert "partial" not in resumed or not resumed["partial"]
    got = check_cli(box.cli("jobs", "results", jid), {0})
    for k in ("days", "scores", "bars", "areas", "products"):
        if k in want:
            assert got[k] == want[k], (k, got[k], want[k])
    audit_store(box, monkeypatch, temp_ok=False)
    # nothing left wedges a later call: the same command answers from the finished job
    again = check_cli(box.cli(*command), {0})
    assert H.job_id(again) == jid and again["provenance"]["cached"] is True


@pytest.mark.parametrize("command,point,days", [(GHG, "caiso.ghg.day", ["2026-10-01"]),
                                                (("caiso", "ir", "--start", "2026-11-01", "--days", "2"), "caiso.ir.day", ["2026-11-01"])],
                         ids=["ghg", "ir"])
def test_jobs_cancel_answers_partial(command, point, days, world):
    """A real `jobs cancel` on a held runner: the job reads cancelled and its result is partial, with the days finished."""
    H.core_tests()
    from agent_procs import Box, check_cli, reached

    root = H.fresh(f"cancel-{point}")
    box = Box(root / "box", H.environment(world, root / "res"))
    hooks = box.hook({"main": RUNNER, "pause": {point: 2}})  # the second day has not started
    jid = H.job_id(check_cli(box.cli(*command, "--detach"), {0}))
    reached(hooks, point)
    check_cli(box.cli("jobs", "cancel", jid), {0})
    (hooks / f"{point}.go").touch()
    assert box.cli("jobs", "wait", jid, "--timeout-s", "240")["code"] == 7
    doc = check_cli(box.cli("jobs", "results", jid), {0})
    assert doc["partial"] is True and doc["days"] == days, doc
