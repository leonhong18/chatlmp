"""What the MCP server tells an agent about itself: the size cap's `fix` and which commands it serves.

A `truncated` block promises a fix that gets the rest of the result (docs/agents.md, "Output conventions"), and the
server's help, the guide and the docs say which commands can be called over MCP. These hold each statement to what
the server does.
"""
from __future__ import annotations

import io
import json
import re
from pathlib import Path

import pytest

from chatlmp import brand

COMPONENT = "docs"  # tests/components.py
ROOT = Path(__file__).resolve().parents[1]


def _server(max_bytes: int):
    from chatlmp.agent.mcp import Server

    return Server(io.BytesIO(), max_bytes=max_bytes)


def _fields(op) -> set[str]:
    return set(op.input.model_fields)


def test_a_cut_list_names_only_inputs_the_command_has():
    """`commands` takes no `limit` or `full` and writes no Parquet (the CLI refuses: "has no element tables to
    write"), yet a cut `commands` result told the agent to lower `limit`, drop `full` or write Parquet. With every
    market package installed, `commands` is over the 64 KB cap; here a small cap cuts it the same way."""
    from chatlmp.agent.ops import get

    op = get("commands")
    out = _server(4096).call(op, {})
    fix = out["truncated"]["fix"]
    assert "commands" in out["truncated"]["paths"]
    for absent in ("limit", "full", "parquet"):
        assert absent not in _fields(op) and absent not in fix, fix
    assert "--max-bytes" in fix and f"{brand.COMMAND} commands" in fix, fix


def test_the_fix_for_a_cut_list_gets_the_rest():
    """The fix names `group`, and asking for each group in turn returns every command, none of them cut."""
    from chatlmp.agent.ops import get, registry

    op = get("commands")
    whole = len(json.dumps(_server(10 ** 9).call(op, {}), default=str))
    biggest = max(len(json.dumps(_server(10 ** 9).call(op, {"group": g}), default=str))
                  for g in _server(10 ** 9).call(op, {})["groups"])
    server = _server(max(biggest + 512, 1024))  # under the whole list (with or without plug-ins), over every group
    assert biggest + 512 < whole, "too few commands for a cap between a group and the list"
    cut = server.call(op, {})
    assert "`group`" in cut["truncated"]["fix"], cut["truncated"]
    groups = list(cut["groups"])  # every group with its count, whole even when the list is cut
    assert sorted(groups) == sorted({o.group for o in registry().values()} | {"agents"})
    seen = []
    for g in groups:
        part = server.call(op, {"group": g})
        assert "truncated" not in part, (g, part["truncated"])
        assert {c["group"] for c in part["commands"]} == {g}
        seen += [c["command"] for c in part["commands"]]
    assert sorted(seen) == sorted([o.name.replace(".", " ") for o in registry().values()] + ["mcp"])


@pytest.mark.cases("ieee118")
def test_a_cut_solve_names_its_own_inputs_and_parquet():
    """A solve has `limit`, `full` and element tables: its fix names all three, and the Parquet command it names
    carries the case it needs."""
    from chatlmp.agent.ops import get

    out = _server(3000).call(get("dc"), {"case": "ieee118", "full": True})
    fix = out["truncated"]["fix"]
    assert "`limit`" in fix and "`full`" in fix, fix
    assert re.search(rf"{brand.COMMAND} dc --case ieee118 .*--format parquet --out <dir>", fix), fix


def _runs_from_a_shell(fix: str, env: dict, cwd: Path) -> list[str]:
    """Each command the fix says to run from a shell (none with a `<placeholder>`), run as printed: the ones that fail."""
    import shlex
    import subprocess
    import sys

    bad = []
    for cmd in re.findall(rf"`({brand.COMMAND} [^`<]*)`", fix):
        argv = shlex.split(cmd)[1:]
        p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", *argv], capture_output=True, text=True,
                           env=env, cwd=cwd, timeout=300)
        if p.returncode:
            bad.append(f"{cmd}: exit {p.returncode}: {p.stdout[-300:]}{p.stderr[-300:]}")
    return bad


def test_a_cut_results_shell_form_carries_every_required_input(tmp_path, env):
    """`schema n1` cut at a 2 KB cap said to run `chatlmp schema` from a shell, which
    exits 2 (`command` is required); the shell form carries every required input the call was made with."""
    from chatlmp.agent.ops import get

    fix = _server(2048).call(get("schema"), {"command": "n1"})["truncated"]["fix"]
    assert f"`{brand.COMMAND} schema n1`" in fix, fix
    assert not _runs_from_a_shell(fix, env, tmp_path)


@pytest.mark.cases("ieee118")
def test_a_cut_solves_shell_form_carries_its_required_flags(tmp_path, env):
    """`ptdf` requires `source` and `sink`: its shell forms name them as flags, and run as printed."""
    from chatlmp.agent.ops import get

    args = {"case": "ieee118", "source": "bus:10", "sink": "system:0", "full": True}
    fix = _server(3000).call(get("ptdf"), args)["truncated"]["fix"]
    assert f"`{brand.COMMAND} ptdf --case ieee118 --source bus:10 --sink system:0`" in fix, fix
    assert f"{brand.COMMAND} ptdf --case ieee118 --source bus:10 --sink system:0 --format parquet" in fix, fix
    assert not _runs_from_a_shell(fix, env, tmp_path)


def test_a_cut_job_result_names_the_jobs_results_call():
    """A `jobs results` call returns the job's command's result (`command: n1`); its fix named `chatlmp n1` without the
    case it needs, which exits 2 as printed. It names the call that was made, with the job's id."""
    out = {"command": "n1", "schema_version": 2, "rows": [{"branch": k, "loading": 1.0, "pad": "x" * 40}
                                                          for k in range(400)]}
    fix = _server(4096).cap(out, {"id": "n1-3f2a9c01d4e5"}, "jobs.results")["truncated"]["fix"]
    assert f"`{brand.COMMAND} jobs results n1-3f2a9c01d4e5`" in fix and "lower `limit`" in fix, fix
    assert f"{brand.COMMAND} n1" not in fix, fix


def test_the_server_instructions_scope_the_real_solve_claim_to_network_tools():
    """The instructions every client reads said "Every evaluation is a real solve ...: nothing is learned", while
    a plug-in's tools may estimate from prices, forecast or infer."""
    from chatlmp.agent.mcp import INSTRUCTIONS

    text = " ".join(INSTRUCTIONS.split())
    assert "Every evaluation is a real solve" not in text
    assert "network tool" in text and "plug-in" in text


def _shell_only() -> list[str]:
    from chatlmp.agent.ops import registry

    return sorted([o.name.replace(".", " ") for o in registry().values() if not o.mcp] + ["mcp"])


def test_the_mcp_help_names_the_commands_it_does_not_serve(env):
    """`chatlmp mcp --help` said "every command is callable either way", but `cases import`, `cases export`,
    `snapshot pull` and `jobs wait` are refused over MCP ("is not available over MCP") and `--all-tools` does not
    list them."""
    import subprocess
    import sys

    p = subprocess.run([sys.executable, "-m", "chatlmp.agent.mcp", "--help"], capture_output=True, text=True,
                       env=env, timeout=120)
    text = " ".join(p.stderr.split())
    assert "every command is callable either way" not in text
    for words in _shell_only():
        assert f"`{words}`" in text, (words, text)


def test_the_guide_names_the_commands_mcp_does_not_serve():
    from chatlmp.agent.commands.discovery import guide_text

    mcp_part = " ".join(guide_text().split("\nMCP\n", 1)[1].split("\nDATA\n", 1)[0].split())
    assert "lists every one." not in mcp_part
    for words in _shell_only():
        assert f"`{words}`" in mcp_part, (words, mcp_part)


def test_the_agent_docs_name_the_commands_mcp_does_not_serve():
    """docs/agents.md said every command stays callable by its own tool name and quoted a tool count and size
    ("all 71 are about 190 KB") that the registry had outgrown."""
    text = (ROOT / "docs" / "agents.md").read_text()
    part = " ".join(text.split("## The MCP server", 1)[1].split("\n## ", 1)[0].split())
    assert "Every command stays callable" not in part
    assert not re.search(r"all \d+ are about \d+ KB", part), "a tool count and size the registry outgrows"
    for words in _shell_only():
        assert f"`{words}`" in part, (words, "docs/agents.md, The MCP server")
