"""A cross-process same-request test for `markets.backcast` (the core's
tests/test_agent_identity.py method): the same request in fresh processes and an MCP server is one run, one job, one
result, answered from the cache after the first; a presentation flag changes nothing, a different window does."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from conftest import PLUGINS, SANDBOX, sandbox_env

sys.path.insert(0, str(Path(__file__).parent / "hardening"))
import core_suites  # noqa: E402
import world  # noqa: E402

pytestmark = pytest.mark.hardening


@pytest.fixture(scope="module")
def arch():
    return world.build(SANDBOX / "identity-world")


@pytest.fixture
def box(tmp_path, arch):
    ap = core_suites.load("agent_procs")
    env = sandbox_env(CHATLMP_PLUGINS=PLUGINS, CHATLMP_SPP_FILES=str(arch), CHATLMP_DATA=str(tmp_path / "data"))
    return ap.Box(tmp_path / "box", env)


def _id(doc: dict) -> tuple:
    return doc["provenance"]["run"], (doc.get("job") or {}).get("id") if isinstance(doc.get("job"), dict) else doc.get("job")


@pytest.mark.parametrize("rung,days,cached_after", [("E0", 2, True), ("E2", 1, True)])
def test_the_same_request_in_fresh_processes_is_one_run(box, rung, days, cached_after):
    ap = core_suites.load("agent_procs")
    base = ("markets", "backcast", "--market", "spp", "--rung", rung, "--days", str(days), "--wait-s", "300")
    first = ap.check_cli(box.cli(*base), {0})
    again = ap.check_cli(box.cli(*base, "--limit", "1"), {0})  # presentation does not change the run
    assert first["provenance"]["cached"] is False
    assert _id(again) == _id(first) and again["provenance"]["cached"] is cached_after
    m = box.mcp("--all-tools")
    try:
        m.init()
        reply = m.request("tools/call", {"name": "markets_backcast", "arguments": {
            "market": "spp", "rung": rung, "days": days, "wait_s": 300}}, timeout=360)
    finally:
        m.close()
    assert ap.tool_error(reply) is None
    doc = reply["result"]["structuredContent"]
    assert _id(doc) == _id(first) and doc["provenance"]["cached"] is True
    assert doc["days"] == first["days"] and doc["scores"] == first["scores"]
    other = ap.check_cli(box.cli("markets", "backcast", "--market", "spp", "--rung", rung, "--days", "1",
                                 "--start", "2026-11-10", "--wait-s", "300"), {0})
    assert _id(other) != _id(first)


def test_the_same_spp_op_in_fresh_processes_is_one_run(box):
    ap = core_suites.load("agent_procs")
    args = ("spp", "dc-ties", "--day", "2026-11-07")
    a, b = ap.check_cli(box.cli(*args), {0}), ap.check_cli(box.cli(*args), {0})
    assert a["provenance"]["run"] == b["provenance"]["run"] and a["flows"] == b["flows"]


def test_the_market_digest_does_not_depend_on_the_hash_seed():
    """`market_stamp` needs no help from this package: the same market under different seeds is one digest."""
    code = "from chatlmp_markets.commands import common as K; print(K.market_stamp(K.market('spp'))['definition'])"
    seen = set()
    for seed in ("1", "2", "3"):
        p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL,
                           env=sandbox_env(CHATLMP_PLUGINS=PLUGINS, PYTHONHASHSEED=seed))
        assert p.returncode == 0, p.stderr[-2000:]
        seen.add(p.stdout.strip().splitlines()[-1])
    assert len(seen) == 1, seen
