"""The MCP contract under load (docs/agents.md, "The MCP server"; docs/testing.md, "The agent hardening suites"). It
extends tests/test_agent_mcp.py, which holds the protocol one call at a time.

The tool list is exactly the generated reference (`docs/reference/mcp-tools.json`: names, input and output schemas);
every tool's error path, all of them sent at once, answers a structured error, and the server stays alive and its
stream clean; and the first calls of a fresh server, arriving while its first PyPSA import is under way, succeed."""
from __future__ import annotations

import json
import sys

import pytest

from agent_procs import REPO, TRACEBACK, Box, tool_error

pytestmark = pytest.mark.hardening

REFERENCE = REPO / "docs" / "reference" / "mcp-tools.json"
# a wrong value for each JSON Schema type (with an unknown argument beside it, so no call can run)
WRONG = {"string": {"not": "a string"}, "integer": "nan", "number": "inf", "boolean": [1], "array": 5, "object": [],
         "null": 5}


def _reference() -> list[dict]:
    """The core's tools (docs/reference/ lists the core alone, so the servers here load no plug-in)."""
    return json.loads(REFERENCE.read_text())["tools"]


def _types(schema: dict) -> list[str]:
    if "type" in schema:
        return [schema["type"]] if isinstance(schema["type"], str) else list(schema["type"])
    return [t for s in schema.get("anyOf", []) for t in _types(s)]


def _wrong(schema: dict):
    """A value no type of `schema` accepts (None when every type here takes anything)."""
    ok = set(_types(schema))
    for t, v in WRONG.items():
        if t in ok:
            continue
        if not any(_accepts(t2, v) for t2 in ok):
            return v
    return None


def _accepts(t: str, v) -> bool:
    return {"string": isinstance(v, str), "integer": False, "number": False, "boolean": False,
            "array": isinstance(v, list), "object": isinstance(v, dict), "null": v is None}.get(t, True)


def test_the_tool_list_is_the_reference(tmp_path, env):
    """`--all-tools` lists exactly the generated reference, entry for entry; the default list is its core tools (input
    schemas only) and `run`."""
    from chatlmp.agent.mcp import CORE, RUN_TOOL

    box = Box(tmp_path, dict(env, CHATLMP_PLUGINS=""))  # the core's tools, as the reference lists them
    ref = {t["name"]: t for t in _reference()}
    lists = {}
    for args in (("--all-tools",), ()):
        m = box.mcp(*args)
        try:
            m.init()
            lists[args] = m.request("tools/list")["result"]["tools"]
        finally:
            m.close()
        m.check_stream()
    every = lists[("--all-tools",)]
    assert [t["name"] for t in every] == sorted(ref, key=lambda n: [t["name"] for t in _reference()].index(n))
    for t in every:
        assert t == ref[t["name"]], t["name"]
    default = {t["name"]: t for t in lists[()]}
    assert set(default) == set(CORE) | {"run"}
    for name in CORE:
        assert default[name] == {k: v for k, v in ref[name].items() if k != "outputSchema"}, name
    assert default["run"] == {k: v for k, v in RUN_TOOL.items() if k != "outputSchema"}


def _error_calls(m) -> list[tuple[dict, str]]:
    """Every tool's error paths, each with the error code it must answer: an unknown argument ("unknown": refused as
    invalid_input, by name, whatever else is missing); every required argument null; a wrong type for each argument
    (beside an unknown one, so nothing runs); `run`'s own shapes."""
    calls = []
    for t in _reference():
        name, props = t["name"], t["inputSchema"].get("properties", {})
        calls.append((m.call_msg(name, {"__bogus__": 1}), "unknown"))
        if t["inputSchema"].get("required"):
            calls.append((m.call_msg(name, {"__bogus__": 1, **{k: None for k in t["inputSchema"]["required"]}}),
                          "invalid_input"))
        for k, s in props.items():
            v = _wrong(s)
            if v is not None:
                calls.append((m.call_msg(name, {k: v, "__bogus__": 1}), "invalid_input"))
        calls.append((m.call_msg("run", {"command": name, "input": {"__bogus__": 1}}), "unknown"))
    calls += [(m.call_msg("run", {"command": "warp"}), "usage"), (m.call_msg("run", {"command": 5}), "invalid_input"),
              (m.call_msg("run", {"command": "dc", "input": [], "x": 1}), "invalid_input"),
              (m.call_msg("run", ["dc"]), "invalid_input"), (m.call_msg("run", {"command": "cases.import"}), "refused")]
    return calls


def test_every_error_path_is_a_structured_error_and_the_server_lives(tmp_path, env):
    box = Box(tmp_path, dict(env, CHATLMP_PLUGINS=""))  # the core's tools, as the reference lists them
    m = box.mcp("--all-tools")
    try:
        m.init()
        calls = _error_calls(m)
        rpc = [m.call_msg(t["name"], "not an object") for t in _reference()] + [
            m.call_msg("no_such_tool", {}), m.message("tools/call", {"arguments": {}}), m.message("no/such/method")]
        alive = [m.call_msg("version", {}), m.message("ping")]
        m.send(*[c for c, _ in calls], *rpc, *alive)  # all at once: a thread per call
        got = m.collect([c["id"] for c, _ in calls] + [r["id"] for r in rpc] + [a["id"] for a in alive])
        after = m.request("tools/call", {"name": "commands", "arguments": {}})  # still serving
    finally:
        m.close()
    wrong = []
    for c, code in calls:
        err = tool_error(got[c["id"]])
        if code == "unknown":  # the unknown argument is named, not just some other problem with the call
            if err is None or err["code"] != "invalid_input" or "__bogus__" not in err["message"]:
                wrong.append((c["params"]["name"], c["params"]["arguments"], err))
        elif err is None or err["code"] != code:
            wrong.append((c["params"]["name"], c["params"]["arguments"], err))
    assert not wrong, wrong[:10]
    for r in rpc:
        assert got[r["id"]]["error"]["code"] in (-32602, -32601), got[r["id"]]
    assert tool_error(got[alive[0]["id"]]) is None and got[alive[1]["id"]]["result"] == {}
    assert tool_error(after) is None
    m.check_stream()
    assert not TRACEBACK.search(m.stderr()), m.stderr()[-3000:]


# The server, with its first PyPSA import held mid-way (as the import system leaves it: `pypsa` in sys.modules,
# `Network` not yet set) until each of the first N calls has asked for the module, every later one only once the
# import is under way: a call that lands mid-import, deterministically.
HELD = r"""
import sys, threading, time
from chatlmp.pypsa_model import deferred

N, entered, guard = int(sys.argv[1]), [], threading.Lock()
real = deferred.import_pypsa


def counted():
    with guard:
        entered.append(1)
        first = len(entered) == 1
    while not first and "pypsa" not in sys.modules:  # arrive once the first import has started
        time.sleep(0.001)
    return real()


def loaded(name):
    m = sys.modules.get(name)
    return m is not None and not getattr(m.__spec__, "_initializing", True)


class Hold:
    done = False

    def find_spec(self, name, path=None, target=None):
        p = sys.modules.get("pypsa")
        if not Hold.done and p is not None and not hasattr(p, "Network") and loaded("pypsa.optimization.optimize"):
            Hold.done = True
            end = time.time() + 60
            while len(entered) < N and time.time() < end:
                time.sleep(0.01)
        return None


deferred.import_pypsa = counted
sys.meta_path.insert(0, Hold())
from chatlmp.agent.mcp import main
sys.exit(main(sys.argv[2:]))
"""
FIRST = [("dc", {"case": "ieee118", "limit": 1}), ("ac", {"case": "ieee118", "limit": 1}),
         ("opf", {"case": "ieee118", "limit": 1}), ("snapshot_create", {"case": "ieee118", "edits": ["load_scale area=1 factor=1.2"]}),
         ("ptdf", {"case": "ieee118", "source": "bus:10", "sink": "bus:80"}),
         ("edit", {"command": ["check"], "case": "ieee118", "edits": ["branch_status branch=3 on=false"]})]


@pytest.mark.cases("ieee118")
def test_the_first_calls_of_a_fresh_server_succeed_mid_import(tmp_path, env):
    box = Box(tmp_path, env)
    calls = FIRST * 2
    m = box.mcp(argv=[sys.executable, "-c", HELD, str(len(calls))])
    try:
        m.init()
        msgs = [m.call_msg(name, args) for name, args in calls]
        m.send(*msgs)
        got = m.collect([x["id"] for x in msgs])
    finally:
        m.close()
    failed = [(x["params"]["name"], tool_error(got[x["id"]])) for x in msgs if tool_error(got[x["id"]])]
    assert not failed, failed
    m.check_stream()
