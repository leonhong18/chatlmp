"""PJM's ops under real concurrency (the core's "agent hardening suites", docs/testing.md; `agent_procs` reused
unchanged): three MCP servers and CLI processes released together on one store, with one `pjm.reserves` job submitted
from several; then with its runner held at a named point, status and cancels from every process, the resume finishing
the job. Afterwards every JSON file in the store parses, every CLI call printed one JSON document with a documented
exit code, every MCP request got one reply on a clean stream, and nothing outside the box was written.

The core's own stress suite is built on IEEE 118 and the edit/snapshot/sweep ops, which this package does not have:
it could not be reused unchanged, only its harness (AGENTS.md "Hardening")."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

import core_suite

pytestmark = pytest.mark.hardening
procs = core_suite.load("agent_procs")
Box, Stamp, check_cli, reached, released, audit_store, tool_error = (procs.Box, procs.Stamp, procs.check_cli, procs.reached,
                                                                     procs.released, procs.audit_store, procs.tool_error)
SERVERS = 3
DAY = "2026-08-04"
RES = {"day": DAY, "days": 3}
RES_ARGS = ("pjm", "reserves", "--day", DAY, "--days", "3")
HOLD = "pjm.reserves.day"


def _cli_wave():
    calls = [("pjm", "contingency-graph", "--limit", "5"), ("pjm", "contingency-graph", "--station", "ALDERTON"),
             ("markets", "constraints", "--market", "pjm", "--day", DAY, "--limit", "3"),
             ("markets", "losses", "--market", "pjm", "--day", DAY, "--limit", "2"), ("markets", "list", "--market", "pjm")]
    calls += [(*RES_ARGS, "--detach")] * 4
    calls += [("markets", "params", "--market", "pjm", "--prefix", "reserve.", "--limit", "2")]
    return calls


def _mcp_wave(m, s: int):
    return [m.call_msg("pjm_contingency_graph", {"limit": 3}), m.call_msg("markets_list", {"market": "pjm"}),
            m.call_msg("pjm_reserves", {**RES, "wait_s": 0}), m.call_msg("markets_decompose", {"market": "pjm", "day": DAY, "limit": 2}),
            m.call_msg("markets_constraints", {"market": "pjm", "day": DAY, "limit": 2}), m.call_msg("run", {"command": "jobs.list", "input": {}})]


def _job_id(env, box) -> str:
    return check_cli(box.cli(*RES_ARGS, "--detach"), {0})["job"]


def test_mcp_servers_and_cli_processes_on_one_store(tmp_path, env, monkeypatch):
    box = Box(tmp_path / "box", env)
    hooks = box.hook({"delay": {"store.replace.job.json": 0.02}, "pause": {HOLD: 3}, "main": "chatlmp.agent.jobs"})
    stamp = Stamp(tmp_path / "stamp")
    servers = [box.mcp() for _ in range(SERVERS)]
    try:
        for m in servers:
            m.init()
        waves = [_mcp_wave(m, s) for s, m in enumerate(servers)]
        recs = released(box, _cli_wave(), then=lambda: [m.send(*w) for m, w in zip(servers, waves)])
        docs = [check_cli(r) for r in recs]
        replies = [m.collect([msg["id"] for msg in wave]) for m, wave in zip(servers, waves)]
        for wave, got in zip(waves, replies):
            errs = [(msg["params"], tool_error(got[msg["id"]])) for msg in wave]
            assert not [e for e in errs if e[1]], errs
        job_ids = {d["job"] for d in docs if d.get("command") == "pjm.reserves" and "job" in d}
        assert len(job_ids) == 1, job_ids  # the same request from four CLI processes is one job
        jid = job_ids.pop()
        assert [d.name for d in box.run_dirs()] == [jid], "the same request made more than one job"

        # the runner holds at the third day: status and cancels from every process meet it running
        pid = reached(hooks, HOLD, timeout=120)
        assert check_cli(box.cli("jobs", "status", jid), {0})["state"] == "running"
        cancels = released(box, [("jobs", "cancel", jid)] * 3 + [("jobs", "status", jid)])
        for r in cancels:
            check_cli(r)
        (hooks / f"{HOLD}.go").write_text("go")  # the cancel is recorded: let the runner reach its next check
        assert check_cli(box.cli("jobs", "wait", jid, "--timeout-s", "120"), {0, 7})
        partial = check_cli(box.cli("jobs", "results", jid), {0, 7})
        if partial.get("error"):
            assert partial["error"]["code"] == "cancelled"
        else:
            assert partial["partial"] is True and len(partial["days"]) == 2

        # a resume from several processes finishes the work and the job reads done
        resumes = released(box, [("jobs", "resume", jid)] * 3)
        for r in resumes:
            check_cli(r)
        box.unhook()
        assert check_cli(box.cli("jobs", "wait", jid, "--timeout-s", "120"), {0})["state"] == "done"
        whole = check_cli(box.cli("jobs", "results", jid), {0})
        assert whole["days"] == [DAY, "2026-08-05", "2026-08-06"] and not whole.get("partial")
    finally:
        for m in servers:
            m.close()
    for m in servers:
        m.check_stream()
    audit_store(box, monkeypatch)
    leaked = stamp.written([tmp_path, Path(env["CHATLMP_PJM_ARCHIVE"])], inside=[box.root])
    assert not leaked, leaked[:20]
