"""Agent packaging (docs/agents.md "Quick start" and "Connect your agent", skills/, examples/agent-prompts/).

A9: installs and runs from outside the repo. A11: client MCP snippets are JSON-valid and the skill is portable.
A12: a rename stays one line in packages/solver/src/chatlmp/brand.py, plus the console script's name in the root
pyproject.toml, which a test holds equal to it.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from chatlmp import brand, legacy

import components as C

COMPONENT = "product"  # tests/components.py
ROOT = Path(__file__).resolve().parents[1]
AGENTS_MD = ROOT / "docs" / "agents.md"


# ---- the command's identity lives only in brand.py ------------------------------------------------------
def test_only_brand_py_hardcodes_a_cli_identity():
    """`prog=` (argparse) and a second `COMMAND =`/`MCP_SERVER =` assignment outside brand.py would survive a
    rename wrong. Scoped to `agent/` (the `chatlmp` command and its MCP server); the dev tools under
    `python -m chatlmp.<x>` (lab, osm_region, ...) are separate entry points named after the Python
    package, which a brand.COMMAND rename does not touch."""
    offenders = []
    for path in (C.portion("agent") / "agent").rglob("*.py"):
        if path.name in ("brand.py",) or "__pycache__" in path.parts:
            continue
        text = path.read_text()
        if re.search(r'\bprog\s*=\s*["\']', text):
            offenders.append(f"{path.relative_to(ROOT)}: hardcoded prog=")
        if re.search(r'^\s*(COMMAND|MCP_SERVER|DISPLAY_NAME)\s*=\s*["\']', text, re.M):
            offenders.append(f"{path.relative_to(ROOT)}: redefines a brand constant")
    assert not offenders, "\n".join(offenders)


def test_the_console_scripts_are_the_brands_and_declared_once():
    """The root pyproject.toml (the `chatlmp` meta distribution) declares the console scripts literally: a build hook
    that read brand.py could not build from an sdist, where no sibling component's files are. So their names are
    held equal to `brand.COMMAND` and the earlier name's `legacy.LEGACY_COMMAND` here, and no component declares a
    script of its own (two distributions owning one file in bin/ would overwrite each other)."""
    scripts = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["scripts"]
    assert scripts == {brand.COMMAND: "chatlmp.agent.cli:main",
                       legacy.LEGACY_COMMAND: "chatlmp.agent.cli:legacy_main"}, scripts
    from chatlmp.agent import cli

    assert callable(cli.main) and callable(cli.legacy_main)
    for comp, folder in C.FOLDER.items():
        project = tomllib.loads((folder / "pyproject.toml").read_text())["project"]
        assert not {"scripts", "gui-scripts"} & set(project) and \
            "console_scripts" not in project.get("entry-points", {}), f"{C.DISTRIBUTION[comp]} declares a script"


def test_renaming_brand_command_rebrands_every_example_and_next_step():
    """Op.examples and Op.next (`--help`, `commands`, `schema`, the MCP tool description) are written once, by
    hand, as `chatlmp <sub> ...`; `ops.register` normalises the literal command word to `brand.COMMAND` so
    a rename does not leave 219 strings pointing at a command that no longer exists. Runs in a subprocess:
    this process's own `chatlmp.agent.ops` registry must stay built under the real brand."""
    script = (
        "import re\n"
        "from chatlmp import brand\n"
        "brand.COMMAND = 'renamed-cli'\n"
        "from chatlmp.agent.ops import registry\n"
        "ops = registry()\n"
        "assert ops, 'registry must not be empty'\n"
        "old_command = re.compile(r'\\bchatlmp\\b(?!\\.\\w)')\n"
        "bad = [(n, s) for n, op in ops.items() for s in op.examples + op.next if old_command.search(s)]\n"
        "assert not bad, bad\n"
        "assert any('renamed-cli' in s for op in ops.values() for s in op.examples), "
        "'rebranded examples must actually use the new command'\n"
        "print('OK')\n"
    )
    result = subprocess.run([sys.executable, "-c", script], cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0 and "OK" in result.stdout, result.stdout + result.stderr


# ---- A9: installs and discovers the tool without reading the repo ---------------------------------------
@pytest.fixture(scope="session")
def installed_venv(tmp_path_factory):
    """A throwaway venv, not the shared `uv tool install` directory, so test runs in parallel on the same machine
    never race over the same global tool name. `uv tool install --from <repo> chatlmp` and `uvx --from
    <repo> chatlmp` were verified by hand; this covers the same install path: uv takes the components from the
    workspace (the root pyproject.toml's sources) and builds each one's wheel. `--no-editable` because `uv pip install`
    would otherwise link the workspace's components editable, back into this checkout, where `uv tool install` installs
    their wheels."""
    venv = tmp_path_factory.mktemp("gs-venv") / "venv"
    subprocess.run(["uv", "venv", "--no-project", str(venv)], check=True, capture_output=True, text=True)
    subprocess.run(["uv", "pip", "install", "--no-editable", "--python", str(venv / "bin" / "python"), str(ROOT)],
                   check=True, capture_output=True, text=True, timeout=600)
    return venv


@pytest.mark.slow
def test_installs_into_an_isolated_venv_and_runs(installed_venv, tmp_path):
    chatlmp = installed_venv / "bin" / brand.COMMAND
    assert chatlmp.exists(), "the console script must be named from brand.COMMAND and be on PATH-equivalent"
    site = next((installed_venv / "lib").glob("python*/site-packages"))
    linked = [p.name for p in site.glob("*.pth") if str(ROOT) in p.read_text()]
    assert not linked, f"components linked into the checkout instead of installed: {linked}"

    # Generous timeout: a cold import of scipy/pandapower/pypsa/highspy can be I/O- rather than CPU-bound,
    # and badly so under the load of other test suites running on the same machine at the same time.
    help_out = subprocess.run([str(chatlmp), "--help"], capture_output=True, text=True, timeout=90,
                              cwd=tmp_path)
    assert help_out.returncode == 0 and brand.COMMAND in help_out.stdout

    cmds = subprocess.run([str(chatlmp), "commands"], capture_output=True, text=True, timeout=90, cwd=tmp_path)
    assert cmds.returncode == 0
    doc = json.loads(cmds.stdout)
    assert doc["cli"] == brand.COMMAND and len(doc["commands"]) > 10


@pytest.mark.cases("texas2k", "ieee118")
@pytest.mark.slow
def test_examples_resolve_from_an_installed_tool_outside_the_repo(installed_venv, tmp_path):
    """Recipes 4 and 5 (sweep run, tune run) and the quick start write a repo-relative `examples/...` spec
    path. The solver ships `examples/` inside the package `chatlmp.bundled` (the checkout's top-level `examples/`
    links to it, and `chatlmp.bundled.resolve` finds a spec there), so this must run with no checkout, and no
    `examples/` directory, anywhere near the current directory."""
    chatlmp = installed_venv / "bin" / brand.COMMAND
    outside = tmp_path / "outside-any-checkout"
    outside.mkdir()
    assert not (outside / "examples").exists()
    env = {**os.environ, "CHATLMP_AGENT_DATA": str(tmp_path / "agent-data")}

    result = subprocess.run([str(chatlmp), "tune", "run", "examples/tune/first-overload.yaml"],
                            capture_output=True, text=True, timeout=90, cwd=outside, env=env)
    assert result.returncode == 0, result.stdout + result.stderr
    doc = json.loads(result.stdout)
    assert doc["status"] == "converged"


@pytest.mark.slow
def test_installed_tool_runs_the_labs_defaults(installed_venv, tmp_path, monkeypatch):
    """The solver's wheel ships the approximation lab's results (`chatlmp/bundled/approximations.json`, which the
    checkout's docs/approximations.json links to), so an installed tool with no checkout runs the checkout's session
    defaults (each operation's engine among them) and so the same run hashes (`config.approx_results`)."""
    from chatlmp.approx import default_settings

    env = {k: v for k, v in os.environ.items() if k != "CHATLMP_ENGINE"}
    code = ("import json; from chatlmp.config import APPROX_RESULTS; from chatlmp.approx import "
            "default_settings; print(json.dumps({'path': str(APPROX_RESULTS), "
            "'settings': default_settings().as_dict()}))")
    result = subprocess.run([str(installed_venv / "bin" / "python"), "-c", code], capture_output=True, text=True,
                            timeout=120, cwd=tmp_path, env=env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "note: no approximation-lab results" not in result.stderr
    out = json.loads(result.stdout)
    shipped = Path(out["path"])
    assert "site-packages" in shipped.parts and shipped.name == "approximations.json"
    assert shipped.read_bytes() == (ROOT / "docs" / "approximations.json").read_bytes()
    monkeypatch.delenv("CHATLMP_ENGINE", raising=False)
    assert out["settings"] == default_settings().as_dict()


def test_lab_results_resolve_from_the_package(tmp_path, monkeypatch, capsys):
    """config.approx_results: the package's copy (`chatlmp.bundled`, read with importlib.resources: in a checkout it is
    the file the checkout's docs/approximations.json links to), else none (and then one note on stderr, not a silent
    fall back to the built-in defaults)."""
    from importlib import resources

    from chatlmp import approx, config

    found = config.approx_results()
    assert found == C.portion("solver") / "bundled" / "approximations.json"
    assert found.resolve() == (ROOT / "docs" / "approximations.json").resolve()
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    monkeypatch.setattr(resources, "files", lambda name: pkg)
    assert config.approx_results() is None
    (pkg / "approximations.json").write_text(json.dumps({"shortcuts": {"engine_dc": {"adopted": True}}}))
    assert config.approx_results() == pkg / "approximations.json"
    monkeypatch.setattr(approx, "APPROX_RESULTS", None)
    monkeypatch.setattr(approx, "_MISSING", [])
    assert approx.lab_results() == {} and approx.lab_results() == {}
    assert capsys.readouterr().err.count("note: no approximation-lab results") == 1


@pytest.mark.cases("texas2k", "ieee118")
def test_doctor_names_the_data_dir_cases_and_workers():
    from chatlmp.agent.ops import run_op
    from chatlmp.config import DATA

    out = run_op("doctor", {})
    assert out["data"]["dir"] == str(DATA)
    assert isinstance(out["cases"], list) and out["cases"]
    assert "count" in out["workers"]


# ---- A11: six client MCP configs, each valid, plus a portable skill --------------------------------------
def _connect_section() -> str:
    text = AGENTS_MD.read_text()
    m = re.search(r"^## Connect your agent\n(.*?)^## ", text, re.S | re.M)
    assert m, "docs/agents.md must have a 'Connect your agent' section"
    return m.group(1)


def test_connect_your_agent_has_six_valid_client_configs():
    section = _connect_section()
    json_blocks = re.findall(r"```json\n(.*?)\n```", section, re.S)
    toml_blocks = re.findall(r"```toml\n(.*?)\n```", section, re.S)
    assert len(json_blocks) + len(toml_blocks) >= 6, (
        f"expected >= 6 client configs, found {len(json_blocks)} JSON + {len(toml_blocks)} TOML")
    for block in json_blocks:
        doc = json.loads(block)  # raises if any snippet is not valid JSON
        assert "chatlmp" in json.dumps(doc)
    for block in toml_blocks:
        doc = tomllib.loads(block)  # raises if the Codex config is not valid TOML
        assert "chatlmp" in json.dumps(doc)

    for client in ("Claude Code", "Codex CLI", "Gemini CLI", "Cursor", "opencode", "pi"):
        assert f"**{client}**" in section, f"{client} is missing its own heading in 'Connect your agent'"


def test_each_client_config_puts_the_server_where_its_client_reads_it():
    """The opencode snippet nested the server as `"mcp": {"servers": {…}}`, where opencode's layout keys each server
    directly under `mcp` (with `type: local` and the command as one array). Each client's snippet is held to the key
    the page gives it: `mcpServers` (Claude Code, Gemini CLI, Cursor, pi), `mcp_servers` (Codex's TOML) and `mcp`
    (opencode). The clients' own docs are not read here (the page says what was checked against them)."""
    section = _connect_section()
    blocks = re.split(r"^\*\*(Claude Code|Codex CLI|Gemini CLI|Cursor|opencode|pi)\*\*", section, flags=re.M)
    by_client = dict(zip(blocks[1::2], blocks[2::2]))
    for client, body in by_client.items():
        if client == "Codex CLI":
            doc = tomllib.loads(re.search(r"```toml\n(.*?)\n```", body, re.S).group(1))
            assert doc["mcp_servers"]["chatlmp"]["command"] == "uv", client
            continue
        doc = json.loads(re.search(r"```json\n(.*?)\n```", body, re.S).group(1))
        if client == "opencode":
            server = doc["mcp"]["chatlmp"]
            assert server["type"] == "local" and server["command"][-2:] == ["chatlmp", "mcp"], server
            assert "servers" not in doc["mcp"], "opencode keys servers directly under `mcp`"
        else:
            assert doc["mcpServers"]["chatlmp"]["args"][-2:] == ["chatlmp", "mcp"], client
    assert set(by_client) == {"Claude Code", "Codex CLI", "Gemini CLI", "Cursor", "opencode", "pi"}


def test_skill_md_is_portable_and_short():
    skill = ROOT / "skills" / "chatlmp" / "SKILL.md"
    text = skill.read_text()
    lines = text.splitlines()
    assert len(lines) <= 150, f"SKILL.md has {len(lines)} lines, over the 150-line budget"
    assert text.startswith("---\n"), "SKILL.md needs YAML frontmatter (name, description)"
    front = text.split("---\n", 2)[1]
    assert "name:" in front and "description:" in front
    assert re.search(r"^## .*recipe", text, re.I | re.M), "SKILL.md must list its recipes"
    assert "chatlmp guide" in text or "chatlmp doctor" in text, "must point at the shell entry points"
    assert "add_gen" in text, "recipe 7 (add a unit) shows the network edits"


def test_plugin_version_matches_pyproject():
    """The Claude Code plugin pins users to the version in plugin.json/marketplace.json (the plugin reference:
    "Setting it keeps users on that version until you change it"), so a version bump in pyproject.toml that is not
    mirrored here silently strands plugin users on the old commit."""
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text())
    version = pyproject["project"]["version"]

    plugin = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text())
    assert plugin["version"] == version, f"plugin.json version {plugin['version']!r} != pyproject {version!r}"

    marketplace = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text())
    assert marketplace["metadata"]["version"] == version, (
        f"marketplace.json version {marketplace['metadata']['version']!r} != pyproject {version!r}")
    for entry in marketplace["plugins"]:
        if entry["name"] == plugin["name"]:
            break
    else:
        raise AssertionError(f"marketplace.json lists no plugin named {plugin['name']!r}")


def test_what_an_agent_reads_first_tells_it_to_repeat_the_notice():
    """Every result on a case with a notice carries it, but nothing an agent reads first said to pass it on: the MCP
    instructions, `chatlmp guide`, the skill and every copy-paste prompt now do, and the first three also say what a
    relaxed OPF status means."""
    from chatlmp.agent.commands.discovery import guide_text
    from chatlmp.agent.mcp import INSTRUCTIONS

    skill = (ROOT / "skills" / "chatlmp" / "SKILL.md").read_text()
    for name, text in (("MCP instructions", INSTRUCTIONS), ("guide", guide_text()), ("SKILL.md", skill)):
        flat = " ".join(text.split())
        assert "`notice`" in flat and "whole" in flat, f"{name} does not say to repeat the notice"
        assert "relaxed at penalty" in flat, f"{name} does not say what a relaxed OPF status means"
    for p in sorted((ROOT / "examples" / "agent-prompts").glob("*.md")):
        words = " ".join(w for w in p.read_text().split() if w != ">")  # the prompt is a quoted block
        assert "quote it whole" in words, f"{p.name} does not ask for the notice"


def test_agent_prompts_exist():
    prompts_dir = ROOT / "examples" / "agent-prompts"
    prompts = sorted(prompts_dir.glob("*.md"))
    assert len(prompts) >= 3, f"expected >= 3 copy-paste prompts, found {len(prompts)}"
    for p in prompts:
        assert len(p.read_text().strip()) > 200, f"{p.name} looks too short to be a usable prompt"


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
