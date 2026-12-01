"""The market's ops under real concurrent processes on one store (the core's tests/test_agent_stress.py method;
docs/hardening.md): MCP servers and CLI processes released together, running the same back-cast from every process,
then reading every op at once. Every CLI printed one JSON document with a documented exit code, every MCP request got
exactly one reply on a clean stream, the store's JSON and Parquet files are whole, and the archive is unchanged.

A waiter on a job another process runs can read `lost` for a job that finished: the core's `jobs.status` reads `job.json` as
running, then finds the run lock free because the runner has just recorded `done` and exited (docs/hardening.md, "Proposed
core changes"). `_settled` accepts that answer only when `jobs status` then reads `done` and `jobs results` loads the result,
so a job that really died still fails here."""
from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd
import pytest

from conftest import PLUGINS, SANDBOX, sandbox_env

sys.path.insert(0, str(Path(__file__).parent / "hardening"))
import core_suites  # noqa: E402
import world  # noqa: E402

pytestmark = pytest.mark.hardening

SERVERS = 2
SAME_E1 = ("markets", "backcast", "--market", "spp", "--rung", "E1", "--days", "2", "--wait-s", "300")
SAME_E2 = ("markets", "backcast", "--market", "spp", "--rung", "E2", "--days", "1", "--wait-s", "300")


def _settled(ap, box, doc: dict) -> dict:
    """`doc`, or for a waiter that read `lost`, the job's own result once its status proves it finished."""
    if doc.get("state") != "lost":
        return doc
    st = ap.check_cli(box.cli("jobs", "status", doc["job"]), {0})
    assert st["state"] == "done", f"job {doc['job']} really is {st['state']}"
    return ap.check_cli(box.cli("jobs", "results", doc["job"]), {0})


@pytest.fixture(scope="module")
def arch():
    return world.build(SANDBOX / "stress-world")


def test_every_op_from_every_process_at_once(tmp_path, arch, monkeypatch):
    ap = core_suites.load("agent_procs")
    env = sandbox_env(CHATLMP_PLUGINS=PLUGINS, CHATLMP_SPP_FILES=str(arch), CHATLMP_DATA=str(tmp_path / "data"))
    box = ap.Box(tmp_path / "box", env)
    box.env["CHATLMP_TEST_HOOKS"] = str(tmp_path / "no-hooks.json")  # a no-op spec, so a delay can be added below
    (tmp_path / "no-hooks.json").write_text('{"dir": "' + str(tmp_path) + '", "delay": {"store.replace.job.json": 0.02}}')
    stamp = ap.Stamp(tmp_path / "stamp")
    cli = [SAME_E1] * 3 + [SAME_E2] * 3 + [
        ("spp", "areas", "--day", "2026-11-09"), ("spp", "dc-ties", "--day", "2026-11-07"),
        ("spp", "curves", "--day", "2026-11-07", "--interval", "0"), ("markets", "decompose", "--market", "spp", "--limit", "3"),
        ("markets", "constraints", "--market", "spp")]
    servers = [box.mcp("--all-tools") for _ in range(SERVERS)]
    try:
        for m in servers:
            m.init()
        waves = []
        for m in servers:
            waves.append([m.call_msg("spp_areas", {"day": "2026-11-09"}),
                          m.call_msg("spp_curves", {"day": "2026-11-07", "interval": "0"}),
                          m.call_msg("spp_dc_ties", {"catalogue": True, "day": "2026-11-07"}),
                          m.call_msg("markets_backcast", {"market": "spp", "rung": "E1", "days": 2, "wait_s": 300}),
                          m.call_msg("markets_backcast", {"market": "spp", "rung": "E2", "days": 1, "wait_s": 300}),
                          m.call_msg("run", {"command": "jobs.list", "input": {}})])
        recs = ap.released(box, cli, then=lambda: [m.send(*w) for m, w in zip(servers, waves)])
        replies = [m.collect([msg["id"] for msg in w], timeout=420) for m, w in zip(servers, waves)]
    finally:
        for m in servers:
            m.close()
    for m in servers:
        m.check_stream()
        assert not ap.TRACEBACK.search(m.stderr()), m.stderr()[-3000:]
    docs = [_settled(ap, box, ap.check_cli(r)) for r in recs]
    assert all("error" not in d or d.get("state") for d in docs), [d for d in docs if "error" in d][:3]

    def mcp_doc(reply: dict) -> dict:
        err = ap.tool_error(reply)
        if err is not None and err["code"] == "cancelled" and "job" in err.get("details", {}):
            return _settled(ap, box, {"state": "lost", "job": err["details"]["job"]})
        assert err is None, err
        return _settled(ap, box, reply["result"]["structuredContent"])

    from_servers = [[mcp_doc(got[msg["id"]]) for msg in w] for w, got in zip(waves, replies)]
    runs = {d["provenance"]["run"] for d in docs[:3]}
    assert len(runs) == 1, f"the same E1 back-cast from three processes was {len(runs)} runs"
    assert {d["job"]["id"] for d in docs[3:6]} == {docs[3]["job"]["id"]}
    from_mcp = {w[3]["provenance"]["run"] for w in from_servers}
    assert from_mcp == runs, "an MCP server computed a different run for the same request"
    box.unhook()
    for p in (tmp_path / "data").rglob("*.parquet"):
        pd.read_parquet(p)  # whole
    ap.audit_store(box, monkeypatch, temp_ok=True)
    assert not stamp.written([arch], inside=[tmp_path]), "the archive changed"
