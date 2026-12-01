"""The IESO sections of the Markets view: panel sections only, no view, tool or key of their own, and the
core's typecheck and extension self-test with `CHATLMP_UI_EXT` naming the markets extension and this one, run on this
repository's own `frontend/` (chatlmp-markets' `markets/common/frontend-ext/README.md`, "Checking it"). Those two steps
skip with the reason when `frontend/node_modules` or chatlmp-markets' extension is absent; no network is used."""
from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
EXT = ROOT / "frontend-ext"
REPO = ROOT.parents[1]  # markets/ieso -> the repository root
FRONTEND = REPO / "frontend"
MARKETS_EXT = REPO / "markets" / "common" / "frontend-ext"
PANELS = ("prices", "constraints", "reserves", "scoreboard")
WANTED = {"ieso:prices:components", "ieso:prices:interties", "ieso:prices:oemp", "ieso:prices:terms",
          "ieso:constraints:flags", "ieso:reserves:sets", "ieso:scoreboard:rungs"}


def texts() -> str:
    return "\n".join(p.read_text(encoding="utf-8") for p in sorted(EXT.glob("*.ts*")))


def test_no_view_tool_or_key_of_its_own():
    t = texts()
    assert not re.search(r"registerPage|registerTool", t)
    ids = re.findall(r"registerPanelSection\(\{ id: '([^']+)', tool: TOOL", t)
    assert set(ids) == WANTED and len(ids) == len(WANTED)
    assert all(i.split(":")[1] in PANELS for i in ids)
    assert "const TOOL = 'markets'" in t


def test_the_sections_read_the_ops_agents_read():
    t = texts()
    for op in ("markets.decompose", "markets.constraints", "markets.params", "markets.backcast", "ieso.interties",
               "ieso.oemp"):
        assert f"'{op}'" in t, op
    assert "stored: true" in t, "the view never starts a re-clear"
    assert "out of market" in t and "at least 5 days" in t and "never public" in t


def test_money_is_labelled_from_the_result_never_written_as_dollars():
    """IESO's figures are Canadian dollars: every one goes through `money` with the currency of the result it came from."""
    t = texts()
    assert "F.num" not in t, "a bare number is money with no label"
    assert not re.search(r"\$\d|\$/M|[−-]\$", t.replace("'$'", "")), "a literal dollar figure or unit"
    assert "CAD: 'C$'" in t
    calls = re.findall(r"\bmoney\(((?:[^()]|\([^()]*\))*)\)", t.split("const spelled")[1])
    assert len(calls) >= 12, calls
    for args in calls:
        assert re.search(r"\bcurrency\b", args), f"money({args}) has no currency"
    for name in ("Decompose", "Interties", "Oemp", "Constraints", "Backcast"):
        assert re.search(rf"interface {name}(?: extends Marked)? \{{[^}}]*?currency: string", t), name
    assert "Canadian dollars (CAD)" in t


def _npm(script: str) -> subprocess.CompletedProcess:
    env = dict(os.environ, CHATLMP_UI_EXT=f"{MARKETS_EXT}{os.pathsep}{EXT}")
    return subprocess.run(["npm", "--prefix", str(FRONTEND), "run", script], capture_output=True, text=True,
                          env=env, timeout=280)


@pytest.mark.parametrize("script,marker", [("typecheck", "typecheck:"), ("test:ext", "ext-selftest: all passed")])
def test_the_extension_typechecks_on_this_repositorys_core(script, marker):
    if not (FRONTEND / "node_modules").is_dir():
        pytest.skip("no frontend/node_modules: install the frontend first "
                    "(markets/common/frontend-ext/README.md, 'Checking it')")
    if not (MARKETS_EXT / "index.ts").is_file():
        pytest.skip(f"chatlmp-markets' extension is not in this repository ({MARKETS_EXT.relative_to(REPO)})")
    p = _npm(script)
    assert p.returncode == 0, p.stdout[-3000:] + p.stderr[-3000:]
    assert marker in p.stdout, p.stdout[-1000:]
