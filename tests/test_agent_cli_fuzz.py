"""The CLI under generated arguments (docs/agents.md, "Output conventions"; docs/testing.md, "The agent hardening
suites"). It extends tests/test_agent_contract.py, which holds one exit code at a time, to argument shapes nobody wrote
down: malformed, over-long and path-like ids, unicode, negative and huge numbers, `nan` and `inf`, missing, unreadable
and malformed files, wrong types, unknown and repeated flags.

A seeded generator builds each call from the command's own input model (its flags and their types), so a new command
is fuzzed as soon as it registers. Every call must print exactly one JSON document (text only where the command or
`--format table` asks for it, and errors are JSON whatever the format), exit with a documented code (never 1: an
`internal` error is a bug by definition), never show a Python traceback, and write nothing outside its box. Most calls
run in this process, where they are cheap; a sample runs as real processes, as an agent runs them.

Commands that would do real work beyond a quick solve of IEEE 118 (jobs, imports, a plug-in's long commands, a market
case, a UI pull) are only given inputs their model refuses before anything runs: the fuzz is for the request's edges,
not for long solves."""
from __future__ import annotations

import datetime as dt
import json
import random
import traceback
import typing
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from agent_procs import CLOSED_PORT, REPO, TRACEBACK, Box, Stamp, audit_store, check_cli, one_document

pytestmark = [pytest.mark.hardening, pytest.mark.cases("ieee118")]

SEED = 20261027
IN_PROCESS, PROCESSES = 500, 40
CASE = "ieee118"
# run for real when the call is valid: quick on IEEE 118, writing only the agent store (and paths inside the box)
CHEAP = {"dc", "ac", "opf", "ptdf", "lodf", "otdf", "topology", "provenance", "compare", "cases.list", "cases.show",
         "cases.export", "snapshot.create", "snapshot.show", "snapshot.list", "edit", "edits", "schema", "commands",
         "guide", "version", "doctor", "runs.list", "runs.show", "runs.open", "jobs.list", "jobs.status", "jobs.results",
         "jobs.cancel", "jobs.wait", "sweep.results", "sweep.status", "sweep.list", "sweep.summarize", "tune.status",
         "tune.results", "ui", "pypsa.check"}
REFUSED = json.dumps({"__bogus__": 1})  # an input every model refuses, before any work

PATHS = {"edits_file", "patch_out", "path", "files", "spec", "out"}
IDISH = {"id", "case", "snapshot", "base", "other", "station", "session", "provider", "state", "pair", "gap",
         "contingency", "bus", "kind", "series", "stations", "q", "query", "sql", "label", "title", "note", "actor",
         "category", "command", "metrics"}
IDS = ["", " ", "../x", "../../etc/passwd", "/etc/passwd", "a" * 5000, "n1-000000000000", "sw-zzzzzzzzzzzz",
       "n1-0123456789AB", "7c1e9a2f04b1", "7C1E9A2F04B1", "7c1e9a2f04b", "Ωμέγα", "‮txt.exe", "😀" * 50,
       "--case", "-1", "upload-abcdef12", "upload-../x", "ieee118;rm -rf x", "'", '"', "%s%n", "\\", "a/b", "*",
       "ieee118\n", "ieee118 ", "IEEE118", "texas2k\t", "case=ieee118", "null", "[]", "{}", "0", "1e309"]
NUMS = ["-1", "0", "-0", "1", "1e308", "1e309", "-1e309", "99999999999999999999999", "nan", "NaN", "-nan", "inf",
        "-inf", "Infinity", "0x10", "1_000", "1.5.5", "", "true", "[]", "{}", "null", "١٢", "5" * 400, "2.5e-324"]
EDITS = ["teleport bus=1", "branch_status branch=99999", "branch_status branch=-1", "load_scale area=1 factor=nan",
         "load_scale area=1 factor=inf", "load_scale area=1 factor=1e309", "load_scale area=Ω factor=1.1", "{bad json",
         '{"op": "set"}', '{"op": "load_scale", "area": 1, "factor": "$f"}', "set gen=0 pmax=-1e309",
         "set gen=999999999999999999999 pmax=1", "branch_status branch=Ω on=maybe", "", " ", "=", "load_scale",
         "add_bus name=Ω number=1 kv=nan lon=0 lat=0", "remove bus=99999999999999999999", "remove branch=a-b-c-d-e",
         "cost_model model=x file=unreadable.json", "cost_model model=x file=binary.json",
         "cost_model model=x file=deep.json", "load_scale area=1 factor=1.05", "branch_rating branch=0 mva=-5",
         "set branch=0 rate=" + "9" * 400, "branch_status branch=1-2-1 on=false"]
GROUPS = ["area:1", "area:Ω", "bus:", ":5", "zone:nan", "buses:1,2,x", "area:-1", "area:1:2", "bus:99999999999999999999",
          "Ω", "", "area", "buses:" + ",".join(["1"] * 3000), "zone:3"]
JSONS = ["{", "null", "[]", '"x"', '{"a": NaN}', REFUSED, "1e999", "[" * 5000 + "]" * 5000, '{"case": 5}',
         '{"edits": 5}', '{"limit": "nan"}', "﻿{}", '{"case": "ieee118", "edits": ["load_scale area=1 factor=1.1"]}']
DATES = ["2026-02-30", "0000-01-01", "9999-12-31", "yesterday", "", "2026-10-10", "2026-13-01", "1e9"]
FILES = ["plan.json", "missing.json", "sub/new/plan.json", "unreadable.json", "dir.json", "empty.json", "binary.json",
         "loop.json", "deep.json", "nan.json", "spec.yaml", "/dev/null/x.json", "/dev/null", "", ".", "out",
         "a" * 300 + ".json", "Ωμέγα.json"]
INPUTS = JSONS + [f"@{f}" for f in FILES] + ["@", "-"]


def _files(work: Path) -> None:
    """The files the generated calls name, in the box's working directory."""
    (work / "plan.json").write_text(json.dumps([{"op": "load_scale", "area": 1, "factor": 1.05}]))
    (work / "unreadable.json").write_text("[]")
    (work / "unreadable.json").chmod(0)
    (work / "dir.json").mkdir()
    (work / "empty.json").write_text("")
    (work / "binary.json").write_bytes(bytes(range(256)) * 4)
    (work / "loop.json").symlink_to("loop.json")
    (work / "deep.json").write_text("[" * 100000 + "]" * 100000)
    (work / "nan.json").write_text('[{"op": "load_scale", "area": 1, "factor": NaN}]')
    (work / "spec.yaml").write_text("{: :\n  - [unclosed")


def _fields(op) -> list[tuple]:
    from chatlmp.agent.cli import _unwrap

    out = []
    for name, f in op.input.model_fields.items():
        base, is_list = _unwrap(f.annotation)
        if typing.get_origin(base) is list:
            base, is_list = typing.get_args(base)[0], True
        out.append((name, base, is_list, f.is_required(), f.default))
    return out


def _kind(name: str, base) -> str:
    from chatlmp.agent.target import Group

    if name in PATHS:
        return "path"
    if name == "edits":
        return "edit"
    if base is bool:
        return "bool"
    if base is int:
        return "int"
    if base is float:
        return "float"
    if base is Group:
        return "group"
    if base in (dt.date, dt.datetime):
        return "date"
    if base is str:
        return "id" if name in IDISH else "str"
    return "json"


def _value(r: random.Random, kind: str, valid: list[str]) -> str:
    pool = {"path": FILES, "edit": EDITS, "int": NUMS, "float": NUMS, "group": GROUPS, "date": DATES,
            "id": IDS + valid * 3, "str": IDS + NUMS, "json": JSONS + IDS}[kind]
    return r.choice(pool)


def _example(r: random.Random, ops: list, valid: list[str]) -> list[str]:
    from chatlmp.agent.cli import POSITIONAL, _flag

    op = r.choice(ops)
    argv = op.name.split(".")
    fields = _fields(op)
    for name, base, is_list, req, _ in fields:  # a required positional, most of the time
        if name in POSITIONAL and req and r.random() < 0.85:
            k = _kind(name, base)
            argv += [_value(r, k, valid) for _ in range(r.randint(1, 3) if is_list else 1)]
    for name, base, is_list, req, default in r.sample(fields, min(len(fields), r.randint(0, 4))):
        if name in POSITIONAL and req:
            continue
        k = _kind(name, base)
        if k == "bool":
            argv.append(("--no-" + name.replace("_", "-")) if default is True else _flag(name))
            continue
        for _ in range(r.randint(1, 3) if is_list or r.random() < 0.1 else 1):  # a repeated flag: argparse keeps one
            argv += [_flag(name), _value(r, k, valid)]
    if op.targeted and r.random() < 0.6:
        argv += ["--case", CASE]
    if r.random() < 0.08:
        argv.append(r.choice(["--frobnicate", "--", "-x", "--limit", "--case=", "extra", "--edit"]))
    if r.random() < 0.12:
        argv += ["--input", r.choice(INPUTS)]
    if r.random() < 0.1:
        fmt = r.choice(["table", "parquet", "xml", "", "text"])
        argv += ["--format", fmt] + (["--out", r.choice(FILES)] if fmt == "parquet" and r.random() < 0.8 else [])
    if op.name == "doctor":
        argv.append("--no-ui")
    if op.name not in CHEAP:  # never real work: the model refuses the input before anything runs
        argv += ["--input", REFUSED]
    return argv


def _format(argv: list[str], op_name: str | None) -> str:
    fmt = next((argv[i + 1] for i in range(len(argv) - 2, -1, -1) if argv[i] == "--format"), None)
    return fmt or ("text" if op_name == "guide" else "json")


def _op_of(argv: list[str]) -> str | None:
    from chatlmp.agent.ops import registry

    for n in (2, 1):
        name = ".".join(argv[:n])
        if name in registry():
            return name
    return None


def _check(rec: dict) -> str | None:
    """Why a call broke the contract, or None."""
    try:
        if rec["code"] == 0 and _format(rec["argv"][1:], _op_of(rec["argv"][1:])) in ("table", "text"):
            assert rec["stdout"].strip() and not TRACEBACK.search(rec["stdout"] + rec["stderr"]), rec["stderr"][-2000:]
            return None
        check_cli(rec)
        return None
    except AssertionError as e:
        return str(e)[:3000]


def _bare(tmp_path, env, monkeypatch) -> Box:
    """A box with the generated calls' files and an empty store; this process's own calls use it too (the store, each
    plug-in's stores and the working directory)."""
    from chatlmp.agent.commands import discovery

    b = Box(tmp_path / "box", env)
    _files(b.work)
    for k, v in (("CHATLMP_AGENT_DATA", b.store), *b.stores.items()):
        monkeypatch.setenv(k, str(v))
    monkeypatch.chdir(b.work)
    url = f"http://127.0.0.1:{CLOSED_PORT}"
    for k in ("API_URL", "UI_URL"):
        monkeypatch.setattr(discovery, k, url)
    return b


@pytest.fixture
def bare(tmp_path, env, monkeypatch):
    b = _bare(tmp_path, env, monkeypatch)
    yield b
    (b.work / "unreadable.json").chmod(0o600)


@pytest.fixture
def box(tmp_path, env, monkeypatch):
    """`bare`, with one snapshot, one finished job and one finished sweep for the generated calls to name."""
    b = _bare(tmp_path, env, monkeypatch)
    b.valid = [CASE, "dc", "n1", "sweep.run"]
    b.valid.append(check_cli(b.cli("snapshot", "create", "--case", CASE, "--edit", "load_scale area=1 factor=1.05"),
                             {0})["snapshot"])
    b.valid.append(check_cli(b.cli("n1", "--case", CASE, "--ac-top-k", "1"), {0})["job"]["id"])
    spec = {"spec": {"case": CASE, "command": "dc", "edits": [{"op": "load_scale", "area": 1, "factor": "$f"}],
                     "parameters": {"f": {"values": [1.0, 1.1]}}, "metrics": ["branch.p[0]"]}}
    b.valid.append(check_cli(b.cli("sweep", "run", "--input", json.dumps(spec)), {0})["job"]["id"])
    yield b
    (b.work / "unreadable.json").chmod(0o600)


def _ops():
    from chatlmp.agent.ops import registry

    return sorted(registry().values(), key=lambda o: o.name)


def _report(bad: list[tuple]) -> str:
    seen, lines = set(), []
    for argv, why in sorted(bad, key=lambda b: len(" ".join(b[0]))):
        key = why.splitlines()[0][:120] if why else ""
        if key in seen:
            continue
        seen.add(key)
        lines.append(f"{' '.join(argv)[:400]}\n    {why[:600]}")
    return f"{len(bad)} calls broke the contract ({len(seen)} distinct), shortest first:\n" + "\n".join(lines[:25])


def test_generated_calls_keep_the_contract_in_process(box, tmp_path, env, capsys, monkeypatch):
    from chatlmp.agent.cli import main

    r, ops = random.Random(SEED), _ops()
    stamp = Stamp(tmp_path / "stamp")
    bad = []
    for _ in range(IN_PROCESS):
        argv = _example(r, ops, box.valid)
        capsys.readouterr()
        try:
            code = main(list(argv))
        except BaseException:  # noqa: BLE001 - anything that escapes main breaks the contract
            bad.append((["chatlmp", *argv], "escaped main:\n" + traceback.format_exc()[-2000:]))
            continue
        out = capsys.readouterr()
        why = _check({"argv": ["chatlmp", *argv], "code": code, "stdout": out.out, "stderr": out.err})
        if why:
            bad.append((["chatlmp", *argv], why))
    assert not bad, _report(bad)
    audit_store(box, monkeypatch)
    leaked = stamp.written([tmp_path, Path(env["CHATLMP_DATA"]), REPO], inside=[box.root])
    assert not leaked, leaked[:20]


def test_generated_calls_keep_the_contract_as_processes(box, tmp_path, env, monkeypatch):
    r, ops = random.Random(SEED + 1), _ops()
    calls = [_example(r, ops, box.valid) for _ in range(PROCESSES)]
    stamp = Stamp(tmp_path / "stamp")
    with ThreadPoolExecutor(6) as pool:
        recs = list(pool.map(lambda argv: box.cli(*argv, timeout=180), calls))
    bad = [(rec["argv"], why) for rec in recs if (why := _check(rec))]
    assert not bad, _report(bad)
    audit_store(box, monkeypatch)
    leaked = stamp.written([tmp_path, Path(env["CHATLMP_DATA"]), REPO], inside=[box.root])
    assert not leaked, leaked[:20]


# what the generator found, each as it found it (with the error it must answer, and what its message must say where
# another refusal could give the same code): the CLI answered `internal` (exit 1), or ran a misspelt input
LONG = "a" * 300 + ".json"  # a file name over the system's limit: stat raises rather than say it is not there
FOUND = [(("ui", "7c1e9a2f04b1", "--input", "1e999"), "invalid_input", "--input is a number"),  # not an object: TypeError
         (("tune", "results", "x", "--input", "null"), "invalid_input", "--input is null"),
         (("dc", "--input", "[]"), "invalid_input", "--input is an array"),  # once ignored: "no case given"
         (("dc", "--input", '"ieee118"'), "invalid_input", "--input is a string"),  # once "a valid dictionary"
         (("dc", "--case", CASE, "--input", "@deep.json"), "invalid_input", ""),  # nested too deeply: RecursionError
         (("opf", "--case", CASE, "--edit", "cost_model model=x file=deep.json"), "invalid_input", ""),
         (("dc", "--case", CASE, "--edits-file", "deep.json"), "invalid_input", ""),
         (("snapshot", "create", "--input", '{"case": "ieee118", "edit": ["load_scale area=1 factor=2"]}'),
          "invalid_input", ""),
         (("sweep", "run", "unreadable.json", "--input", REFUSED), "invalid_input", ""),  # PermissionError
         (("tune", "run", "unreadable.json", "--input", REFUSED), "invalid_input", ""),
         (("sweep", "run", LONG, "--input", REFUSED), "not_found", ""),  # OSError: File name too long
         (("tune", "run", LONG, "--input", REFUSED), "not_found", ""),
         (("dc", "--case", CASE, "--edits-file", LONG), "not_found", ""),
         (("dc", "--case", CASE, "--format", "parquet", "--out", "unreadable.json"), "usage", ""),  # FileExistsError
         (("dc", "--case", CASE, "--format", "parquet", "--out", "/dev/null/out"), "usage", "")]  # not even as root


@pytest.mark.parametrize("argv,code,says", FOUND, ids=[" ".join(a)[:60] for a, _, _ in FOUND])
def test_what_the_generator_found_is_a_clean_error(argv, code, says, bare, capsys):
    from chatlmp.agent.cli import main
    from chatlmp.agent.errors import EXIT

    exit_code = main(list(argv))
    out = capsys.readouterr()
    doc = check_cli({"argv": ["chatlmp", *argv], "code": exit_code, "stdout": out.out, "stderr": out.err})
    assert exit_code == EXIT[code] and doc["error"]["code"] == code and says in doc["error"]["message"], doc
    assert not bare.snapshot_files(), "a misspelt input saved a snapshot"


def test_the_generator_reaches_every_command_and_its_edges():
    """The generated calls cover every registered command, and the edges the module docstring names."""
    r, ops = random.Random(SEED), _ops()
    calls = [_example(r, ops, [CASE]) for _ in range(2000)]
    reached = {_op_of(a) for a in calls}
    assert reached >= {o.name for o in ops}, sorted({o.name for o in ops} - reached)
    flat = [x for a in calls for x in a]
    for edge in ("nan", "inf", "-1", "1e309", "a" * 5000, "../x", "Ωμέγα", "@unreadable.json", "@missing.json",
                 "unreadable.json", "--frobnicate"):
        assert edge in flat, edge
    assert one_document('{"a": 1}\n', "x") == {"a": 1}
