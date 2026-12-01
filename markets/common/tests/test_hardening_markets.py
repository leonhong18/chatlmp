"""The core's agent-hardening suites with the `markets.*` ops registered (docs/guide/markets.md, "Hardening"; the core's
docs/testing.md, "The agent hardening suites"): real CLI and MCP processes on one store, the same `markets.backcast`
request from several processes at once, runners SIGKILLed at named test-hook points, the seeded flag fuzz, MCP under
load. The helpers are the core's own (`Box`, `released`, `Mcp`, `audit_store`, `reached`, `kill`; the fuzz generator and
the MCP error-path test) at the pinned revision, through `testing.core_suite`.

Reuse notes (why some of the core's suites are re-scoped rather than run as they are): the core's stress, crash and
fuzz tests fix their scenarios on `ieee118` solves and core sweeps, which a markets plug-in does not have; their
machinery is reused below on `markets.backcast`, which is the markets write path. The core's tool-list-is-the-reference
test needs the generated docs/reference it skips under plug-ins, and its mid-PyPSA-import test exercises a core import
this package does not make; the burst test below is its markets counterpart."""
from __future__ import annotations

import json
import re
from pathlib import Path

import pandas as pd
import pytest

import conftest as C
from chatlmp_markets import testing as kit
import toy_hours

pytestmark = pytest.mark.hardening

ROOT = Path(__file__).resolve().parents[1]
PLUGINS = "chatlmp_markets.plugin,fx_mkt_full,fx_mkt_bare"
procs = kit.core_suite(ROOT, "agent_procs")
Box, released, audit_store, check_cli, reached, kill, tool_error = (
    procs.Box, procs.released, procs.audit_store, procs.check_cli, procs.reached, procs.kill, procs.tool_error)

E2 = ("markets", "backcast", "--market", "fx_full", "--rung", "E2")
JOB_RUNNER = "chatlmp.agent.jobs"
OPS = ["markets.backcast", "markets.constraints", "markets.decompose", "markets.guide", "markets.list", "markets.losses",
       "markets.mitigation", "markets.nodes", "markets.params", "markets.sf"]
DAYS = ["2026-01-05", "2026-01-06"]


def base_env(box_root: Path, **extra) -> dict:
    return C.sandbox_env(**{"CHATLMP_PLUGINS": PLUGINS, "FX_MARKETS_ROOT": str(box_root / "fx"), **extra})


def box_at(root: Path, hooks: dict | None = None) -> Box:
    root.mkdir(parents=True, exist_ok=True)
    return Box(root, base_env(root), hooks)


def calls_of(box: Box) -> list[tuple[str, str, int]]:
    return toy_hours.calls(box.root / "fx" / "model")


def store_rows(box: Box, variant: str = "base") -> dict[str, pd.DataFrame]:
    folder = box.root / "fx" / "results" / variant
    return {p.stem: pd.read_parquet(p) for p in sorted(folder.glob("*.parquet"))}  # a torn file raises here


def job_of(h: dict) -> str:
    j = h["job"]
    return j["id"] if isinstance(j, dict) else j


def scores(doc: dict) -> dict:
    return {k: doc[k] for k in ("market", "rung", "variant", "days", "days_without_data", "ok", "bars", "scores")}


# ---- the same request across processes ----------------------------------------------------------------------------
def test_the_same_backcast_from_several_processes_is_one_job(tmp_path, monkeypatch):
    """Five processes released together with one E2 request: one job, one run of each hour, one identical answer. The
    runner waits at a named point so every submission meets a job already running."""
    box = box_at(tmp_path / "box")
    hooks = box.hook({"main": JOB_RUNNER, "pause": {"jobs.result-written": 1}})
    calls = [(*E2, "--detach")] * 5
    recs = released(box, calls)
    docs = [check_cli(r, {0}) for r in recs]
    jids = {job_of(d) for d in docs}
    assert len(jids) == 1, jids
    jid = jids.pop()
    reached(hooks, "jobs.result-written")
    (hooks / "jobs.result-written.go").touch()
    assert check_cli(box.cli("jobs", "wait", jid, "--timeout-s", "120"), {0})["state"] == "done"
    res = check_cli(box.cli("jobs", "results", jid), {0})
    assert res["days"] == DAYS and res["ok"]
    assert [d.name for d in box.run_dirs()] == [jid]
    assert len(calls_of(box)) == len(set(calls_of(box))) == 48, "an hour was re-cleared"
    rows = store_rows(box)
    assert sorted(rows) == DAYS and all(len(v) == 24 and v["hour"].is_unique for v in rows.values())
    box.unhook()
    # asked again later, from another process: the finished job answers, nothing is re-cleared
    again = check_cli(box.cli(*E2), {0})
    assert scores(again) == scores(res) and len(calls_of(box)) == 48
    audit_store(box, monkeypatch)


def test_overlapping_backcasts_do_not_lose_rows(tmp_path, monkeypatch):
    """Different requests on one result store at once: every hour ends up stored, once, and every day file reads whole.
    (Each op saves whole days; `test_write_path_hooks.py` holds the lock against saves of different hours of one day.)"""
    box = box_at(tmp_path / "box", {"delay": {"markets.store.day-written": 0.05, "markets.replace.2026-01-05.parquet": 0.05}})
    calls = [(*E2,), (*E2, "--days", "1"), (*E2, "--start", "2026-01-06", "--days", "1"), (*E2, "--variant", "plus"),
             (*E2, "--variant", "plus", "--days", "1"), ("markets", "backcast", "--market", "fx_full", "--rung", "E0")]
    for r in released(box, calls):
        check_cli(r, {0})
    box.unhook()
    for variant in ("base", "plus"):
        rows = store_rows(box, variant)
        assert sorted(rows) == DAYS and all(len(v) == 24 and v["hour"].is_unique for v in rows.values()), variant
    audit_store(box, monkeypatch)


# ---- the same request in processes with different hash seeds -----------------------------------------------------------
SEEDED = ["chatlmp_markets.plugin", "fx_mkt_full", "fx_mkt_seed"]
EVERY_OP = [("markets", "list", "--market", "fx_seed"), ("markets", "guide", "--market", "fx_seed"),
            ("markets", "decompose", "--market", "fx_seed", "--day", "2026-01-05"),
            ("markets", "constraints", "--market", "fx_seed", "--day", "2026-01-05"),
            ("markets", "losses", "--market", "fx_seed", "--day", "2026-01-05"),
            ("markets", "sf", "--market", "fx_seed", "--day", "2026-01-05"),
            ("markets", "nodes", "--market", "fx_seed", "--day", "2026-01-05"),
            ("markets", "params", "--market", "fx_seed", "--at", "2026-01-05"),
            ("markets", "mitigation", "--market", "fx_seed", "--case", "peak")]
E2S = ("markets", "backcast", "--market", "fx_seed", "--rung", "E2")


def seeded_box(root: Path, seed: int | None = None, hooks: dict | None = None) -> Box:
    root.mkdir(parents=True, exist_ok=True)
    box = Box(root, base_env(root, CHATLMP_PLUGINS=",".join(SEEDED)), hooks)
    if seed is not None:
        box.env["PYTHONHASHSEED"] = str(seed)
    return box


def test_a_markets_definition_digests_alike_in_every_process(tmp_path):
    """The bug this holds: a digest of `repr(market)` follows each process's hash seed through a frozenset's order."""
    import subprocess
    import sys

    code = ("import hashlib, json; from chatlmp_markets import registry; from chatlmp_markets.commands import common as K\n"
            "m = registry.get('fx_seed'); print(json.dumps([K.market_stamp(m)['definition'], hashlib.sha256(repr(m).encode()).hexdigest()]))")
    env = base_env(tmp_path, CHATLMP_PLUGINS=",".join(SEEDED))
    got = [json.loads(subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120,
                                     env={**env, "PYTHONHASHSEED": str(s)}, check=True).stdout.strip().splitlines()[-1])
           for s in range(1, 7)]
    assert len({g[0] for g in got}) == 1, got
    assert len({g[1] for g in got}) > 1, "repr agreed across seeds: this market cannot show the bug"


def test_the_digest_is_stable_for_what_json_cannot_hold():
    from chatlmp_markets.commands.common import _stable

    def f():
        pass

    assert _stable(f).endswith("test_the_digest_is_stable_for_what_json_cannot_hold.<locals>.f")
    assert " at 0x" not in str(_stable(object()))


@pytest.mark.parametrize("args", EVERY_OP, ids=[a[1] for a in EVERY_OP])
def test_every_ops_run_id_is_the_same_in_every_process(tmp_path, args):
    box = seeded_box(tmp_path / "box")
    runs = set()
    for seed in (1, 2, 3):
        box.env["PYTHONHASHSEED"] = str(seed)
        runs.add(check_cli(box.cli(*args), {0})["provenance"]["run"])
    assert len(runs) == 1, runs


def test_the_same_backcast_under_different_hash_seeds_is_one_job(tmp_path):
    first = seeded_box(tmp_path / "box", 1, {"main": JOB_RUNNER, "pause": {"jobs.result-written": 1}})
    jids = set()
    for s in (1, 2, 3, 4):
        first.env["PYTHONHASHSEED"] = str(s)
        jids.add(job_of(check_cli(first.cli(*E2S, "--detach"), {0})))
    assert len(jids) == 1, jids
    jid = jids.pop()
    reached(first.root / "hooks", "jobs.result-written")
    (first.root / "hooks" / "jobs.result-written.go").touch()
    first.env["PYTHONHASHSEED"] = "5"
    assert check_cli(first.cli("jobs", "wait", jid, "--timeout-s", "120"), {0})["state"] == "done"
    assert [d.name for d in first.run_dirs()] == [jid] and len(calls_of(first)) == 48


def test_a_killed_backcast_resumes_from_a_process_with_another_hash_seed(tmp_path, monkeypatch, capsys):
    box = seeded_box(tmp_path / "box", 1, {"main": JOB_RUNNER, "pause": {"markets.backcast.day-saved": 1}})
    jid = job_of(check_cli(box.cli(*E2S, "--detach"), {0}))
    kill(reached(box.root / "hooks", "markets.backcast.day-saved"))
    box.unhook()
    box.env["PYTHONHASHSEED"] = "2"
    done = check_cli(box.cli("jobs", "resume", jid, "--wait-s", "180"), {0})
    assert done["job"]["id"] == jid and done["job"]["state"] == "done" and done["days"] == DAYS
    box.env["PYTHONHASHSEED"] = "3"
    again = check_cli(box.cli(*E2S), {0})
    assert job_of(again) == jid


# ---- stress: everything at once -------------------------------------------------------------------------------------
READS = [("markets", "list"), ("markets", "decompose", "--market", "fx_full", "--day", "2026-01-05", "--limit", "2"),
         ("markets", "constraints", "--market", "fx_full", "--day", "2026-01-05"),
         ("markets", "losses", "--market", "fx_full", "--limit", "2"), ("markets", "sf", "--market", "fx_full", "--limit", "2"),
         ("markets", "nodes", "--market", "fx_full", "--day", "2026-01-05"), ("markets", "params", "--market", "fx_full"),
         ("markets", "mitigation", "--market", "fx_full", "--case", "peak"), ("markets", "guide", "--market", "fx_full"),
         ("markets", "decompose", "--market", "fx_bare")]


def _mcp_wave(m) -> list[dict]:
    full = {"market": "fx_full"}
    msgs = [m.call_msg("markets_list", {}), m.call_msg("markets_decompose", {**full, "day": "2026-01-05", "limit": 2}),
            m.call_msg("markets_sf", {**full, "limit": 2}), m.call_msg("markets_losses", {**full, "limit": 2}),
            m.call_msg("markets_guide", {}),
            m.call_msg("markets_backcast", {"market": "fx_full", "rung": "E2", "wait_s": 0}),
            m.call_msg("markets_backcast", {"market": "fx_full", "rung": "E0"}),
            m.call_msg("markets_decompose", {"market": "fx_bare"})]
    return msgs


def test_mcp_servers_and_cli_processes_on_one_store(tmp_path, monkeypatch):
    box = box_at(tmp_path / "box", {"delay": {"markets.store.day-written": 0.02, "store.replace.job.json": 0.01}})
    stamp = procs.Stamp(tmp_path / "stamp")
    servers = [box.mcp("--all-tools") for _ in range(2)]
    try:
        for m in servers:
            m.init()
        waves = [_mcp_wave(m) for m in servers]
        recs = released(box, [*READS, (*E2, "--detach"), (*E2, "--detach")], then=lambda: [m.send(*w) for m, w in zip(servers, waves)])
        replies = [m.collect([x["id"] for x in w]) for m, w in zip(servers, waves)]
        for r in recs:
            check_cli(r)
        jid = job_of(procs.one_document(recs[-1]["stdout"], "E2"))
        waited = check_cli(box.cli("jobs", "wait", jid, "--timeout-s", "180"), {0})
    finally:
        for m in servers:
            m.close()
    box.unhook()
    assert waited["state"] == "done"
    assert not [(m["params"]["name"], tool_error(g[m["id"]])) for w, g in zip(waves, replies) for m in w
                if tool_error(g[m["id"]]) and tool_error(g[m["id"]])["code"] == "internal"]
    for w, g in zip(waves, replies):
        errs = [tool_error(g[x["id"]]) for x in w]
        bare = errs[-1]
        assert bare and bare["code"] == "unavailable", errs
    for m in servers:
        m.check_stream()
        assert not procs.TRACEBACK.search(m.stderr()), m.stderr()[-3000:]
    assert calls_of(box) and len(calls_of(box)) == len(set(calls_of(box))) == 48
    audit_store(box, monkeypatch)
    leaked = stamp.written([tmp_path, Path(base_env(tmp_path)["CHATLMP_DATA"])], inside=[box.root])
    assert not leaked, leaked[:20]


# ---- kills at named points --------------------------------------------------------------------------------------------
POINTS = [("markets.backcast.chunk", 1, JOB_RUNNER, "the first chunk cleared, nothing saved"),
          ("markets.replace.2026-01-05.parquet", 1, JOB_RUNNER, "a day file written, not yet renamed"),
          ("markets.store.day-written", 1, JOB_RUNNER, "the day file in place, the next day's finalize not run"),
          ("markets.backcast.day-saved", 1, JOB_RUNNER, "the first day saved, the second still to clear"),
          ("jobs.result-written", 1, JOB_RUNNER, "the result written, its state not yet recorded"),
          ("markets.backcast.day-saved", 1, "chatlmp.agent.cli", "a foreground job: the CLI process is the runner")]


@pytest.fixture(scope="module")
def reference(tmp_path_factory):
    box = box_at(tmp_path_factory.mktemp("reference") / "box")
    return scores(check_cli(box.cli(*E2), {0}))


@pytest.mark.parametrize("point,hit,main,what", POINTS, ids=[f"{p[0]}-{p[2].rsplit('.', 1)[1]}" for p in POINTS])
def test_a_backcast_killed_at_a_point_resumes_to_the_uninterrupted_scoreboard(point, hit, main, what, tmp_path, reference,
                                                                               monkeypatch, capsys):
    box = box_at(tmp_path / "box")
    monkeypatch.setenv("CHATLMP_AGENT_DATA", str(box.store))
    monkeypatch.chdir(box.work)
    hooks = box.hook({"main": main, "pause": {point: hit}})
    if main == JOB_RUNNER:
        jid, proc = job_of(check_cli(box.cli(*E2, "--detach"), {0})), None
    else:
        proc = box.start(*E2)
    pid = reached(hooks, point, proc=proc)
    if proc is not None:
        jid = next(d.name for d in box.run_dirs())
    before = {k: len(v) for k, v in store_rows(box).items()}
    kill(pid)
    if proc is not None:
        proc.communicate(timeout=30)
    box.unhook()

    def here(*args):
        return procs.in_process(capsys, *args)

    # the dead runner reads lost at once; nothing reads done; the files it left read whole
    assert check_cli(here("jobs", "status", jid), {0})["state"] == "lost", what
    r = here("jobs", "results", jid)
    assert r["code"] == 7 and check_cli(r)["error"]["code"] == "cancelled", r["stdout"][:500]
    audit_store(box, monkeypatch, temp_ok=True)
    assert {k: len(v) for k, v in store_rows(box).items()} == before, "the dead runner's files changed"

    # resume re-clears only what was not saved, and the scoreboard equals the uninterrupted one
    done = check_cli(box.cli("jobs", "resume", jid, "--wait-s", "180"), {0})
    assert done["job"]["id"] == jid and done["job"]["state"] == "done"
    assert scores(done) == reference, what
    rows = store_rows(box)
    assert sorted(rows) == DAYS and all(len(v) == 24 and v["hour"].is_unique for v in rows.values())
    made = calls_of(box)
    assert len(set(made)) == 48
    for key, n in before.items():  # a saved day is never re-cleared
        assert n == 24 and not [c for c in made if c[1] == key and made.count(c) > 1], (key, what)
    # nothing the crash left wedges a later call: the same request answers from the finished job
    again = check_cli(box.cli(*E2), {0})
    assert scores(again) == reference and job_of(again) == jid
    audit_store(box, monkeypatch)


# ---- the seeded flag fuzz ----------------------------------------------------------------------------------------------
FUZZ = r"""
import contextlib, io, json, random, sys, traceback
sys.path.append(sys.argv[1])
import test_agent_cli_fuzz as F
from chatlmp.agent.cli import main
from chatlmp.agent.ops import registry
from chatlmp_markets.commands.common import MarketOp
# the generic market ops only: the verifier and the data release (verify, fetch, build) read and write files of
# their own and are tested in their own suites
ops = sorted((o for n, o in registry().items() if n.startswith("markets.") and isinstance(o, MarketOp)),
             key=lambda o: o.name)
F.CHEAP = F.CHEAP | {o.name for o in ops}
F.IDISH = F.IDISH | {"market", "source", "constraint", "location", "variant", "interval", "prefix", "rung"}
VALID = ["fx_full", "fx_bare", "E0", "E1", "E2", "base", "peak", "C1", "PJM", "2026-01-05", "2026-01-06"]
F._files(__import__("pathlib").Path("."))
r, bad, reached = random.Random(int(sys.argv[2])), [], {}
BASE = {"markets.mitigation": ["--case", "peak"]}
for _ in range(int(sys.argv[3])):
    argv = F._example(r, ops, VALID)
    words = 2 if ".".join(argv[:2]) in {o.name for o in ops} else 1
    if r.random() < 0.7:  # a valid call underneath: argparse keeps the last of a repeated flag, so the fuzz's values win
        name = ".".join(argv[:words])
        argv[words:words] = ["--market", "fx_full", *BASE.get(name, [])]
    if argv[:2] == ["markets", "backcast"] and r.random() < 0.5:
        argv += ["--rung", r.choice(["E0", "E1", "E2"])]
    out, err = io.StringIO(), io.StringIO()
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(list(argv))
    except BaseException:
        bad.append((argv, "escaped main:\n" + traceback.format_exc()[-1500:]))
        continue
    why = F._check({"argv": ["chatlmp", *argv], "code": code, "stdout": out.getvalue(), "stderr": err.getvalue()})
    if why:
        bad.append((argv, why))
    if code == 0:
        reached[".".join(argv[:2])] = reached.get(".".join(argv[:2]), 0) + 1
print(json.dumps({"bad": bad, "reached": reached}))
"""


def _fuzz(tmp_path, seed: int, n: int) -> dict:
    import subprocess
    import sys

    box = box_at(tmp_path / "box")
    tests = str(kit.core_clone(ROOT) / "tests")
    stamp = procs.Stamp(tmp_path / "stamp")
    p = subprocess.run([sys.executable, "-c", FUZZ, tests, str(seed), str(n)], capture_output=True, text=True,
                       env=box.env, cwd=box.work, timeout=540, stdin=subprocess.DEVNULL)
    assert p.returncode == 0, p.stderr[-4000:]
    doc = json.loads(p.stdout.strip().splitlines()[-1])
    fuzz = kit.core_suite(ROOT, "test_agent_cli_fuzz")
    assert not doc["bad"], fuzz._report([(a, w) for a, w in doc["bad"]])
    leaked = stamp.written([tmp_path, Path(base_env(tmp_path)["CHATLMP_DATA"])], inside=[box.root])
    assert not leaked, leaked[:20]
    return doc


def test_generated_calls_keep_the_contract_in_process(tmp_path):
    doc = _fuzz(tmp_path, 20261108, 600)
    missed = {o for o in OPS if not doc["reached"].get(o)}
    assert not missed, f"the fuzz never got a successful answer from {missed}: it is not reaching their code"


GENERATE = r"""
import json, random, sys
sys.path.append(sys.argv[1])
import test_agent_cli_fuzz as F
from chatlmp.agent.ops import registry
from chatlmp_markets.commands.common import MarketOp
# the generic market ops only: the verifier and the data release (verify, fetch, build) read and write files of
# their own and are tested in their own suites
ops = sorted((o for n, o in registry().items() if n.startswith("markets.") and isinstance(o, MarketOp)),
             key=lambda o: o.name)
F.CHEAP = F.CHEAP | {o.name for o in ops}
F.IDISH = F.IDISH | {"market", "source", "constraint", "location", "variant", "interval", "prefix", "rung"}
r = random.Random(int(sys.argv[2]))
out = [F._example(r, ops, ["fx_full", "fx_bare", "E0", "base", "2026-01-05"]) for _ in range(int(sys.argv[3]))]
print(json.dumps(out))
"""


def test_generated_calls_keep_the_contract_as_processes(tmp_path, monkeypatch):
    """A sample of the core's generated calls as real processes: one JSON document, a documented exit code, no traceback."""
    import subprocess
    import sys
    from concurrent.futures import ThreadPoolExecutor

    fuzz = kit.core_suite(ROOT, "test_agent_cli_fuzz")
    box = box_at(tmp_path / "box")
    fuzz._files(box.work)
    tests = str(kit.core_clone(ROOT) / "tests")
    p = subprocess.run([sys.executable, "-c", GENERATE, tests, "20261109", "24"], capture_output=True, text=True,
                       env=box.env, cwd=box.work, timeout=300, stdin=subprocess.DEVNULL)
    assert p.returncode == 0, p.stderr[-2000:]
    calls = json.loads(p.stdout.strip().splitlines()[-1])
    with ThreadPoolExecutor(4) as pool:
        recs = list(pool.map(lambda a: box.cli(*a, timeout=180), calls))
    bad = [(rec["argv"], fuzz._check(rec)) for rec in recs if fuzz._check(rec)]
    assert not bad, fuzz._report(bad)
    audit_store(box, monkeypatch)


# ---- MCP under load ------------------------------------------------------------------------------------------------
def test_every_markets_tool_error_path_is_a_structured_error_and_the_server_lives(tmp_path, monkeypatch):
    """The core's own check (tests/test_agent_mcp_load.py), on this plug-in's tools (`testing.mcp_error_paths`)."""
    env = base_env(tmp_path)
    box = Box(tmp_path / "list", env)
    m = box.mcp("--all-tools")
    try:
        m.init()
        tools = m.request("tools/list")["result"]["tools"]
    finally:
        m.close()
    ours = [t for t in tools if t["name"].startswith("markets_")]
    assert {o.replace(".", "_") for o in OPS} <= {t["name"] for t in ours}, [t["name"] for t in ours]
    wrong = kit.mcp_error_paths(ROOT, tmp_path / "load", env, ours)
    assert not wrong, wrong[:10]


def test_the_first_calls_of_a_fresh_server_all_succeed(tmp_path):
    """A burst as a fresh server's first calls, racing the first plug-in load and the registry on the server's threads."""
    box = box_at(tmp_path / "box")
    m = box.mcp("--all-tools")
    try:
        m.init()
        full = {"market": "fx_full"}
        msgs = [m.call_msg(n, a) for n, a in
                [("markets_list", {}), ("markets_guide", full),
                 ("markets_decompose", {**full, "day": "2026-01-05", "limit": 1}), ("markets_sf", {**full, "limit": 1}),
                 ("markets_constraints", full), ("markets_params", full), ("markets_nodes", full)] * 3]
        m.send(*msgs)
        got = m.collect([x["id"] for x in msgs], timeout=180)
    finally:
        m.close()
    failed = [(x["params"]["name"], tool_error(got[x["id"]])) for x in msgs if tool_error(got[x["id"]])]
    assert not failed, failed
    m.check_stream()
    assert not procs.TRACEBACK.search(m.stderr()), m.stderr()[-3000:]
