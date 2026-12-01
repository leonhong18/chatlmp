"""Interface version 4 of the shared layer (chatlmp-markets `docs/interfaces.md`, "Interface version 4"): what it
changes for this package, held where a user or agent meets it.

- **A day in progress, through the CLI.** A real-time file saved while its day was in progress and imported after the
  day ended: a rule that saw only the name's day against the clock would take it, so `chatlmp nyiso import` reads the
  saved time too.
- **Repeated rows** (the shared kit's `fuzz_parser` checks that a file with every row repeated parses to the good file's
  value or is refused): an exact copy of a row is read once; a repeated stamp with different values is still kept with
  its issue (the real-time constraint and flow files do repeat stamps around RTD-CAM runs).
- **Back-cast windows**: `--start D --days N` is N calendar days; days in it with no data are listed and make the run
  not ok, and a window holding no day with data is `not_found`.
"""
from __future__ import annotations

import datetime as dt
import os

import pytest
from world_helpers import D0, D1, copy, env_for, ept, op, world  # noqa: F401

from chatlmp_nyiso import data
from chatlmp_nyiso import files as F
from chatlmp_nyiso.data._base import AdapterError

RT_HEADER = ('"Time Stamp","Name","PTID","LBMP ($/MWHr)","Marginal Cost Losses ($/MWHr)",'
             '"Marginal Cost Congestion ($/MWHr)"\n')


# ---- a day in progress: the import command reads the saved time -----------------------------------------------------
def test_the_import_command_skips_a_file_saved_before_its_day_ended(tmp_path):
    """Through `chatlmp nyiso import`: a real-time zonal file saved at 14:00 EPT on its own day and imported days later
    is partial (its later rows are RTC advisory prices) and is skipped, with the reason; it stays where it is and nothing
    is filed. A file of another day saved after that day ended is filed."""
    downloads, archive = tmp_path / "downloads", tmp_path / "archive"
    downloads.mkdir()
    day = dt.date(2026, 11, 9)
    early = downloads / f"{day:%Y%m%d}realtime_zone.csv"
    early.write_text(RT_HEADER + '"11/09/2026 00:05:00","SYNTH ZONE A",1090001,30.00,1.00,0.00\n')
    saved = ept(day, 14).timestamp()
    os.utime(early, (saved, saved))
    late = downloads / "20261108realtime_gen.csv"  # saved now, long after its day
    late.write_text(RT_HEADER + '"11/08/2026 00:05:00","SYNTH GEN_00",1910100,30.00,1.00,0.00\n')
    code, rep = op(env_for(tmp_path, archive), "nyiso", "import", "--files", str(downloads))  # the archive variable
    assert code == 0 and rep["root"] == str(archive), rep
    by = {r["file"].rsplit("/", 1)[-1]: r for r in rep["rows"]}
    assert by[late.name]["status"] == "filed", rep
    assert by[early.name]["status"] == "skipped" and f"before its operating day {day} ended" in by[early.name]["reason"]
    assert early.exists() and not (archive / "rt-lbmp-zone" / day.isoformat()).exists()
    assert rep["counts"] == {"filed": 1, "kept": 0, "versioned": 0, "skipped": 1}, rep["counts"]


def test_every_real_time_daily_product_is_held_to_its_day_end():
    """The products posted as their day goes (`IN_PROGRESS`) are held to their day's end; a day-ahead file, posted
    before its day starts, is not (it is whole when posted), nor is a monthly zip."""
    rules = {r.product: r for r in F.RULES}
    assert set(F.IN_PROGRESS) >= {"rt-lbmp-zone", "rt-lbmp-gen", "rt-constraints", "rt-asp", "interface-flows"}
    assert all(rules[k].in_progress for k in F.IN_PROGRESS)
    assert not rules["dam-lbmp-gen"].in_progress and not rules["dam-lbmp-gen.month"].in_progress


# ---- repeated rows -------------------------------------------------------------------------------------------------
CONS_HEADER = '"Time Stamp","Time Zone","Limiting Facility","Facility PTID","Contingency","Constraint Cost($)"\n'


def _cons(*rows: str) -> bytes:
    return (CONS_HEADER + "".join(rows)).encode()


def test_an_exact_copy_of_a_constraint_row_is_read_once():
    row = '"11/05/2026 10:40:00","EST","SYNTHA 345 SYNTHB 345 1",1990201,"BASE CASE",-12.50\n'
    once = data.parse("rt-constraints", _cons(row), name="20261105LimitingConstraints.csv")
    twice = data.parse("rt-constraints", _cons(row, row), name="20261105LimitingConstraints.csv")
    assert twice.records == once.records and not [i for i in twice.issues if i.kind == "repeated"]


def test_a_repeated_constraint_stamp_with_another_cost_is_still_kept_with_its_issue():
    """A real file can stamp one constraint twice at one time with two costs (data/constraints.py): both rows stay,
    `repeated` says so, and `latest` reads the file's last."""
    a = '"11/05/2026 10:40:00","EST","SYNTHA 345 SYNTHB 345 1",1990201,"BASE CASE",-12.50\n'
    b = '"11/05/2026 10:40:00","EST","SYNTHA 345 SYNTHB 345 1",1990201,"BASE CASE",-14.00\n'
    t = data.parse("rt-constraints", _cons(a, b), name="20261105LimitingConstraints.csv")
    assert len(t.records) == 2 and any(i.kind == "repeated" for i in t.issues), t.issues
    from chatlmp_nyiso.data import constraints as C
    assert [r.posted_cost for r in C.latest(t.records)] == [-14.0]


def test_a_repeated_lake_erie_instant_is_read_once_or_said():
    """A keyless instant series had no repeat check at all: a second row at one instant was kept beside the first,
    silently. An exact copy is read once; a second value at one instant is kept with a `repeated` issue, as the other
    files that follow RTD runs do."""
    head = '"Time Stamp","Lake Erie Circulation (MWH)"\n'
    one = data.parse("erie-rt", (head + '"11/05/2026 00:05:00",-120\n').encode(), name="20261105ErieCirculationRT.csv")
    t = data.parse("erie-rt", (head + '"11/05/2026 00:05:00",-120\n' * 2).encode(), name="20261105ErieCirculationRT.csv")
    assert t.records == one.records and not t.issues
    t = data.parse("erie-rt", (head + '"11/05/2026 00:05:00",-120\n"11/05/2026 00:05:00",-110\n').encode(),
                   name="20261105ErieCirculationRT.csv")
    assert len(t.records) == 2 and [i.kind for i in t.issues] == ["repeated"], t.issues


def test_an_exact_copy_after_a_differing_repeat_keeps_the_files_last_row_last():
    """Of rows A, B, A at one stamp, the copy kept is the last, so `latest` still reads the file's last row (A)."""
    from chatlmp_nyiso.data import constraints as C

    a = '"11/05/2026 10:40:00","EST","SYNTHA 345 SYNTHB 345 1",1990201,"BASE CASE",-12.50\n'
    b = '"11/05/2026 10:40:00","EST","SYNTHA 345 SYNTHB 345 1",1990201,"BASE CASE",-14.00\n'
    t = data.parse("rt-constraints", _cons(a, b, a), name="20261105LimitingConstraints.csv")
    assert [r.posted_cost for r in t.records] == [-14.0, -12.5]
    assert [r.posted_cost for r in C.latest(t.records)] == [-12.5]


# ---- back-cast windows (interface v4: --days is calendar days) -------------------------------------------------------
def test_a_window_running_past_the_data_lists_the_days_after_it(world, tmp_path):
    root = copy(world, tmp_path)
    code, out = op(env_for(tmp_path, root), "markets", "backcast", "--market", "nyiso", "--rung", "E0",
                   "--start", D1.isoformat(), "--days", "3")
    assert code == 0 and out["ok"] is False, out  # an answer whose verdict is a fail, not a refusal
    assert out["days"] == [D1.isoformat()], out["days"]
    gone = [d["day"] for d in out["days_without_data"]]
    assert gone == [(D1 + dt.timedelta(days=i)).isoformat() for i in (1, 2)], out["days_without_data"]


def test_a_window_holding_no_day_with_data_is_not_found(world, tmp_path):
    root = copy(world, tmp_path)
    code, out = op(env_for(tmp_path, root), "markets", "backcast", "--market", "nyiso", "--rung", "E0",
                   "--start", (D1 + dt.timedelta(days=30)).isoformat(), "--days", "2")
    assert code == 3 and out["error"]["code"] == "not_found", out
