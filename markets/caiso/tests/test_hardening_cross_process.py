"""The same `markets.backcast` request from several fresh processes and an MCP server, released together:
one job, one run hash, one run directory and one answer, the same answer a fresh store computes, for E0, E1 and E2.
A run hash that depends on the process (a hash-randomised `repr`, a `set` order) fails here."""
from __future__ import annotations

import pytest

import caiso_world as CW
import hardening_support as H

pytestmark = pytest.mark.hardening

D1 = "2026-10-01"
WINDOW = {"E0": ("--start", D1, "--days", "3"), "E1": ("--start", D1, "--days", "3"), "E2": ("--start", D1, "--days", "1")}


@pytest.fixture(scope="module")
def world():
    return CW.build_archive(H.fresh("cross-world") / "archive", e2=True)


@pytest.mark.parametrize("rung", ["E0", "E1", "E2"])
def test_the_same_request_is_one_job(rung, world, monkeypatch):
    H.core_tests()
    from agent_procs import Box, audit_store, check_cli, released, tool_error

    root = H.fresh(f"cross-{rung}")
    args = ("markets", "backcast", "--market", "caiso", "--rung", rung, *WINDOW[rung])
    box = Box(root / "box", H.environment(world, root / "res"))
    m = box.mcp("--all-tools")
    try:
        m.init()
        msgs = [m.call_msg("markets_backcast", {"market": "caiso", "rung": rung, **dict(zip(("start", "days"), (D1, int(WINDOW[rung][3])))),
                                                "wait_s": 0}) for _ in range(2)]
        recs = released(box, [(*args, "--detach")] * 6, then=lambda: m.send(*msgs))
        mcp = m.collect([x["id"] for x in msgs], 180)
    finally:
        m.close()
    m.check_stream()
    jobs = [H.job_id(check_cli(r, {0})) for r in recs]
    assert len(set(jobs)) == 1, jobs
    for x in msgs:
        assert tool_error(mcp[x["id"]]) is None, mcp[x["id"]]
        assert H.job_id(mcp[x["id"]]["result"]["structuredContent"]) == jobs[0]
    done = check_cli(box.cli("jobs", "wait", jobs[0], "--timeout-s", "300"), {0})
    assert done["state"] == "done", done
    assert len(box.run_dirs()) == 1, box.run_dirs()
    a = check_cli(box.cli("jobs", "results", jobs[0]), {0})
    again = check_cli(box.cli(*args), {0})
    assert H.job_id(again) == jobs[0] and again["provenance"]["cached"] is True
    other = Box(root / "other", H.environment(world, root / "res2"))
    b = check_cli(other.cli(*args), {0})
    assert a["provenance"]["run"] == b["provenance"]["run"]  # the same request hashes the same, whichever process
    assert H.stable(a)["scores"] == H.stable(b)["scores"] and H.stable(a)["days"] == H.stable(b)["days"]
    assert H.stable(a)["bars"] == H.stable(b)["bars"]
    audit_store(box, monkeypatch)
