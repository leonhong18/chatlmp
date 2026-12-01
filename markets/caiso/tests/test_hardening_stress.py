"""The agent store under real concurrent processes with CAISO's ops (the core's `tests/test_agent_stress.py`, its `Box`,
`released`, `Mcp` and `audit_store`): three MCP servers and CLI processes released together; one `markets.backcast` submitted
from many processes, held by the runner at a named point, its status and cancels from every process, cut to `partial`, then
resumed from every process to the uninterrupted result. Every CLI call printed one JSON document with a documented exit
code, every MCP request got one reply on a clean stream, and nothing outside the box was written."""
from __future__ import annotations

import pytest

import caiso_world as CW
import hardening_support as H

pytestmark = pytest.mark.hardening

RUNNER = "chatlmp.agent.jobs"
POINT = "caiso.prices"
JOB = ("markets", "backcast", "--market", "caiso", "--rung", "E1", "--start", "2026-10-01", "--days", "3")
READS = [("caiso", "footprint", "--on", "2026-11-01"), ("caiso", "footprint", "--on", "2026-11-01", "--baa", "PACE"),
         ("caiso", "ghg", "--start", "2026-10-01", "--days", "1", "--detach"), ("caiso", "ir", "--start", "2026-11-01", "--days", "1", "--detach"),
         ("markets", "decompose", "--market", "caiso", "--day", "2026-10-02", "--limit", "2"),
         ("markets", "constraints", "--market", "caiso", "--day", "2026-10-02"),
         ("markets", "losses", "--market", "caiso", "--day", "2026-10-02", "--limit", "2"), ("caiso", "files"),
         ("markets", "params", "--market", "caiso", "--at", "2026-10-01", "--limit", "2"),
         ("jobs", "list"), ("runs", "list")]


def test_mcp_servers_and_cli_processes_on_one_store(monkeypatch):
    H.core_tests()
    from agent_procs import Box, Stamp, audit_store, check_cli, reached, released, tool_error

    root = H.fresh("stress")
    archive = CW.build_archive(root / "archive")
    results = root / "results"
    ref = Box(root / "reference", H.environment(archive, results))
    whole = check_cli(ref.cli(*JOB), {0})
    box = Box(root / "box", H.environment(archive, results))
    box.env["CHATLMP_WORKERS"] = "1"
    hooks = box.hook({"main": RUNNER, "pause": {POINT: 2}})  # the second day: a cancel lands before the third
    stamp = Stamp(root / "stamp")
    servers = [box.mcp("--all-tools") for _ in range(3)]
    try:
        for m in servers:
            m.init()
        wave1 = [[m.call_msg("caiso_footprint", {"on": "2026-11-01"}), m.call_msg("caiso_files", {}),
                  m.call_msg("markets_backcast", {"market": "caiso", "rung": "E1", "start": "2026-10-01", "days": 3, "wait_s": 0}),
                  m.call_msg("caiso_ghg", {"start": "2026-10-01", "days": 1, "wait_s": 0})] for m in servers]
        recs = released(box, [*READS, *([(*JOB, "--detach")] * 5)], then=lambda: [m.send(*w) for m, w in zip(servers, wave1)])
        for m, w in zip(servers, wave1):
            got = m.collect([x["id"] for x in w], 240)
            for x in w:
                assert tool_error(got[x["id"]]) is None, (x["params"], got[x["id"]])
        docs = [check_cli(r) for r in recs]
        assert all(r["code"] == 0 for r in recs), [r["argv"] for r in recs if r["code"]]
        jobs = {H.job_id(d) for d in docs[-5:]}
        assert len(jobs) == 1, jobs
        jid = next(iter(jobs))
        reached(hooks, POINT, timeout=240)
        # 2: status and cancels from every process while the runner holds
        calls = [("jobs", "status", jid), ("jobs", "cancel", jid), ("jobs", "cancel", jid)]
        wave2 = [[m.call_msg("jobs_status", {"id": jid}), m.call_msg("jobs_cancel", {"id": jid})] for m in servers]
        held = released(box, calls, then=lambda: [m.send(*w) for m, w in zip(servers, wave2)])
        for m, w in zip(servers, wave2):
            got = m.collect([x["id"] for x in w], 240)
            assert all(tool_error(got[x["id"]]) is None for x in w), got
        for r in held:
            check_cli(r, {0})
        (hooks / f"{POINT}.go").touch()
        stopped = box.cli("jobs", "wait", jid, "--timeout-s", "240")
        assert stopped["code"] == 7, stopped["stdout"][:800]
        cut = box.cli("jobs", "results", jid)
        doc = check_cli(cut, {0})  # the partial result is kept and says what it is
        assert doc["partial"] is True and doc["days"] == ["2026-10-01", "2026-10-02"], doc
        # 3: resumes from every process
        box.unhook()
        wave3 = [[m.call_msg("run", {"command": "jobs.resume", "input": {"id": jid}})] for m in servers]
        resumed = released(box, [("jobs", "resume", jid)] * 2, then=lambda: [m.send(*w) for m, w in zip(servers, wave3)])
        for m, w in zip(servers, wave3):
            got = m.collect([x["id"] for x in w], 240)
            assert all(tool_error(got[x["id"]]) is None for x in w), got
        for r in resumed:
            check_cli(r, {0})
        assert check_cli(box.cli("jobs", "wait", jid, "--timeout-s", "240"), {0})["state"] == "done"
        final = check_cli(box.cli("jobs", "results", jid), {0})
        assert "partial" not in final or not final["partial"]
        assert final["days"] == whole["days"] and final["scores"] == whole["scores"] and final["bars"] == whole["bars"]
    finally:
        for m in servers:
            m.close()
    for m in servers:
        m.check_stream()
    audit_store(box, monkeypatch)
    assert not stamp.written([H.SANDBOX / "pytest" / "data"], inside=[box.root]), "written outside the box"
    assert not stamp.written(H.outside_roots(), inside=H.outside_prune(box.root)), "written outside the sandbox"
