"""The agent contract (docs/agents.md, "Output conventions" and "Conformance"), checked mechanically.

The matrix runs every targeted command on every case as its own process, the way an agent does: one JSON document on
stdout that validates against the command's own output schema (JSON Schema Draft 2020-12), no NaN or Infinity, a
`provenance` block, exit 0 and an empty stderr. Long commands are started with --detach and followed with
`jobs status`, then either waited for (their result is checked too) or cancelled. A market case (a plug-in's PTDF-form
case with no network), when one is built, must be refused cleanly by every one of them. Then one test per exit code
2-8, discovery (help, examples, next steps, the guide, doctor) and determinism.

The processes run in the session's sandboxed data directory (the `env` fixture, tests/conftest.py), so nothing here
writes to the shared data.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pytest
from jsonschema import Draft202012Validator

from chatlmp import brand
from chatlmp.agent.cli import _rewrite, build_parser, main
from chatlmp.agent.errors import EXIT
from chatlmp.agent.ops import JobHandle, get, registry, run_op
from chatlmp.testing.cases import have as _have, market_cases, plugin_cases

# The cases the matrix runs on: the core's public cases, waited for, then every case a loaded plug-in registers (its
# jobs are cancelled once they start: a reconstructed grid's full runs take minutes). A case whose provider says
# `kind = "market"` has no network: every network command must refuse it.
CORE_GRID = ["ieee118", "ieee300", "texas2k"]
GRID = CORE_GRID + plugin_cases("grid")
MARKETS = market_cases()
TARGETED = sorted(o.name for o in registry().values() if o.targeted)
SAMPLE_DAY = str(Path(__file__).resolve().parents[1] / "examples" / "timeseries" / "texas2k-day.csv")  # any case can run it
TIMING = {"solve_ms", "factor_ms", "timings", "ms", "build_ms", "post_ms", "total_ms", "elapsed_s"}


def waited(op: str, case: str) -> bool:
    """Whether a job row waits for its result, or cancels the job (on a plug-in's case, and Texas2k's full AC N-1)."""
    return case in ("ieee118", "ieee300") or (case == "texas2k" and op != "n1")


# ---- the processes -------------------------------------------------------------------------------------------------
def gs(env: dict, *args: str, timeout: float = 600) -> dict:
    """One CLI process, as an agent runs it."""
    p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", *args], capture_output=True, text=True,
                       env=env, timeout=timeout, stdin=subprocess.DEVNULL)
    return {"argv": [brand.COMMAND, *args], "code": p.returncode, "stdout": p.stdout, "stderr": p.stderr}


def _reject(token):
    raise ValueError(f"{token} is not JSON")


def document(rec: dict) -> dict:
    """The one JSON document a run printed (NaN and Infinity are not JSON)."""
    lines = [x for x in rec["stdout"].splitlines() if x.strip()]
    assert len(lines) == 1, f"{rec['argv']}: {len(lines)} lines on stdout"
    return json.loads(lines[0], parse_constant=_reject)


def check(rec: dict, schema: dict, code: int = 0) -> dict:
    """The output contract of one successful run."""
    where = " ".join(rec["argv"])
    assert rec["code"] == code, f"{where}: exit {rec['code']}\n{rec['stdout'][:2000]}\n{rec['stderr'][-2000:]}"
    assert rec["stderr"] == "", f"{where}: stderr is not empty:\n{rec['stderr'][-2000:]}"
    doc = document(rec)
    Draft202012Validator(schema).validate(doc)
    assert isinstance(doc.get("provenance"), dict) and doc["provenance"]["tool"]["name"] == brand.COMMAND, where
    return doc


def check_error(rec: dict, code: str) -> dict:
    """The error contract: {"error": {code, message, fix}} on stdout and the code's exit status."""
    where = " ".join(rec["argv"])
    assert rec["code"] == EXIT[code], f"{where}: exit {rec['code']}, expected {EXIT[code]}\n{rec['stdout'][:2000]}"
    assert not re.search(r"Warning|Traceback", rec["stderr"]), f"{where}: {rec['stderr'][-2000:]}"
    doc = document(rec)
    err = doc["error"]
    assert err["code"] == code and isinstance(err["message"], str) and err["message"], where
    assert isinstance(err.get("fix"), str) and err["fix"], f"{where}: no fix"
    return doc


# ---- the matrix ----------------------------------------------------------------------------------------------------
def picks(case_id: str) -> dict:
    """Inputs for the commands that need some, from the case itself: the bus with the most capacity sends, the bus
    with the most load receives, and the most loaded branch whose outage islands nothing is the outage."""
    from chatlmp.session import Session

    s = Session(case_id)
    c = s.case
    cap = np.zeros(c.nb)
    np.add.at(cap, c.gen_bus, np.where(s.state.gen_on, s.state.pmax, 0.0))
    src, snk = int(c.bus[int(np.argmax(cap)), 0]), int(c.bus[int(np.argmax(s.pd)), 0])
    pf = np.abs(s.solve("dc")["dc"].pf)
    out = next(int(k) for k in np.argsort(-pf)[:50] if not s.lodf(int(k))["radial"])
    return {"src": f"bus:{src}", "snk": f"bus:{snk}", "out": str(out)}


def args_for(op: str, case: str, p: dict) -> list[str]:
    a = [*op.split("."), "--case", case]
    if op in ("ptdf", "otdf", "atc"):
        a += ["--source", p["src"], "--sink", p["snk"]]
    if op in ("lodf", "otdf"):
        a += ["--outage", p["out"]]
    if op == "sens.dlmp":
        a += ["--at", p["snk"]]
    if op == "sens.fd":
        a += ["--param", f"transfer source={p['src']} sink={p['snk']} mw=$x", "--at", "0", "--step", "10",
              "--metrics", f"branch.p[{p['out']}]"]
    if op == "timeseries":
        a += ["--inputs", SAMPLE_DAY, "--hours", "12"]
    return a


def _row(env: dict, op_name: str, case: str, p: dict) -> list[dict]:
    """Run one row: the command (and for a job, its follow-ups). Every step is kept for the assertions."""
    op = get(op_name)
    a = args_for(op_name, case, p)
    if case in MARKETS or not op.long:
        return [gs(env, *a)]
    steps = [gs(env, *a, "--detach")]
    try:
        jid = document(steps[0])["job"]
    except Exception:
        return steps
    jid = jid["id"] if isinstance(jid, dict) else jid  # a job already done answers with its result
    steps.append(gs(env, "jobs", "status", jid))
    if waited(op_name, case):
        steps.append(gs(env, "jobs", "wait", jid, "--timeout-s", "600"))
        steps.append(gs(env, "jobs", "results", jid, "--limit", "3"))
    else:
        steps.append(gs(env, "jobs", "cancel", jid))
        steps.append(gs(env, "jobs", "wait", jid, "--timeout-s", "600"))
    return steps


@pytest.fixture(scope="module")
def matrix(env) -> dict:
    ids = [c for c in [*GRID, *MARKETS] if _have(c)]
    inputs = {c: picks(c) if c not in MARKETS else {"src": "area:1", "snk": "area:2", "out": "0"} for c in ids}
    rows = [(o, c) for o in TARGETED for c in ids]
    with ThreadPoolExecutor(6) as pool:
        futs = {r: pool.submit(_row, env, r[0], r[1], inputs[r[1]]) for r in rows}
        return {r: f.result() for r, f in futs.items()}


@pytest.mark.parametrize("case", [*GRID, *MARKETS])
@pytest.mark.parametrize("op_name", TARGETED)
def test_contract(matrix, op_name, case):
    if (op_name, case) not in matrix:
        pytest.skip(f"{case} is not available here" if not _have(case) else f"{case} was not built when the matrix ran")
    op, steps = get(op_name), matrix[(op_name, case)]
    if case in MARKETS:  # a PTDF-form case: every network command refuses it, with a fix
        err = check_error(steps[0], "invalid_input")["error"]
        assert "market" in err["message"], err
        return
    schema = op.output_schema()
    first = check(steps[0], schema)
    if not op.long:
        assert first["command"] == op_name
        return
    status = check(steps[1], schema)
    assert status["command"] == op_name and status["state"] in ("queued", "running", "done")
    if waited(op_name, case):  # the handle when done, then the result itself
        assert check(steps[2], JobHandle.model_json_schema())["state"] == "done"
        res = check(steps[3], op.output.model_json_schema())
        assert res["command"] == op_name and res["provenance"]["case"]["id"] == case
        assert res["provenance"]["run"] == status["provenance"]["run"]  # the handle named the result's run
    else:  # cancelled: the wait reports how it ended
        check(steps[2], JobHandle.model_json_schema())
        if steps[3]["code"] == 0:
            assert document(steps[3])["state"] == "done"  # it finished before the cancel landed
        else:
            check_error(steps[3], "cancelled")


def test_matrix_size(matrix):
    """Every targeted command runs on every built case: at least 60 rows once five cases are built (the three public
    cases and two a plug-in adds)."""
    built = [c for c in [*GRID, *MARKETS] if _have(c)]
    assert set(matrix) == {(o, c) for o in TARGETED for c in built}
    assert len(matrix) >= 60 or len(built) < 5


def test_unrated_opf_is_a_result(capsys, ieee118):
    """The bug that started this file: IEEE 118 has no ratings, so the OPF's max loading is NaN, which used to fail
    the whole command with "Out of range float values are not JSON compliant" (exit 2) and warn on --format table."""
    import warnings

    doc = document(cli(capsys, "opf", "--case", "ieee118", "--no-cache", "--limit", "2"))
    assert doc["solver_status"] == "Optimal" and doc["summary"]["max_loading"] is None
    with warnings.catch_warnings(record=True) as w:
        warnings.simplefilter("always")
        assert main(["opf", "--case", "ieee118", "--no-cache", "--format", "table"]) == 0
    assert not [x for x in w if issubclass(x.category, RuntimeWarning)], [str(x.message) for x in w]
    assert re.search(r"^summary\.max_loading\s+–$", capsys.readouterr().out, re.M)


# An agent's sandbox (macOS Seatbelt: Claude Code's, Codex's workspace-write) denies the sysctl behind
# os.sysconf("SC_SEM_NSEMS_MAX"), which ProcessPoolExecutor reads before anything else; this is the same failure in a
# fresh process, before anything has checked the limit.
SANDBOXED = """\
import os, sys
real = os.sysconf
def sysconf(name):
    if name == "SC_SEM_NSEMS_MAX":
        raise PermissionError(1, "Operation not permitted")
    return real(name)
os.sysconf = sysconf
from chatlmp.agent.cli import main
sys.exit(main(sys.argv[1:]))
"""


@pytest.mark.parametrize("args", [
    ["n1", "--case", "ieee118", "--edit", "load_scale area=1 factor=1.002", "--limit", "2"],
    ["sweep", "run", json.dumps({"name": "sandboxed", "case": "ieee118", "command": "dc",
                                 "edits": [{"op": "load_scale", "area": 1, "factor": "$f"}],
                                 "parameters": {"f": {"values": [1.0, 1.01, 1.02]}}, "metrics": ["summary.load_mw"]})],
], ids=["n1", "sweep"])
def test_sandboxed_agent_runs_pool_work_in_process(env, args):
    """Where no process pool can start, the pool's work runs in the command's own process: exit 0, the same JSON
    contract, one note on stderr and `provenance.pool` saying so (it used to exit 1, `internal`)."""
    if not _have("ieee118"):
        pytest.skip("ieee118 not available")
    p = subprocess.run([sys.executable, "-c", SANDBOXED, *args, "--no-cache"], capture_output=True, text=True,
                       env=env, timeout=600, stdin=subprocess.DEVNULL)
    rec = {"argv": [brand.COMMAND, *args], "code": p.returncode, "stdout": p.stdout, "stderr": ""}
    doc = check(rec, get("sweep.run" if args[0] == "sweep" else args[0]).output_schema())
    assert doc["provenance"]["pool"]["mode"] == "serial" and "PermissionError" in doc["provenance"]["pool"]["reason"]
    assert p.stderr.count("no process pool here") == 1 and "Traceback" not in p.stderr, p.stderr
    if args[0] == "n1":
        assert doc["screened"] == doc["ac_confirmed"] == 186 and doc["job"]["state"] == "done"
    else:
        assert doc["scenarios"] == doc["ok"] == 3 and not doc["partial"]


# ---- exit codes 2-8 ------------------------------------------------------------------------------------------------
def cli(capsys, *args) -> dict:
    code = main(list(args))
    cap = capsys.readouterr()
    return {"argv": [brand.COMMAND, *args], "code": code, "stdout": cap.out, "stderr": cap.err}


@pytest.mark.parametrize("args,code", [
    (["dc", "--frobnicate"], "usage"),
    (["warp"], "usage"),
    ([], "usage"),
    (["dc", "--case", "ieee118", "--limit", "0"], "invalid_input"),
    (["dc", "--case", "ieee118", "--edit", "teleport bus=1"], "invalid_input"),
    (["dc", "--case", "nope"], "not_found"),
    (["dc", "--case", "ieee118", "--edit", "branch_status branch=9999"], "not_found"),
    (["jobs", "status", "n1-000000000000"], "not_found"),
    (["snapshot", "pull", "--api", "http://example.com:8770"], "refused"),
])
def test_error_contract(capsys, ieee118, args, code):
    check_error(cli(capsys, *args), code)


def test_a_failed_job_names_its_command(capsys, ieee118):
    """A job's error is recorded by its runner, with its own fix, as an inline command's is."""
    # a day the file does not cover fails inside the job (bad hours are refused before one is made)
    err = check_error(cli(capsys, "timeseries", "--case", "ieee118", "--inputs", SAMPLE_DAY, "--start", "2020-01-01",
                          "--hours", "1", "--no-cache"), "not_found")["error"]
    assert "--start 2026-10-10" in err["fix"] and err["details"]["job"].startswith("ts-")


def test_a_bad_flag_names_its_job_command(capsys):
    err = check_error(cli(capsys, "timeseries", "--case", "ieee118", "--inputs", SAMPLE_DAY, "--hours", "12", "13"),
                      "usage")["error"]
    assert err["message"] == "unrecognized arguments: 13" and err["fix"] == f"`{brand.COMMAND} timeseries --help`"


def test_a_bad_flag_names_its_command(capsys):
    err = check_error(cli(capsys, "dc", "--case", "ieee118", "13"), "usage")["error"]
    assert err["message"] == "unrecognized arguments: 13" and err["fix"] == f"`{brand.COMMAND} dc --help`"


class _Unbuilt:
    id, title, description, uploaded = "unbuilt-test", "An unbuilt case", "registered by the contract test", False

    def available(self):
        return False, "its files have not been fetched"

    def load(self):  # pragma: no cover - never reached
        raise AssertionError("an unavailable case must not load")


def test_exit_4_unavailable(capsys, monkeypatch):
    from chatlmp import cases

    monkeypatch.setitem(cases._REGISTRY, _Unbuilt.id, _Unbuilt())
    err = check_error(cli(capsys, "dc", "--case", _Unbuilt.id), "unavailable")["error"]
    assert "not been fetched" in err["message"]
    # doctor: exit 4 when no case at all is available, with the whole report in details
    monkeypatch.setattr(cases, "providers", lambda: [_Unbuilt()])
    err = check_error(cli(capsys, "doctor", "--no-ui"), "unavailable")["error"]
    assert err["details"]["cases"] == [{"id": _Unbuilt.id, "available": False, "uploaded": False,
                                        "reason": "its files have not been fetched", "plugin": "core", "notice": None}]
    assert f"`{brand.COMMAND} cases fetch`" in err["fix"]  # what an installed tool can run (no repo scripts)


def test_exit_5_diverged_ac(capsys, texas):
    """A diverged AC solve prints its result (with the diagnostics) and an error block beside it."""
    rec = cli(capsys, "ac", "--case", "texas2k", "--edit", "renewables fraction=0.99", "--limit", "3")
    doc = check_error(rec, "solve_failed")
    assert doc["converged"] is False and doc["diagnostics"]["history"]
    Draft202012Validator(get("ac").output_schema()).validate(doc)


def test_exit_6_and_7_jobs(env):
    """A detached job: `jobs wait --timeout-s 0` while it runs is pending (6); cancelled, the wait says so (7)."""
    if not _have("texas2k"):
        pytest.skip("texas2k not available")
    # an edit no other test uses: a job of its own, not one the matrix already finished
    h = check(gs(env, "n1", "--case", "texas2k", "--edit", "load_scale area=1 factor=1.001", "--detach"),
              get("n1").output_schema())
    assert h["state"] in ("queued", "running")
    jid = h["job"]
    check_error(gs(env, "jobs", "wait", jid, "--timeout-s", "0"), "pending")
    check(gs(env, "jobs", "cancel", jid), JobHandle.model_json_schema())
    rec = gs(env, "jobs", "wait", jid, "--timeout-s", "600")
    if rec["code"] == 0:
        pytest.skip("the N-1 finished before the cancel landed")
    err = check_error(rec, "cancelled")["error"]
    assert jid in err["message"] and f"jobs resume {jid}" in err["fix"]
    # the partial result is kept and says what it is
    part = check(gs(env, "jobs", "results", jid, "--limit", "2"), get("n1").output_schema())
    assert part["job"]["state"] == "cancelled"


def test_exit_8_refused_over_mcp():
    """An uploaded model is sealed from MCP agents: refused (8) with the flag that opens it."""
    import io

    from chatlmp.agent.errors import AgentError, from_exception
    from chatlmp.agent.mcp import Server

    with pytest.raises(AgentError) as e:
        Server(io.BytesIO()).call(get("dc"), {"case": "upload-abcdef12"})
    err = from_exception(e.value)
    assert err.exit_code == 8
    payload = err.payload("dc")["error"]
    assert payload["code"] == "refused" and "--allow-uploads" in payload["fix"] and payload["message"]


def test_every_code_has_a_default_fix():
    from chatlmp.agent.errors import AgentError

    for code in EXIT:
        assert AgentError(code, "x").payload("dc")["error"]["fix"], code
        assert AgentError(code, "x").payload()["error"]["fix"], code


# ---- discovery -----------------------------------------------------------------------------------------------------
def test_top_level_help(capsys):
    assert main(["--help"]) == 0
    text = capsys.readouterr().out
    lines = text.rstrip("\n").splitlines()
    assert len(lines) <= 80, len(lines)
    assert lines[-1].startswith("Start with") and f"{brand.COMMAND} guide" in lines[-1]
    assert re.search(r"^\s+mcp\s", text, re.M)  # the server is listed though main() runs it before parsing


@pytest.mark.parametrize("name", sorted(registry()))
def test_command_help(capsys, name):
    """Every command's --help has a description, at least one example and a next step; every example parses."""
    op = get(name)
    assert main([*name.split("."), "--help"]) == 0
    text = capsys.readouterr().out
    assert "examples:\n" in text and "\nnext:\n" in text, text
    parser = build_parser()
    for ex in op.examples:
        words = shlex.split(ex, comments=True)
        words = words[: next((i for i, w in enumerate(words) if w in (">", "|")), len(words))]
        assert words[0] == brand.COMMAND, ex
        ns = parser.parse_args(_rewrite(words[1:]))
        assert ns._op == name, ex


def test_commands_lists_every_command(capsys):
    doc = document(cli(capsys, "commands"))
    listed = {c["command"] for c in doc["commands"]}
    assert listed == {n.replace(".", " ") for n in registry()} | {"mcp"}


def test_guide(capsys):
    assert main(["guide"]) == 0
    text = capsys.readouterr().out
    lines = text.rstrip("\n").splitlines()
    assert 40 <= len(lines) <= 120, len(lines)
    assert not text.lstrip().startswith("{")  # plain text, like --help
    for code in EXIT:
        assert re.search(rf"^\s+{EXIT[code]}\s+{code}\s", text, re.M), code
    for word in ("--detach", "jobs wait", "jobs results", "--limit", "--full", "--format", "mcp", "provenance",
                 "CHATLMP_DATA", "snapshot create", "--edit"):
        assert word in text, word
    doc = document(cli(capsys, "guide", "--format", "json"))
    Draft202012Validator(get("guide").output_schema()).validate(doc)
    assert doc["text"].rstrip("\n") == text.rstrip("\n")


@pytest.mark.cases("texas2k", "ieee118")
def test_doctor(capsys):
    rec = cli(capsys, "doctor", "--no-ui")
    assert rec["code"] == 0, rec["stdout"]
    doc = document(rec)
    Draft202012Validator(get("doctor").output_schema()).validate(doc)
    assert doc["data"]["dir"] and doc["workers"]["count"] >= 1 and doc["versions"]["engine"]
    assert {c["id"] for c in doc["cases"]} >= {"texas2k", "ieee118"} and doc["ok"] is True
    assert "ui_running" not in doc["interfaces"]


@pytest.mark.cases("ieee118")
def test_doctor_warns_while_the_test_only_hooks_are_on(tmp_path, monkeypatch):
    """A settings-file entry or the earlier name sets CHATLMP_TEST_HOOKS as the environment does, and arms the hooks
    (agent/testhooks.py) that only the hardening suites should."""
    from chatlmp.agent import testhooks

    def warned() -> list[str]:
        return [p for p in run_op("doctor", {"ui": False})["problems"] if testhooks.VAR in p]

    monkeypatch.setattr(testhooks, "_SPEC", None)  # read again here, and as it was after
    monkeypatch.delenv(testhooks.VAR, raising=False)
    assert not warned()
    (tmp_path / "hooks.json").write_text(json.dumps({"dir": str(tmp_path)}))  # no points: nothing pauses
    monkeypatch.setenv(testhooks.VAR, str(tmp_path / "hooks.json"))
    assert warned()


# ---- the case notice -----------------------------------------------------------------------------------------------
NOTICED = "chatlmp_testplugins:NOTICED"  # tests/fixtures/plugins: three-bus grids with a notice, and one without
NOTICES = {"noticed": "Test notice: a made-up three-bus grid, not a real one.",  # its provider declares it
           "noticed-meta": "Test notice set by load(): a made-up three-bus grid."}  # only its load() sets it


def noticed_env(env: dict) -> dict:
    fixtures = str(Path(__file__).resolve().parent / "fixtures" / "plugins")
    return dict(env, CHATLMP_PLUGINS=NOTICED, PYTHONPATH=os.pathsep.join(filter(None, [fixtures, env.get("PYTHONPATH")])))


def test_a_result_on_a_noticed_case_carries_its_notice(env):
    """A case's notice (cases/__init__.py) is a top-level `notice` on every result on that case, as the output schema
    says: a solve, the same solve answered from the cache, and a job's result. A result on a case without one has no
    `notice` at all. The cases are a test plug-in's, so each command runs in its own process with it loaded."""
    e = noticed_env(env)
    dc, n1 = get("dc").output_schema(), get("n1").output.model_json_schema()

    def rows(case: str) -> list[dict]:
        first = check(gs(e, "dc", "--case", case), dc)
        return [first, check(gs(e, "dc", "--case", case), dc), check(gs(e, "n1", "--case", case, "--limit", "2"), n1)]

    with ThreadPoolExecutor(3) as pool:
        out = dict(zip(["noticed", "noticed-meta", "noticed-none"],
                       pool.map(rows, ["noticed", "noticed-meta", "noticed-none"])))
    for case, (first, cached, job) in out.items():
        assert cached["provenance"]["cached"] and job["command"] == "n1" and job["provenance"]["case"]["id"] == case
        for doc in (first, cached, job):
            assert doc.get("notice") == NOTICES.get(case), (case, doc.get("notice"))
            assert ("notice" in doc) == (case in NOTICES), case  # absent, never null, on a case without one


_UNTARGETED = r"""
import io, json, sys
from contextlib import redirect_stdout
from pathlib import Path
from chatlmp.agent import jobs, store
from chatlmp.agent.cli import main
from chatlmp.agent.ops import run_op
from chatlmp.importers.psse import read_raw
from chatlmp.model.matpower import parse_matpower
import pyarrow.parquet as pq

out_dir = Path(sys.argv[1])
got = {}
for case in ("noticed", "noticed-meta", "noticed-none"):
    g = got[case] = {}
    edit = {"op": "load_scale", "area": 1, "factor": 1.05}
    snap = run_op("snapshot.create", {"case": case, "edits": [edit], "label": "probe " + case})
    g["snapshot create"] = snap.get("notice")
    g["snapshot show"] = run_op("snapshot.show", {"id": snap["snapshot"]}).get("notice")
    g["edit check"] = run_op("edit", {"command": ["check"], "case": case, "edits": [edit]}).get("notice")
    g["compare"] = run_op("compare", {"other": snap["snapshot"], "command": "dc"}).get("notice")
    spec = {"name": "probe", "case": case, "command": "dc", "metrics": ["summary.max_loading"],
            "edits": [{"op": "load_scale", "area": 1, "factor": "$f"}], "parameters": {"f": {"values": [0.9, 1.1]}}}
    sw, done = jobs.submit("sweep.run", {"spec": spec})
    assert done, sw
    g["sweep run"] = sw.get("notice")
    for word in ("status", "results", "summarize"):
        g["sweep " + word] = run_op("sweep." + word, {"id": sw["run"]}).get("notice")
    g["jobs status"] = run_op("jobs.status", {"id": sw["run"]}).get("notice")
    g["jobs results"] = run_op("jobs.results", {"id": sw["run"]}).get("notice")
    g["sweep.json"] = json.loads((store.find_run(sw["run"]) / "sweep.json").read_text()).get("notice")
    tspec = {**{k: spec[k] for k in ("case", "command", "edits")}, "name": "probe",
             "parameters": {"f": {"bounds": [0.9, 1.1]}}, "objective": {"minimize": "summary.max_loading"},
             "max_evals": 4}
    tu, done = jobs.submit("tune.run", {"spec": tspec})
    assert done, tu
    g["tune run"] = tu.get("notice")
    for word in ("status", "results"):
        g["tune " + word] = run_op("tune." + word, {"id": tu["run"]}).get("notice")
    g["tune.json"] = json.loads((store.find_run(tu["run"]) / "tune.json").read_text()).get("notice")
    n1, done = jobs.submit("n1", {"case": case, "limit": 2})
    g["jobs status (n1)"] = run_op("jobs.status", {"id": n1["job"]["id"]}).get("notice")
    with redirect_stdout(io.StringIO()):
        assert main(["dc", "--case", case, "--format", "parquet", "--out", str(out_dir / case)]) == 0
    g["scalars.json"] = json.loads((out_dir / case / "scalars.json").read_text()).get("notice")
    # the exports: the notice as a comment their readers skip, so each reads back as the case it was written from
    m, raw = out_dir / f"{case}.m", out_dir / f"{case}.raw"
    run_op("cases.export", {"case": case, "to": "m", "path": str(m)})
    run_op("cases.export", {"case": case, "to": "raw", "path": str(raw)})
    lines = [x[2:] for x in m.read_text().splitlines() if x.startswith("% ")]
    at = next((i for i, x in enumerate(lines) if x.startswith("Notice: ")), None)
    g["matpower"] = None if at is None else " ".join(lines[at:])[len("Notice: "):]
    third = raw.read_text().splitlines()[2]
    g["raw"] = third[8:] if third.startswith("Notice: ") else None
    mp, (rc, _) = parse_matpower(m), read_raw(raw)
    g["_read_back"] = [mp["bus"].shape[0], mp["branch"].shape[0], rc.nb, rc.nl, float(mp["bus"][:, 2].sum()),
                       float(rc.bus[:, 2].sum())]
    # every Parquet file carries it in its own key-value metadata
    md = lambda p: ((pq.read_schema(p).metadata or {}).get(b"notice") or b"").decode() or None
    g["bus.parquet"] = md(out_dir / case / "bus.parquet")
    g["scenarios.parquet"] = md(store.find_run(sw["run"]) / "scenarios.parquet")
    g["evaluations.parquet"] = md(store.find_run(tu["run"]) / "evaluations.parquet")
    # an export opened again (`cases import`) is an upload that carries the notice: listed, and on every result
    nc = out_dir / f"{case}.nc"
    ex = run_op("cases.export", {"case": case, "to": "pypsa", "path": str(nc)})
    for kind, files in (("m", [m]), ("raw", [raw]), ("pypsa", [nc] + ([Path(ex["sidecar"])] if ex.get("sidecar") else []))):
        up = run_op("cases.import", {"files": [str(f) for f in files]})
        uid = up["case"]["id"]
        g["import " + kind] = up.get("notice")
        g["cases list, " + kind] = {c["id"]: c for c in run_op("cases.list", {})["cases"]}[uid]["notice"]
        g["dc, " + kind] = run_op("dc", {"case": uid, "limit": 1}).get("notice")
print(json.dumps(got))
"""


def test_every_result_on_a_noticed_case_carries_its_notice_and_so_do_its_files(env, tmp_path):
    """A case's notice reached only the targeted commands' results: comparing two states of the case, a sweep or a
    tune over it and the reads of their runs, a snapshot, an edit check and a job's status carried none, though
    docs/agents.md says every result on the case has it. Each does now, and so do the files written from it: a sweep's
    sweep.json, a tune's tune.json, the Parquet frame's scalars.json, every Parquet file's own metadata, and the
    MATPOWER and RAW exports (as a comment line their readers skip, so the case reads back the same). An export opened
    again (MATPOWER, RAW or PyPSA netCDF) keeps it: the upload lists it and its results carry it. A case without a
    notice has none anywhere."""
    e = dict(noticed_env(env), CHATLMP_WORKERS="1")
    r = subprocess.run([sys.executable, "-c", _UNTARGETED, str(tmp_path)], env=e, capture_output=True, text=True,
                       timeout=600, stdin=subprocess.DEVNULL)
    assert r.returncode == 0, r.stderr[-4000:]
    got = json.loads(r.stdout.splitlines()[-1])
    for case, surfaces in got.items():
        nb, nl, nb_raw, nl_raw, pd_m, pd_raw = surfaces.pop("_read_back")
        assert (nb, nl, nb_raw, nl_raw) == (3, 3, 3, 3) and abs(pd_m - pd_raw) < 1e-9, (case, nb, nl, nb_raw, nl_raw)
        for where, text in surfaces.items():
            assert text == NOTICES.get(case), (case, where, text)


def test_schemas_are_valid():
    """Every input and output schema, and every MCP tool definition, is itself a valid Draft 2020-12 schema."""
    from chatlmp.agent.mcp import Server, tool_def

    for op in registry().values():
        Draft202012Validator.check_schema(op.input_schema())
        Draft202012Validator.check_schema(op.output_schema())
    tools = Server(None, all_tools=True).tool_list()
    assert {"guide", "doctor"} <= {t["name"] for t in tools}
    for t in tools:
        Draft202012Validator.check_schema(t["inputSchema"])
        Draft202012Validator.check_schema(t["outputSchema"])
    for t in Server(None).tool_list():  # the default list: the core tools and `run`, input schemas only
        Draft202012Validator.check_schema(t["inputSchema"])
    # a job handle validates against a long tool's relaxed output schema, as a finished result does
    n1 = tool_def(get("n1"))["outputSchema"]
    Draft202012Validator(n1).validate({"command": "n1", "schema_version": 1, "job": "n1-x", "state": "running",
                                       "dir": "/tmp", "next": []})


# ---- determinism ---------------------------------------------------------------------------------------------------
def _same(a, b, path="$", skip=frozenset()):
    if isinstance(a, dict):
        assert isinstance(b, dict) and set(a) == set(b), f"{path}: {sorted(set(a) ^ set(b))}"
        for k in a:
            if k not in skip:
                _same(a[k], b[k], f"{path}.{k}", skip)
    elif isinstance(a, list):
        assert isinstance(b, list) and len(a) == len(b), path
        for i, (x, y) in enumerate(zip(a, b)):
            _same(x, y, f"{path}[{i}]", skip)
    else:
        assert a == b, f"{path}: {a!r} != {b!r}"


DETERMINISM = [("dc", {}), ("ac", {}), ("opf", {}), ("ptdf", {"source": "area:7", "sink": "area:4"}),
               ("lodf", {"outage": 1834}), ("sens.dlmp", {"at": "area:7"})]


@pytest.mark.parametrize("name,extra", DETERMINISM, ids=[d[0] for d in DETERMINISM])
def test_determinism(texas, name, extra):
    """The same command twice gives the same JSON: two fresh solves differ only in timings and provenance's created and
    cached; a cached answer differs from the fresh one only in those two provenance fields."""
    inputs = {"case": "texas2k", "limit": 5, **extra}
    for k in ("source", "sink", "at"):
        if k in inputs:
            kind, i = inputs[k].split(":")
            inputs[k] = {"kind": kind, "id": int(i)}
    a = run_op(name, {**inputs, "no_cache": True})
    b = run_op(name, {**inputs, "no_cache": True})
    c = run_op(name, inputs)
    assert c["provenance"]["cached"] and not a["provenance"]["cached"]
    for x in (a, b, c):
        x["provenance"].pop("created")
        x["provenance"].pop("cached")
    _same(a, b, skip=TIMING)
    _same(b, c, skip=TIMING)
    assert json.dumps(b, sort_keys=True) == json.dumps(c, sort_keys=True)


# ---- identity: what a result names is what an edit takes (docs/flexibility.md, "Identity") ---------------------------
IDENTITY_EDITS = ["remove branch=3", "remove gen=0", "add_gen name=new-unit bus=10 pmax=100 p=50",
                  "add_branch name=new-line from=5 to=11 x=0.02"]
IDENTITY_INPUTS = {
    "dc": {}, "ac": {}, "opf": {}, "scopf": {}, "pypsa.check": {}, "n1": {"ac_top_k": 5}, "n11": {"k": 5, "ac_top": 5},
    "ptdf": {"source": {"kind": "bus", "id": 10}, "sink": {"kind": "bus", "id": 80}},
    "lodf": {"outage": ["8-30-1", "new-line"]},
    "otdf": {"source": {"kind": "bus", "id": 10}, "sink": {"kind": "bus", "id": 80}, "outage": "8-30-1"},
    "sens.dlmp": {"at": {"kind": "bus", "id": 80}},
    "sens.fd": {"param": "load_scale area=1 factor=$x", "at": 1.0, "metrics": ["branch.p[new-line]"]},
    "atc": {"source": {"kind": "bus", "id": 10}, "sink": {"kind": "bus", "id": 80}, "ac_top": 0},
    "hosting": {"buses": [10, 80], "ac_top": 0},
    "timeseries": {"inputs": SAMPLE_DAY, "hours": [12]},
}
_ID_LISTS = {"branches": "branch_keys", "ctg_branches": "ctg_branch_keys", "outaged_branches": "outaged_branch_keys",
             "element_branches": "element_branch_keys", "gens": "gen_keys", "ctg_gens": "ctg_gen_keys"}


def _identity_problems(node, net, path="") -> list[str]:
    """Every (case row, name) pair in a result names one element of `net`: the row's element, or null and a name
    for an element an edit added (or null and null for none)."""
    from chatlmp.pypsa_model import refs

    def one(kind, row, key, where):
        if row is None:
            if key is not None and key in {str(x) for c in refs.CLASSES[kind] for x in net.c[c].static.index
                                           if not np.isnan(float(net.c[c].static.at[x, "gs_row"]))}:
                return [f"{where}: null id beside the case element {key!r}"]
            return []
        try:
            got = refs.resolve(net, kind, int(row))[1]
        except Exception as e:  # noqa: BLE001
            return [f"{where}: {kind} {row} does not resolve ({e})"]
        return [] if got == key else [f"{where}: {kind} {row} is {got!r}, the row says {key!r}"]

    out: list[str] = []
    if isinstance(node, list):
        for i, x in enumerate(node):
            out += _identity_problems(x, net, f"{path}[{i}]")
    elif isinstance(node, dict) and not path.startswith("provenance"):
        for k, v in node.items():
            p = f"{path}.{k}" if path else k
            kind = "gen" if k == "gen" else "branch" if (k == "branch" or k.endswith("_branch") or k == "worst") else None
            if kind and (v is None or isinstance(v, int)) and not isinstance(v, bool):
                kf = "key" if k in ("branch", "gen") else "worst_key" if k == "worst" else k[:-len("_branch")] + "_key"
                if kf not in node:
                    out.append(f"{p}: no {kf} beside it")
                else:
                    out += one(kind, v, node[kf], p)
            elif k in _ID_LISTS and isinstance(v, list):
                keys = node.get(_ID_LISTS[k])
                if keys is None or len(keys) != len(v):
                    out.append(f"{p}: no {_ID_LISTS[k]} of its length")
                else:
                    for i, (r, key) in enumerate(zip(v, keys)):
                        out += one("gen" if "gen" in k else "branch", r, key, f"{p}[{i}]")
            elif k == "tables" and isinstance(v, dict):
                for t, cols in v.items():
                    for c, vals in cols.items():
                        kc = "key" if c in ("branch", "gen") and "key" in cols and t in (c, "binding", "outage",
                                                                                           "limiter", "pair",
                                                                                           "congestion", "marginal") \
                            else c[:-len("_branch")] + "_key" if c.endswith("_branch") else None
                        if kc is None or kc not in cols:
                            continue
                        for i, (r, key) in enumerate(zip(vals, cols[kc])):
                            out += one("gen" if c == "gen" else "branch", r, key, f"{p}.{t}.{c}[{i}]")
            else:
                out += _identity_problems(v, net, p)
    return out


@pytest.mark.parametrize("op_name", TARGETED)
def test_identity_conformance(op_name, ieee118):
    """Every targeted command, after edits that remove and add branches and units: each id it reports (rows, fields,
    lists, `--full` tables) and the name beside it are one element of the edited network. A new command fails here
    until it is given inputs above."""
    from chatlmp.agent.target import resolve, session_for

    assert op_name in IDENTITY_INPUTS, f"give {op_name} inputs in IDENTITY_INPUTS"
    op = get(op_name)
    inputs = {**IDENTITY_INPUTS[op_name], "case": "ieee118", "edits": IDENTITY_EDITS}
    if "full" in op.input.model_fields:
        inputs["full"] = True
    out = run_op(op_name, inputs)
    assert out["schema_version"] == 2 and "note" not in out
    net = session_for(resolve({"case": "ieee118", "edits": IDENTITY_EDITS})).net
    problems = _identity_problems(out, net)
    assert not problems, "\n".join(problems[:20])
