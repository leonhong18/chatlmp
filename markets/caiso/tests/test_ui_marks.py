"""CAISO's Markets-view sections show each result's invented-data mark above their content, and
the result's issues, notes, reasons and flags under it, held by rendering them (the shared kit's marks check,
`chatlmp_markets.testing.ui_marks`; `markets/common/frontend-ext/README.md`, "Market sections").

The answers are this package's own op documents: each op a section asks for, run through the CLI on the marked synthetic
files folder (`caiso_world.build_archive`), as the view's routes would answer it. The check stamps each document with
marks naming its op, so a section reading two results must show both. Two sections read only when asked (the IR, RC and
GHG reads and the E0 and E1 scores, behind a button); the check cannot click, so they are rendered a second time from a
copy of the extension whose switches start on. Skipped, with the reason, when this repository's `frontend/node_modules`,
node or chatlmp-markets' extension is absent (frontend-ext/README.md, "Checking it"); nothing reaches a network.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

import caiso_world as CW
import hardening_support as H
from chatlmp_markets import testing as kit
from test_frontend_ext import FRONTEND, _markets_ui

EXT = H.ROOT / "frontend-ext"
DAY = CW.D1.isoformat()
IR_DAY = CW.IR_DAY.isoformat()

pytestmark = pytest.mark.skipif(not (FRONTEND / "node_modules" / "vite").is_dir() or not shutil.which("node"),
                                reason="no frontend/node_modules or no node: see frontend-ext/README.md, 'Checking it'")

# every op a CAISO section or a generic panel asks for, run as the CLI runs it on the synthetic world
OPS = {
    "markets.list": ["markets", "list", "--market", "caiso"],
    "markets.decompose": ["markets", "decompose", "--market", "caiso", "--day", DAY, "--limit", "5000"],
    "caiso.footprint": ["caiso", "footprint", "--on", DAY, "--limit", "1000"],
    "markets.constraints": ["markets", "constraints", "--market", "caiso", "--day", DAY, "--limit", "1000"],
    "caiso.ir": ["caiso", "ir", "--start", IR_DAY, "--days", "1", "--limit", "500"],
    "caiso.ghg": ["caiso", "ghg", "--start", DAY, "--days", "1", "--limit", "25"],
    "markets.backcast": ["markets", "backcast", "--market", "caiso", "--rung", "E0", "--start", DAY, "--days", "1"],
    "caiso.files": ["caiso", "files"],
    "markets.losses": ["markets", "losses", "--market", "caiso", "--day", DAY, "--limit", "5000"],
    "markets.params": ["markets", "params", "--market", "caiso", "--at", DAY, "--prefix", "reserve", "--limit", "500"],
}
SECTIONS = {  # each CAISO section and the results it reads with its switches on
    "caiso:prices:components": {"markets.decompose", "caiso.footprint"},
    "caiso:constraints:penalty": {"markets.constraints"},
    "caiso:reserves:ir": {"caiso.ir", "caiso.ghg"},
    "caiso:scoreboard:rungs": {"markets.list", "markets.backcast"},
    "caiso:prices:files": {"caiso.files"},
}
# the read-when-asked switches, each a `useState(false)` that a button sets
SWITCHES = ("const [read, setRead] = useState(false)", "const [score, setScore] = useState(false)")


def _cli(world: tuple[Path, Path], args: list[str], code: int = 0) -> dict:
    p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", *args], capture_output=True, text=True,
                       env=H.environment(*world), stdin=subprocess.DEVNULL, timeout=300, cwd=H.ROOT)
    lines = [x for x in p.stdout.splitlines() if x.strip()]
    assert p.returncode == code and len(lines) == 1, (args, p.stdout[-2000:], p.stderr[-2000:])
    return json.loads(lines[0])


@pytest.fixture(scope="module")
def world() -> dict:
    _markets_ui()  # skips, with the reason, before any op runs when chatlmp-markets' extension is not here
    root = H.fresh("ui-marks")
    CW.build_archive(root / "archive")
    w = (root / "archive", root / "results")
    answers = {name: _cli(w, args) for name, args in OPS.items()}
    assert all(answers[k].get("synthetic") for k in ("markets.decompose", "caiso.ir", "caiso.ghg")), \
        "the world is marked invented, so its documents lead with the mark"
    return {"market": answers["markets.list"]["markets"][0], "answers": answers}


def _switched_on() -> Path:
    """A copy of this extension whose read-when-asked switches start on, in a fresh folder of the git-ignored sandbox."""
    H.SANDBOX.mkdir(parents=True, exist_ok=True)
    out = Path(tempfile.mkdtemp(prefix="ui-marks-", dir=H.SANDBOX)) / "frontend-ext"
    shutil.copytree(EXT, out)
    f = out / "sections.tsx"
    text = f.read_text()
    for s in SWITCHES:
        assert text.count(s) == 1, s
        text = text.replace(s, s.replace("useState(false)", "useState(true)"))
    f.write_text(text)
    return out


def _marks(world: dict, ext: Path) -> dict:
    return kit.ui_marks(FRONTEND, _markets_ui(), also=[ext], market=world["market"], day=DAY, answers=world["answers"])


def test_every_caiso_section_shows_each_results_invented_data_mark(world):
    """The check on CAISO's five sections as they open, with this package's own documents: nothing missing, nothing
    unanswered, nothing raised, and each section that reads on open read what it shows."""
    got = _marks(world, EXT)
    assert set(got["sections"]) == set(SECTIONS), got["sections"]
    assert not kit.missing_marks(got), kit.missing_marks(got)
    for sid, piece in got["sections"].items():
        assert piece["errors"] == [] and piece["unanswered"] == [], (sid, piece)
    assert set(got["sections"]["caiso:prices:components"]["answered"]) == SECTIONS["caiso:prices:components"]
    assert set(got["sections"]["caiso:prices:files"]["answered"]) == SECTIONS["caiso:prices:files"]
    assert got["sections"]["caiso:reserves:ir"]["asked"] == []  # an all-node day is read only when asked


def test_the_sections_read_when_asked_show_the_mark_too(world):
    """The IR, RC and GHG reads and the E0 and E1 scores, rendered with their switches on: every result each section reads
    is answered and its mark shown."""
    got = _marks(world, _switched_on())
    assert not kit.missing_marks(got), kit.missing_marks(got)
    for sid, ops in SECTIONS.items():
        piece = got["sections"][sid]
        assert set(piece["answered"]) == ops and piece["errors"] == [], (sid, piece)
    # one answer serves the scoreboard's three markets.backcast reads (the kit keys by op name): each rung shows it
    board = got["sections"]["caiso:scoreboard:rungs"]["text"]
    assert board.count(kit.marks_for("markets.backcast")["synthetic"]) == 3, board[:800]


def test_the_mark_leads_each_sections_content(world):
    """Above the content: the component map's mark comes before its table, and the IR section's before its prices."""
    got = _marks(world, _switched_on())
    comp = got["sections"]["caiso:prices:components"]["text"]
    assert comp.index(kit.marks_for("markets.decompose")["synthetic"]) < comp.index("MCE (energy)")
    ir = got["sections"]["caiso:reserves:ir"]["text"]
    assert ir.index(kit.marks_for("caiso.ir")["synthetic"]) < ir.index("Deployment factor")


def test_the_scoreboard_says_not_checked_never_fail_for_a_report_only_rung(world):
    """`markets.backcast`'s `ok` is three-valued since interface version 3: E1 on the world is `ok: null` (its bars are
    report-only), which the scoreboard row showed as "fail"; it reads "not checked", with the result's own note under it."""
    e1 = _cli((H.SANDBOX / "hardening" / "ui-marks" / "archive", H.SANDBOX / "hardening" / "ui-marks" / "results"),
              ["markets", "backcast", "--market", "caiso", "--rung", "E1", "--start", DAY, "--days", "1"])
    assert e1["ok"] is None and e1["days"] == [DAY]
    got = kit.ui_marks(FRONTEND, _markets_ui(), also=[_switched_on()], market=world["market"], day=DAY,
                       answers={**world["answers"], "markets.backcast": e1})
    text = got["sections"]["caiso:scoreboard:rungs"]["text"]
    assert "not checked (report-only)" in text and " fail " not in f" {text} "
    assert e1["notes"][0] in text


def test_each_section_shows_its_results_issues_notes_and_flags(world):
    """The component map, the constraints and the GHG table show their results' issues and notes (and the GHG
    table its flags), as the IR table shows its notes: a file with missing intervals or a GHG flag is never a clean
    table."""
    flagged = dict(world["answers"])
    flagged["caiso.ghg"] = {**flagged["caiso.ghg"], "flags": ["2026-04-15: a flag the check invented"]}
    got = kit.ui_marks(FRONTEND, _markets_ui(), also=[_switched_on()], market=world["market"], day=DAY, answers=flagged)
    # every result a section shows content of shows its issues and notes; the BAA roles (caiso.footprint) and the
    # ladder's bars (markets.list) are read for one column each, so only their marks are held there
    assert kit.missing_marks(got, sections=("synthetic", "issues", "notes")) == [
        "section caiso:prices:components read caiso.footprint and shows no issues, no market_notes of it",
        "section caiso:scoreboard:rungs read markets.list and shows no issues, no market_notes of it"]
    assert "2026-04-15: a flag the check invented" in got["sections"]["caiso:reserves:ir"]["text"]
    for sid, op in (("caiso:prices:components", "markets.decompose"), ("caiso:constraints:penalty", "markets.constraints"),
                    ("caiso:reserves:ir", "caiso.ghg")):
        for note in world["answers"][op].get("notes", []):
            assert note in got["sections"][sid]["text"], (sid, note)
