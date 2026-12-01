"""The MCP contract under load, with this market's tools (the core's tests/test_agent_mcp_load.py, whose `_error_calls`
is loaded at the pinned revision): every tool's error paths in one burst, then a burst of real calls, each answering once,
on a stream that carries nothing else. The core's "the tool list is the reference" check is for the core's own generated
reference file, so it stays in the core; here the tool list is asserted for the ops this market registers."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

from conftest import PLUGINS, SANDBOX, sandbox_env

sys.path.insert(0, str(Path(__file__).parent / "hardening"))
import core_suites  # noqa: E402
import world  # noqa: E402

pytestmark = pytest.mark.hardening
MINE = ("spp_", "markets_")


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    arch = world.build(SANDBOX / "mcp-world")
    return sandbox_env(CHATLMP_PLUGINS=PLUGINS, CHATLMP_SPP_FILES=str(arch),
                       CHATLMP_DATA=str(tmp_path_factory.mktemp("mcp-data")))


def _mine(tools: list[dict]) -> list[dict]:
    return [t for t in tools if t["name"].startswith(MINE) or t["name"] in ("commands", "version")]


def test_every_error_path_is_a_structured_error_and_the_server_lives(tmp_path, env):
    ap, mod = core_suites.load("agent_procs"), core_suites.load("test_agent_mcp_load")
    box = ap.Box(tmp_path, env)
    m = box.mcp("--all-tools")
    try:
        m.init()
        tools = _mine(m.request("tools/list")["result"]["tools"])
        assert {"spp_areas", "spp_dc_ties", "spp_curves", "markets_backcast", "markets_constraints"} <= {t["name"] for t in tools}
        mod._reference = lambda: tools
        calls = mod._error_calls(m)
        rpc = [m.call_msg(t["name"], "not an object") for t in tools] + [m.call_msg("no_such_tool", {})]
        alive = [m.call_msg("version", {}), m.message("ping")]
        m.send(*[c for c, _ in calls], *rpc, *alive)
        got = m.collect([c["id"] for c, _ in calls] + [r["id"] for r in rpc] + [a["id"] for a in alive])
        after = m.request("tools/call", {"name": "commands", "arguments": {}})
    finally:
        m.close()
    wrong = []
    for c, code in calls:
        err = ap.tool_error(got[c["id"]])
        if code == "unknown":
            if err is None or err["code"] != "invalid_input" or "__bogus__" not in err["message"]:
                wrong.append((c["params"]["name"], err))
        elif err is None or err["code"] != code:
            wrong.append((c["params"]["name"], c["params"]["arguments"], err))
    assert not wrong, wrong[:10]
    for r in rpc:
        assert got[r["id"]]["error"]["code"] in (-32602, -32601), got[r["id"]]
    assert ap.tool_error(got[alive[0]["id"]]) is None and ap.tool_error(after) is None
    m.check_stream()
    assert not ap.TRACEBACK.search(m.stderr()), m.stderr()[-3000:]


REAL = [("spp_areas", {"day": "2026-11-09"}), ("spp_dc_ties", {"day": "2026-11-07"}),
        ("spp_dc_ties", {"catalogue": True, "day": "2026-11-07"}), ("spp_curves", {"day": "2026-11-07", "interval": "0"}),
        ("markets_list", {"market": "spp"}),
        ("markets_decompose", {"market": "spp", "day": "2026-11-09", "limit": 3}),
        ("markets_constraints", {"market": "spp", "day": "2026-11-09"}),
        ("markets_backcast", {"market": "spp", "rung": "E0", "days": 1, "wait_s": 120})]


def test_a_burst_of_real_calls_each_answers_once(tmp_path, env):
    ap = core_suites.load("agent_procs")
    box = ap.Box(tmp_path, env)
    m = box.mcp("--all-tools")
    calls = REAL * 3
    try:
        m.init()
        msgs = [m.call_msg(n, a) for n, a in calls]
        m.send(*msgs)
        got = m.collect([x["id"] for x in msgs], timeout=300)
    finally:
        m.close()
    bad = [(x["params"]["name"], ap.tool_error(got[x["id"]])) for x in msgs if ap.tool_error(got[x["id"]])]
    assert not bad, bad[:5]
    docs = [got[x["id"]]["result"]["structuredContent"] for x in msgs]
    assert {d["command"] for d in docs} == {"spp.areas", "spp.dc-ties", "spp.curves", "markets.list",
                                            "markets.decompose", "markets.constraints", "markets.backcast"}
    m.check_stream()
    assert not ap.TRACEBACK.search(m.stderr()), m.stderr()[-3000:]
