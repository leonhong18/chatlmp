"""The agent hardening suites, with MISO's ops registered and the synthetic world filed (the core's docs/testing.md, "The
agent hardening suites"). What the core's suites do on IEEE 118 is done here on this market's ops, with the core's own
helpers (`tests/core_suites.py`): real CLI and MCP processes, processes released at a barrier, runners SIGKILLed at
named test-hook points, the seeded flag fuzz, and the MCP burst. Three more: `miso import` killed at its named points
and run again, adapter fuzz through the import's checks, and the same `markets.backcast` request across processes."""
from __future__ import annotations

import json
import os
import random
import shutil
import subprocess
import sys
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

import core_suites
from conftest import PLUGINS, SYNTHETIC, WORLD, fixture_files, invented_archive, sandbox_env

pytestmark = pytest.mark.hardening

AP = core_suites.load("agent_procs")
Box, Stamp, audit_store, check_cli, kill, reached, released, tool_error, in_process = (
    AP.Box, AP.Stamp, AP.audit_store, AP.check_cli, AP.kill, AP.reached, AP.released, AP.tool_error, AP.in_process)
RUNNER = "chatlmp.agent.jobs"
RDT = ("miso", "rdt", "--day", "2026-03-03")
ELMP = ("miso", "elmp-effect", "--day", "2026-03-03")
E1 = ("markets", "backcast", "--market", "miso", "--rung", "E1")
E2 = ("markets", "backcast", "--market", "miso", "--rung", "E2")
DECOMPOSE = ("markets", "decompose", "--market", "miso", "--day", "2026-03-03", "--limit", "3")
CONSTRAINTS = ("markets", "constraints", "--market", "miso", "--day", "2026-03-03")
MARKET_OPS = ("miso.rdt", "miso.elmp-effect", "markets.decompose", "markets.constraints", "markets.losses", "markets.sf",
              "markets.nodes", "markets.params", "markets.list", "markets.backcast")


def untimed(v):
    """A result without what differs between two runs of the same request (timings; the provenance's `created`)."""
    if isinstance(v, dict):
        return {k: untimed(x) for k, x in v.items() if k not in ("ms", "elapsed_s", "created", "cached", "dir", "job",
                                                                "progress", "run", "updated")}
    return [untimed(x) for x in v] if isinstance(v, list) else v


# ---- stress: real processes, released together ----------------------------------------------------------------------
def test_the_market_ops_under_real_concurrent_processes(world, tmp_path, env, monkeypatch):
    box = Box(tmp_path / "box", env, {"delay": {"store.replace.job.json": 0.02}})
    archive = WORLD / "archive"
    stamp = Stamp(tmp_path / "stamp")
    same = {"rdt": RDT, "elmp": ELMP, "e1": E1, "e2": E2}
    calls = [*(args for args in same.values() for _ in range(3)), DECOMPOSE, DECOMPOSE, CONSTRAINTS,
             ("markets", "params", "--market", "miso", "--prefix", "rdt."),
             ("miso", "rdt", "--day", "2026-03-20"),  # a refusal among them
             ("miso", "elmp-effect", "--location", "HUB")]
    servers = [box.mcp("--all-tools") for _ in range(2)]
    replies = {}
    try:
        for m in servers:
            m.init()

        def fire():
            for m in servers:
                msgs = [m.call_msg("miso_rdt", {"day": "2026-03-03", "wait_s": 120}),
                        m.call_msg("miso_elmp_effect", {"day": "2026-03-03", "wait_s": 120}),
                        m.call_msg("markets_decompose", {"market": "miso", "day": "2026-03-03", "limit": 3}),
                        m.call_msg("no_such_tool", {})]
                m.send(*msgs)
                replies[m] = msgs

        recs = released(box, calls, then=fire, timeout=400)
        for m, msgs in replies.items():
            got = m.collect([x["id"] for x in msgs], timeout=300)
            assert tool_error(got[msgs[0]["id"]]) is None and tool_error(got[msgs[1]["id"]]) is None
            assert tool_error(got[msgs[2]["id"]]) is None
            assert got[msgs[3]["id"]]["error"]["code"] == -32602
    finally:
        for m in servers:
            m.close()
    for m in servers:
        m.check_stream()
        assert not AP.TRACEBACK.search(m.stderr()), m.stderr()[-3000:]
    docs = [check_cli(r) for r in recs]
    for args in same.values():  # the same request: one run, one job
        idx = [i for i, c in enumerate(calls) if c == args]
        assert all(recs[i]["code"] == 0 for i in idx), [recs[i]["stdout"][:500] for i in idx]
        assert len({docs[i]["provenance"]["run"] for i in idx}) == 1, args
        assert len({(docs[i].get("job") or {}).get("id") for i in idx}) == 1, args
    assert docs[-2]["error"]["code"] == "not_found"
    audit_store(box, monkeypatch)
    leaked = stamp.written([archive, Path(env["CHATLMP_DATA"]) / "markets"], inside=[box.root, WORLD / "masked"])
    markets = Path(env["CHATLMP_DATA"]) / "markets"
    allowed = {str(markets), str(markets / "miso")}  # E2's stamped results (its cache) and the folders that hold them
    assert not [p for p in leaked if "/backcast" not in p and p not in allowed], leaked[:20]


# ---- crash and resume at named points ---------------------------------------------------------------------------------
POINTS = [("jobs.result-written", RUNNER, RDT, "the result written, its state not yet recorded"),
          ("jobs.result-written", RUNNER, ELMP, "the result written, its state not yet recorded"),
          ("store.replace.job.json", RUNNER, RDT, "job.json's first rewrite, written but not renamed"),
          ("jobs.result-written", RUNNER, E1, "a back-cast's result written, its state not yet recorded"),
          ("jobs.result-written", RUNNER, E2, "an E2 re-clear's result written, its state not yet recorded"),
          ("jobs.result-written", "chatlmp.agent.cli", E1, "a foreground job: the CLI process is the runner")]


@pytest.fixture(scope="module")
def reference(world, env, tmp_path_factory):
    box = Box(tmp_path_factory.mktemp("reference"), env)
    return {c: check_cli(box.cli(*c), {0}) for c in (RDT, ELMP, E1, E2)}


@pytest.mark.parametrize("point,main,command,what", POINTS, ids=[f"{p[0]}-{p[2][0]}-{p[2][1]}-{i}" for i, p in enumerate(POINTS)])
def test_a_runner_killed_at_a_point_resumes_to_the_uninterrupted_result(point, main, command, what, tmp_path, env, reference,
                                                                        monkeypatch, capsys):
    box = Box(tmp_path / "box", env)
    monkeypatch.setenv("CHATLMP_AGENT_DATA", str(box.store))
    monkeypatch.chdir(box.work)
    hooks = box.hook({"main": main, "pause": {point: 1}})
    if main == RUNNER:
        h = check_cli(box.cli(*command, "--detach"), {0})
        jid, proc = h["job"] if isinstance(h["job"], str) else h["job"]["id"], None
    else:
        proc = box.start(*command)
    pid = reached(hooks, point, proc=proc)
    if proc is not None:
        jid = next(d.name for d in box.run_dirs())
    kill(pid)
    if proc is not None:
        proc.communicate(timeout=30)
    box.unhook()
    # never reads done without a whole result; the dead runner reads lost
    st = check_cli(box.cli("jobs", "status", jid), {0})
    assert st["state"] == "lost", f"{what}: the dead runner reads {st['state']}"
    audit_store(box, monkeypatch, temp_ok=True)
    out = check_cli(box.cli("jobs", "resume", jid, "--wait-s", "300"), {0})
    assert out["job"]["id"] == jid and out["job"]["state"] == "done"
    assert untimed(out) == untimed(reference[command]), what
    again = check_cli(box.cli(*command), {0})
    assert again["job"]["id"] == jid and again["provenance"]["cached"] is True
    check_cli(box.cli("jobs", "list"), {0})
    audit_store(box, monkeypatch, temp_ok=point == "store.replace.job.json")


# ---- the same request across processes ----------------------------------------------------------------------------------
def test_a_request_is_one_job_under_any_hash_seed(world, tmp_path, env):
    """Processes whose hash seeds differ, one after another on one store: one run and one job, the later ones answered
    from it. The market holds frozenset fields, whose `repr` follows the seed, so this fails on any fingerprint of it."""
    from chatlmp_miso.market import MARKET

    assert any(isinstance(r.products, frozenset) and len(r.products) > 1 for r in MARKET.requirements)
    box = Box(tmp_path / "box", env)
    for command in (E1, RDT):
        docs = []
        for seed in ("0", "1", "2", "20261108"):
            box.env["PYTHONHASHSEED"] = seed
            docs.append(check_cli(box.cli(*command), {0}))
        assert len({d["provenance"]["run"] for d in docs}) == 1, command
        assert len({d["job"]["id"] for d in docs}) == 1, command
        assert all(d["provenance"]["cached"] is True for d in docs[1:]), command
        assert all(untimed(d) == untimed(docs[0]) for d in docs[1:]), command


def test_the_same_backcast_from_many_processes_is_one_job(world, tmp_path, env, monkeypatch):
    """Five processes released together, and an MCP server: one job, one result; a later process answers from it."""
    box = Box(tmp_path / "box", env)
    m = box.mcp("--all-tools")
    try:
        m.init()
        msg = m.call_msg("markets_backcast", {"market": "miso", "rung": "E1", "wait_s": 300})
        recs = released(box, [E1] * 5, then=lambda: m.send(msg), timeout=300)
        reply = m.collect([msg["id"]], timeout=300)[msg["id"]]
    finally:
        m.close()
    m.check_stream()
    docs = [check_cli(r, {0}) for r in recs]
    assert tool_error(reply) is None
    assert len({d["job"]["id"] for d in docs}) == 1 and len({d["provenance"]["run"] for d in docs}) == 1
    assert reply["result"]["structuredContent"]["job"]["id"] == docs[0]["job"]["id"]
    assert len(box.run_dirs()) == 1
    later = check_cli(box.cli(*E1), {0})
    assert later["provenance"]["cached"] is True and untimed(later) == untimed(docs[0])
    audit_store(box, monkeypatch)


def test_a_re_clear_from_many_processes_agrees(world, tmp_path, env):
    box = Box(tmp_path / "box", env)
    recs = released(box, [E2] * 4, timeout=300)
    docs = [check_cli(r, {0}) for r in recs]
    assert len({d["job"]["id"] for d in docs}) == 1
    assert all(untimed(d) == untimed(docs[0]) for d in docs)


# ---- the seeded flag fuzz ------------------------------------------------------------------------------------------------
def test_generated_market_calls_keep_the_contract(world, tmp_path, env):
    """The core's generator on this market's ops: most values malformed, and `market` often really `miso`, so real work
    runs too. Each call answers one JSON document with a documented exit code (never 1), no traceback, nothing written
    outside the box."""
    fuzz = core_suites.load("test_agent_cli_fuzz")
    box = Box(tmp_path / "box", env)
    fuzz._files(box.work)
    code = r"""
import json, random, sys
sys.path.insert(0, sys.argv[1])
import test_agent_cli_fuzz as fuzz
from chatlmp.agent.ops import registry
MARKET_OPS = set(json.loads(sys.argv[2]))
fuzz.CHEAP = fuzz.CHEAP | MARKET_OPS
fuzz.IDISH = fuzz.IDISH | {"market"}
ops = sorted((o for n, o in registry().items() if n in MARKET_OPS), key=lambda o: o.name)
assert {o.name for o in ops} == MARKET_OPS, sorted(o.name for o in ops)
r = random.Random(20261108)
print(json.dumps([fuzz._example(r, ops, ["miso", "2026-03-03"]) for _ in range(150)]))
"""
    p = subprocess.run([sys.executable, "-c", code, str(core_suites.core_root() / "tests"), json.dumps(MARKET_OPS)],
                       capture_output=True, text=True, env=env, timeout=120)
    assert p.returncode == 0, p.stderr[-2000:]
    calls = json.loads(p.stdout.strip().splitlines()[-1])
    stamp = Stamp(tmp_path / "stamp")
    with ThreadPoolExecutor(6) as pool:
        recs = list(pool.map(lambda argv: box.cli(*argv, timeout=180), calls))
    bad = [(rec["argv"], why) for rec in recs if (why := fuzz._check(rec))]
    assert not bad, fuzz._report(bad)
    (box.work / "unreadable.json").chmod(0o600)
    leaked = stamp.written([WORLD / "archive", Path(env["CHATLMP_DATA"])], inside=[box.root])
    assert not leaked, leaked[:20]


# ---- MCP under load ------------------------------------------------------------------------------------------------------
def test_every_tools_error_path_is_a_structured_error_with_the_market_tools(world, tmp_path, env, monkeypatch):
    """The core's burst, on a server with MISO loaded (`chatlmp_markets.testing.mcp_error_paths`: the core's own test
    runs the core alone): every MISO and markets tool's unknown, null and wrong-type arguments answer the structured
    error, the JSON-RPC errors hold, and the server still serves."""
    from chatlmp_markets import testing as kit

    box = Box(tmp_path / "live", env)
    m = box.mcp("--all-tools")
    try:
        m.init()
        live = m.request("tools/list")["result"]["tools"]
    finally:
        m.close()
    ours = [t for t in live if t["name"].startswith(("miso_", "markets_"))]
    assert {"miso_rdt", "miso_elmp_effect", "miso_import", "markets_backcast"} <= {t["name"] for t in ours}
    wrong = kit.mcp_error_paths(core_suites.core_root(), tmp_path / "burst", env, ours)
    assert not wrong, wrong[:10]


def test_the_first_calls_of_a_fresh_server_succeed(world, tmp_path, env):
    box = Box(tmp_path, env)
    m = box.mcp("--all-tools")
    try:
        m.init()
        msgs = [m.call_msg("miso_rdt", {"day": "2026-03-03", "wait_s": 120}),
                m.call_msg("miso_elmp_effect", {"day": "2026-03-03", "wait_s": 120}),
                m.call_msg("markets_decompose", {"market": "miso", "day": "2026-03-03", "limit": 1}),
                m.call_msg("miso_rdt", {"day": "2026-03-03", "wait_s": 120})]
        m.send(*msgs)
        got = m.collect([x["id"] for x in msgs], timeout=300)
    finally:
        m.close()
    assert [tool_error(got[x["id"]]) for x in msgs] == [None] * 4
    m.check_stream()


# ---- `miso import` killed at its named points, then run again ---------------------------------------------------------
IMPORT = ("miso", "import", "--files")


def _saved(tmp_path) -> tuple[Path, Path, list[str]]:
    """A folder of files a person saved (invented ones, so the archive is marked invented), and the archive."""
    saved = tmp_path / "downloads"
    saved.mkdir()
    names = ["20260308_da_exante_lmp.csv", "20260307_da_bc.xls", "20261101_da_expost_ramp_mcp.xlsx", "20260308_nai.json"]
    for n in names:
        shutil.copy(SYNTHETIC / n, saved / n)
    return saved, invented_archive(tmp_path / "archive"), names


def _filed(archive: Path) -> list[str]:
    return sorted(p.name for p in archive.rglob("*") if p.is_file() and not p.name.startswith(".")
                  and p.name != "SYNTHETIC")


def _cli_import(saved: Path, env: dict, **kw):
    return subprocess.Popen([sys.executable, "-m", "chatlmp.agent.cli", *IMPORT, str(saved)], env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, stdin=subprocess.DEVNULL, **kw)


@pytest.mark.parametrize("point", ["miso.import.part", "miso.import.filed"])
def test_an_import_killed_at_a_point_then_run_again_files_each_report_once(point, tmp_path):
    saved, archive, names = _saved(tmp_path)
    before = {p.name: p.read_bytes() for p in saved.iterdir()}
    hooks_dir = tmp_path / "hooks"
    hooks_dir.mkdir()
    spec = hooks_dir / "spec.json"
    spec.write_text(json.dumps({"dir": str(hooks_dir), "pause": {point: 2}}))  # the second file, mid-import
    env = sandbox_env(CHATLMP_PLUGINS=PLUGINS, CHATLMP_MISO_ARCHIVE=str(archive), CHATLMP_TEST_HOOKS=str(spec))
    p = _cli_import(saved, env)
    pid = reached(hooks_dir, point, proc=p, timeout=180)
    kill(pid)
    p.communicate(timeout=30)
    env.pop("CHATLMP_TEST_HOOKS")
    r = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", *IMPORT, str(saved)], env=env, capture_output=True,
                       text=True, timeout=180, stdin=subprocess.DEVNULL)
    assert r.returncode == 0, r.stderr[-2000:] + r.stdout[-2000:]
    doc = json.loads(r.stdout.strip().splitlines()[-1])
    assert doc["counts"]["skipped"] == 0 and doc["counts"]["versioned"] == 0, doc
    assert {row["status"] for row in doc["rows"]} <= {"filed", "kept"}, doc["rows"]
    assert _filed(archive) == sorted(names), _filed(archive)  # each report once, under its own name
    assert not [x for x in archive.rglob("*.part")], "a part file was left"
    assert {p.name: p.read_bytes() for p in saved.iterdir()} == before, "the person's files were changed"


def test_a_second_import_waits_for_the_first_and_corrupts_nothing(tmp_path):
    saved, archive, names = _saved(tmp_path)
    hooks_dir = tmp_path / "hooks"
    hooks_dir.mkdir()
    spec = hooks_dir / "spec.json"
    spec.write_text(json.dumps({"dir": str(hooks_dir), "pause": {"miso.import.filed": 1}}))
    env = sandbox_env(CHATLMP_PLUGINS=PLUGINS, CHATLMP_MISO_ARCHIVE=str(archive), CHATLMP_TEST_HOOKS=str(spec))
    first = _cli_import(saved, env)
    pid = reached(hooks_dir, "miso.import.filed", proc=first, timeout=180)
    env.pop("CHATLMP_TEST_HOOKS")
    second = _cli_import(saved, env)
    try:
        second.wait(timeout=5)
        raise AssertionError("the second import ran while the first held the archive")
    except subprocess.TimeoutExpired:
        pass
    kill(pid)
    first.communicate(timeout=30)
    out, err = second.communicate(timeout=180)
    assert second.returncode == 0 and "Traceback" not in err, err[-2000:]
    doc = json.loads(out.strip().splitlines()[-1])
    assert {row["status"] for row in doc["rows"]} <= {"filed", "kept"}, doc["rows"]
    assert _filed(archive) == sorted(names)


# ---- adapter fuzz, through the import's checks -------------------------------------------------------------------------
def test_mutated_files_are_parsed_or_refused_never_a_crash(tmp_path):
    """Seeded damage to every synthetic report (cut, bytes flipped, a row duplicated, zip members damaged). The parser
    itself may only refuse with `FormatError` (`validate` would hide anything else as a rejection, so it is called
    second), and the filing path answers a verdict."""
    from chatlmp_miso import data as adapters
    from chatlmp_miso.data import FormatError
    from chatlmp_miso.data.inbox import validate

    r = random.Random(20261108)
    seen = 0
    for src in fixture_files():
        data = src.read_bytes()
        for k in range(10):
            out = bytearray(data)
            how = k % 5
            if how == 0:
                out = out[: r.randrange(len(out) + 1)]
            elif how == 1:
                for _ in range(1 + len(out) // 2000):
                    out[r.randrange(len(out))] = r.randrange(256)
            elif how == 2:
                lines = bytes(out).split(b"\n")
                i = r.randrange(len(lines))
                lines.insert(i, lines[i])
                out = bytearray(b"\n".join(lines))
            elif how == 3:
                lines = bytes(out).split(b"\n")
                lines = [l for i, l in enumerate(lines) if i != r.randrange(max(len(lines), 1))]
                out = bytearray(b"\n".join(lines))
            else:
                if src.suffix == ".zip":
                    buf = tmp_path / "z.zip"
                    with zipfile.ZipFile(buf, "w") as z:
                        z.writestr("wrong_name.txt", b"not the report")
                    out = bytearray(buf.read_bytes())
                else:
                    out = bytearray(b"\x00" * min(len(out), 64)) + out
            f = tmp_path / src.name
            f.write_bytes(bytes(out))
            try:
                adapters.parse(bytes(out), src.name)
            except FormatError:
                pass  # anything else raised here is the bug this test exists for
            v = validate(f)
            assert isinstance(v.ok, bool) and isinstance(v.reason, str), src.name
            seen += 1
    assert seen == 10 * len(fixture_files())


def test_damaged_files_in_the_archive_keep_the_ops_contract(world, tmp_path, env):
    """The reports that pass the inbox are not the only ones an op meets: seeded damage to filed reports, then every op
    that reads them. Each answers one JSON document with a documented exit code, never 1."""
    fuzz = core_suites.load("test_agent_cli_fuzz")
    root = tmp_path / "archive"
    shutil.copytree(WORLD / "archive", root)
    r = random.Random(7031)
    targets = [p for product in ("da_exante_lmp", "da_expost_lmp", "da_pbc", "da_bc", "rt_pbc", "rt_irsf")
               for p in (root / product).rglob("*") if p.is_file()]
    for f in targets:
        data = bytearray(f.read_bytes())
        for _ in range(1 + len(data) // 1500):
            data[r.randrange(len(data))] = r.randrange(256)
        f.write_bytes(bytes(data[: r.randrange(len(data) // 2, len(data) + 1)]))
    box = Box(tmp_path / "box", dict(env, CHATLMP_MISO_ARCHIVE=str(root)))
    calls = [("miso", "rdt", "--day", "2026-03-03", "--days", "2"), ("miso", "rdt", "--run", "rt"),
             ("miso", "elmp-effect", "--day", "2026-03-03", "--days", "2"),
             ("markets", "decompose", "--market", "miso"), ("markets", "constraints", "--market", "miso"),
             ("markets", "losses", "--market", "miso"), ("markets", "sf", "--market", "miso"),
             ("markets", "backcast", "--market", "miso", "--rung", "E1")]
    with ThreadPoolExecutor(4) as pool:
        recs = list(pool.map(lambda argv: box.cli(*argv, timeout=180), calls))
    bad = [(rec["argv"], why) for rec in recs if (why := fuzz._check(rec))]
    assert not bad, fuzz._report(bad)
