"""NYISO's sections of the Markets view: each shows the invented-data mark, the issues and the market notes of every
result it reads, held by rendering.

`chatlmp_markets.testing.ui_marks` renders, without a browser, the view's generic panels and every section registered
for the market, each on its own, with every request answered by a document stamped as invented (`stamp_marks`: a
`synthetic` text, one issue and one market note, each naming its op); `missing_marks` names each piece that read a
stamped document and does not show its marks, and each request the check had no answer for. The answers are this
package's own documents: each `markets.*` op the sections and panels ask for, run through the CLI on the synthetic
NYISO world (`tests/fixtures/agent_world.py`). The sections are held to all three marks (the shared default holds a
section to `synthetic` only).

Needs what the typecheck uses (`tests/test_ui_nyiso.py`): the repository's `frontend/` with its `node_modules`, and the
shared layer's extension at `markets/common/frontend-ext` (its `kit/marks.mjs` renders). Skipped, with the reason,
without them. No browser, no network.
"""
from __future__ import annotations

import copy as _copy
import shutil
import tempfile
from pathlib import Path

import pytest
from world_helpers import D0, copy, env_for, op, world  # noqa: F401
from chatlmp_markets import testing as kit
from conftest import ROOT, SANDBOX

EXT = ROOT / "frontend-ext"
REPO = ROOT.parents[1]  # the repository root (this package is markets/nyiso)
FRONTEND = REPO / "frontend"
MARKETS_EXT = REPO / "markets" / "common" / "frontend-ext"
SECTIONS = {"nyiso:prices:components", "nyiso:constraints:penalty", "nyiso:reserves:nested", "nyiso:scoreboard:ladder"}

pytestmark = pytest.mark.skipif(
    not (FRONTEND / "node_modules" / "vite").is_dir() or not (MARKETS_EXT / "kit" / "marks.mjs").is_file()
    or not shutil.which("node"), reason="needs the repository's frontend/node_modules, the shared layer's extension "
                                        "(markets/common/frontend-ext/kit/marks.mjs) and node")

DAY = D0.isoformat()
# what the sections and the generic panels ask for, run as the CLI runs it on the world
OPS = {
    "markets.decompose": ["markets", "decompose", "--market", "nyiso", "--day", DAY, "--limit", "40"],
    "markets.constraints": ["markets", "constraints", "--market", "nyiso", "--day", DAY, "--limit", "200"],
    "markets.losses": ["markets", "losses", "--market", "nyiso", "--day", DAY, "--limit", "5000"],
    "markets.params": ["markets", "params", "--market", "nyiso", "--at", DAY, "--prefix", "reserves.", "--limit", "500"],
    "markets.backcast": ["markets", "backcast", "--market", "nyiso", "--rung", "E0", "--start", DAY, "--days", "2"],
}


@pytest.fixture(scope="module")
def docs(world, tmp_path_factory):
    tmp = tmp_path_factory.mktemp("nyiso-ui-marks")
    root = copy(world, tmp)
    env = env_for(tmp, root)
    code, listed = op(env, "markets", "list", "--market", "nyiso")
    assert code == 0, listed
    answers = {}
    for name, args in OPS.items():
        code, out = op(env, *args)
        assert code == 0 and "error" not in out, (name, out)
        answers[name] = out
    return {"market": listed["markets"][0], "answers": answers}


def _marks(docs: dict, ext: Path = EXT, answers: dict | None = None) -> dict:
    return kit.ui_marks(FRONTEND, MARKETS_EXT, also=[ext], market=docs["market"], day=DAY,
                        answers=answers if answers is not None else docs["answers"])


def test_every_nyiso_section_shows_the_marks_of_what_it_read(docs):
    got = _marks(docs)
    assert SECTIONS <= set(got["sections"]), sorted(got["sections"])
    missing = kit.missing_marks(got, sections=("synthetic", "issues", "notes"))
    assert not missing, missing
    text = {s: got["sections"][s]["text"] for s in SECTIONS}
    # each section rendered its own content from this package's documents, not a loading or refused state
    loc = docs["answers"]["markets.decompose"]["locations"][0]["location"]
    assert "NYISO component map" in text["nyiso:prices:components"] and loc in text["nyiso:prices:components"]
    assert "Penalty class" in text["nyiso:constraints:penalty"]
    assert "Region" in text["nyiso:reserves:nested"] and "NYCA" in text["nyiso:reserves:nested"]
    assert "E2" in text["nyiso:scoreboard:ladder"]
    for s in SECTIONS:  # every section read at least one document, and the check answered it
        assert got["sections"][s]["answered"] and not got["sections"][s]["unanswered"], (s, got["sections"][s])


def test_the_shortage_step_prices_are_labelled_per_mwh(docs):
    """The transmission shortage step prices are $/MWh (params/penalties.csv), not $/MW."""
    text = _marks(docs)["sections"]["nyiso:constraints:penalty"]["text"]
    assert _bare("Step prices ($/MWh)") in _bare(text) and _bare("($/MW)") not in _bare(text), text[:2000]


def _bare(s: str) -> str:
    """The rendered text with its spacing taken out (the renderer puts a space between text nodes)."""
    return "".join(s.split())


def test_the_ladder_says_not_checked_for_a_rung_with_no_hard_bar(docs):
    """`ok` is three-valued; the ladder read null as a fail ("fails its bars"). A rung not checked says so."""
    doc = _copy.deepcopy(docs["answers"]["markets.backcast"])
    doc.update(ok=None, reasons=[], bars=[])
    got = _marks(docs, answers=dict(docs["answers"], **{"markets.backcast": doc}))
    text = got["sections"]["nyiso:scoreboard:ladder"]["text"]
    assert "not checked" in text and "fails" not in text, text[:2000]
    doc.update(ok=False, reasons=["E0 damlbmp_gen 2026-07-14: a reason the check invented"])
    got = _marks(docs, answers=dict(docs["answers"], **{"markets.backcast": doc}))
    assert _bare("fails: E0 damlbmp_gen 2026-07-14: a reason the check invented") in \
        _bare(got["sections"]["nyiso:scoreboard:ladder"]["text"])


def test_the_check_fails_on_sections_that_drop_the_marks(docs):
    """The check can fail: the same extension with its `Marks` drawing nothing is named, section by section."""
    SANDBOX.mkdir(parents=True, exist_ok=True)
    out = Path(tempfile.mkdtemp(prefix="nyiso-marks-", dir=SANDBOX)) / "frontend-ext"
    shutil.copytree(EXT, out)
    f = out / "sections.tsx"
    old = "  const { synthetic, issues, notes } = marksOf(props.docs)\n"
    assert old in f.read_text()
    f.write_text(f.read_text().replace(old, "  return null\n" + old))
    missing = kit.missing_marks(_marks(docs, ext=out), sections=("synthetic", "issues", "notes"))
    named = {s for s in SECTIONS if any(m.startswith(f"section {s} ") for m in missing)}
    assert named == SECTIONS, missing
