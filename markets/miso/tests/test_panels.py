"""MISO's sections of the Markets view (`frontend-ext/`): one section per panel through the core's `registerPanelSection`,
no view, no tool, no key; the core's typecheck and extension self-test with chatlmp-markets' extension first
(`frontend-ext/README.md`, "Checking it"), from the repository's own `frontend/` and `markets/common/frontend-ext`;
those two checks skip with the reason when either, or `frontend/node_modules`, is absent. `npm` runs only the installed
tools."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
EXT = ROOT / "frontend-ext"
CORE = ROOT.parents[1]  # the repository root: markets/miso -> the core's frontend/
MARKETS = CORE / "markets" / "common" / "frontend-ext"
# the panels of the Markets view MISO adds sections to (chatlmp-markets frontend-ext/state.ts PANELS)
PANELS = {"prices", "constraints", "losses", "reserves", "scoreboard"}
# MISO's sections
EXPECT = {"miso:prices:components", "miso:prices:elmp-effect", "miso:constraints:rdt", "miso:reserves:cascade",
          "miso:scoreboard:rungs"}


def sources() -> str:
    return "".join(f.read_text() for f in sorted(EXT.rglob("*.ts*")) if "node_modules" not in str(f))


def test_the_sections_are_the_designs_and_go_through_the_extension_provider():
    text = (EXT / "sections.tsx").read_text()
    ids = set(re.findall(r"id: '(miso:\w+:[\w-]+)'", text))
    assert ids == EXPECT
    assert {i.split(":")[1] for i in ids} <= PANELS
    assert "registerPanelSection" in text and "tool: TOOL" in text and "const TOOL = 'markets'" in text


def test_no_new_view_tool_or_key():
    text = sources()
    for banned in ("registerPage(", "registerTool("):
        assert banned not in text, banned
    assert not re.search(r"\bkey:\s*'[a-z0-9]'", text), "a keyboard key: the Markets view owns its one key"


def test_every_money_figure_is_labelled_from_its_result():
    text = (EXT / "sections.tsx").read_text()
    calls = re.findall(r"\bmoney\(([^()]*)\)", text)
    assert calls and all(c.endswith(", d.currency") for c in calls), calls
    assert text.count("F.usd(") == 1, "only the helper may reach the core's dollar formatter"
    assert not re.search(r"\$/MW", text)
    api = (EXT / "api.ts").read_text()
    for doc in ("RdtDoc", "ElmpDoc"):
        assert re.search(rf"interface {doc}(?: extends Doc)? \{{\s*currency: string", api), doc


def test_the_readme_names_every_section():
    readme = (EXT / "README.md").read_text()
    for section in EXPECT:
        assert section in readme, section


def test_the_extension_names_itself():
    assert '"name": "chatlmp-miso-ui"' in (EXT / "package.json").read_text()


needs_core = pytest.mark.skipif(not (CORE / "frontend" / "node_modules").is_dir() or not MARKETS.is_dir() or not
                                shutil.which("npm"), reason="no frontend/node_modules at the repository root, or no "
                                "markets/common/frontend-ext (frontend-ext/README.md, \"Checking it\")")


def _npm(script: str) -> subprocess.CompletedProcess:
    ext = f"{MARKETS}{os.pathsep}{EXT}"
    env = {k: v for k, v in os.environ.items() if not k.startswith("CHATLMP_")}
    env.update(CHATLMP_UI_EXT=ext, npm_config_offline="true", npm_config_update_notifier="false")
    return subprocess.run([shutil.which("npm") or "npm", "--prefix", str(CORE / "frontend"), "run", script],
                          capture_output=True, text=True, env=env, timeout=600, stdin=subprocess.DEVNULL)


@needs_core
def test_the_core_typecheck_passes_after_markets():
    p = _npm("typecheck")
    assert p.returncode == 0, p.stdout[-4000:] + p.stderr[-2000:]
    assert "chatlmp-miso-ui" in p.stdout


@needs_core
def test_the_core_selftest_loads_the_extension_without_a_conflict():
    p = _npm("test:ext")
    assert p.returncode == 0, p.stdout[-4000:] + p.stderr[-2000:]
    assert "ext-selftest: all passed" in p.stdout
    real = next(line for line in p.stdout.splitlines() if "CHATLMP_UI_EXT loads with no conflict" in line)
    assert '"chatlmp-miso-ui"' in real
