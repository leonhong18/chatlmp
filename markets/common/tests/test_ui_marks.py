"""The Markets view shows the invented-data mark, held by rendering it.

No test in any package rendered a panel: the extension tests were source greps and a typecheck, so a panel that dropped
the `synthetic` warning passed every suite (several market packages' panels each did so once). `chatlmp_markets.testing.ui_marks` (the shared kit; `frontend-ext/kit/marks.mjs` renders)
renders each generic panel and each section registered for a market on its own, with every request answered by a
document stamped with a `synthetic` mark, an issue and a market note, and `missing_marks` names each piece that read
one and does not show it. Market packages reuse it for their own sections (frontend-ext/README.md, "Market sections").

The answers here are the fixture market fx_full's own op documents (tests/fixtures/markets_world.py), so each panel
renders its real content. Skipped, with the reason, when the core clone or its node_modules is absent
(frontend-ext/README.md, "Checking it"): the suite builds no frontend and reaches no network.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from chatlmp_markets import testing as kit
from conftest import ROOT, SANDBOX, sandbox_env

EXT = ROOT / "frontend-ext"
try:
    FRONTEND = kit.core_root(ROOT) / "frontend"
except RuntimeError:
    FRONTEND = ROOT / "no-core-checkout" / "frontend"
SECTIONS = Path(__file__).resolve().parent / "fixtures" / "ui-sections"
PLUGINS = "chatlmp_markets.plugin,fx_mkt_full"
DAY = "2026-01-05"

needs_core = pytest.mark.skipif(not (FRONTEND / "node_modules" / "vite").is_dir() or not shutil.which("node"),
                                reason="the core's frontend is not installed or no node: see frontend-ext/README.md, "
                                       "'Checking it'")
pytestmark = needs_core

# what each generic panel asks for (frontend-ext/panels/*.tsx), run as the CLI runs it
OPS = {
    "markets.decompose": ["markets", "decompose", "--market", "fx_full", "--day", DAY, "--limit", "40"],
    "markets.constraints": ["markets", "constraints", "--market", "fx_full", "--day", DAY, "--limit", "100"],
    "markets.losses": ["markets", "losses", "--market", "fx_full", "--day", DAY, "--limit", "5000"],
    "markets.params": ["markets", "params", "--market", "fx_full", "--at", DAY, "--prefix", "reserve", "--limit", "500"],
    "markets.backcast": ["markets", "backcast", "--market", "fx_full", "--rung", "E0", "--days", "7", "--stored",
                         "--limit", "500"],
}
# a few words of each panel's own content: the panel rendered past its loading state
CONTENT = {"prices": "Energy price spread per area", "constraints": "", "losses": "", "reserves": "Requirement set",
           "scoreboard": ""}


def _cli(args: list[str]) -> dict:
    env = sandbox_env(CHATLMP_PLUGINS=PLUGINS, FX_MARKETS_ROOT=str(SANDBOX / "fx-ui-marks"))
    p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", *args], capture_output=True, text=True, env=env,
                       timeout=300, stdin=subprocess.DEVNULL)
    assert p.returncode == 0, (args, p.stdout[-2000:], p.stderr[-2000:])
    return json.loads(p.stdout)


@pytest.fixture(scope="module")
def world() -> dict:
    row = _cli(["markets", "list", "--market", "fx_full"])["markets"][0]
    return {"market": row, "answers": {name: _cli(args) for name, args in OPS.items()}}


def _marks(world: dict, ext: Path = EXT, also=()) -> dict:
    return kit.ui_marks(FRONTEND, ext, also=also, market=world["market"], day=DAY, answers=world["answers"])


def _mutant(edit: dict[str, tuple[str, str]]) -> Path:
    """A copy of the view with one statement taken out of each named file, in a fresh folder of the git-ignored sandbox."""
    SANDBOX.mkdir(parents=True, exist_ok=True)
    out = Path(tempfile.mkdtemp(prefix="ui-marks-", dir=SANDBOX)) / "frontend-ext"
    shutil.copytree(EXT, out)
    for rel, (old, new) in edit.items():
        f = out / rel
        text = f.read_text()
        assert text.count(old) == 1, (rel, old)
        f.write_text(text.replace(old, new))
    return out


def test_every_generic_panel_shows_the_mark_issues_and_market_notes(world):
    """Each generic panel, rendered alone on fx_full's own documents marked as invented, shows the warning, the issue,
    the market note and the credit its market's terms require, and its content (it got past loading without raising)."""
    got = _marks(world)
    for panel, piece in got["panels"].items():  # the credit, not only the other three (`missing_marks`' default)
        for key in piece.get("answered", []):
            assert kit.marks_for(None if key == "*" else key)["credit"] in piece.get("text", ""), (panel, key)
    assert set(got["panels"]) == {"prices", "constraints", "losses", "reserves", "scoreboard"}
    assert got["unknown_panels"] == []
    assert not kit.missing_marks(got), kit.missing_marks(got)
    for panel, piece in got["panels"].items():
        assert piece["answered"], (panel, piece["asked"])
        assert piece["errors"] == [], (panel, piece["errors"])
        assert CONTENT[panel] in piece["text"], (panel, piece["text"][:600])
        assert piece["unanswered"] == [], (panel, piece["unanswered"])
    # the warning leads: it comes before the panel's own content
    prices = got["panels"]["prices"]["text"]
    assert prices.index(kit.marks_for("markets.decompose")["synthetic"]) < prices.index(CONTENT["prices"])


def test_the_check_fails_on_a_panel_that_drops_the_mark(world):
    """The check can fail: a copy of the view whose Reserves panel no longer puts `Marks` above its content is named,
    and only it; a copy whose shared `Answered` wrapper drops `Marks` names every panel that answers through it; and a
    copy whose `Marks` hides the mark of one op's result only names that result and its panel, though every other panel
    still shows its own (each document's marks name its op)."""
    one = _marks(world, _mutant({"panels/reserves.tsx": ("<Marks doc={a.data} />", "")}))
    gone = kit.missing_marks(one)
    assert len(gone) == 1 and gone[0].startswith("panel reserves read markets.params and shows no invented-data mark"), gone

    wrapper = _marks(world, _mutant({"panels/common.tsx": ("<><Marks doc={props.a.data} />{props.children(props.a.data)}</>",
                                                           "<>{props.children(props.a.data)}</>")}))
    named = sorted({x.split()[1] for x in kit.missing_marks(wrapper)})
    assert named == ["constraints", "losses", "prices", "scoreboard"], kit.missing_marks(wrapper)

    # after the one line that reads the marks, whatever it destructures, the decompose panel's marks are dropped
    half = _marks(world, _mutant({"panels/common.tsx": ("= marksOf(props.doc)\n",
                                                        "= marksOf(props.doc)\n"
                                                        "  if (props.doc?.command === 'markets.decompose') return null\n")}))
    assert [x.split(" and ")[0] for x in kit.missing_marks(half)] == ["panel prices read markets.decompose"], \
        kit.missing_marks(half)


def test_a_package_section_that_runs_an_op_must_show_the_mark(world):
    """A package's section is checked on its own, under the market it is registered for: one that reads an op and shows
    its `synthetic` passes, one that drops it is named, one that reads nothing has nothing to show, and another
    market's section is not rendered for this one (tests/fixtures/ui-sections)."""
    got = _marks(world, also=[SECTIONS])
    assert set(got["sections"]) == {"*:prices:marked", "fx_full:constraints:unmarked", "*:losses:static",
                                    "fx_full:reserves:own-route"}, got["sections"]
    assert got["sections"]["*:losses:static"]["asked"] == []
    # a section reading its package's own route with no answer given is named, never passed for want of one
    assert kit.missing_marks(got) == [
        "section fx_full:constraints:unmarked read markets.constraints and shows no invented-data mark (`synthetic`) of it",
        "section fx_full:reserves:own-route asked for fxpkg.facts and the check had no answer: pass its document in "
        "answers (keyed 'fxpkg.facts'), or a refusal ({'error': ...}) if it should be refused"]
    # answered by its op name (`/api/fxpkg/op/fxpkg.facts`), it is held to the mark like any other
    own = kit.ui_marks(FRONTEND, EXT, also=[SECTIONS], market=world["market"], day=DAY,
                       answers={**world["answers"], "fxpkg.facts": {"command": "fxpkg.facts", "ok": True}})
    assert [x for x in kit.missing_marks(own) if "own-route" in x] == [
        "section fx_full:reserves:own-route read fxpkg.facts and shows no invented-data mark (`synthetic`) of it"]
    # the generic panels leave the sections out, so a section's mark never stands in for its panel's
    assert "rows read by the marked section" in got["sections"]["*:prices:marked"]["text"]
    assert "rows read by the marked section" not in got["panels"]["prices"]["text"]


def test_stamp_marks_marks_a_copy():
    doc = {"command": "markets.decompose", "ok": True, "provenance": {"run": "r", "synthetic": False}}
    out = kit.stamp_marks(doc)
    assert out["synthetic"] == kit.MARK_SYNTHETIC and out["issues"] == [kit.MARK_ISSUE]
    assert out["market_notes"] == [kit.MARK_NOTE] and out["provenance"]["synthetic"] is True
    assert out["credit"] == kit.MARK_CREDIT and "credit" not in doc
    assert doc["provenance"]["synthetic"] is False and "synthetic" not in doc
    named = kit.stamp_marks(doc, "markets.params")
    assert named["synthetic"] == kit.marks_for("markets.params")["synthetic"] and "markets.params" in named["synthetic"]
    assert named["synthetic"] != kit.marks_for("markets.backcast")["synthetic"]
