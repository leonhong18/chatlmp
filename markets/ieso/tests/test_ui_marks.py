"""Every IESO section of the Markets view shows, above its content, the invented-data mark of each
document it reads, with that document's issues and notes, held by rendering it.

`chatlmp_markets.testing.ui_marks` (the shared kit; chatlmp-markets' `frontend-ext/kit/marks.mjs` renders, without a
browser) renders each generic panel and each section registered for IESO on its own, with every request answered by
this package's own op documents from its synthetic world (`kit.write_world`), each stamped with a `synthetic` mark, an
issue and a market note naming its op; `missing_marks` names each piece that read one and does not show it. The same
render holds the two unit labels (shadow prices per MWh of flow, reserve prices per MW). It renders on this
repository's own `frontend/` and chatlmp-markets' extension (`markets/common/frontend-ext`), and is skipped, with the
reason, when `frontend/node_modules`, node or that extension is absent (`markets/common/frontend-ext/README.md`,
"Checking it"): the suite builds no frontend and reaches no network.
"""
from __future__ import annotations

import copy
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from chatlmp_markets import testing as shared

import kit

ROOT = Path(__file__).resolve().parents[1]
EXT = ROOT / "frontend-ext"
REPO = ROOT.parents[1]  # markets/ieso -> the repository root
FRONTEND = REPO / "frontend"
MARKETS_EXT = REPO / "markets" / "common" / "frontend-ext"
DAY = "2026-11-06"

pytestmark = pytest.mark.skipif(
    not (FRONTEND / "node_modules" / "vite").is_dir() or not (MARKETS_EXT / "kit" / "marks.mjs").is_file()
    or not shutil.which("node"),
    reason="no frontend/node_modules, no chatlmp-markets extension (markets/common/frontend-ext) or no node "
           "(markets/common/frontend-ext/README.md, 'Checking it')")

# What each piece asks for, run as the CLI runs it: the IESO sections' own inputs (frontend-ext/sections.tsx), and the
# generic panels' (chatlmp-markets' panels), which the check renders too.
OPS = {
    "markets.decompose": ["markets", "decompose", "--market", "ieso", "--day", DAY, "--limit", "1"],
    "markets.constraints": ["markets", "constraints", "--market", "ieso", "--day", DAY, "--limit", "500"],
    "markets.losses": ["markets", "losses", "--market", "ieso", "--day", DAY, "--limit", "500"],
    "markets.params": ["markets", "params", "--market", "ieso", "--at", DAY, "--limit", "1"],
    "markets.backcast": ["markets", "backcast", "--market", "ieso", "--rung", "E0", "--days", "7", "--limit", "1"],
    "ieso.interties": ["ieso", "interties", "--start", DAY, "--days", "1", "--limit", "1"],
    "ieso.oemp": ["ieso", "oemp", "--start", DAY, "--days", "1", "--limit", "1"],
}
# Each IESO section: each document it reads, with words of the content that document's marks must come before.
SECTIONS = {
    "ieso:prices:components": {"markets.decompose": "Meaning here"},
    "ieso:prices:interties": {"ieso.interties": "Hours NISL"},
    "ieso:prices:oemp": {"ieso.oemp": "DA OZP mean"},
    "ieso:prices:terms": {"markets.params": "Your files"},
    "ieso:constraints:flags": {"markets.constraints": "binding rows on"},
    "ieso:reserves:sets": {"markets.params": "Location set"},
    "ieso:scoreboard:rungs": {"markets.backcast": "Bars, or why it refuses"},
}
REASON = "MARKS-CHECK REASON: why the check's rung failed"


def _cli(env: dict, args: list[str]) -> dict:
    p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", *args], capture_output=True, text=True, env=env,
                       timeout=300, stdin=subprocess.DEVNULL)
    assert p.returncode == 0, (args, p.stdout[-2000:], p.stderr[-2000:])
    return json.loads(p.stdout)


@pytest.fixture(scope="module")
def world(tmp_path_factory) -> dict:
    root = tmp_path_factory.mktemp("ui-marks")
    kit.write_world(root / "files")
    env = kit.env(root / "files", CHATLMP_AGENT_DATA=str(root / "agent"), CHATLMP_DATA=str(root / "data"))
    answers = {name: _cli(env, args) for name, args in OPS.items()}
    # the constraints section lists penalty-priced constraints only: give the document one, so its table renders
    cons = copy.deepcopy(answers["markets.constraints"])
    if not any(c["penalty_priced"] for c in cons["constraints"]):
        cons["constraints"][0].update(penalty_priced=1, penalty_class="test", max_mu=-1234.5)
    answers["markets.constraints"] = cons
    # a rung that failed carries its reasons: the scoreboard must show them
    answers["markets.backcast"] = {**answers["markets.backcast"], "ok": False, "reasons": [REASON]}
    row = _cli(env, ["markets", "list", "--market", "ieso"])["markets"][0]
    return {"market": row, "answers": answers}


@pytest.fixture(scope="module")
def rendered(world) -> dict:
    return shared.ui_marks(FRONTEND, MARKETS_EXT, also=[EXT], market=world["market"], day=DAY, answers=world["answers"])


def test_every_ieso_section_shows_each_documents_marks_above_its_content(rendered, world):
    """Nothing missing, with the synthetic mark, the issues and the market notes required of every IESO section (the
    shared check's default for a section is the mark alone), each op's own `notes` shown, and IESO's notice visible on
    every section."""
    assert set(SECTIONS) <= set(rendered["sections"]), sorted(rendered["sections"])
    missing = shared.missing_marks(rendered, sections=("synthetic", "issues", "notes"))
    assert not missing, missing
    for sid, contents in SECTIONS.items():
        piece = rendered["sections"][sid]
        assert not piece["errors"] and set(contents) <= set(piece["answered"]), (sid, piece)
        text = piece["text"]
        for op, content in contents.items():
            assert content in text, (sid, op, text[:1500])
            assert text.index(shared.marks_for(op)["synthetic"]) < text.index(content), (sid, op)
            for note in world["answers"][op].get("notes") or []:
                assert " ".join(note.split()) in text, (sid, op, note)
    assert any(world["answers"][op].get("notes") for c in SECTIONS.values() for op in c)  # the check has notes to see
    from chatlmp_ieso.reports import ATTRIBUTION

    for sid in SECTIONS:
        assert ATTRIBUTION in " ".join(rendered["sections"][sid]["text"].split()), sid  # the notice, not collapsed


def test_the_scoreboard_shows_a_failed_rungs_reasons(rendered):
    """The scoreboard shows why a rung failed, not only that it did."""
    assert REASON in rendered["sections"]["ieso:scoreboard:rungs"]["text"]


def test_a_shadow_price_is_labelled_per_mwh_and_a_rule_is_not_a_quantity(rendered, world):
    """A constraint's shadow price is C$ per MWh of flow, as IESO publishes it (no 'per MW'); a reserve
    requirement written as rule text reads as a rule, never as a quantity with the unit 'text'."""
    flags = rendered["sections"]["ieso:constraints:flags"]["text"]
    assert "Max μ, C$/MWh" in flags and "per MW" not in flags
    sets = rendered["sections"]["ieso:reserves:sets"]["text"]
    rules = [r for r in world["answers"]["markets.params"]["requirements"] if r["unit"] == "text"]
    assert rules
    for r in rules:
        assert f"{r['quantity']} text" not in sets and f"rule: {r['quantity']}" in sets, (r, sets[:2000])
