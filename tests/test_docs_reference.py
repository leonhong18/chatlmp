"""docs/reference/ is generated (scripts/gen_reference.py): it must match the code it is generated from. The reference
is the core alone, so it must match in every environment, whatever plug-ins it installs or `CHATLMP_PLUGINS` names.
Each check runs in a process of its own: plug-ins load once per process, and this one may have loaded some."""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

COMPONENT = "docs"  # tests/components.py
ROOT = Path(__file__).resolve().parents[1]
GEN = ROOT / "scripts" / "gen_reference.py"
REF = ROOT / "docs" / "reference"
FIXTURES = ROOT / "tests" / "fixtures" / "plugins"  # small test plug-ins (tests/test_plugins.py)
FIX = "run `uv run python scripts/gen_reference.py` and commit what it writes"

# The core's surface, from a process that loads no plug-in: what the reference must list, and nothing else.
SURFACE = """
import json
from chatlmp import brand, plugins
from chatlmp.agent.ops import registry
from chatlmp.api.app import app
assert not plugins.loaded(), plugins.names()
ops = registry().values()
print(json.dumps({"command": brand.COMMAND, "commands": [op.name for op in ops],
                  "tools": [op.tool_name for op in ops if op.mcp],
                  "endpoints": [[m.upper(), p] for p, ms in app.openapi()["paths"].items() for m in ms]}))
"""


def _check(env: dict) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(GEN), "--check"], env=env, capture_output=True, text=True, timeout=120)


def test_reference_is_current(env):
    """With every installed plug-in discoverable (`CHATLMP_PLUGINS` unset), as a developer runs the generator."""
    run = _check({k: v for k, v in env.items() if k != "CHATLMP_PLUGINS"})
    assert run.returncode == 0, f"docs/reference/ is stale: {FIX}\n{run.stdout}{run.stderr}"


def test_reference_ignores_the_plugins_named(env):
    """A plug-in named in `CHATLMP_PLUGINS` (a test one that adds a command, a tool and a route) changes nothing."""
    path = os.pathsep.join([str(FIXTURES), env.get("PYTHONPATH", "")]).rstrip(os.pathsep)
    run = _check(dict(env, CHATLMP_PLUGINS="chatlmp_testplugins:ALPHA", PYTHONPATH=path))
    assert run.returncode == 0, f"the reference depends on the plug-ins loaded: {FIX}\n{run.stdout}{run.stderr}"


def test_reference_does_not_depend_on_the_ports(env):
    """Parallel worktrees set their own ports; the registry reads them at import."""
    run = _check(dict(env, CHATLMP_API_PORT="1", CHATLMP_UI_PORT="2"))
    assert run.returncode == 0, run.stdout + run.stderr


def test_reference_lists_the_core_and_nothing_else(env):
    """Every command, MCP tool and endpoint of the core alone has its section, and no other one has."""
    run = subprocess.run([sys.executable, "-c", SURFACE], env=dict(env, CHATLMP_PLUGINS=""), capture_output=True,
                         text=True, timeout=120)
    assert run.returncode == 0, run.stdout + run.stderr
    core = json.loads(run.stdout)
    cli, mcp, http = ((REF / n).read_text(encoding="utf-8") for n in ("cli.md", "mcp.md", "http.md"))
    cmd = core["command"]
    commands = {f"{cmd} {name.replace('.', ' ')}" for name in core["commands"]} | {f"{cmd} mcp"}
    assert set(re.findall(r"^### `(.+)`$", cli, re.M)) == commands
    assert set(re.findall(r"^### `(.+)`$", mcp, re.M)) == set(core["tools"])
    tools = json.loads((REF / "mcp-tools.json").read_text(encoding="utf-8"))["tools"]
    assert sorted(t["name"] for t in tools) == sorted(core["tools"])
    assert set(re.findall(r"^### `([A-Z]+) (/\S*)`$", http, re.M)) == {tuple(e) for e in core["endpoints"]}
