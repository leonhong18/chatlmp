"""CAISO's ops over MCP under load (the core's `tests/test_agent_mcp_load.py`, its `_wrong` generator): every error path
of every `caiso_*` and `markets_*` tool in one burst, each a structured error and the server still alive; valid calls of
every tool at once; a fresh server's first calls arriving mid-import; the default list stays small (the ops reachable
through `run`)."""
from __future__ import annotations

import json

import pytest

import caiso_world as CW
import hardening_support as H

pytestmark = pytest.mark.hardening

VALID = {"caiso_footprint": {"on": "2026-11-01"}, "caiso_ghg": {"start": "2026-10-01", "days": 1, "wait_s": 0},
         "caiso_ir": {"start": "2026-11-01", "days": 1, "wait_s": 0}, "markets_list": {"market": "caiso"},
         "markets_decompose": {"market": "caiso", "day": "2026-10-01", "limit": 2},
         "markets_constraints": {"market": "caiso", "day": "2026-10-01"},
         "markets_losses": {"market": "caiso", "day": "2026-10-01", "limit": 2},
         "markets_sf": {"market": "caiso", "day": "2026-10-01", "limit": 2},
         "markets_backcast": {"market": "caiso", "rung": "E0", "start": "2026-10-01", "days": 1, "wait_s": 0},
         "markets_params": {"market": "caiso", "at": "2026-10-01", "limit": 2},
         "caiso_files": {"limit": 2}}


@pytest.fixture(scope="module")
def world():
    return CW.build_archive(H.fresh("mcp-world") / "archive")


def test_every_error_path_is_a_structured_error_and_the_server_lives(world):
    H.core_tests()
    import test_agent_mcp_load as Core
    from agent_procs import TRACEBACK, Box, tool_error

    root = H.fresh("mcp-errors")
    box = Box(root / "box", H.environment(world, root / "res"))
    m = box.mcp("--all-tools")
    try:
        m.init()
        tools = [t for t in m.request("tools/list")["result"]["tools"] if t["name"].startswith(("caiso_", "markets_"))]
        assert {"caiso_footprint", "caiso_ghg", "caiso_ir", "markets_backcast"} <= {t["name"] for t in tools}
        calls = []
        for t in tools:
            name, props = t["name"], t["inputSchema"].get("properties", {})
            calls.append((m.call_msg(name, {"__bogus__": 1}), "unknown"))
            for k, s in props.items():
                v = Core._wrong(s)
                if v is not None:
                    calls.append((m.call_msg(name, {k: v, "__bogus__": 1}), "invalid_input"))
            calls.append((m.call_msg("run", {"command": name.replace("_", ".", 1), "input": {"__bogus__": 1}}), "unknown"))
        alive = [m.call_msg("version", {}), m.message("ping")]
        m.send(*[c for c, _ in calls], *alive)
        got = m.collect([c["id"] for c, _ in calls] + [a["id"] for a in alive], 240)
        after = m.request("tools/call", {"name": "commands", "arguments": {}})
    finally:
        m.close()
    wrong = []
    for c, code in calls:
        err = tool_error(got[c["id"]])
        if code == "unknown":
            if err is None or err["code"] != "invalid_input" or "__bogus__" not in err["message"]:
                wrong.append((c["params"], err))
        elif err is None or err["code"] != code:
            wrong.append((c["params"], err))
    assert not wrong, wrong[:8]
    assert tool_error(got[alive[0]["id"]]) is None and got[alive[1]["id"]]["result"] == {}
    assert tool_error(after) is None
    m.check_stream()
    assert not TRACEBACK.search(m.stderr()), m.stderr()[-3000:]


def test_valid_calls_at_once_and_first_calls_mid_import(world):
    H.core_tests()
    from agent_procs import TRACEBACK, Box, tool_error

    root = H.fresh("mcp-burst")
    box = Box(root / "box", H.environment(world, root / "res"))
    m = box.mcp("--all-tools")
    try:
        # the first calls of a fresh server, sent together with `initialize`, while its imports are under way
        init = m.message("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}})
        first = [m.call_msg(n, a) for n, a in VALID.items() if n in ("caiso_footprint", "markets_list")]
        m.send(init, *first)
        got = m.collect([init["id"], *[x["id"] for x in first]], 240)
        assert all(tool_error(got[x["id"]]) is None for x in first), got
        burst = [m.call_msg(n, a) for n, a in VALID.items() for _ in range(3)]
        m.send(*burst)
        got = m.collect([x["id"] for x in burst], 240)
        bad = [(x["params"], tool_error(got[x["id"]])) for x in burst if tool_error(got[x["id"]])]
        assert not bad, bad[:5]
        from chatlmp_caiso.commands import notes
        for x in burst:
            if x["params"]["name"] == "caiso_footprint":
                assert got[x["id"]]["result"]["structuredContent"]["provenance"]["must_know"] == notes.FACTS
        # the default list stays small; the ops are reachable through `run`
        dflt = box.mcp()
        try:
            dflt.init()
            names = {t["name"] for t in dflt.request("tools/list")["result"]["tools"]}
            assert "run" in names and not any(n.startswith("caiso_") for n in names)
            r = dflt.request("tools/call", {"name": "run", "arguments": {"command": "caiso.footprint", "input": {"on": "2026-11-01"}}})
            assert tool_error(r) is None and r["result"]["structuredContent"]["on"] == "2026-11-01"
        finally:
            dflt.close()
        dflt.check_stream()
    finally:
        m.close()
    m.check_stream()
    assert not TRACEBACK.search(m.stderr()), m.stderr()[-3000:]


def test_must_know_survives_the_size_cap(world):
    """The core's size cap cuts long lists and drops fields until a result fits: the facts must still arrive."""
    H.core_tests()
    from agent_procs import Box, tool_error

    from chatlmp_caiso.commands import notes

    root = H.fresh("mcp-cap")
    box = Box(root / "box", H.environment(world, root / "res"))
    m = box.mcp("--all-tools", "--max-bytes", "6000")
    try:
        m.init()
        r = m.request("tools/call", {"name": "caiso_ghg", "arguments": {"start": "2026-10-01", "days": 3, "limit": 1000}}, timeout=180)
    finally:
        m.close()
    assert tool_error(r) is None
    doc = r["result"]["structuredContent"]
    assert doc["provenance"]["must_know"] == notes.FACTS and doc.get("truncated"), list(doc)
