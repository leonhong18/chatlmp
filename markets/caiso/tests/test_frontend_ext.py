"""CAISO's Markets sections: no view, tool or key of their own, every section on one of the view's panels, and the core's
typecheck and extension self-test green with chatlmp-markets' extension before this one, run on this repository's own
`frontend/` (frontend-ext/README.md, "Checking it"). Those two steps skip with the reason when `frontend/node_modules` or
chatlmp-markets' extension (`markets/common/frontend-ext`) is absent; no network is used."""
from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest

import hardening_support as H

EXT = H.ROOT / "frontend-ext"
REPO = H.ROOT.parents[1]  # markets/caiso -> the repository root
FRONTEND = REPO / "frontend"
PANELS = {"prices", "constraints", "losses", "reserves", "scoreboard"}  # the Markets view's panels (its state.ts)


def _source() -> str:
    return "\n".join(p.read_text() for p in sorted(EXT.glob("*.ts*")))


def test_no_view_tool_or_key_of_its_own():
    src = _source()
    assert not re.search(r"registerPage|registerTool|\bkey:\s*'", src.replace("key: 'keyed'", ""))
    assert "registerPanelSection" in src


def test_every_section_is_on_a_panel_of_the_view():
    ids = re.findall(r"registerPanelSection\(\{ id: '([^']+)', tool: '([^']+)'", _source())
    assert len(ids) == 5
    for sid, tool in ids:
        market, panel, name = sid.split(":")
        assert market == "caiso" and tool == "markets" and panel in PANELS and name
    assert {p for _, panel, _ in (s.split(":") for s, _ in ids) for p in [panel]} == {
        "prices", "constraints", "reserves", "scoreboard"}


def test_every_money_figure_is_labelled_from_its_results_currency():
    src = (EXT / "sections.tsx").read_text()
    assert "`$${" not in src and "F.num(v, 2)" not in src
    calls = re.findall(r"\bmoney\((.+?)\)(?=[<},])", src.replace("mean(rows, c)", "M").replace("mean(rows, 'lmp')", "M"))
    assert len(calls) == 10, calls  # the component map, max mu, the cap, and the IR and GHG tables
    assert all(c.endswith(", d.currency") for c in calls), calls
    for doc in ("DecomposeDoc", "ConstraintsDoc", "IrDoc", "GhgDoc"):
        assert f"interface {doc} extends Marked {{ currency: string;" in src  # Marked: the mark and findings


def test_the_files_section_credits_the_california_iso_and_fetches_nothing():
    """CAISO's terms ask that its content be credited: the section that shows the files says so, and says nothing here
    fetches."""
    src = (EXT / "sections.tsx").read_text()
    assert "Source: California ISO (OASIS)" in src and "'caiso.files'" in src
    assert "Nothing here fetches from OASIS or any CAISO API" in src
    # every card that shows OASIS figures carries the credit visibly (the files card has it as its aside)
    assert src.count("<Card ") == src.count("<Credit />") + 1, (src.count("<Card "), src.count("<Credit />"))
    credit = re.search(r"function Credit\(\) \{\n  return (.+)\n\}", src)
    assert credit and credit.group(1).startswith("<p ") and "{CREDIT}" in credit.group(1)  # a line, never collapsed


def _markets_ui() -> Path:
    """chatlmp-markets' extension in this repository (the Markets view these sections join)."""
    ext = REPO / "markets" / "common" / "frontend-ext"
    if not (ext / "index.ts").is_file():
        pytest.skip(f"chatlmp-markets' extension is not in this repository yet ({ext.relative_to(REPO)})")
    return ext


@pytest.fixture(scope="module")
def toolchain():
    if not (FRONTEND / "node_modules" / ".bin").is_dir():
        pytest.skip("no frontend/node_modules: see frontend-ext/README.md, 'Checking it'")
    return {**os.environ, "CHATLMP_UI_EXT": f"{_markets_ui()}{os.pathsep}{EXT}"}


@pytest.mark.parametrize("script", ["typecheck", "test:ext"])
def test_core_checks_pass_with_this_extension(script, toolchain):
    p = subprocess.run(["npm", "--prefix", str(FRONTEND), "run", "--silent", script], capture_output=True, text=True,
                       env=toolchain, timeout=240)
    assert p.returncode == 0, p.stdout[-4000:] + p.stderr[-2000:]
