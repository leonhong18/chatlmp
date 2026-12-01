"""Run identity across processes (docs/agents.md, "Reproducibility and the cache"; docs/testing.md, "The agent hardening
suites"): an agent's calls land in fresh processes, so the same request must be the same run in every one of them.
It extends tests/test_agent_jobs.py and tests/test_agent_store.py, which hold ids and sessions within one process.

The same command in two fresh CLI processes, or a CLI process and an MCP server, gets the same run id and the second
answers from the cache; a snapshot saved in one process opens unchanged in another; and a snapshot of an uploaded
model made through the API opens from the CLI, on the same fingerprint."""
from __future__ import annotations

import json

import pytest

from agent_procs import Box, check_cli, tool_error

pytestmark = [pytest.mark.hardening, pytest.mark.cases("ieee118")]

EDIT = "load_scale area=1 factor=1.05"
SAME = {  # one request, written the ways an agent may write it: each must be the one run
    "dc": [("dc", "--case", "ieee118", "--edit", EDIT, "--limit", "3"),
           ("dc", "--limit", "7", "--edit", "load_scale area=1 factor=1.0500", "--case", "ieee118"),
           ("dc", "--input", json.dumps({"case": "ieee118", "edits": [{"op": "load_scale", "area": 1, "factor": 1.05}]}))],
    "ac": [("ac", "--case", "ieee118", "--edit", EDIT), ("ac", "--case", "ieee118", "--edit", EDIT, "--full")],
    "n1": [("n1", "--case", "ieee118", "--ac-top-k", "2", "--edit", EDIT),
           ("n1", "--case", "ieee118", "--ac-top-k", "2", "--edit", EDIT, "--limit", "1")],
}
TOOL = {"dc": ("dc", {"case": "ieee118", "edits": [EDIT]}), "ac": ("ac", {"case": "ieee118", "edits": [EDIT]}),
        "n1": ("n1", {"case": "ieee118", "ac_top_k": 2, "edits": [EDIT], "wait_s": 120})}


def _run_of(doc: dict) -> tuple:
    return doc["provenance"]["run"], (doc.get("job") or {}).get("id")


@pytest.mark.parametrize("command", sorted(SAME))
def test_the_same_command_in_fresh_processes_is_one_run(command, tmp_path, env):
    box = Box(tmp_path, env)
    first, *again = [check_cli(box.cli(*args), {0}) for args in SAME[command]]
    assert first["provenance"]["cached"] is False
    for doc in again:  # presentation (limit, full) and how the edit is written do not change the run
        assert _run_of(doc) == _run_of(first) and doc["provenance"]["cached"] is True, doc["provenance"]
    m = box.mcp()
    try:
        m.init()
        name, args = TOOL[command]
        reply = m.request("tools/call", {"name": name, "arguments": args}, timeout=300)
    finally:
        m.close()
    assert tool_error(reply) is None
    doc = reply["result"]["structuredContent"]
    assert _run_of(doc) == _run_of(first) and doc["provenance"]["cached"] is True


def test_a_snapshot_saved_in_one_process_opens_unchanged_in_another(tmp_path, env):
    box = Box(tmp_path, env)
    made = check_cli(box.cli("snapshot", "create", "--case", "ieee118", "--edit", EDIT, "--edit",
                             "branch_status branch=7 on=false", "--label", "Ωμέγα: a label kept as written"), {0})
    sid = made["snapshot"]
    stored = json.loads((box.store / "snapshots" / f"{sid}.json").read_text())
    shown = check_cli(box.cli("snapshot", "show", sid), {0})
    assert {k: shown[k] for k in ("id", "case", "edits", "label")} == {k: stored[k] for k in ("id", "case", "edits", "label")}
    m = box.mcp()
    try:
        m.init()
        reply = m.request("tools/call", {"name": "run", "arguments": {"command": "snapshot.show", "input": {"id": sid}}})
    finally:
        m.close()
    assert tool_error(reply) is None and reply["result"]["structuredContent"]["edits"] == stored["edits"]
    solved = check_cli(box.cli("dc", "--snapshot", sid, "--limit", "3"), {0})
    p = solved["provenance"]
    assert p["snapshot"] == p["state"] == sid and p["case"]["fingerprint"] == stored["case_fp"]
    direct = check_cli(box.cli("dc", "--case", "ieee118", "--edit", EDIT, "--edit", "branch_status branch=7 on=false",
                               "--limit", "3"), {0})
    assert direct["provenance"]["state"] == sid and direct["top_loaded"] == solved["top_loaded"]
    run = check_cli(box.cli("runs", "show", sid), {0})
    assert run["same_run"] is True and run["open"]["available"] is True
    assert json.loads((box.store / "snapshots" / f"{sid}.json").read_text()) == stored  # opening it wrote nothing


def test_a_snapshot_of_an_api_upload_opens_from_the_cli_on_the_same_fingerprint(tmp_path, env):
    """The API imports an upload and saves a snapshot of a session on it; a fresh CLI process opens that snapshot on
    the same case fingerprint (not "made on another build of the case"), and solves it to the API process's run."""
    from fastapi.testclient import TestClient

    from chatlmp.agent.ops import run_op
    from chatlmp.api.app import app
    from chatlmp.config import CASES_DIR

    with TestClient(app, base_url="http://127.0.0.1") as c:
        uid = c.post("/api/uploads", json={"title": "identity"}).json()["id"]
        try:
            assert c.put(f"/api/uploads/{uid}/files/case118.m",
                         content=(CASES_DIR / "ieee118" / "case118.m").read_bytes()).status_code == 200
            r = c.post(f"/api/uploads/{uid}/import")
            assert r.status_code == 200, r.text
            cid = r.json()["case"]["id"]
            s = c.post("/api/sessions", json={"case": cid}).json()["network"]["session"]
            assert c.post(f"/api/sessions/{s}/edit?solve=none", json={"op": "load_scale", "area": 1,
                                                                      "factor": 1.05}).status_code == 200
            snap = c.post(f"/api/sessions/{s}/snapshot", json={}).json()
            here = run_op("dc", {"snapshot": snap["snapshot"]})["provenance"]
            box = Box(tmp_path, env)
            rec = box.cli("dc", "--snapshot", snap["snapshot"])
            there = check_cli(rec)["provenance"] if rec["code"] == 0 else {}
            assert rec["code"] == 0, rec["stdout"][:1000]
            assert there["case"]["fingerprint"] == here["case"]["fingerprint"] and there["run"] == here["run"]
        finally:
            c.delete(f"/api/uploads/{uid}")
