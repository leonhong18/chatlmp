"""The agent-hardening suites for this market (the core's docs/testing.md, "The agent hardening suites"), reusing the
core's harness from the repository root's `tests/` (`agent_procs`: Box, Mcp, the CLI and store audits, the seeded fuzz):

- **stress**: several CLI and MCP processes on one store, released together, over `nyiso.*` and `markets.*`;
- **crash and resume**: runners SIGKILLed at named points (`chatlmp.agent.testhooks`); a resume gives the uninterrupted
  result and nothing the kill left wedges a later call;
- **MCP under load**: tool lists and structured errors in one burst, the first calls of a fresh server;
- **the seeded flag fuzz** over every op this market owns (`hardening_fuzz.py`);
- **this market's additions**: `nyiso.import` killed mid-copy and run again, and the same `markets.backcast` request from
  several processes. (`tests/test_adapter_fuzz.py` is the third, the adapter fuzz.)

The core's stress, crash and identity suites are bound to IEEE 118 solves, sweeps and snapshots, so their machinery is
reused rather than the test files themselves. Nothing here contacts a host: a job's data is the synthetic archive and the
import reads local files.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest
from conftest import PLUGINS, sandbox_env
from hardening_fuzz import CORE_TESTS, core_module

from fixtures import agent_world as A

pytestmark = pytest.mark.hardening

D0, D1 = A.DAYS
RUNNER = "chatlmp.agent.jobs"
HERE = Path(__file__).parent
TIMING = {"ms", "total_ms", "timings", "elapsed_s", "created", "cached", "job", "dir", "updated"}


@pytest.fixture(scope="module")
def procs():
    if not (CORE_TESTS / "agent_procs.py").is_file():
        pytest.skip(f"the core's hardening harness is not at {CORE_TESTS} (this package outside its repository)")
    return core_module("agent_procs")


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    return A.build(tmp_path_factory.mktemp("nyiso-archive"))


@pytest.fixture
def base_env(world, tmp_path):
    return sandbox_env(CHATLMP_PLUGINS=PLUGINS, CHATLMP_NYISO_ARCHIVE=str(world.root),
                       CHATLMP_DATA=str(tmp_path / "data"))


@pytest.fixture
def box(procs, tmp_path, base_env):
    return procs.Box(tmp_path / "box", base_env)


def run_audit(box, procs) -> None:
    """The core's store audit, in a process that has this market's ops registered (its index reads each job's op)."""
    code = ("import sys, json\nsys.path.append(sys.argv[1])\nimport agent_procs as procs\n"
            "import chatlmp_markets.testing\n"
            "from types import SimpleNamespace as NS\nfrom pathlib import Path\n"
            "class MP:\n    def setenv(self, k, v):\n        import os; os.environ[k] = v\n"
            "box = NS(store=Path(sys.argv[2]), run_dirs=lambda: sorted(d for d in (Path(sys.argv[2]) / 'runs').iterdir() "
            "if d.is_dir() and d.name != 'cache') if (Path(sys.argv[2]) / 'runs').is_dir() else [], "
            "snapshot_files=lambda: sorted((Path(sys.argv[2]) / 'snapshots').glob('*.json')) if "
            "(Path(sys.argv[2]) / 'snapshots').is_dir() else [])\n"
            "index = procs.audit_store(box, MP(), temp_ok=True)\nprint(json.dumps({'total': index['total']}))\n")
    p = subprocess.run([sys.executable, "-c", code, str(CORE_TESTS), str(box.store)], capture_output=True, text=True,
                       env=box.env, timeout=120)
    assert p.returncode == 0, p.stderr[-3000:]


def untimed(v):
    if isinstance(v, dict):
        return {k: untimed(x) for k, x in v.items() if k not in TIMING}
    return [untimed(x) for x in v] if isinstance(v, list) else v


# ---- stress --------------------------------------------------------------------------------------------------------
def test_cli_and_mcp_processes_at_once(procs, box, world, tmp_path):
    stamp = procs.Stamp(tmp_path / "stamp")
    a = D0.isoformat()
    calls = [("nyiso", "proxy", "--start", a, "--days", "2")] * 5 + [("nyiso", "cts", "--bid", "5", "--external-price", "30", "--start", a)] * 3 + [
        ("markets", "constraints", "--market", "nyiso", "--day", a), ("markets", "decompose", "--market", "nyiso", "--day", a),
        ("markets", "backcast", "--market", "nyiso", "--rung", "E0", "--start", a, "--days", "2"),
        ("markets", "params", "--market", "nyiso", "--at", a, "--prefix", "reserves."),
        ("markets", "list", "--market", "nyiso"), ("markets", "params", "--market", "nyiso", "--prefix", "data_hosts."),
        ("nyiso", "proxy", "--start", "2031-01-01"), ("nyiso", "cts", "--bid", "9999", "--external-price", "1")]
    mcps = [box.mcp("--all-tools") for _ in range(2)]
    ids: dict = {}
    for m in mcps:
        m.init()

    def fire():
        for m in mcps:
            msgs = [m.call_msg("nyiso_proxy", {"start": a, "days": 2, "wait_s": 120}),
                    m.call_msg("nyiso_cts", {}),
                    m.call_msg("markets_list", {"market": "nyiso"}),
                    m.call_msg("nyiso_proxy", {"start": "2031-01-01", "wait_s": 120}),
                    m.call_msg("nyiso_cts", {"bid": 9999.0, "external_price": 1.0, "wait_s": 120})]
            ids[id(m)] = m.send(*msgs)

    recs = procs.released(box, calls, then=fire, timeout=300)
    docs = [procs.check_cli(r) for r in recs]
    for rec, doc in zip(recs, docs):
        if rec["argv"][1:4] == ["nyiso", "proxy", "--start"] and rec["argv"][4] == a:
            assert rec["code"] == 0 and doc["days"] == [a, D1.isoformat()], rec["argv"]
    assert sorted(r["code"] for r in recs[-2:]) == [2, 3], "the two bad requests are refused"
    good = [d for r, d in zip(recs, docs) if r["argv"][1:5] == ["nyiso", "proxy", "--start", a]]
    assert len({d["provenance"]["run"] for d in good}) == 1, "the same request shares one run"
    jobs = [p.name for p in box.run_dirs() if p.name.startswith("nyp-")]
    assert len(jobs) == 2, jobs  # the good request (all five, one run) and the refused one (started, then failed)
    for m in mcps:
        replies = m.collect(ids[id(m)], timeout=300)
        errors = [procs.tool_error(replies[i]) for i in ids[id(m)]]
        assert errors[0] is None and errors[1] is None and errors[2] is None, errors
        assert errors[3]["code"] == "not_found" and errors[4]["code"] == "invalid_input", errors
    for m in mcps:
        m.close()
        m.check_stream()
        assert "Traceback" not in m.stderr()
    run_audit(box, procs)
    assert not stamp.written([world.root], inside=[box.root]), "nothing writes the archive"


# ---- crash and resume ----------------------------------------------------------------------------------------------
PROXY = ("nyiso", "proxy", "--start", D0.isoformat(), "--days", "2", "--process", "rt")
CTS = ("nyiso", "cts", "--bid", "5", "--external-price", "30", "--start", D0.isoformat(), "--days", "2")
POINTS = [
    ("nyiso.proxy.day", 1, RUNNER, PROXY, "the first day read, the second still to come"),
    ("jobs.result-written", 1, RUNNER, PROXY, "the result written, its state not yet recorded"),
    ("store.replace.job.json", 1, RUNNER, PROXY, "job.json's rewrite by the runner, written but not renamed"),
    ("jobs.result-written", 1, "chatlmp.agent.cli", PROXY, "a foreground job: the CLI process is the runner"),
    ("nyiso.cts.day", 1, RUNNER, CTS, "the first day read"),
    ("jobs.result-written", 1, RUNNER, CTS, "the result written, its state not yet recorded"),
]


def _reference(procs, tmp, base_env, command):
    box = procs.Box(tmp, base_env)
    return procs.check_cli(box.cli(*command), {0})


@pytest.mark.parametrize("point,hit,main,command,what", POINTS, ids=[f"{p[0]}-{p[3][1]}-{p[2].rsplit('.', 1)[1]}" for p in POINTS])
def test_killed_runner_resumes_to_the_uninterrupted_result(procs, box, tmp_path, base_env, point, hit, main, command, what):
    ref = _reference(procs, tmp_path / "ref", base_env, command)
    hooks = box.hook({"main": main, "pause": {point: hit}})
    if main == RUNNER:
        jid = procs.check_cli(box.cli(*command, "--detach"), {0})["job"]
        proc = None
    else:
        proc = box.start(*command)
    pid = procs.reached(hooks, point, proc=proc)
    if proc is not None:
        jid = next(d.name for d in box.run_dirs())
    procs.kill(pid)
    if proc is not None:
        proc.communicate(timeout=30)
    box.unhook()
    st = procs.check_cli(box.cli("jobs", "status", jid), {0})
    assert st["state"] in ("lost",), (what, st["state"])
    rec = box.cli("jobs", "results", jid)
    assert rec["code"] == 7 and procs.one_document(rec["stdout"], "results")["error"]["code"] == "cancelled", rec["stdout"]
    res = procs.check_cli(box.cli("jobs", "resume", jid), {0})
    assert res.get("state") != "failed", res
    done = procs.check_cli(box.cli("jobs", "wait", jid, "--timeout-s", "120"), {0})
    assert done["state"] == "done", done
    final = procs.check_cli(box.cli("jobs", "results", jid), {0})
    assert untimed(final) == untimed(ref), what
    run_audit(box, procs)


def test_cancel_lands_at_a_known_day_and_returns_partial(procs, box):
    hooks = box.hook({"main": RUNNER, "pause": {"nyiso.proxy.day": 1}})
    jid = procs.check_cli(box.cli(*PROXY, "--detach"), {0})["job"]
    procs.reached(hooks, "nyiso.proxy.day")
    procs.check_cli(box.cli("jobs", "cancel", jid), {0})
    (hooks / "nyiso.proxy.day.go").touch()
    box.unhook()
    rec = box.cli("jobs", "wait", jid, "--timeout-s", "60")
    assert rec["code"] == 7, rec["stdout"]
    part = procs.check_cli(box.cli("jobs", "results", jid), {0})
    assert part["partial"] is True and part["job"]["state"] == "cancelled" and part["days"] == [D0.isoformat()]
    res = procs.check_cli(box.cli("jobs", "resume", jid), {0})
    assert res.get("state") != "failed"
    assert procs.check_cli(box.cli("jobs", "wait", jid, "--timeout-s", "60"), {0})["state"] == "done"
    whole = procs.check_cli(box.cli("jobs", "results", jid), {0})
    assert "partial" not in whole or not whole["partial"]
    assert whole["days"] == [D0.isoformat(), D1.isoformat()]


# ---- the same request across processes ----------------------------------------------------------------------------
@pytest.mark.parametrize("rung", ["E0", "E1", "E2"])
def test_the_same_backcast_from_many_processes_shares_one_run(procs, box, world, rung, base_env):
    command = ("markets", "backcast", "--market", "nyiso", "--rung", rung, "--start", D0.isoformat(), "--days", "1")
    recs = procs.released(box, [command] * 5, timeout=540)
    docs = [procs.check_cli(r, {0}) for r in recs]
    assert len({d["provenance"]["run"] for d in docs}) == 1, [d["provenance"]["run"] for d in docs]
    assert len({json.dumps(untimed({k: d[k] for k in ("ok", "bars", "scores", "days")}), sort_keys=True) for d in docs}) == 1
    run_dirs = [p for p in box.run_dirs() if p.name.startswith("mbc-")]
    assert len(run_dirs) == 1, [p.name for p in run_dirs]
    # a fresh process answers from the stored result: the request is the same across processes
    again = procs.check_cli(box.cli(*command), {0})
    assert again["provenance"]["run"] == docs[0]["provenance"]["run"] and again["provenance"]["cached"] is True
    if rung == "E2":  # the store holds one row per hour, written by one runner
        import pandas as pd

        store = Path(base_env["CHATLMP_DATA"]) / "nyiso" / "backcast"
        rows = pd.concat([pd.read_parquet(p) for p in store.rglob("*.parquet")], ignore_index=True)
        assert rows.duplicated(["day", "hour"]).sum() == 0 and len(rows) == 24
    run_audit(box, procs)


def test_mcp_and_cli_share_one_run(procs, box):
    command = ("nyiso", "proxy", "--start", D0.isoformat(), "--days", "2")
    doc = procs.check_cli(box.cli(*command), {0})
    m = box.mcp("--all-tools")
    m.init()
    rid = m.send(m.call_msg("nyiso_proxy", {"start": D0.isoformat(), "days": 2, "wait_s": 60}))[0]
    reply = m.collect([rid], timeout=120)[rid]
    assert procs.tool_error(reply) is None
    body = reply["result"]["structuredContent"]
    assert body["provenance"]["run"] == doc["provenance"]["run"] and body["provenance"]["cached"] is True
    m.close()
    m.check_stream()


# ---- MCP under load ------------------------------------------------------------------------------------------------
def test_mcp_burst_of_errors_and_results(procs, box):
    m = box.mcp("--all-tools")
    m.init()
    msgs = []
    for _ in range(6):
        msgs += [m.call_msg("nyiso_cts", {}), m.call_msg("nyiso_proxy", {"start": "2031-01-01", "wait_s": 30}),
                 m.call_msg("nyiso_proxy", {"bogus": 1}), m.call_msg("markets_decompose", {"market": "nope"}),
                 m.call_msg("markets_decompose", {"market": "nyiso", "day": D0.isoformat(), "limit": 3})]
    ids = m.send(*msgs)
    replies = m.collect(ids, timeout=300)
    assert len(replies) == 30
    codes = [(procs.tool_error(replies[i]) or {}).get("code") for i in ids]
    assert codes.count(None) == 12 and codes.count("invalid_input") == 6 and codes.count("not_found") == 12, codes
    m.close()
    m.check_stream()
    assert "Traceback" not in m.stderr()


def test_mcp_error_paths_on_nyisos_own_tools(procs, box, tmp_path, base_env):
    """The core's MCP error-path check (`chatlmp_markets.testing.mcp_error_paths`) on this package's tools: unknown,
    null and wrong-type arguments answer the structured error, bad calls answer JSON-RPC errors, the server serves on."""
    from chatlmp_markets import testing as kit

    m = box.mcp("--all-tools")
    m.init()
    listed = m.message("tools/list")
    m.send(listed)
    tools = [t for t in m.collect([listed["id"]], timeout=120)[listed["id"]]["result"]["tools"]
             if t["name"].startswith("nyiso_")]
    m.close()
    assert {t["name"] for t in tools} == {"nyiso_proxy", "nyiso_cts", "nyiso_import"}, [t["name"] for t in tools]
    assert kit.mcp_error_paths(HERE.parent, tmp_path / "mcp-errors", base_env, tools) == []


def test_mcp_first_calls_of_a_fresh_server_and_default_tool_list(procs, box):
    m = box.mcp()
    start = m.message("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                     "clientInfo": {"name": "pytest", "version": "0"}})
    run = m.call_msg("run", {"command": "nyiso.cts", "input": {}})
    listed = m.message("tools/list")
    m.send(start, run, listed)
    replies = m.collect([start["id"], run["id"], listed["id"]], timeout=180)
    assert procs.tool_error(replies[run["id"]]) is None
    names = {t["name"] for t in replies[listed["id"]]["result"]["tools"]}
    assert "run" in names and "nyiso_cts" not in names, "the default list stays the core's; `run` reaches every op"
    m.close()
    m.check_stream()


# ---- the seeded flag fuzz ------------------------------------------------------------------------------------------
def test_seeded_flag_fuzz_keeps_the_contract(procs, base_env, tmp_path, world):
    stamp = procs.Stamp(tmp_path / "stamp")
    p = subprocess.run([sys.executable, str(HERE / "hardening_fuzz.py"), str(tmp_path / "fuzz"), "20261108", "500", "40"],
                       capture_output=True, text=True, env=dict(base_env, CHATLMP_AGENT_DATA=str(tmp_path / "fuzz" / "agent")),
                       timeout=900, cwd=HERE)
    assert p.returncode == 0, p.stdout[-3000:] + p.stderr[-3000:]
    report = json.loads(p.stdout.strip().splitlines()[-1])
    assert report["ok"], report["report"]
    assert report["calls"] == 540
    assert not stamp.written([world.root], inside=[tmp_path / "fuzz"]), "nothing writes the archive"


# ---- nyiso.import killed mid-copy and run again ---------------------------------------------------------------------
def _import(env, root: Path, folder: Path, **kw):
    argv = [sys.executable, "-m", "chatlmp.agent.cli", "nyiso", "import", "--files", str(folder), "--root", str(root)]
    return argv, dict(env=env, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, **kw)


@pytest.mark.parametrize("product", ["dam-lbmp-gen", "rt-lbmp-gen"])
def test_import_killed_mid_copy_and_run_again(procs, world, tmp_path, base_env, product):
    """Kill `chatlmp nyiso import` with a copy written but not in place (`nyiso.import.part`): the reader never sees the
    half-made copy, and the next run files every file once, byte for byte, leaving no partial file behind."""
    from datetime import date

    root, downloads = tmp_path / "filed", tmp_path / "downloads"
    downloads.mkdir()
    days = set()
    for f in sorted((world.root / product).glob("*/*")):
        shutil.copy2(f, downloads / f.name)
        days.add(date.fromisoformat(f.parent.name))
    hookdir = tmp_path / "hooks"
    hookdir.mkdir()
    spec = tmp_path / "hooks.json"
    spec.write_text(json.dumps({"dir": str(hookdir), "pause": {"nyiso.import.part": 1}}))
    argv, kw = _import(dict(base_env, CHATLMP_TEST_HOOKS=str(spec)), root, downloads)
    proc = subprocess.Popen(argv, **kw)
    procs.kill(procs.reached(hookdir, "nyiso.import.part", proc=proc))
    proc.communicate(timeout=30)
    assert list(root.rglob(".*.part")), "the kill lands with a partial copy on disk"
    from chatlmp_nyiso.backcast.archive import Archive as Reader

    assert Reader(root).days(product) == [], "a partial copy is never read"
    argv2, kw2 = _import(base_env, root, downloads)
    done = subprocess.run(argv2, timeout=120, **kw2)
    assert done.returncode == 0, done.stderr[-3000:]
    doc = json.loads(done.stdout.strip().splitlines()[-1])
    assert doc["counts"]["skipped"] == 0 and doc["counts"]["versioned"] == 0, doc
    assert not list(root.rglob(".*.part")), "the next run leaves no partial copy"
    for f in downloads.iterdir():
        d = next(p for p in (root / product).glob(f"*/{f.name}"))
        assert d.read_bytes() == f.read_bytes()
    assert sorted(Reader(root).days(product)) == sorted(days) and {D0, D1} <= days
