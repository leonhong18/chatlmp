"""PJM's Markets-view sections (frontend-ext/) against the core: no view, tool or key of its own; every section id is
`pjm:<panel>:<name>` of a panel the view has; and the core's typecheck and extension self-test, listed after
chatlmp-markets' extension, on the repository's own `frontend/` (frontend-ext/README.md; skipped with the reason when
its `node_modules` or chatlmp-markets' extension is absent).
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parents[1]  # markets/pjm -> the repository root
EXT = ROOT / "frontend-ext"
CORE = REPO
MARKETS = REPO / "markets" / "common"
PANELS = {"prices", "constraints", "losses", "reserves", "scoreboard"}


def text() -> str:
    return "\n".join(f.read_text() for f in EXT.rglob("*") if f.suffix in (".ts", ".tsx"))


def test_no_view_tool_or_key_of_its_own():
    t = text()
    assert "registerPage(" not in t and "registerTool(" not in t and "key:" not in t.split("registerPanelSection")[0]


def test_every_section_is_a_pjm_section_of_a_markets_panel():
    ids = re.findall(r"registerPanelSection\(\{ id: '([^']+)', tool: '([^']+)'", text())
    assert len(ids) >= 5
    assert {tool for _, tool in ids} == {"markets"}
    for sid, _ in ids:
        market, panel, _name = sid.split(":")
        assert market == "pjm" and panel in PANELS, sid
    assert {"pjm:prices:components", "pjm:constraints:penalties", "pjm:reserves:requirement-sets",
            "pjm:scoreboard:rungs"} <= {s for s, _ in ids}


def test_readme_lists_every_section():
    readme = (EXT / "README.md").read_text()
    for sid in re.findall(r"registerPanelSection\(\{ id: '([^']+)'", text()):
        assert f"`{sid}`" in readme, sid


def _calls(source: str, name: str) -> list[str]:
    """The argument text of every `name(...)` call, by matching parentheses."""
    out = []
    for m in re.finditer(rf"\b{name}\(", source):
        depth, i = 1, m.end()
        while depth:
            depth += {"(": 1, ")": -1}.get(source[i], 0)
            i += 1
        out.append(source[m.end():i - 1])
    return out


def _top_level_commas(args: str) -> int:
    depth = commas = 0
    for c in args:
        depth += c in "([{"
        depth -= c in ")]}"
        commas += c == "," and depth == 0
    return commas


def test_money_is_labelled_from_the_results_currency():
    source = (EXT / "sections.tsx").read_text()
    calls = _calls(source, "money")
    assert len(calls) >= 8
    for args in calls:
        assert _top_level_commas(args) >= 1 and "urrency" in args, args  # money(v, <a result's currency>)
    assert source.count("F.usd(") == 1, "F.usd is only inside money()"
    assert not re.search(r"\$\$\{|\$\d", source), "a literal dollar amount or a hand-written `$${v}`"
    assert "$/MWh" not in source
    for doc in ("ListDoc", "DecomposeDoc", "ConstraintsDoc", "ReservesDoc"):
        # every result type extends `Doc`, the marks every op result carries
        declared = re.search(rf"interface {doc}(?: extends Doc)? \{{.*?\n?.*?\n", source).group(0)
        assert "currency: string" in declared, doc


def test_a_refusal_answered_with_200_is_still_read_as_a_refusal():
    """`markets` and `pjm` routes answer expected refusals 200, so the status alone would show an empty section."""
    assert "if (!res.ok || doc?.error)" in (EXT / "sections.tsx").read_text()


def test_the_scoreboard_shows_not_checked_never_fail_for_a_null_verdict():
    """`markets.backcast`'s `ok` is three-valued (interface v3): PJM's E2 is null, "not checked". The Scoreboard section
    showed `d.ok ? 'pass' : 'fail'`, so a rung nothing could fail read as failed. It maps true, false and null."""
    source = (EXT / "sections.tsx").read_text()
    assert "d.ok ? 'pass' : 'fail'" not in source
    assert re.search(r"ok === true \? 'pass' : ok === false \? 'fail' : 'not checked'", source)
    assert re.search(r"interface BackcastDoc(?: extends Doc)? \{[^}]*ok: boolean \| null", source)
    assert "{verdict(d.ok)}" in source


needs_core = pytest.mark.skipif(
    not (CORE / "frontend" / "node_modules").is_dir() or not (MARKETS / "frontend-ext").is_dir() or not shutil.which("npm"),
    reason="no installed core frontend (frontend/node_modules at the repository root), no markets/common/frontend-ext, "
           "or no npm (frontend-ext/README.md, \"Checking it\")")


def _npm(script: str) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if not k.startswith("CHATLMP_")}
    env.update(CHATLMP_UI_EXT=f"{MARKETS / 'frontend-ext'}{os.pathsep}{EXT}", npm_config_offline="true",
               npm_config_update_notifier="false")
    return subprocess.run([shutil.which("npm") or "npm", "--prefix", str(CORE / "frontend"), "run", script],
                          capture_output=True, text=True, env=env, timeout=600, stdin=subprocess.DEVNULL)


@needs_core
def test_core_typecheck_with_the_extension():
    p = _npm("typecheck")
    assert p.returncode == 0, p.stdout[-4000:] + p.stderr[-2000:]
    assert "chatlmp-pjm-ui" in p.stdout


@needs_core
def test_core_extension_selftest_loads_it_without_a_conflict():
    p = _npm("test:ext")
    assert p.returncode == 0, p.stdout[-4000:] + p.stderr[-2000:]
    assert "ext-selftest: all passed" in p.stdout
    line = next(x for x in p.stdout.splitlines() if "CHATLMP_UI_EXT loads with no conflict" in x)
    assert "chatlmp-pjm-ui" in line
