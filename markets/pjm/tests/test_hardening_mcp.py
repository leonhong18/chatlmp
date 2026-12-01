"""MCP under load (the core's `test_agent_mcp_load.py` burst: its call builder, pointed at this market's tools on a server
with the plug-ins on): every tool's error paths sent at once answer a structured error and the server lives; a fresh
server's first calls arrive together and succeed; the tool list carries the guidance for each PJM reader. The core's
reference file and its first-import test (IEEE 118, PyPSA) do not apply to a plug-in."""
from __future__ import annotations

import pytest

import core_suite
from guidance_check import statement_in

pytestmark = pytest.mark.hardening
procs = core_suite.load("agent_procs")
Box, tool_error = procs.Box, procs.tool_error
DAY = "2026-08-04"
READERS = {"pjm_contingency_graph", "pjm_reserves"}


@pytest.fixture(scope="module")
def tools(tmp_path_factory, env):
    box = Box(tmp_path_factory.mktemp("list"), env)
    m = box.mcp("--all-tools")
    try:
        m.init()
        got = m.request("tools/list")["result"]["tools"]
    finally:
        m.close()
    m.check_stream()
    return [t for t in got if t["name"].startswith(("markets_", "pjm_"))]


def test_every_error_path_is_structured_and_the_server_lives(tools, tmp_path, env):
    """The core's MCP error-path burst on this market's tools, in a server with the plug-ins loaded (the shared kit's
    `mcp_error_paths`; the core's own test runs the core alone)."""
    from chatlmp_markets import testing as kit

    wrong = kit.mcp_error_paths(core_suite.ROOT, tmp_path, env, tools)
    assert not wrong, wrong[:10]


def test_a_fresh_server_answers_its_first_calls_together(tmp_path, env):
    box = Box(tmp_path, env)
    m = box.mcp("--all-tools")
    try:
        m.init()
        msgs = [m.call_msg("pjm_contingency_graph", {"limit": 3}), m.call_msg("pjm_reserves", {"day": DAY, "wait_s": 120}),
                m.call_msg("markets_list", {"market": "pjm"}), m.call_msg("markets_decompose", {"market": "pjm", "day": DAY, "limit": 2}),
                m.call_msg("markets_constraints", {"market": "pjm", "day": DAY}),
                m.call_msg("markets_params", {"market": "pjm", "prefix": "reserve_curve."})]
        m.send(*msgs)
        got = m.collect([x["id"] for x in msgs], timeout=240)
        failed = [(x["params"]["name"], tool_error(got[x["id"]])) for x in msgs if tool_error(got[x["id"]])]
    finally:
        m.close()
    assert not failed, failed
    m.check_stream()


def test_pjm_tools_describe_what_an_agent_must_know(tools):
    from chatlmp_pjm.guidance import STATEMENTS

    pjm = {t["name"]: t for t in tools if t["name"].startswith("pjm_")}
    assert set(pjm) == {*READERS, "pjm_import"}
    for t in pjm.values():
        assert t["inputSchema"].get("additionalProperties") is False and t["outputSchema"]
        assert "Example (CLI form):" in t["description"]
    for name in READERS:
        d = pjm[name]["description"]
        # the description carries the statements, or (cut short by the core) points at the whole summary, which
        # tests/test_agent_docs.py holds to carry every one
        missing = [k for k, s in STATEMENTS.items() if not statement_in(s, d)]
        assert not missing or "The whole summary: `schema`" in d, (name, missing)
