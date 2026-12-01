"""The agent store under real concurrent processes: several MCP servers and CLI processes, released together, on one
store (docs/testing.md, "The agent hardening suites"). It extends tests/test_agent_store.py, whose threads and two
appenders pin the store's primitives, to the whole path an agent drives: edits, snapshots, solves, a sweep submitted
from five processes at once, then cancelled from several while it runs and resumed from several, and job status
throughout.

Afterwards: every edit that was applied is in the edits file exactly once; every JSON file in the store parses and the
runs index lists exactly its run folders and snapshots; every CLI call printed one JSON document with a documented exit
code, and every MCP request got exactly one reply on a stream that carried nothing else; and nothing outside the box
was written. The writes the calls race on are widened by the test-only delay hooks, so a lost update is not left to
luck, and the sweep's runner waits at a test-only pause as its last scenario starts, so the cancel always meets a
running sweep and cuts that scenario short."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from agent_procs import REPO, TRACEBACK, Box, Stamp, audit_store, check_cli, reached, released, tool_error

pytestmark = [pytest.mark.hardening, pytest.mark.cases("ieee118")]

SERVERS, APPENDS, CLI_APPENDS, SCENARIOS = 3, 6, 4, 24
SHARED = "load_scale area=1 factor=1.5"  # the same snapshot and the same solve from every process
# an N-1 per scenario (a command a cancel can cut short), solved in order by the runner itself (one worker)
SPEC = {"name": "stress", "case": "ieee118", "command": "n1", "cache": False, "inputs": {"ac_top_k": 2},
        "edits": [{"op": "load_scale", "area": 1, "factor": "$f"}],
        "parameters": {"f": {"range": [0.9, 1.1], "steps": SCENARIOS}}, "metrics": ["n1.ac_confirmed"]}
# every racing write waits before it lands, so two read-modify-writes that are not serialised lose one
DELAYS = {"store.replace.plan.json": 0.03, "store.replace.job.json": 0.01, "store.replace.sweep.json": 0.01}
# the runner waits as its last scenario starts: the cancel lands inside it, with nothing left to skip, so that one
# scenario is cut short (counted as solved, it would make the sweep read done)
PAUSE = "sweep.scenario"


def _ids():
    """What the calls will name, computed here as every process computes it: the shared snapshot's id and the sweep's
    job id."""
    from chatlmp.agent import jobs
    from chatlmp.agent.ops import get, validate
    from chatlmp.agent.target import parse_edit, resolve

    sid = resolve({"case": "ieee118", "edits": [parse_edit(SHARED)]}).snapshot_id
    op = get("sweep.run")
    return sid, jobs.job_id(op, validate(op, {"spec": SPEC}))


def _mcp_wave(m, s: int, sid: str) -> list[dict]:
    msgs = [m.call_msg("edit", {"command": ["add", "load", f"name=m{s}-{i}", "bus=1", "pd=1"], "edits_file": "plan.json"})
            for i in range(APPENDS)]
    msgs += [m.call_msg("edit", {"command": ["list"], "edits_file": "plan.json"}),
             m.call_msg("snapshot_create", {"case": "ieee118", "edits": [SHARED]}),
             m.call_msg("snapshot_create", {"case": "ieee118", "edits": [f"load_scale area=1 factor={1.01 + s / 100}"]}),
             m.call_msg("run", {"command": "snapshot.show", "input": {"id": sid}}),
             m.call_msg("dc", {"case": "ieee118", "edits": [SHARED], "limit": 1}),
             m.call_msg("dc", {"case": "ieee118", "edits": [f"load_scale area=1 factor={1.2 + s / 100}"], "limit": 1}),
             m.call_msg("sweep_run", {"spec": SPEC, "wait_s": 0}),
             m.call_msg("run", {"command": "runs.list", "input": {"limit": 1000}}),
             m.call_msg("run", {"command": "snapshot.list", "input": {}}),
             m.call_msg("run", {"command": "jobs.list", "input": {}})]
    return msgs


def _cli_wave(box: Box, sid: str) -> list[tuple[str, ...]]:
    plan = str(box.work / "plan.json")
    spec = json.dumps({"spec": SPEC})
    calls = [("edit", "add", "load", f"name=c{k}", "bus=1", "pd=1", "--edits-file", plan) for k in range(CLI_APPENDS)]
    calls += [("edit", "list", "--edits-file", plan)] * 2
    calls += [("snapshot", "create", "--case", "ieee118", "--edit", SHARED), ("snapshot", "show", sid),
              ("dc", "--case", "ieee118", "--edit", SHARED, "--limit", "1"),
              ("sweep", "run", "--input", spec, "--detach"), ("sweep", "run", "--input", spec, "--detach"),
              ("runs", "list", "--limit", "1000")]
    return calls


def _wave(box: Box, servers, cli: list[tuple[str, ...]], mcp) -> tuple[list[dict], list[dict], list[dict]]:
    """CLI processes and each server's calls (`mcp(server, s)`), released together: the CLI documents, and each
    server's messages and replies."""
    waves = [mcp(m, s) for s, m in enumerate(servers)]
    recs = released(box, cli, then=lambda: [m.send(*w) for m, w in zip(servers, waves)])
    replies = [m.collect([msg["id"] for msg in wave]) for m, wave in zip(servers, waves)]
    docs = [check_cli(r) for r in recs]
    for wave, got in zip(waves, replies):
        errs = [(msg["params"], tool_error(got[msg["id"]])) for msg in wave]
        assert not [e for e in errs if e[1] and e[1]["code"] == "internal"], errs
    return list(zip(recs, docs)), waves, replies


def _structured(waves, replies, name: str) -> list[dict]:
    """Every server's results for the tool `name`, each of which must have succeeded."""
    out = []
    for wave, got in zip(waves, replies):
        for msg in wave:
            if msg["params"]["name"] == name:
                assert tool_error(got[msg["id"]]) is None, (msg["params"], tool_error(got[msg["id"]]))
                out.append(got[msg["id"]]["result"]["structuredContent"])
    return out


def test_mcp_servers_and_cli_processes_on_one_store(tmp_path, env, monkeypatch):
    sid, sweep = _ids()
    warm = Box(tmp_path / "warm", env)  # what a first call may cache under the data directory, before the stamp
    check_cli(warm.cli("dc", "--case", "ieee118", "--edit", SHARED, "--limit", "1"), {0})
    check_cli(warm.cli("snapshot", "create", "--case", "ieee118", "--edit", SHARED), {0})
    box = Box(tmp_path / "box", env)
    box.env["CHATLMP_WORKERS"] = "1"  # the runner solves the scenarios itself, so its pause lands in the last one
    hooks = box.hook({"delay": DELAYS, "pause": {PAUSE: SCENARIOS}})
    stamp = Stamp(tmp_path / "stamp")
    servers = [box.mcp() for _ in range(SERVERS)]
    try:
        for m in servers:  # a server's own first calls are tests/test_agent_mcp_load.py's
            m.init()
            assert tool_error(m.request("tools/call", {"name": "dc", "arguments": {"case": "ieee118", "limit": 1}})) is None
        # 1: edits, snapshots, solves and the sweep's submissions, all at once
        first, waves, replies = _wave(box, servers, _cli_wave(box, sid), lambda m, s: _mcp_wave(m, s, sid))
        # 2: once its runner holds at the last scenario, status and cancels from every process (the submissions'
        # replies have all arrived: the job exists for each of them)
        reached(hooks, PAUSE, timeout=300)
        cli = [("jobs", "status", sweep), ("jobs", "cancel", sweep), ("jobs", "cancel", sweep), ("sweep", "cancel", sweep)]
        held, held_waves, held_replies = _wave(box, servers, cli, lambda m, s: [
            m.call_msg("jobs_status", {"id": sweep}), m.call_msg("jobs_cancel", {"id": sweep})])
        (hooks / f"{PAUSE}.go").touch()
        stopped = box.cli("jobs", "wait", sweep, "--timeout-s", "300")
        cut = check_cli(box.cli("jobs", "results", sweep, "--limit", "1"), {0})
        # 3: resumes from every process at once
        cli = [("jobs", "resume", sweep), ("jobs", "resume", sweep)]
        resumed, res_waves, res_replies = _wave(
            box, servers, cli, lambda m, s: [m.call_msg("run", {"command": "jobs.resume", "input": {"id": sweep}})])
        check_cli(box.cli("jobs", "wait", sweep, "--timeout-s", "300"), {0})
        result = check_cli(box.cli("jobs", "results", sweep, "--limit", "1"), {0})
    finally:
        (hooks / f"{PAUSE}.go").touch()  # a runner that reaches the pause after a failure goes straight on
        for m in servers:
            m.close()
    box.unhook()

    # every CLI call kept the contract (checked in each wave); every MCP request got one reply, and nothing else
    for m in servers:
        m.check_stream()
        assert not TRACEBACK.search(m.stderr()), m.stderr()[-3000:]  # warnings may go there; a crash never

    # every edit that was applied is in the history exactly once, and only those
    names = [op["name"] for op in json.loads((box.work / "plan.json").read_text())]
    applied = [f"m{s}-{i}" for s in range(SERVERS) for i in range(APPENDS)] + [f"c{k}" for k in range(CLI_APPENDS)]
    edit_errors = [tool_error(g[msg["id"]]) for wave, g in zip(waves, replies) for msg in wave
                   if msg["params"]["name"] == "edit" and msg["params"]["arguments"]["command"][0] == "add"]
    edit_errors = [e for e in edit_errors if e] + [d for r, d in first if r["argv"][1:3] == ["edit", "add"] and r["code"]]
    assert not edit_errors, edit_errors
    assert sorted(names) == sorted(applied), (len(names), len(applied))
    lists = [d for r, d in first if r["argv"][1:3] == ["edit", "list"] and r["code"] == 0]
    lists += [g[msg["id"]]["result"]["structuredContent"] for wave, g in zip(waves, replies) for msg in wave
              if msg["params"]["name"] == "edit" and msg["params"]["arguments"]["command"] == ["list"]
              and not g[msg["id"]]["result"]["isError"]]
    for d in lists:  # a list read while the appends landed saw a whole file, never a torn one (or none yet: exit 3)
        seen = [e["op"]["name"] for e in d["edits"]]
        assert len(seen) == len(set(seen)) and set(seen) <= set(applied)

    # one snapshot for the shared edits, whoever saved it; a show saw it whole or not yet
    shared = [d for r, d in first if r["argv"][1:3] == ["snapshot", "create"]]
    shared += [d for d in _structured(waves, replies, "snapshot_create") if d["edits"] == shared[0]["edits"]]
    assert {d["snapshot"] for d in shared} == {sid} and len(shared) == 1 + SERVERS
    stored = json.loads((box.store / "snapshots" / f"{sid}.json").read_text())
    assert stored["edits"] == shared[0]["edits"]
    for r, d in first:
        if r["argv"][1:3] == ["snapshot", "show"]:
            assert (r["code"] == 3 and d["error"]["code"] == "not_found") or d["edits"] == stored["edits"], d

    # the same solve is the same run from every process
    runs = {d["provenance"]["run"] for r, d in first if r["argv"][1] == "dc"}
    runs |= {d["provenance"]["run"] for d in _structured(waves, replies, "dc") if d["provenance"]["state"] == sid}
    assert len(runs) == 1

    # the sweep, submitted from five processes, is one job
    subs = [d for r, d in first if r["argv"][1:3] == ["sweep", "run"]] + _structured(waves, replies, "sweep_run")
    assert len(subs) == 2 + SERVERS and {d["job"] for d in subs} == {sweep}, subs
    # every status and cancel met it running, and the cancel cut its last scenario short: the job reads cancelled
    # and its results are partial, that scenario counted under cancelled, never as solved
    met = [d for _, d in held] + _structured(held_waves, held_replies, "jobs_status")
    met += _structured(held_waves, held_replies, "jobs_cancel")
    assert len(met) == 4 + 2 * SERVERS and {(d["job"], d["state"]) for d in met} == {(sweep, "running")}, met
    assert stopped["code"] == 7 and check_cli(stopped)["error"]["code"] == "cancelled", stopped["stdout"][:1000]
    assert cut["job"]["state"] == "cancelled" and cut["partial"] is True
    assert (cut["done"], cut["ok"], cut["cancelled"]) == (SCENARIOS - 1, SCENARIOS - 1, 1), cut
    # every resume named the job; the run they started solved only the scenario the cancel cut short, and finished
    # whole
    for d in [d for _, d in resumed] + _structured(res_waves, res_replies, "run"):
        assert d.get("job") == sweep or d["job"]["id"] == sweep, d
    assert result["job"]["id"] == sweep and result["job"]["state"] == "done" and result["partial"] is False
    assert result["resumed"] == SCENARIOS - 1 and result["cancelled"] == 0
    assert result["done"] == result["ok"] == result["scenarios"] == SCENARIOS
    assert [d.name for d in box.run_dirs()] == [sweep]

    audit_store(box, monkeypatch)
    leaked = stamp.written([tmp_path, Path(env["CHATLMP_DATA"]), REPO], inside=[box.root])
    assert not leaked, leaked[:20]
