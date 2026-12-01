"""NYISO's sections of the Markets view (frontend-ext/) against the repository's own frontend.

- **No new view or key**: the extension registers panel sections only, each `nyiso:<panel>:<name>` of the `markets`
  view, one for each panel this market adds to.
- **The core's typecheck and extension self-test** with chatlmp-markets' extension and this one: the repository's
  `frontend/` with its `node_modules`, and the shared layer's extension at `markets/common/frontend-ext`. Skipped, with
  the reason, without them. npm runs offline.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
EXT = ROOT / "frontend-ext"
CORE = ROOT.parents[1]  # the repository root (this package is markets/nyiso)
MARKETS = CORE / "markets" / "common" / "frontend-ext"
PANELS = {"prices", "constraints", "losses", "reserves", "scoreboard"}  # the shared Markets view's panels
WANTED = {"prices", "constraints", "reserves", "scoreboard"}  # the panels this market adds a section to


def text() -> str:
    return "\n".join(f.read_text() for f in sorted(EXT.rglob("*.ts*")))


def test_no_new_view_tool_or_key():
    t = text()
    assert "registerPage(" not in t and "registerTool(" not in t
    assert "registerCaseKind(" not in t and not re.search(r"\bkey:\s*['\"]\w['\"]", t)


def test_a_section_for_each_panel_this_market_adds_to():
    ids = re.findall(r"registerPanelSection\(\{ id: '([^']+)', tool: VIEW", (EXT / "index.ts").read_text())
    assert ids and all(i.startswith("nyiso:") for i in ids), ids
    panels = [i.split(":")[1] for i in ids]
    assert set(panels) <= PANELS and set(panels) >= WANTED, panels


def test_the_view_is_named_markets():
    assert "const VIEW = 'markets'" in (EXT / "index.ts").read_text()


def test_money_is_labelled_from_the_results_currency():
    sections = (EXT / "sections.tsx").read_text()
    assert not re.search(r"\busd\(", sections) and "F.usd" not in sections and "$/MW" not in sections
    calls = re.findall(r"\bmoney\(([^()]*)\)", sections)
    assert len(calls) == 5 and all(c.endswith(", d.currency") for c in calls), calls
    assert "moneyUnit(d.currency)" in sections
    api = (EXT / "api.ts").read_text()
    assert "F.usd(v, digits)" in api and "toFixed" not in api  # the core's writing: −$1.00, never $-1.00


def test_a_refusal_answered_200_is_still_a_refusal():
    assert "!res.ok || doc?.error" in (EXT / "api.ts").read_text()


def test_the_heading_separates_no_data_from_no_feature():
    sections = (EXT / "sections.tsx").read_text()
    assert "cause === 'no_member'" in sections and "cause === 'no_data'" in sections
    assert "props.error.missing ? \"not in this market's package yet\"" not in sections


def _npm(script: str) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if not k.startswith("CHATLMP_")}
    env.update(CHATLMP_UI_EXT=f"{MARKETS}{os.pathsep}{EXT}", npm_config_offline="true", npm_config_update_notifier="false")
    return subprocess.run([shutil.which("npm") or "npm", "--prefix", str(CORE / "frontend"), "run", script],
                          capture_output=True, text=True, env=env, timeout=600, stdin=subprocess.DEVNULL)


needs_core = pytest.mark.skipif(not (CORE / "frontend" / "node_modules").is_dir() or not MARKETS.is_dir() or
                                not shutil.which("npm"), reason="needs the repository's frontend/node_modules, the "
                                "shared layer's extension (markets/common/frontend-ext) and npm")


@needs_core
def test_core_typecheck_with_the_extension():
    p = _npm("typecheck")
    assert p.returncode == 0, p.stdout[-4000:] + p.stderr[-2000:]
    assert "chatlmp-nyiso-ui" in p.stdout


@needs_core
def test_core_extension_selftest_loads_it_without_a_conflict():
    p = _npm("test:ext")
    assert p.returncode == 0, p.stdout[-4000:] + p.stderr[-2000:]
    assert "ext-selftest: all passed" in p.stdout
