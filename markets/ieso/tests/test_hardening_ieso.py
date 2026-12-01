"""The agent hardening suites with IESO's ops registered, reusing the core's own modules from this repository's
`tests/` (`core_suites`).

- `test_the_core_suites_hold_with_this_market_registered`: the core's stress, crash, fuzz, identity and MCP-load
  suites, run unchanged with this market's plug-ins loaded, in a nested pytest.
- The rest aim the same machinery at this market's ops, whose request shapes and job the core's suites never exercise:
  a burst of CLI and MCP calls on one store, a backcast job killed at named test-hook points and resumed, the seeded
  flag fuzz with valid IESO flags, every error path through MCP at once, and one backcast request from many processes.

The read ops (`ieso.interties`, `ieso.oemp`) write nothing beyond their result. `ieso.import` is the package's one
write path, with the hook points `ieso.import.kept-aside`, `ieso.import.temp-written` and `ieso.import.written`, each
killed at below.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import core_suites
import kit
from conftest import ROOT, SANDBOX, sandbox_env

pytestmark = pytest.mark.hardening

try:
    SUITES = core_suites.tests_folder(ROOT)
except core_suites.Unavailable as e:
    pytest.skip(f"the core's hardening modules are not readable here: {e}", allow_module_level=True)
AP = core_suites.module(ROOT, "agent_procs")

DATA = SANDBOX / "hardening-data"
# The public IEEE 118-bus case the core's suites run on: MATPOWER's case files are fetched on demand, never shipped, so
# it is read from the session's data folder, where `chatlmp cases fetch` puts it (docs/data.md, docs/ci.md), or the
# core suites skip with that reason. Nothing here fetches it.
IEEE118 = Path(os.environ["CHATLMP_DATA"]) / "cases" / "ieee118"
NO_CASE = (f"the public IEEE 118-bus case is not in the data folder ({IEEE118 / 'case118.m'}): `chatlmp cases fetch` "
           "puts it there; this package never ships it")
BACKCAST = ("markets", "backcast", "--market", "ieso", "--rung", "E0", "--days", "3")
RUNNER = "chatlmp.agent.jobs"
PLUGIN_TOOLS = ("markets_decompose", "markets_constraints", "markets_losses", "markets_sf", "markets_params",
                "markets_backcast", "ieso_interties", "ieso_oemp", "ieso_import")


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    root = tmp_path_factory.mktemp("ieso-hardening-world")
    kit.write_world(root)
    return root


@pytest.fixture(scope="module")
def base_env(world):
    cases = DATA / "cases" / "ieee118"  # this module's own data folder mirrors the session's: the case or nothing
    cases.parent.mkdir(parents=True, exist_ok=True)
    if cases.is_dir():
        shutil.rmtree(cases)
    if (IEEE118 / "case118.m").is_file():
        shutil.copytree(IEEE118, cases)
    return sandbox_env(CHATLMP_PLUGINS=kit.PLUGINS, CHATLMP_IESO_FILES=str(world), CHATLMP_DATA=str(DATA),
                       CHATLMP_WORKERS="2", CHATLMP_PRELOAD="0")


def box_of(root: Path, base_env: dict) -> "AP.Box":
    return AP.Box(root, base_env)


def test_the_core_suites_hold_with_this_market_registered(base_env, tmp_path):
    """The core's suites as written, with this market's plug-ins loaded. One test of the identity suite is left out:
    it opens an API upload through FastAPI's test client, which needs `httpx2`, a package this environment does not
    have offline (a core dev dependency, unrelated to the market)."""
    if not (IEEE118 / "case118.m").is_file():
        pytest.skip(NO_CASE)
    deselect = "test_agent_identity.py::test_a_snapshot_of_an_api_upload_opens_from_the_cli_on_the_same_fingerprint"
    env = {**base_env, "PYTHONDONTWRITEBYTECODE": "1", "CHATLMP_AGENT_DATA": str(tmp_path / "agent"),
           "CHATLMP_TEST_ROOT": str(tmp_path / "sessions")}
    suites = [str(SUITES / name) for name in core_suites.SUITES]
    p = subprocess.run([sys.executable, "-m", "pytest", *suites, "-q", "-p", "no:cacheprovider", "-p", core_suites.PLUGIN,
                        "--noconftest", "-o", "addopts=", "-m", "hardening", "--rootdir", str(SUITES.parent), "--tb=short",
                        "--deselect", f"tests/{deselect}"],
                       capture_output=True, text=True, env=env, cwd=SUITES.parent, timeout=900)
    tail = "\n".join(p.stdout.splitlines()[-25:])
    assert p.returncode == 0, tail + p.stderr[-2000:]
    assert " passed" in p.stdout and " failed" not in p.stdout, tail
    print(tail)


def _mcp_wave(m) -> list[dict]:
    return [m.call_msg("markets_decompose", {"market": "ieso", "day": "2026-11-06", "limit": 1}),
            m.call_msg("markets_constraints", {"market": "ieso", "day": "2026-11-06"}),
            m.call_msg("markets_params", {"market": "ieso", "prefix": "caps.", "limit": 2}),
            m.call_msg("markets_params", {"market": "ieso", "prefix": "data_terms.", "limit": 2}),
            m.call_msg("markets_losses", {"market": "ieso", "limit": 2}),
            m.call_msg("ieso_interties", {"start": "2026-11-06", "days": 3, "limit": 3}),
            m.call_msg("ieso_oemp", {"lfda": 1.0, "limit": 2}),
            m.call_msg("markets_backcast", {"market": "ieso", "rung": "E0", "days": 3, "wait_s": 120}),
            m.call_msg("run", {"command": "ieso.oemp", "input": {"lfda": 1.0, "limit": 2}})]


def _cli_wave() -> list[tuple[str, ...]]:
    return [("markets", "decompose", "--market", "ieso", "--day", "2026-11-06", "--limit", "1"),
            ("ieso", "interties", "--start", "2026-11-06", "--days", "3", "--limit", "3"),
            ("ieso", "oemp", "--lfda", "1", "--limit", "2"), ("ieso", "oemp", "--lfda", "1", "--limit", "2"),
            ("markets", "params", "--market", "ieso", "--prefix", "caps.", "--limit", "2"),
            ("markets", "params", "--market", "ieso", "--prefix", "data_terms.", "--limit", "2"),
            ("markets", "losses", "--market", "ieso", "--limit", "2"),
            BACKCAST, BACKCAST]


def test_processes_and_servers_on_one_store(tmp_path, base_env, monkeypatch):
    """Three MCP servers and nine CLI processes, released together: every reply has the contract, the same request is
    the same run from every process, one job holds the backcast, and the world's files and the data folder are
    untouched."""
    box = box_of(tmp_path / "box", base_env)
    stamp = AP.Stamp(tmp_path / "stamp")
    world = Path(base_env["CHATLMP_IESO_FILES"])
    servers = [box.mcp("--all-tools") for _ in range(3)]
    try:
        for m in servers:
            m.init()
        waves = [_mcp_wave(m) for m in servers]
        recs = AP.released(box, _cli_wave(), then=lambda: [m.send(*w) for m, w in zip(servers, waves)], timeout=240)
        replies = [m.collect([msg["id"] for msg in w], timeout=240) for m, w in zip(servers, waves)]
    finally:
        for m in servers:
            m.close()
    docs = [AP.check_cli(r, {0}) for r in recs]
    for m in servers:
        m.check_stream()
        assert not AP.TRACEBACK.search(m.stderr()), m.stderr()[-3000:]
    runs: dict[str, set] = {}
    for rec, doc in zip(recs, docs):
        runs.setdefault(" ".join(rec["argv"][1:]), set()).add(doc["provenance"]["run"])
    backcasts = [d for r, d in zip(recs, docs) if r["argv"][1:3] == ["markets", "backcast"]]
    for wave, got in zip(waves, replies):
        for msg in wave:
            r = got[msg["id"]]
            err = AP.tool_error(r)
            assert err is None, (msg["params"], err)
            if msg["params"]["name"] == "markets_backcast":
                backcasts.append(r["result"]["structuredContent"])
    assert all(len(v) == 1 for v in runs.values()), runs
    assert {b["provenance"]["run"] for b in backcasts} == {backcasts[0]["provenance"]["run"]}
    assert len({json.dumps(b["scores"], sort_keys=True) for b in backcasts}) == 1
    dirs = box.run_dirs()
    assert [d.name for d in dirs if d.name.startswith("mbc-")] and len(dirs) == 1, [d.name for d in dirs]
    AP.audit_store(box, monkeypatch)
    leaked = stamp.written([world, DATA], inside=[box.root])
    assert not leaked, leaked[:20]


POINTS = [("jobs.result-written", RUNNER, True), ("store.replace.job.json", RUNNER, True),
          ("jobs.result-written", "chatlmp.agent.cli", False)]


@pytest.fixture(scope="module")
def uninterrupted(base_env, tmp_path_factory):
    box = box_of(tmp_path_factory.mktemp("reference"), base_env)
    return AP.check_cli(box.cli(*BACKCAST), {0})


@pytest.mark.parametrize("point,main,detach", POINTS, ids=[f"{p}-{m.rsplit('.', 1)[1]}" for p, m, _ in POINTS])
def test_a_backcast_killed_at_a_point_resumes_to_the_same_result(point, main, detach, tmp_path, base_env, uninterrupted,
                                                                  monkeypatch, capsys):
    box = box_of(tmp_path / "box", base_env)
    monkeypatch.setenv("CHATLMP_AGENT_DATA", str(box.store))
    monkeypatch.chdir(box.work)
    hooks = box.hook({"main": main, "pause": {point: 1}})
    if detach:
        h = AP.check_cli(box.cli(*BACKCAST, "--detach"), {0})
        jid, proc = (h["job"]["id"] if isinstance(h["job"], dict) else h["job"]), None
    else:
        proc = box.start(*BACKCAST)
    pid = AP.reached(hooks, point, proc=proc)
    if proc is not None:
        jid = next(d.name for d in box.run_dirs())
    AP.kill(pid)
    if proc is not None:
        proc.communicate(timeout=30)
    box.unhook()
    # the dead runner reads lost at once, and no result reads done
    st = AP.check_cli(box.cli("jobs", "status", jid), {0})
    assert st["state"] == "lost", st
    r = box.cli("jobs", "wait", jid, "--timeout-s", "0")
    assert r["code"] == 7 and AP.check_cli(r)["error"]["code"] == "cancelled", r["stdout"][:500]
    AP.audit_store(box, monkeypatch, temp_ok=True)
    # resume finishes the job, to the uninterrupted run's result
    out = AP.check_cli(box.cli("jobs", "resume", jid, "--wait-s", "120"), {0})
    assert out["job"]["id"] == jid and out["job"]["state"] == "done", out
    for key in ("days", "ok", "bars", "scores", "days_without_data"):
        assert out[key] == uninterrupted[key], key
    # nothing the crash left wedges a later call
    again = AP.check_cli(box.cli(*BACKCAST), {0})
    assert again["job"]["id"] == jid and again["scores"] == uninterrupted["scores"]
    AP.audit_store(box, monkeypatch, temp_ok=point == "store.replace.job.json")


E2_POINTS = ["markets.backcast.day-saved", "markets.store.day-written"]
E2_BACKCAST = ("markets", "backcast", "--market", "ieso", "--rung", "E2", "--start", "2026-11-06", "--days", "3")


@pytest.fixture(scope="module")
def e2_env(base_env, tmp_path_factory):
    import synthetic_fundamental as Z

    root = tmp_path_factory.mktemp("ieso-e2-world")
    Z.write(root / "files", root / "inputs")
    return {**base_env, "CHATLMP_IESO_FILES": str(root / "files"), "CHATLMP_IESO_FUNDAMENTAL": str(root / "inputs"),
            "CHATLMP_DATA": str(root / "data")}


@pytest.mark.parametrize("point", E2_POINTS)
def test_e2_killed_in_its_store_resumes_to_the_same_scores(point, tmp_path, e2_env, monkeypatch):
    """Rung E2 writes its hours through the shared store (the one IESO write path): a runner killed at each point loses no
    finished day, and the resumed job gives the uninterrupted run's scores."""
    ref = AP.check_cli(box_of(tmp_path / "ref", e2_env).cli(*E2_BACKCAST), {0})
    env = {**e2_env, "CHATLMP_DATA": str(tmp_path / "data")}
    box = box_of(tmp_path / "box", env)
    monkeypatch.setenv("CHATLMP_AGENT_DATA", str(box.store))
    monkeypatch.chdir(box.work)
    hooks = box.hook({"main": RUNNER, "pause": {point: 1}})
    h = AP.check_cli(box.cli(*E2_BACKCAST, "--detach"), {0})
    jid = h["job"]["id"] if isinstance(h["job"], dict) else h["job"]
    AP.kill(AP.reached(hooks, point))
    box.unhook()
    assert AP.check_cli(box.cli("jobs", "status", jid), {0})["state"] == "lost"
    out = AP.check_cli(box.cli("jobs", "resume", jid, "--wait-s", "120"), {0})
    assert out["job"]["state"] == "done" and out["scores"] == ref["scores"] and out["days"] == ref["days"]
    AP.audit_store(box, monkeypatch, temp_ok=True)


def test_one_e2_request_from_many_processes_is_one_job(tmp_path, e2_env, monkeypatch):
    env = {**e2_env, "CHATLMP_DATA": str(tmp_path / "data")}
    box = box_of(tmp_path / "box", env)
    docs = [AP.check_cli(r, {0}) for r in AP.released(box, [E2_BACKCAST] * 6, timeout=240)]
    assert {d["provenance"]["run"] for d in docs} == {docs[0]["provenance"]["run"]}
    assert len({d["job"]["id"] for d in docs}) == 1 and len({json.dumps(d["scores"], sort_keys=True) for d in docs}) == 1


def test_one_backcast_request_from_many_processes_is_one_job(tmp_path, base_env, monkeypatch):
    """Cross-process same-request: six processes released together, each a foreground
    `markets backcast`. One job, one run id, the same answer from each; the store stays whole."""
    box = box_of(tmp_path / "box", base_env)
    recs = AP.released(box, [BACKCAST] * 6, timeout=240)
    docs = [AP.check_cli(r, {0}) for r in recs]
    assert {d["provenance"]["run"] for d in docs} == {docs[0]["provenance"]["run"]}
    assert len({d["job"]["id"] for d in docs}) == 1, [d["job"] for d in docs]
    assert len({json.dumps(d["scores"], sort_keys=True) for d in docs}) == 1
    assert [p.name.split("-")[0] for p in box.run_dirs()] == ["mbc"]
    AP.audit_store(box, monkeypatch)


def test_the_flag_fuzz_keeps_the_contract_over_this_markets_ops(tmp_path, base_env, monkeypatch):
    """The core's seeded generator over `markets.*` and `ieso.*`, in a subprocess with the plug-ins loaded."""
    stamp = AP.Stamp(tmp_path / "stamp")
    root = tmp_path / "box"
    env = {**base_env, "CHATLMP_AGENT_DATA": str(root / "agent"), "PYTHONPATH": str(ROOT / "tests")}
    p = subprocess.run([sys.executable, str(ROOT / "tests" / "market_fuzz.py"), str(root), "20261108", "300"],
                       capture_output=True, text=True, env=env, cwd=tmp_path, timeout=800, stdin=subprocess.DEVNULL)
    assert p.returncode == 0, p.stdout[-3000:] + p.stderr[-3000:]
    report = json.loads(p.stdout.strip().splitlines()[-1])
    assert not report["bad"], json.dumps(report["bad"][:15], indent=1)
    assert report["calls"] >= 300 and {"ieso.interties", "ieso.oemp", "markets.backcast"} <= set(report["ops"])
    answered = report["codes"].get("0", 0) + report["codes"].get("p0", 0)
    assert answered >= 40, report["codes"]  # the calls reach the ops, not only the argument parser
    assert report["codes"].get("3", 0) + report["codes"].get("4", 0) > 0, report["codes"]  # and their refusals
    AP.audit_store(AP.Box(root, base_env), monkeypatch, temp_ok=True)
    leaked = stamp.written([DATA, Path(base_env["CHATLMP_IESO_FILES"])], inside=[root])
    assert not leaked, leaked[:20]


def _market_tools(box) -> list[dict]:
    m = box.mcp("--all-tools")
    try:
        m.init()
        tools = m.request("tools/list")["result"]["tools"]
    finally:
        m.close()
    return [t for t in tools if t["name"].startswith(("markets_", "ieso_"))]


def test_every_market_tool_error_path_is_structured_and_the_server_lives(tmp_path, base_env):
    """The core's `_error_calls` over this market's tools. Its `_reference()` reads the core's generated tool list and
    skips when plug-ins are chosen, so the live list stands in for it here."""
    ML = core_suites.module(ROOT, "test_agent_mcp_load")  # the core's module, in this repository

    box = box_of(tmp_path / "box", base_env)
    tools = _market_tools(box)
    assert {t["name"] for t in tools} >= set(PLUGIN_TOOLS)
    original = ML._reference
    ML._reference = lambda: tools
    m = box.mcp("--all-tools")
    try:
        m.init()
        calls = ML._error_calls(m)
        alive = [m.call_msg("version", {}), m.message("ping")]
        m.send(*[c for c, _ in calls], *alive)
        got = m.collect([c["id"] for c, _ in calls] + [a["id"] for a in alive], timeout=240)
        first = m.request("tools/call", {"name": "ieso_oemp", "arguments": {"lfda": 1.0, "limit": 1}})
    finally:
        m.close()
        ML._reference = original
    wrong = []
    for c, code in calls:
        err = AP.tool_error(got[c["id"]])
        if code == "unknown":
            if err is None or err["code"] != "invalid_input" or "__bogus__" not in err["message"]:
                wrong.append((c["params"], err))
        elif err is None or err["code"] != code:
            wrong.append((c["params"], err))
    assert not wrong, wrong[:10]
    assert AP.tool_error(got[alive[0]["id"]]) is None and AP.tool_error(first) is None
    m.check_stream()
    assert not AP.TRACEBACK.search(m.stderr()), m.stderr()[-3000:]


def test_the_market_ops_write_nothing_beyond_their_result(tmp_path, base_env):
    box = box_of(tmp_path / "box", base_env)
    stamp = AP.Stamp(tmp_path / "stamp")
    for name, args in kit.OPS.items():
        if name != "markets.backcast":
            AP.check_cli(box.cli(*name.split("."), *args), {0})
    leaked = stamp.written([DATA, Path(base_env["CHATLMP_IESO_FILES"]), box.store, *box.stores.values()], inside=[])
    assert not [x for x in leaked if not x.endswith(".lock")], leaked[:20]


IMPORT_POINTS = ["ieso.import.kept-aside", "ieso.import.temp-written", "ieso.import.written"]


@pytest.mark.parametrize("point", IMPORT_POINTS)
def test_an_import_killed_at_each_point_loses_nothing_and_a_rerun_finishes(point, tmp_path, base_env):
    """`ieso import`, the package's one write path: a process SIGKILLed at each point leaves the name whole (the earlier
    file or the new one, never half of either), never loses the earlier file, and a rerun brings the folder to the
    uninterrupted import's state. A stray temporary file (a dot name no reader lists) is the most a kill leaves."""
    files = tmp_path / "files"
    name = "PUB_DATotals_20261106.xml"
    old_text = kit.S.fixtures()[name]
    new_text = old_text.replace("<CreatedAt>2026-11-05T13:30:08", "<CreatedAt>2026-11-05T13:31:08", 1)  # a re-issue
    assert new_text != old_text
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    (tmp_path / "a" / name).write_text(old_text, encoding="utf-8")
    (tmp_path / "b" / name).write_text(new_text, encoding="utf-8")
    box = box_of(tmp_path / "box", {**base_env, "CHATLMP_IESO_FILES": str(files)})
    first = AP.check_cli(box.cli("ieso", "import", "--files", str(tmp_path / "a" / name)), {0})
    assert first["counts"]["imported"] == 1
    target = files / "DATotals" / name
    hooks = box.hook({"main": "chatlmp.agent.cli", "pause": {point: 1}})
    proc = box.start("ieso", "import", "--files", str(tmp_path / "b" / name))
    AP.kill(AP.reached(hooks, point, proc=proc))
    proc.communicate(timeout=30)
    box.unhook()
    assert target.read_text(encoding="utf-8") in (old_text, new_text)  # whole, whichever it is
    kept = [p for p in target.parent.iterdir() if p.name.startswith("PUB_") and p != target]
    if point != "ieso.import.written" or target.read_text(encoding="utf-8") == new_text:
        assert [p.read_text(encoding="utf-8") for p in kept] == [old_text], kept  # the earlier file is never lost
    again = AP.check_cli(box.cli("ieso", "import", "--files", str(tmp_path / "b" / name)), {0})
    assert again["counts"]["refused"] == 0, again
    assert target.read_text(encoding="utf-8") == new_text
    kept = [p for p in target.parent.iterdir() if p.name.startswith("PUB_") and p != target]
    assert [p.read_text(encoding="utf-8") for p in kept] == [old_text], kept
    strays = [p.name for p in target.parent.iterdir() if p.name.startswith(".")]
    assert all(s.startswith(".import-") and s.endswith(".part") for s in strays), strays
