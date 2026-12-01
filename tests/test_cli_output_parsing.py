"""CLI output and parsing: stdout is one JSON document whatever a library prints on fd 1, and the flags,
files and ids the CLI is given are described and refused precisely."""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from chatlmp import brand
from chatlmp.agent.cli import build_parser, main
from chatlmp.agent.errors import EXIT

# A HiGHS that prints its banner on construction (highspy 1.16 does, before `output_flag` applies): one line straight
# onto fd 1 and one through C's buffered stdout, in every process that builds a `Highs` (sweep workers included, as
# they start with the same PYTHONPATH).
BANNER = """\
import ctypes, os
import highspy
_init = highspy.Highs.__init__
def __init__(self, *a, **k):
    os.write(1, b"Running HiGHS banner pid %d\\n" % os.getpid())
    ctypes.CDLL(None).printf(b"Includes a buffered banner line\\n")
    _init(self, *a, **k)
highspy.Highs.__init__ = __init__
"""
CLI = "import sys\nfrom chatlmp.agent.cli import main\nsys.exit(main(sys.argv[1:]))\n"
# Ctrl-C mid-command, after a library printed on fd 1: the error still goes out alone on stdout, with exit 130
INTERRUPTED = """\
import ctypes, os, sys
from chatlmp.agent import cli
def run(*a, **k):
    os.write(1, b"Running HiGHS banner\\n")
    ctypes.CDLL(None).printf(b"Includes a buffered banner line\\n")
    raise KeyboardInterrupt
cli.run = run
sys.exit(cli.main(sys.argv[1:]))
"""


def _sub(env, tmp_path: Path, args, code: str = CLI, timeout: int = 300) -> subprocess.CompletedProcess:
    site = tmp_path / "site"
    site.mkdir(exist_ok=True)
    (site / "sitecustomize.py").write_text(BANNER)
    e = dict(env, CHATLMP_AGENT_DATA=str(tmp_path / "agent"),
             PYTHONPATH=os.pathsep.join(p for p in (str(site), env.get("PYTHONPATH")) if p))
    return subprocess.run([sys.executable, "-c", code, *args], capture_output=True, text=True, env=e, cwd=tmp_path,
                          timeout=timeout, stdin=subprocess.DEVNULL)


def _one_json(p: subprocess.CompletedProcess) -> dict:
    assert "HiGHS banner" not in p.stdout and "banner line" not in p.stdout, f"a library's output:\n{p.stdout[:500]}"
    lines = [x for x in p.stdout.splitlines() if x.strip()]
    assert len(lines) == 1, p.stdout[:2000]
    return json.loads(lines[0])


@pytest.mark.parametrize("args", [
    ["opf", "--case", "ieee118", "--no-cache"],
    ["opf", "--case", "ieee118", "--no-cache", "--format", "parquet", "--out", "result"],
    ["compare", "--base", "ieee118", "--other", "ieee118", "--command", "opf", "--no-cache"],
], ids=["opf", "opf-parquet", "compare-opf"])
def test_an_lp_command_prints_only_json_whatever_highs_prints(env, tmp_path, ieee118, args):
    """H1/C3: highspy 1.16 prints a banner on fd 1 from `Highs()`; the CLI's stdout stayed JSON only on 1.15."""
    p = _sub(env, tmp_path, args)
    assert p.returncode == 0, p.stdout[-2000:] + p.stderr[-2000:]
    doc = _one_json(p)
    assert doc["command"] == args[0]
    assert "Running HiGHS banner" in p.stderr and "Includes a buffered banner line" in p.stderr, p.stderr[-2000:]


def test_sweep_workers_print_on_stderr(env, tmp_path, ieee118):
    """H1/C3: a sweep's worker processes inherit fd 1; each one's banner went into the sweep's JSON."""
    spec = {"name": "banner", "case": "ieee118", "command": "opf", "inputs": {},
            "edits": [{"op": "load_scale", "area": 1, "factor": "$f"}], "parameters": {"f": {"values": [0.95, 1.0, 1.05]}},
            "metrics": ["opf.lambda"]}
    (tmp_path / "spec.json").write_text(json.dumps(spec))
    p = _sub(env, tmp_path, ["sweep", "run", "spec.json"], timeout=600)
    assert p.returncode == 0, p.stdout[-2000:] + p.stderr[-2000:]
    doc = _one_json(p)
    assert doc["ok"] == 3, doc
    pids = {int(m) for m in re.findall(r"Running HiGHS banner pid (\d+)", p.stderr)}
    assert pids, p.stderr[-2000:]
    if not (doc.get("provenance") or {}).get("pool"):  # a process pool ran (the first scenario solves in the command's
        assert len(pids) > 1, p.stderr[-2000:]  # own process): its workers' banners are on stderr too


def test_an_interrupted_command_still_prints_only_its_error(env, tmp_path):
    p = _sub(env, tmp_path, ["dc", "--case", "ieee118"], code=INTERRUPTED)
    assert p.returncode == 130, p.stdout + p.stderr[-2000:]
    assert _one_json(p)["error"]["code"] == "cancelled"
    assert "Running HiGHS banner" in p.stderr and "Includes a buffered banner line" in p.stderr


def test_help_stays_on_stdout(env, tmp_path):
    p = _sub(env, tmp_path, ["dc", "--help"])
    assert p.returncode == 0 and p.stdout.startswith(f"usage: {brand.COMMAND} dc"), p.stdout[:300] + p.stderr[-500:]


# ---- flags -----------------------------------------------------------------------------------------------------------
def _action(words: list[str], flag: str):
    p = build_parser()
    for w in words:
        sub = next(a for a in p._actions if a.__class__.__name__ == "_SubParsersAction")
        p = sub.choices[w]
    return next(a for a in p._actions if flag in a.option_strings)


@pytest.mark.parametrize("words,flag", [(["doctor"], "--no-ui"), (["ac"], "--no-enforce-q-limits"),
                                        (["ac"], "--no-controls")])
def test_a_no_flag_says_it_turns_something_off(words, flag):
    """`--no-ui` used to read "check whether the UI and API answer", the opposite of what it does."""
    assert _action(words, flag).help.startswith("turn off: ")


@pytest.mark.parametrize("words,flag,values", [
    (["ac"], "--method", ["nr", "fdxb"]),
    (["ac"], "--engine", ["pypsa", "kernel"]),
    (["compare"], "--command", ["dc", "ac", "opf", "scopf"]),
    (["sens", "fd"], "--scheme", ["central", "forward", "backward"]),
    (["ptdf"], "--basis", ["gen", "load"]),
    (["cases", "export"], "--to", ["raw", "m", "pypsa", "psse", "matpower"]),  # the last two: aliases of raw and m
])
def test_a_choice_flag_lists_its_values(words, flag, values):
    """Literal fields used to render as "(JSON)" with no hint of what they take."""
    a = _action(words, flag)
    assert a.metavar == "{" + ",".join(values) + "}" and "(JSON)" not in (a.help or "")
    assert a.metavar in _parent(words).format_usage()


def _parent(words: list[str]):
    p = build_parser()
    for w in words:
        p = next(a for a in p._actions if a.__class__.__name__ == "_SubParsersAction").choices[w]
    return p


def test_a_bad_choice_is_still_the_models_refusal(capsys, ieee118):
    """The model refuses another value as before (invalid_input, as over MCP), naming the values."""
    code = main(["ac", "--case", "ieee118", "--method", "gauss"])
    err = json.loads(capsys.readouterr().out)["error"]
    assert code == 2 and err["code"] == "invalid_input" and "nr" in err["message"] and "fdxb" in err["message"], err


# ---- files -----------------------------------------------------------------------------------------------------------
def _err(capsys, *args) -> tuple[int, dict]:
    code = main(list(args))
    out = capsys.readouterr().out
    return code, json.loads(out)["error"]


def test_a_missing_file_is_not_found_however_it_is_given(capsys, ieee118, tmp_path):
    """`--input @missing` used to exit 2 and `--edits-file missing` 3."""
    missing = str(tmp_path / "missing.json")
    a = _err(capsys, "dc", "--case", "ieee118", "--input", "@" + missing)
    b = _err(capsys, "dc", "--case", "ieee118", "--edits-file", missing)
    assert a[0] == b[0] == EXIT["not_found"], (a, b)
    assert missing in a[1]["message"] and "path" in a[1]["fix"], a


def test_a_directory_is_called_a_directory(capsys, ieee118, tmp_path):
    """A directory used to be reported as "no such file" (and `edit add` into one was an internal error)."""
    d = str(tmp_path)
    for args in (["dc", "--case", "ieee118", "--input", "@" + d], ["dc", "--case", "ieee118", "--edits-file", d],
                 ["edit", "list", "--edits-file", d], ["edit", "add", "load", "name=x", "bus=1", "pd=5", "--edits-file", d]):
        code, err = _err(capsys, *args)
        assert code == 2 and "is a directory" in err["message"], (args, err)


def test_the_parquet_fix_writes_under_the_working_directory(capsys):
    code, err = _err(capsys, "dc", "--case", "ieee118", "--format", "parquet")
    assert code == 2 and "/tmp" not in err["fix"] and "--out result" in err["fix"], err


# ---- edits -----------------------------------------------------------------------------------------------------------
def test_an_edit_error_names_the_fields_not_the_schema(capsys, ieee118):
    """The fix used to carry the op's whole JSON Schema (hundreds of escaped characters)."""
    code, err = _err(capsys, "dc", "--case", "ieee118", "--edit", "load_scale area=1")
    assert code == 2 and "{" not in err["fix"] and "title" not in err["fix"], err
    assert "factor, area, zone, bus" in err["fix"] and "required: factor" in err["fix"]
    assert f"`{brand.COMMAND} edits`" in err["fix"]


# ---- compare ---------------------------------------------------------------------------------------------------------
def test_compare_explains_a_solves_run_and_state_ids(capsys, ieee118):
    """Compare used to refuse provenance.run and provenance.state as "no snapshot, run or case", with no way on."""
    edit = "load_scale area=1 factor=1.03"
    assert main(["dc", "--case", "ieee118", "--edit", edit]) == 0
    prov = json.loads(capsys.readouterr().out)["provenance"]
    for ref, says in ((prov["run"], "run hash"), (prov["state"], "provenance.state")):
        code, err = _err(capsys, "compare", "--base", "ieee118", "--other", ref)
        assert code == 3 and says in err["message"] and "snapshot create" in err["fix"], err
    # the advice works: the snapshot it saves has the state's id
    assert main(["snapshot", "create", "--case", "ieee118", "--edit", edit]) == 0
    assert json.loads(capsys.readouterr().out)["snapshot"] == prov["state"]
    assert main(["compare", "--base", "ieee118", "--other", prov["state"]]) == 0
    capsys.readouterr()


# ---- discover --------------------------------------------------------------------------------------------------------
def test_dash_dash_version_is_the_version_command(capsys):
    """`chatlmp --version` used to say "incomplete command"."""
    assert main(["--version"]) == 0
    a = json.loads(capsys.readouterr().out)
    assert main(["version"]) == 0
    assert a == json.loads(capsys.readouterr().out) and a["command"] == "version"


@pytest.mark.parametrize("words", [["version"], ["commands"], ["edits"], ["doctor"]])
def test_parquet_is_offered_only_where_there_are_tables(words):
    """These used to offer --format parquet and always refused it."""
    assert "parquet" not in _action(words, "--format").choices
    assert "parquet" in _action(["dc"], "--format").choices and "parquet" in _action(["compare"], "--format").choices


def test_an_alias_is_named_in_its_commands_help():
    p = build_parser()
    sub = next(a for a in p._actions if a.__class__.__name__ == "_SubParsersAction")
    assert "(also: transfer)" in sub.choices["ptdf"].description  # `transfer` ran ptdf, named nowhere
