"""The package entry's verdict (`backcast.run.scoreboard`) says pass or fail as the op does: a window with nothing scored,
a rung's own reasons and a cut day fail, and a missing constraint file does not make every hour uncongested. Each test
reproduces one such case on a copy of the synthetic world (`tests/variants.py`)."""
from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from chatlmp_spp.backcast import run
from chatlmp_spp.backcast.data import SppData
from variants import DAY, HE12, W, cli_env, day_file, op, rewrite, variant, world  # noqa: F401  (world: a fixture)


@pytest.mark.parametrize("rung", ["E0", "E1", "E2"])
def test_a_window_with_nothing_scored_is_not_a_pass(world, rung):
    """`run.scoreboard` was `all(bar.ok)`, True on a rung with no bars, so E1 and E2 said ok on a day with no
    file and nothing scored. The op says ok false, "nothing scored"; the package entry now says the same."""
    empty = date(2026, 11, 20)  # the market builds, the world has no file that day
    b = run.scoreboard(rung, days=[empty], data=SppData(str(world.root)))
    assert b.ok is False, (b.ok, b.reasons)
    assert "nothing scored in the window" in b.reasons and any(r.startswith(f"{empty}: not scored") for r in b.reasons)
    assert b.to_json()["ok"] is False and b.to_json()["reasons"] == b.reasons


def test_e0_reasons_fail_the_package_entry_and_stay_apart_from_file_notes(world, tmp_path):
    """Identical repeated rows give check_e0 a reason no bar measures. `run.scoreboard` passed every reason to
    `score()` as a note, so its ok read the bars only and passed, while the op failed; the reason was lost among the
    file notes. Here the day's settlement-location file repeats every row of hour 12 exactly."""
    def edit(root: Path):
        p = day_file(root, "DA-LMP-SL-{d}0100.csv")
        lines = p.read_text().splitlines(keepends=True)
        p.write_text("".join(lines + [x for x in lines[1:] if f",{W.us(HE12)}," in x]))
    root = variant(world, tmp_path, edit)
    b = run.scoreboard("E0", days=[DAY], data=SppData(str(root)))
    assert all(r.ok for r in b.bars), "the bars alone pass: this reason is check_e0's own"
    assert b.ok is False
    own = [r for r in b.reasons if r.startswith(f"{DAY}: duplicates:")]
    assert own, b.reasons
    assert not any(r in b.notes for r in own)  # a reason is not a note
    assert any("duplicate" in n for n in b.notes), b.notes  # the file finding is still said, as a note
    md = b.to_markdown()
    assert "Verdict: **FAIL**" in md and own[0] in md  # the written report says it too, not only the JSON
    assert run.scoreboard("E0", days=[DAY], data=SppData(str(world.root))).ok is True  # the clean day passes
    # E1 fits these prices, so E0's own failure fails it too, as in the op (`markets backcast --rung E1`)
    e1 = run.scoreboard("E1", days=[DAY], data=SppData(str(root)))
    assert e1.ok is False and any(r.startswith(f"{DAY}: duplicates:") for r in e1.reasons), e1.reasons
    body = op(cli_env(root, tmp_path), "markets", "backcast", "--market", "spp", "--rung", "E1", "--start",
              DAY.isoformat(), "--days", "1", "--wait-s", "300")
    assert body["ok"] is False and any("duplicates" in r for r in body["reasons"]), body["reasons"]
    clean = run.scoreboard("E1", days=[DAY], data=SppData(str(world.root)))
    assert clean.ok is None and "Verdict: **not checked**" in clean.to_markdown()


def test_e0_fails_a_day_cut_to_its_first_hour_on_both_routes(world, tmp_path):
    """Every E0 bar has min_n 1, and the package entry ran check_e0 without the day, so a price file cut to its
    first hour scored as a passing verified day (the op passed it too). With the day and each source's interval length,
    the coverage check fails it, in `run.scoreboard` and in `markets backcast`."""
    def edit(root: Path):
        first = W.us(W.ends(DAY, 3600)[0])
        for pattern in ("DA-LMP-SL-{d}0100.csv", "DA-LMP-B-{d}0100.csv"):
            rewrite(day_file(root, pattern), lambda h, r: r if r[h.index("GMTIntervalEnd")] == first else None)
    root = variant(world, tmp_path, edit)
    b = run.scoreboard("E0", days=[DAY], data=SppData(str(root)))
    assert b.ok is False and any("coverage" in r for r in b.reasons), b.reasons
    e1 = run.scoreboard("E1", days=[DAY], data=SppData(str(root)))
    assert e1.ok is False and any("coverage" in r for r in e1.reasons), e1.reasons
    body = op(cli_env(root, tmp_path), "markets", "backcast", "--market", "spp", "--rung", "E0", "--start",
              DAY.isoformat(), "--days", "1", "--wait-s", "300")
    assert body["ok"] is False and any("coverage" in r for r in body["reasons"]), body["reasons"]


def test_e0_without_a_constraint_file_does_not_call_every_hour_uncongested(world, tmp_path):
    """With no binding-constraint file, every hour had zero binding constraints and was classed uncongested, with
    no note. The hours are now classed from the prices (congestion above the rounding), as the op does with an
    incomplete list, and a note says the file is missing."""
    root = variant(world, tmp_path, lambda r: day_file(r, "DA-BC-{d}0100.csv").unlink())
    b = run.scoreboard("E0", days=[DAY], data=SppData(str(root)))
    classes = set(b.table[(b.table.metric == "identity") & (b.table.hour_class != "all")]["hour_class"])
    assert classes - {"uncongested"}, classes  # the world's constraints bind in most hours, and the prices show it
    assert any(run.NO_CONSTRAINTS_NOTE in n for n in b.notes), b.notes
