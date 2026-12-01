"""MISO's sections of the Markets view, rendered: the invented-data mark, what each card must show beside its numbers
and the ELMP table's rows.

The shared kit (`chatlmp_markets.testing.ui_marks`; chatlmp-markets' `frontend-ext/kit/marks.mjs` renders, with no
browser, no DOM and no network) renders each generic panel and each section registered for MISO on its own, with every
request answered by MISO's own op documents from the synthetic world (`tests/fixtures/miso_world.py`), each stamped
as invented with one issue and one market note naming its op (`stamp_marks`); `missing_marks` names each piece that read
a document and does not show that document's own `synthetic`, and each request it had no answer for.

Skipped, with the reason, when the repository's `frontend/node_modules` or chatlmp-markets' extension
(`markets/common/frontend-ext`) is absent (frontend-ext/README.md, "Checking it"): the suite builds no frontend and
reaches no network.
"""
from __future__ import annotations

import copy
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from chatlmp_markets import testing as kit
from conftest import ROOT, SANDBOX, world_env

EXT = ROOT / "frontend-ext"
REPO = ROOT.parents[1]  # markets/miso -> the repository root
FRONTEND = REPO / "frontend"
MARKETS_UI = REPO / "markets" / "common" / "frontend-ext"
DAY = "2026-03-02"  # the world's first day (miso_world.build)
# MISO's sections (tests/test_panels.py EXPECT) and the generic panels of the view it reads
SECTIONS = {"miso:prices:components", "miso:prices:elmp-effect", "miso:constraints:rdt", "miso:reserves:cascade",
            "miso:scoreboard:rungs"}
PANELS = {"prices", "constraints", "losses", "reserves", "scoreboard"}

pytestmark = pytest.mark.skipif(
    not (FRONTEND / "node_modules" / "vite").is_dir() or not (MARKETS_UI / "kit" / "marks.mjs").is_file()
    or not shutil.which("node"),
    reason="no frontend/node_modules at the repository root, no markets/common/frontend-ext, or no node: see "
           "frontend-ext/README.md, 'Checking it'")

# what the generic panels and MISO's sections ask for, run as the CLI runs it on the synthetic world
OPS = {
    "markets.list": ["markets", "list", "--market", "miso"],
    "markets.decompose": ["markets", "decompose", "--market", "miso", "--day", DAY, "--limit", "40"],
    "markets.constraints": ["markets", "constraints", "--market", "miso", "--day", DAY, "--limit", "100"],
    "markets.losses": ["markets", "losses", "--market", "miso", "--day", DAY, "--limit", "200"],
    "markets.params": ["markets", "params", "--market", "miso", "--at", DAY, "--prefix", "voll.", "--limit", "20"],
    "markets.backcast": ["markets", "backcast", "--market", "miso", "--rung", "E0", "--start", DAY, "--days", "2",
                         "--limit", "200"],
    "miso.rdt": ["miso", "rdt", "--day", DAY, "--limit", "24"],
    "miso.elmp-effect": ["miso", "elmp-effect", "--day", DAY, "--limit", "10"],
}


def _cli(args: list[str], refused: bool = False) -> dict:
    p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", *args], capture_output=True, text=True,
                       env=world_env(), timeout=300, stdin=subprocess.DEVNULL)
    assert p.returncode == (4 if refused else 0), (args, p.stdout[-2000:], p.stderr[-2000:])
    doc = json.loads(p.stdout.strip().splitlines()[-1])
    assert not refused or "error" in doc, doc
    return doc


@pytest.fixture(scope="module")
def docs(world) -> dict:
    """MISO's own documents for every op the view and its sections read, and the market row as the view reads it."""
    answers = {name: _cli(args) for name, args in OPS.items()}
    # the world is marked invented, so what reads its archive leads with `synthetic` (parameters and terms stay real)
    assert all(answers[k].get("synthetic") for k in ("markets.decompose", "markets.constraints", "markets.backcast",
                                                     "miso.rdt", "miso.elmp-effect")), "the world's results are marked"
    return {"market": answers["markets.list"]["markets"][0], "answers": answers}


def _render(docs: dict, answers: dict | None = None, ext: Path = EXT, stamp: bool = True) -> dict:
    return kit.ui_marks(FRONTEND, MARKETS_UI, also=[ext], market=docs["market"], day=DAY,
                        answers=docs["answers"] if answers is None else answers, stamp=stamp)


def _mutant(old: str, new: str) -> Path:
    """A copy of this extension with one statement of sections.tsx replaced, in a fresh folder of the ignored sandbox."""
    SANDBOX.mkdir(parents=True, exist_ok=True)
    out = Path(tempfile.mkdtemp(prefix="miso-marks-", dir=SANDBOX)) / "frontend-ext"
    shutil.copytree(EXT, out, ignore=shutil.ignore_patterns("node_modules"))
    f = out / "sections.tsx"
    text = f.read_text()
    assert text.count(old) == 1, old
    f.write_text(text.replace(old, new))
    return out


def test_tst22_every_miso_section_and_panel_shows_the_invented_data_mark(docs):
    """Each of MISO's sections that reads an op, rendered on its own on MISO's own documents marked as invented, shows
    that document's own `synthetic` (and its issues and market notes), above its numbers; the generic panels under MISO
    show theirs. No piece asks for something the check could not answer."""
    got = _render(docs)
    assert set(got["sections"]) == SECTIONS, got["sections"].keys()
    assert PANELS <= set(got["panels"]) and got["unknown_panels"] == []
    assert not kit.missing_marks(got, sections=("synthetic", "issues", "notes")), \
        kit.missing_marks(got, sections=("synthetic", "issues", "notes"))
    for name, piece in got["sections"].items():
        assert piece["answered"], (name, piece["asked"])
        assert piece["errors"] == [] and piece["unanswered"] == [], (name, piece["errors"], piece["unanswered"])
    # the warning leads: it comes before the section's own numbers
    rdt = got["sections"]["miso:constraints:rdt"]["text"]
    assert rdt.index(kit.marks_for("miso.rdt")["synthetic"]) < rdt.index("Limits")
    board = got["sections"]["miso:scoreboard:rungs"]["text"]
    assert board.index(kit.marks_for("markets.backcast")["synthetic"]) < board.index("Days (last 30)")


def test_tst22_the_check_names_a_section_that_drops_the_mark(docs):
    """The check can fail: a copy of the extension whose shared wrapper (`Answered`) no longer shows the result's
    marks names every section that answers through it, and only those."""
    got = _render(docs, ext=_mutant("<><Marks docs={[d]} />{props.children(d)}</>", "<>{props.children(d)}</>"))
    named = sorted({x.split()[1] for x in kit.missing_marks(got)})
    assert named == ["miso:constraints:rdt", "miso:prices:components", "miso:prices:elmp-effect",
                     "miso:reserves:cascade"], kit.missing_marks(got)


def test_miso34_the_cards_show_reasons_inferred_inputs_and_notes(docs):
    """The scoreboard once showed pass or fail with no cause (and read a null `ok`, "not checked", as a fail); the
    RDT card showed regional prices without `provenance.inferred` (the load-share weight, the unverified RDT sign); the
    ELMP card dropped the op's notes. Each is shown now."""
    answers = copy.deepcopy(docs["answers"])
    failed = answers["markets.backcast"]
    failed.update(ok=False, reasons=["2026-03-02: unconstrained: in 6 intervals with no binding constraint, the "
                                     "prices are not one energy price"], notes=["a note the scoreboard must show"])
    got = _render(docs, answers)
    board = got["sections"]["miso:scoreboard:rungs"]["text"]
    assert "fail" in board and failed["reasons"][0] in board and "a note the scoreboard must show" in board, board
    rdt = got["sections"]["miso:constraints:rdt"]["text"]
    assert answers["miso.rdt"]["provenance"]["inferred"], "the world's RDT result names its inferred inputs"
    for x in answers["miso.rdt"]["provenance"]["inferred"]:
        assert x in rdt, x
    elmp = got["sections"]["miso:prices:elmp-effect"]["text"]
    for x in (*answers["miso.elmp-effect"]["notes"], *answers["miso.elmp-effect"]["provenance"]["inferred"]):
        assert x in elmp, x
    # a rung nothing checked reads "not checked", never "fail" or "pass"
    answers["markets.backcast"] = {**docs["answers"]["markets.backcast"], "ok": None, "reasons": [], "notes": []}
    board = _render(docs, answers)["sections"]["miso:scoreboard:rungs"]["text"]
    assert all(f"{r} not checked" in board for r in ("E0", "E1", "E2")), board
    assert not re.search(r"\b(fail|pass)\b", board), board


def test_miso35_an_hour_whose_node_prices_moved_is_listed(docs):
    """The ELMP table once kept only flagged hours and hours whose MEC moved, so an hour with an ex-post change at
    the nodes and none in MEC (congestion re-priced: HE 14, ΔMEC 0, max |ΔLMP| $20) was left out of a table that has a
    max |ΔLMP| column. It is listed now; an hour where nothing moved is still left out."""
    answers = copy.deepcopy(docs["answers"])
    rows = answers["miso.elmp-effect"]["intervals"]
    assert all(r["delta_mec"] == 0 and r["max_abs_delta_lmp"] == 0 and not r["flagged"] for r in rows[:2])
    rows[0].update(ex_ante_mec=11.11, ex_post_mec=11.11)  # nothing moved in this hour: it stays out of the table
    rows[1].update(hour_ending=14, ex_ante_mec=22.22, ex_post_mec=22.22, max_abs_delta_lmp=20.0)
    text = _render(docs, answers)["sections"]["miso:prices:elmp-effect"]["text"]
    assert "$22.22" in text and "$20.00" in text, text
    assert "$11.11" not in text, text
