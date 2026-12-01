"""PJM's Markets-view sections, rendered without a browser by the shared kit (`chatlmp_markets.testing.ui_marks`,
chatlmp-markets' `frontend-ext/kit/marks.mjs`), each on its own, with every request answered by this package's own op
documents from the synthetic world, stamped as invented (each document's marks name its op). Every section that reads an
op must show that document's `synthetic` above its content (`kit.missing_marks`), and here its issues and market notes
too, as the generic panels do.

Skipped, with the reason, when the repository's `frontend/node_modules` or chatlmp-markets' extension
(`markets/common/frontend-ext`) is absent (frontend-ext/README.md, "Checking it"): the suite builds no frontend and
reaches no network.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from chatlmp_markets import testing as kit

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parents[1]  # markets/pjm -> the repository root
EXT = ROOT / "frontend-ext"
FRONTEND = REPO / "frontend"
MARKETS_UI = REPO / "markets" / "common" / "frontend-ext"
DAY = "2026-08-05"

pytestmark = pytest.mark.skipif(
    not (FRONTEND / "node_modules" / "vite").is_dir() or not (MARKETS_UI / "kit" / "marks.mjs").is_file()
    or not shutil.which("node"),
    reason="no frontend/node_modules at the repository root, no markets/common/frontend-ext/kit/marks.mjs, or no node: "
           "see frontend-ext/README.md, 'Checking it'")

# every op the view asks for with market pjm: the generic panels' requests and PJM's sections' own, run as the CLI runs it
OPS = {
    "markets.list": ["markets", "list", "--market", "pjm"],
    "markets.decompose": ["markets", "decompose", "--market", "pjm", "--day", DAY, "--limit", "40"],
    "markets.constraints": ["markets", "constraints", "--market", "pjm", "--day", DAY, "--limit", "200"],
    "markets.losses": ["markets", "losses", "--market", "pjm", "--day", DAY, "--limit", "200"],
    "markets.params": ["markets", "params", "--market", "pjm", "--at", DAY, "--prefix", "reserve", "--limit", "500"],
    "markets.backcast": ["markets", "backcast", "--market", "pjm", "--rung", "E0", "--days", "7", "--stored"],
    "pjm.contingency-graph": ["pjm", "contingency-graph", "--limit", "10"],
    "pjm.reserves": ["pjm", "reserves", "--day", DAY],
}
SECTIONS = {"pjm:prices:components", "pjm:constraints:penalties", "pjm:constraints:contingencies",
            "pjm:reserves:requirement-sets", "pjm:scoreboard:rungs"}


def _cli(env, args: list[str], code: int = 0) -> dict:
    p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", *args], capture_output=True, text=True, env=env,
                       timeout=300, stdin=subprocess.DEVNULL)
    assert p.returncode == code, (args, p.stdout[-2000:], p.stderr[-2000:])
    return json.loads(p.stdout)


@pytest.fixture(scope="module")
def world(env, tmp_path_factory) -> dict:
    # its own agent store: a result cached here would answer another test's `--detach` with a result, not a job
    own = {**env, "CHATLMP_AGENT_DATA": str(tmp_path_factory.mktemp("ui-marks-agent"))}
    answers = {name: _cli(own, args) for name, args in OPS.items()}
    return {"market": answers["markets.list"]["markets"][0], "answers": answers}


def _marks(world: dict, ext: Path = EXT) -> dict:
    return kit.ui_marks(FRONTEND, MARKETS_UI, also=[ext], market=world["market"], day=DAY, answers=world["answers"])


def test_every_pjm_section_that_reads_an_op_shows_its_mark_issues_and_notes(world):
    """Without the marks a screenshot of invented reserve prices would carry no warning. Each section, rendered alone
    on its own op's document marked invented, shows that document's warning, issue and market note, the warning above
    its content."""
    got = _marks(world)
    assert set(got["sections"]) == SECTIONS, got["sections"].keys()
    assert not kit.missing_marks(got, sections=("synthetic", "issues", "notes")), \
        kit.missing_marks(got, sections=("synthetic", "issues", "notes"))
    for sid, piece in got["sections"].items():
        assert piece["answered"] and piece["errors"] == [] and piece["unanswered"] == [], (sid, piece)
    reserves = got["sections"]["pjm:reserves:requirement-sets"]["text"]
    assert reserves.index(kit.marks_for("pjm.reserves")["synthetic"]) < reserves.index("Reserve clearing by requirement set") \
        or reserves.index(kit.marks_for("pjm.reserves")["synthetic"]) < reserves.index("Product")
    # both documents a section reads are marked: the component map reads markets.list and markets.decompose
    comps = got["sections"]["pjm:prices:components"]
    assert set(comps["answered"]) == {"markets.list", "markets.decompose"}


def test_the_check_fails_on_a_pjm_section_that_drops_the_mark(world, tmp_path):
    """The check can fail here: a copy of the extension whose wrapper drops the marks names every section that answers
    through it."""
    out = tmp_path / "frontend-ext"
    shutil.copytree(EXT, out)
    f = out / "sections.tsx"
    text = f.read_text()
    old = "return <><Marks doc={props.a.data} />{props.children(props.a.data)}</>"
    assert text.count(old) == 1
    f.write_text(text.replace(old, "return <>{props.children(props.a.data)}</>"))
    named = {x.split()[1] for x in kit.missing_marks(_marks(world, out))}
    assert {"pjm:constraints:penalties", "pjm:reserves:requirement-sets", "pjm:scoreboard:rungs",
            "pjm:constraints:contingencies"} <= named, named


def test_the_reserves_section_shows_the_ops_notes_and_the_scoreboard_its_reasons(world):
    """The Reserves section shows `notes` (where the op says no secondary product was read), and the Scoreboard shows
    `reasons`, so a failed rung never reads as only "fail"."""
    answers = dict(world["answers"])
    answers["markets.backcast"] = {**answers["markets.backcast"], "ok": False,
                                   "reasons": ["E0 identity fails on 2026-08-05 (the test's reason)"]}
    got = kit.ui_marks(FRONTEND, MARKETS_UI, also=[EXT], market=world["market"], day=DAY, answers=answers)
    notes = world["answers"]["pjm.reserves"]["notes"]
    assert notes and all(n in got["sections"]["pjm:reserves:requirement-sets"]["text"] for n in notes)
    assert "E0 identity fails on 2026-08-05 (the test's reason)" in got["sections"]["pjm:scoreboard:rungs"]["text"]


def test_requirement_and_cleared_mw_are_compared_statistic_for_statistic(world):
    """A mean requirement beside the largest cleared MW of any interval would read as covered every hour: both columns
    show mean and max, and the headers say so; `pjm.reserves` gives `cleared_mw` statistics beside `requirement_mw`."""
    doc = world["answers"]["pjm.reserves"]
    row = doc["requirement_sets"][0]["products"][0]
    assert set(row["cleared_mw"]) == {"n", "min", "mean", "max"} and row["cleared_mw"]["max"] == row["cleared_mw_max"]
    text = _marks(world)["sections"]["pjm:reserves:requirement-sets"]["text"]
    assert "Requirement (mean · max)" in text and "Cleared (mean · max)" in text
    mw = lambda v: f"{round(v):,} MW"  # noqa: E731  (the section's own format)
    assert f"{mw(row['requirement_mw']['mean'])} · {mw(row['requirement_mw']['max'])}" in text
    assert f"{mw(row['cleared_mw']['mean'])} · {mw(row['cleared_mw']['max'])}" in text
