"""E2's inputs on the synthetic world, the way an agent meets them (`chatlmp markets backcast --market miso --rung
E2`): an input that is missing or damaged is never scored as if it were zero or present, and filing it later re-clears
the stored day.

Each test copies the world's archive and masked-supply package, damages the copy, and runs the op in its own data
folder (its job cache and result store), so one test's stored rows never answer another's."""
from __future__ import annotations

import csv
import datetime as dt
import io
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from conftest import PLUGINS, sandbox_env

import miso_world as W
from chatlmp_miso.backcast import masked as M
from chatlmp_miso.backcast.data import MisoData
from chatlmp_miso.backcast.e2 import MisoE2Source, model as e2_model

CLI = Path(sys.executable).with_name("chatlmp")


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    root = tmp_path_factory.mktemp("miso-e2-world")
    w = W.build()
    W.write(w, root / "archive", root / "masked")
    return w, root


@pytest.fixture
def copy(world, tmp_path):
    """A fresh copy of the world's files: (world, archive, masked, data folder)."""
    w, root = world
    shutil.copytree(root / "archive", tmp_path / "archive")
    shutil.copytree(root / "masked", tmp_path / "masked")
    return w, tmp_path / "archive", tmp_path / "masked", tmp_path / "op-data"


def _op(archive: Path, masked: Path, data: Path, day: dt.date) -> dict:
    env = sandbox_env(CHATLMP_PLUGINS=PLUGINS, CHATLMP_MISO_ARCHIVE=str(archive), CHATLMP_MISO_MASKED=str(masked),
                      CHATLMP_DATA=str(data))
    p = subprocess.run([str(CLI), "markets", "backcast", "--market", "miso", "--rung", "E2", "--start", day.isoformat(),
                        "--days", "1"], env=env, capture_output=True, text=True, timeout=600)
    return {"code": p.returncode, **json.loads(p.stdout)}


def _all_n(out: dict, metric: str = "lambda:north") -> int | None:
    return next((s["n"] for s in out.get("scores", []) if s["metric"] == metric and s["hour_class"] == "all"), None)


def _classes(out: dict) -> set[str]:
    return {s["hour_class"] for s in out.get("scores", [])}


def _edit_offers(masked: Path, field: str, pick) -> str:
    """Blank `field` on every row of one offer code (chosen by `pick`) in each day's offers.csv; the code."""
    code = ""
    for f in masked.glob("*/offers.csv"):
        rows = list(csv.DictReader(io.StringIO(f.read_text())))
        code = pick(rows)
        for r in rows:
            if r["code"] == code:
                r[field] = ""
        out = io.StringIO()
        wr = csv.DictWriter(out, fieldnames=list(rows[0]), lineterminator="\n")
        wr.writeheader()
        wr.writerows(rows)
        f.write_text(out.getvalue())
    return code


# ---- the ex-post file decides the ELMP-flagged hours -----------------------------------------------------------------
def test_with_no_ex_post_file_no_hour_is_scored_and_the_result_says_why(copy):
    """With no ex-post file the ELMP hours could not be flagged, so E2 scored them as ordinary hours (24 of
    24 scored, no flagged class, no note), against the rung's rule that ELMP hours are never scored. Now every hour of
    the day is left out and the reason names the ex-post file."""
    w, archive, masked, data = copy
    day = w.dates[0]
    shutil.rmtree(archive / "da_expost_lmp")
    out = _op(archive, masked, data, day)
    assert out["code"] == 0, out
    assert out["ok"] is False
    assert _all_n(out) is None and "flagged" not in _classes(out)
    assert any("24 of 24 hours have a missing input" in r and "da_expost_lmp" in r and "ELMP" in r
               for r in out["reasons"]), out["reasons"]


def test_filing_the_ex_post_file_later_re_clears_the_stored_day(copy):
    """The job cache and the result store were keyed without the ex-post file, so filing it after E2 ran
    left every later answer unchanged: the ELMP hours stayed scored, ok true, no note. The stamp now holds the ex-post
    file by content, so the same command in the same data folder re-clears the day and flags the ELMP hours."""
    w, archive, masked, data = copy
    day = w.dates[0]
    held = archive.parent / "held-expost"
    shutil.move(archive / "da_expost_lmp", held)
    before = _op(archive, masked, data, day)
    assert _all_n(before) is None
    shutil.move(held, archive / "da_expost_lmp")  # filed a day later
    after = _op(archive, masked, data, day)
    assert after["code"] == 0, after
    assert "flagged" in _classes(after)
    assert _all_n(after) == 24 - len(W.ELMP_HOURS)  # the flagged hours never enter the headline
    assert after["job"] != before["job"] or after.get("reasons") != before.get("reasons")
    assert not any("missing input" in r for r in after["reasons"]), after["reasons"]


def test_ex_post_prices_with_no_row_for_an_hour_leave_that_hour_out(world, monkeypatch):
    """One hour: ex-post prices with no row for an hour cannot flag it, so that hour is left out. (The parser
    refuses a file without all 24 hour columns, so the frame is cut here, at the reader.)"""
    from chatlmp_miso.backcast.data import MisoData as D
    from chatlmp_miso.data._time import he_end

    w, root = world
    day = w.dates[0]
    real = D.price_frame

    def cut(self, d, source=None):
        f = real(self, d, source)
        return f[f["interval_end"] != he_end(day, 5)] if source == "da_expost_lmp" and f is not None else f

    monkeypatch.setattr(D, "price_frame", cut)
    source = MisoE2Source(MisoData(root / "archive", root / "masked", root / "results"))
    assert any("HE5" in m and "da_expost_lmp" in m for m in source.hour(day, 5).missing)
    assert source.hour(day, 6).missing == ()


# ---- the constraint reports decide the RDT's dual and the hour classes -----------------------------------------------
def test_with_no_constraint_reports_no_hour_is_scored_against_mec(copy):
    """With no da_bc/da_pbc report the RDT's dual read as 0, so the published regional prices became
    MEC (South HE16 87.98 read as 64.11) and every hour classed as uncongested: scored, ok true, no issue. Now the day
    is left out and the reason names both reports."""
    w, archive, masked, data = copy
    day = w.dates[0]
    for p in ("da_bc", "da_pbc"):
        shutil.rmtree(archive / p)
    out = _op(archive, masked, data, day)
    assert out["code"] == 0, out
    assert out["ok"] is False and _all_n(out) is None
    why = " ".join(out["reasons"])
    assert "24 of 24 hours have a missing input" in why and "da_pbc" in why and "da_bc" in why, out["reasons"]


@pytest.mark.parametrize("gone, says", [("da_pbc", "RDT's dual"), ("da_bc", "hour classes")])
def test_one_constraint_report_missing_is_named_on_every_hour(copy, gone, says):
    """One report: without da_pbc the RDT dual is unknown (the published South price would be MEC);
    without da_bc the transmission constraints are unknown (congested hours would class as uncongested)."""
    w, archive, masked, data = copy
    day = w.dates[0]
    shutil.rmtree(archive / gone)
    source = MisoE2Source(MisoData(archive, masked, data))
    for h in (1, 16):
        missing = source.hour(day, h).missing
        assert any(gone in m and says in m for m in missing), (h, missing)


def test_with_both_reports_an_hour_with_no_rdt_row_is_a_zero_dual(world):
    """The other side: with both reports filed, an hour the RDT does not bind has no row, and its dual is 0 as
    published, so the hour is cleared and scored (nothing is missing)."""
    w, root = world
    source = MisoE2Source(MisoData(root / "archive", root / "masked", root / "results"))
    day = w.dates[0]
    quiet, bound = source.hour(day, 3), source.hour(day, 17)
    assert quiet.missing == () and bound.missing == ()
    assert quiet.published_lambda["south"] == pytest.approx(quiet.published_lambda["north"])
    assert bound.published_lambda["south"] - bound.published_lambda["north"] > 10.0


# ---- the masked package --------------------------------------------------------------------------------------------
def test_a_blank_region_with_no_fleet_table_leaves_out_the_hours_the_rdt_bound(copy):
    """One offer with no region and no fleet.csv pooled all three regions for the day, so the pooled price
    (no RDT) was scored against the RDT-split published prices: South max error 7.70 -> 29.58, ok true, no note. The
    hours the RDT bound are now left out with the reason; the others, where the pool and the regions price alike, are
    scored."""
    w, archive, masked, data = copy
    day = w.dates[0]
    _edit_offers(masked, "region", lambda rows: min(rows, key=lambda r: float(r["eco_max"] or 0))["code"])
    out = _op(archive, masked, data, day)
    assert out["code"] == 0, out
    rdt_hours = int((w.days[0].eta_ns > 0).sum() + (w.days[0].eta_sn > 0).sum())
    assert any(f"{rdt_hours} of 24 hours have a missing input" in r and "pooled" in r and "fleet.csv" in r
               for r in out["reasons"]), out["reasons"]
    assert _all_n(out) is not None and _all_n(out) < 24 - len(W.ELMP_HOURS)


def test_a_blank_region_with_a_fleet_table_is_placed_and_nothing_is_left_out(copy):
    """The other side of that: with the public fleet table the blank offer is spread by its shares and the RDT stays
    on the plate, so no hour lacks anything."""
    w, archive, masked, data = copy
    day = w.days[0]
    _edit_offers(masked, "region", lambda rows: min(rows, key=lambda r: float(r["eco_max"] or 0))["code"])
    stack = M.read_stack(masked, day.day)
    M.write_day(masked, stack, M.read_aggregates(masked, day.day), day.fleet)
    source = MisoE2Source(MisoData(archive, masked, data))
    assert all(source.hour(day.day, h).missing == () for h in (3, 17))


@pytest.mark.parametrize("field", ["virtual", "status"])
def test_a_blank_virtual_or_status_cell_is_refused_not_guessed(copy, field):
    """`virtual=bool(cell)` read a blank cell (NaN) as True, so a must-run unit dropped out of the commitment
    and every regional price moved (North generation max 391.86 -> 870.13), ok true, no note; a blank status passed
    as the text 'nan'. Both now refuse the day, as `unavailable` naming the cell, not as the caller's bad input."""
    w, archive, masked, data = copy
    day = w.dates[0]
    code = _edit_offers(masked, field, lambda rows: next(r["code"] for r in rows if r["status"] == "must_run"))
    out = _op(archive, masked, data, day)
    assert out["code"] != 0
    err = out["error"]
    assert err["code"] == "unavailable", err
    assert field in err["message"] and code in err["message"], err


def test_virtual_reads_only_true_or_false():
    from chatlmp_markets.backcast.masked import MaskedError

    day = dt.date(2026, 3, 2)
    assert M._virtual("True", day, "C", 1) is True and M._virtual("false", day, "C", 1) is False
    assert M._virtual("1", day, "C", 1) is True and M._virtual(0, day, "C", 1) is False
    for bad in (None, float("nan"), "", "yes", "2"):
        with pytest.raises(MaskedError, match="virtual"):
            M._virtual(bad, day, "C", 1)


# ---- the stamp -------------------------------------------------------------------------------------------------------
def test_the_stamp_covers_the_parameter_tables_and_every_module_e2_reaches(world):
    """Through this package: the stamp hashed four listed modules and no parameter table, so a corrected table
    or parser left every stored row in force. `MisoE2Source.engine_sources` is now a supplement to the shared, derived
    list: the stamp names every parameter table and the parsers, rules and readers E2 imports, and editing a table
    a table re-clears the stored days (the content hashing itself is the shared package's, tested there)."""
    from chatlmp_miso import tables

    w, root = world
    model = e2_model(MisoData(root / "archive", root / "masked", root / "results"))
    files = {Path(p).resolve() for p in model.engine_sources().values()}
    src = Path(tables.__file__).resolve().parent
    for csv_file in sorted((src / "params").glob("*.csv")):
        assert csv_file.resolve() in files, csv_file.name
    for mod in ("data/constraints.py", "data/lmp.py", "data/_read.py", "backcast/data.py", "backcast/masked.py",
                "rules/rdt.py", "tables.py"):
        assert (src / mod).resolve() in files, mod
    # the day's stamp is computable (the ELMP flag is data, not a function, in it) and holds the ex-post file
    day = w.dates[0]
    assert model.stamp("inferred", day) is not None
    key = model.inputs_key("inferred", day)
    assert key["expost"] and key["constraints"] and key["prices"] and key["package"]
    assert all(len(h) == 12 for _, h in [*key["expost"], *key["constraints"], *key["prices"]])  # by content
