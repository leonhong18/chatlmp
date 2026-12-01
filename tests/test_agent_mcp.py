"""The MCP server over real pipes: handshake, tool list, round trips, errors, jobs, bounding and the upload seal."""
from __future__ import annotations

import json
import queue
import subprocess
import sys
import threading
import time

import pytest

from chatlmp import brand
from chatlmp.testing.cases import have as _have


class Client:
    """A line-delimited JSON-RPC client on a server subprocess."""

    def __init__(self, env: dict, *args: str, argv: list[str] | None = None):
        self.p = subprocess.Popen(argv or [sys.executable, "-m", "chatlmp.agent.mcp", *args], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env)
        self.lines: queue.Queue = queue.Queue()
        self.next_id = 0
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for line in self.p.stdout:
            self.lines.put(line)

    def send(self, msg: dict) -> None:
        self.p.stdin.write((json.dumps(msg) + "\n").encode())
        self.p.stdin.flush()

    def request(self, method: str, params: dict | None = None, timeout: float = 120) -> dict:
        self.next_id += 1
        rid = self.next_id
        self.send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}})
        return self.wait(rid, timeout)

    def wait(self, rid, timeout: float) -> dict:
        end = time.time() + timeout
        while True:
            try:
                line = self.lines.get(timeout=max(0.01, end - time.time()))
            except queue.Empty:
                raise TimeoutError(f"no reply to request {rid} within {timeout} s") from None
            msg = json.loads(line)  # every stdout line must be one JSON message
            assert msg["jsonrpc"] == "2.0"
            if msg.get("id") == rid:
                return msg

    def call(self, name: str, arguments: dict, timeout: float = 120) -> dict:
        msg = self.request("tools/call", {"name": name, "arguments": arguments}, timeout)
        assert "result" in msg, msg
        return msg["result"]

    def close(self):
        self.p.stdin.close()
        try:
            self.p.wait(30)
        except subprocess.TimeoutExpired:
            self.p.kill()


@pytest.fixture(scope="module")
def mcp(env):
    c = Client(env)
    yield c
    c.close()


def test_initialize_and_notifications(mcp):
    r = mcp.request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                   "clientInfo": {"name": "pytest", "version": "0"}})["result"]
    assert r["protocolVersion"] == "2025-06-18"
    assert r["serverInfo"]["name"] == brand.MCP_SERVER
    assert "tools" in r["capabilities"]
    assert "jobs_status" in r["instructions"]
    mcp.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
    # a notification gets no reply: the next line on stdout is the ping's
    nid = mcp.next_id + 1
    mcp.send({"jsonrpc": "2.0", "id": nid, "method": "ping"})
    mcp.next_id = nid
    assert json.loads(mcp.lines.get(timeout=10)) == {"jsonrpc": "2.0", "id": nid, "result": {}}


def test_older_protocol_and_unknown_method(mcp):
    r = mcp.request("initialize", {"protocolVersion": "2024-11-05"})["result"]
    assert r["protocolVersion"] == "2024-11-05"
    assert mcp.request("initialize", {"protocolVersion": "1999-01-01"})["result"]["protocolVersion"] == "2025-06-18"
    assert mcp.request("resources/list")["error"]["code"] == -32601


def test_tools_list(env):
    c = Client(env, "--all-tools")
    try:
        tools = {t["name"]: t for t in c.request("tools/list")["result"]["tools"]}
    finally:
        c.close()
    for name in ("dc", "ac", "opf", "scopf", "n1", "ptdf", "lodf", "otdf", "cases_list", "cases_show", "snapshot_create",
                 "schema", "jobs_status", "jobs_results"):
        assert name in tools, name
        t = tools[name]
        assert t["inputSchema"]["type"] == "object"
        assert t["outputSchema"]["type"] == "object"
        assert t["description"]
    assert "cases_import" not in tools  # not exposed over MCP
    assert "wait_s" in tools["n1"]["inputSchema"]["properties"]
    assert {"contingencies", "reserves", "reference", "monitor_min_kv"} <= set(tools["scopf"]["inputSchema"]["properties"])
    assert "jobs_status" in tools["n1"]["description"]
    assert tools["dc"]["outputSchema"]["required"] == ["command", "schema_version"]


@pytest.mark.skipif(not _have("ieee118"), reason="ieee118 not available")
def test_dc_round_trip(mcp):
    r = mcp.call("dc", {"case": "ieee118", "limit": 2})
    assert r["isError"] is False
    out = r["structuredContent"]
    assert out["command"] == "dc"
    assert len(out["top_loaded"]) == 2
    assert out["provenance"]["case"]["id"] == "ieee118"
    assert json.loads(r["content"][0]["text"]) == out


def test_errors(mcp):
    r = mcp.call("dc", {"case": "ieee118", "limit": 0})
    assert r["isError"] is True and "structuredContent" not in r
    err = json.loads(r["content"][0]["text"])["error"]
    assert err["code"] == "invalid_input" and "limit" in err["message"]
    msg = mcp.request("tools/call", {"name": "no_such_tool", "arguments": {}})
    assert msg["error"]["code"] == -32602 and "dc" in msg["error"]["message"]
    mcp.send({"jsonrpc": "2.0", "id": "x"})  # no method
    assert mcp.wait("x", 10)["error"]["code"] == -32600


def test_parse_error(mcp):
    mcp.p.stdin.write(b"{not json\n")
    mcp.p.stdin.flush()
    msg = json.loads(mcp.lines.get(timeout=10))
    assert msg["id"] is None and msg["error"]["code"] == -32700


def test_uploads_refused(mcp):
    # refused before any load: the upload does not exist, so loading it would be not_found
    r = mcp.call("dc", {"case": "upload-abcdef12"})
    assert r["isError"] is True
    err = json.loads(r["content"][0]["text"])["error"]
    assert err["code"] == "refused" and "--allow-uploads" in err["fix"]
    r = mcp.call("cases_show", {"id": "upload-abcdef12"})
    assert json.loads(r["content"][0]["text"])["error"]["code"] == "refused"


def test_sealed_arguments():
    from chatlmp.agent.mcp import sealed

    assert sealed({"case": "upload-abcdef12"})
    assert sealed({"spec": {"case": "upload-abcdef12", "command": "dc"}})
    assert sealed({"id": "upload-abcdef12"})
    assert sealed({"case": "ieee118", "edits": []}) is None
    # an inline JSON or YAML spec is read like a file (it used to pass unchecked)
    assert sealed({"spec": '{"case": "upload-abcdef12", "command": "dc"}'})
    assert sealed({"spec": "case: upload-abcdef12\ncommand: dc\n"})
    assert sealed({"spec": '{"case": "ieee118", "command": "dc"}'}) is None


def test_redact():
    from chatlmp.agent.errors import AgentError
    from chatlmp.agent.mcp import HIDDEN, redact

    out = redact("cases.list", {"cases": [{"id": "upload-abcdef12", "title": "SSWG", "description": "x", "uploaded": True},
                                          {"id": "ieee118", "title": "IEEE 118", "description": "y", "uploaded": False}]})
    assert out["cases"][0]["title"] == out["cases"][0]["description"] == HIDDEN
    assert out["cases"][1]["title"] == "IEEE 118"
    out = redact("sweep.list", {"sweeps": [{"run": "sw-1", "case": "upload-abcdef12"}, {"run": "sw-2", "case": "ieee118"}]})
    assert [r["run"] for r in out["sweeps"]] == ["sw-2"]
    with pytest.raises(AgentError) as e:
        redact("jobs.results", {"command": "n1", "provenance": {"case": {"id": "upload-abcdef12"}}})
    assert e.value.code == "refused"


@pytest.mark.skipif(not _have("texas2k"), reason="texas2k not available")
def test_waiting_tool_does_not_block(mcp):
    mcp.next_id += 2
    slow, ping = mcp.next_id - 1, mcp.next_id
    mcp.send({"jsonrpc": "2.0", "id": slow, "method": "tools/call",
              "params": {"name": "n1", "arguments": {"case": "texas2k", "ac_top_k": 30, "wait_s": 60}}})
    mcp.send({"jsonrpc": "2.0", "id": ping, "method": "ping"})
    first = json.loads(mcp.lines.get(timeout=30))
    assert first["id"] == ping
    r = mcp.wait(slow, 180)["result"]
    assert r["isError"] is False and r["structuredContent"]["screened"] > 0


@pytest.mark.skipif(not _have("ieee118") or not _have("texas2k"), reason="cases not available")
def test_long_jobs(mcp):
    r = mcp.call("n1", {"case": "ieee118", "wait_s": 60}, timeout=180)
    assert r["isError"] is False, r
    out = r["structuredContent"]
    assert out["command"] == "n1" and out["screened"] > 0 and out["job"]["state"] == "done"

    r = mcp.call("n1", {"case": "texas2k", "ac_top_k": 25, "wait_s": 0})
    h = r["structuredContent"]
    assert r["isError"] is False and h["job"].startswith("n1-") and h["state"] in ("queued", "running")
    assert any(n.startswith("jobs_status") for n in h["next"])
    # the job runs elsewhere: status answers while it does
    st = mcp.call("jobs_status", {"id": h["job"]})["structuredContent"]
    assert st["state"] in ("queued", "running", "done")
    end = time.time() + 300
    while True:
        r = mcp.call("jobs_results", {"id": h["job"], "limit": 3})
        if not r["isError"]:
            break
        assert json.loads(r["content"][0]["text"])["error"]["code"] == "pending"
        assert time.time() < end, "the texas2k N-1 job did not finish"
        time.sleep(1)
    out = r["structuredContent"]
    assert out["command"] == "n1" and out["screened"] > 0 and len(out["worst"]) <= 3
    assert out["provenance"]["case"]["id"] == "texas2k"


@pytest.mark.skipif(not _have("texas2k"), reason="texas2k not available")
def test_bounded(env):
    c = Client(env, "--max-bytes", "3000")
    try:
        c.request("initialize", {"protocolVersion": "2025-06-18"})
        r = c.call("dc", {"case": "texas2k", "full": True}, timeout=180)
        assert r["isError"] is False
        out = r["structuredContent"]
        assert out["truncated"]["max_bytes"] == 3000
        assert len(r["content"][0]["text"]) <= 3000 + 200
        assert out["command"] == "dc" and "provenance" in out
    finally:
        c.close()


def test_cli_entry(env):
    help_ = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", "mcp", "--help"], capture_output=True,
                           env=env, timeout=60)
    assert help_.returncode == 0 and b"--allow-uploads" in help_.stderr and help_.stdout == b""
    init = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}})
    p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", "mcp"], input=(init + "\n").encode(),
                       capture_output=True, env=env, timeout=60)
    assert p.returncode == 0
    lines = p.stdout.decode().splitlines()
    assert len(lines) == 1 and json.loads(lines[0])["result"]["protocolVersion"] == "2025-03-26"


@pytest.mark.parametrize("case,max_bytes", [("ieee300", 20000), ("texas2k", 64 * 1024), ("texas2k", 12000)])
def test_the_size_cap_keeps_tables_whole_rows(case, max_bytes):
    """The cap shortens a table by rows, every column to the same length, and keeps every table while the budget
    allows: it once cut columns of one table to different lengths, or dropped every table of Texas2k at 64 KB."""
    import io

    from chatlmp.agent.mcp import Server
    from chatlmp.agent.ops import run_op

    if not _have(case):
        pytest.skip(f"{case} not available")
    out = Server(io.BytesIO(), max_bytes=max_bytes).cap(run_op("dc", {"case": case, "full": True}))
    assert len(json.dumps(out, default=str)) <= max_bytes
    tables = out.get("tables") or {}
    assert set(tables) == {"bus", "branch", "gen"}, out.get("truncated")
    whole = run_op("dc", {"case": case, "full": True})["tables"]
    shares = []
    for name, t in tables.items():
        lengths = {len(v) for v in t.values() if isinstance(v, list)}
        assert len(lengths) == 1 and min(lengths) >= 1, (name, {k: len(v) for k, v in t.items()})
        n = len(next(iter(whole[name].values())))
        if n > 40:
            shares.append(lengths.pop() / n)
    # one share of rows for every table: the largest (branch flows, usually what was asked for) is not starved
    assert max(shares) <= 1.5 * min(shares) and min(shares) > 0.01, shares
    assert out["truncated"]["max_bytes"] == max_bytes and "dropped" not in out["truncated"]


def test_the_default_tool_list_is_the_core_set_and_run(mcp):
    """Every client loads every listed schema into its context (about 190 KB for the whole registry), and some cap the
    number of tools: the default list is the core set plus `run`, within a byte budget."""
    from chatlmp.agent.mcp import CORE

    tools = mcp.request("tools/list")["result"]["tools"]
    assert [t["name"] for t in tools] == sorted(CORE, key=lambda n: _op_name(n)) + ["run"]
    assert len(tools) <= 40 and all("outputSchema" not in t for t in tools)  # `schema` gives those
    assert len(json.dumps(tools, separators=(",", ":"))) < 40 * 1024


def _op_name(tool: str) -> str:
    from chatlmp.agent.ops import get

    return get(tool).name


@pytest.mark.cases("ieee118")
def test_run_reaches_every_other_command(mcp):
    r = mcp.call("run", {"command": "version"})
    assert r["isError"] is False and r["structuredContent"]["command"] == "version"
    assert mcp.call("version", {})["isError"] is False  # an unlisted tool is still callable by its own name
    # a targeted command outside the core set, its input passed through
    r = mcp.call("run", {"command": "sens.dlmp", "input": {"case": "ieee118", "at": "bus:10", "limit": 1}})
    assert r["isError"] is False and r["structuredContent"]["command"] == "sens.dlmp"
    r = mcp.call("run", {"command": "cases.show", "input": {"id": "ieee118", "limit": 1}})
    assert r["isError"] is False and r["structuredContent"]["command"] == "cases.show"
    bad = mcp.call("run", {"command": "warp"})
    assert bad["isError"] is True and json.loads(bad["content"][0]["text"])["error"]["code"] == "usage"
    assert mcp.call("run", {"command": "cases.import", "input": {}})["isError"] is True  # never over MCP


def test_run_with_arguments_that_are_not_an_object_says_what_run_takes(mcp):
    msg = mcp.request("tools/call", {"name": "run", "arguments": ["dc"]})
    out = json.loads(msg["result"]["content"][0]["text"])
    assert msg["result"]["isError"] and out["error"]["code"] == "invalid_input" and "command" in out["error"]["message"]


FIRST_CALLS = 24


def _burst(c: Client, ids: range) -> None:
    """Send one snapshot_create per id in a single write (a barrier: the server reads them together). Each has its
    own edit, so no two calls write the same snapshot file."""
    lines = "".join(json.dumps({"jsonrpc": "2.0", "id": i, "method": "tools/call", "params": {
        "name": "snapshot_create", "arguments": {"case": "ieee118", "edits": [f"branch_rating branch=0 mva={200 + i}"]}}})
        + "\n" for i in ids)
    c.p.stdin.write(lines.encode())
    c.p.stdin.flush()


def _all_succeed(c: Client, ids: range) -> None:
    got, end = {}, time.time() + 300
    while set(ids) - set(got):  # replies come in any order
        try:
            msg = json.loads(c.lines.get(timeout=max(0.01, end - time.time())))
        except queue.Empty:
            raise TimeoutError(f"no reply to {sorted(set(ids) - set(got))[:5]}… within 300 s") from None
        got[msg.get("id")] = msg
    bad = [r.get("result", r) for i, r in got.items() if i in ids and ("result" not in r or r["result"]["isError"])]
    assert not bad, f"{len(bad)} of {len(ids)} first calls failed, e.g. {bad[0]}"


@pytest.mark.skipif(not _have("ieee118"), reason="ieee118 not available")
@pytest.mark.parametrize("server", [1, 2])
def test_concurrent_first_calls_in_a_fresh_server_all_succeed(env, server):
    """The first concurrent calls of a new MCP session used to fail with `module 'pypsa' has no attribute
    'Network'` (2 to 20 of 50). Released together in a fresh server, every one succeeds. The deterministic check of
    the import itself is tests/test_startup.py's `test_a_caller_arriving_mid_import_gets_the_finished_module`."""
    c = Client(env)
    try:
        c.request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t"}})
        _burst(c, range(1000, 1000 + FIRST_CALLS))
        _all_succeed(c, range(1000, 1000 + FIRST_CALLS))
    finally:
        c.close()
