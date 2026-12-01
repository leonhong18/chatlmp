"""Results that say pass or fail honestly, and the three-valued `ok` of interface v3. Shared helpers:
`world_helpers.py`."""
from __future__ import annotations

import datetime as dt
import shutil

import pandas as pd
from world_helpers import D0, D1, copy, env_for, op, results, rewrite, scorer, the_file, world  # noqa: F401

from chatlmp_nyiso.backcast import archive as arc
from chatlmp_nyiso.backcast import ladder as L
from chatlmp_nyiso.backcast import run as R
from fixtures import backcast_world as W


# ---- the three-valued verdict ----------------------------------------------------------------
def test_e1_with_nothing_read_off_fails(tmp_path):
    """`backcast.run E1` on an archive with no files exited 0 with ok true and no bar."""
    (tmp_path / "empty").mkdir()
    code, out = scorer("E1", "--root", str(tmp_path / "empty"))
    assert code == 1 and out["ok"] is False, out
    assert any("readoff_spread" in r for r in out["reasons"]), out["reasons"]


def test_e1_without_a_readable_constraint_fails(world, tmp_path):
    """No day-ahead constraint rows to read off: the read-off bar is built anyway and fails on n."""
    root = copy(world, tmp_path)
    for folder in (root / "dam-constraints").iterdir():  # every posted cost below a cent: nothing large enough to read off
        rewrite(the_file(root, "dam-constraints", dt.date.fromisoformat(folder.name)),
                lambda ls: [",".join(x.rstrip("\n").split(",")[:-1] + ["-0.004"]) + "\n" for x in ls])
    code, out = scorer("E1", "--root", str(root))
    assert code == 1 and out["ok"] is False, out
    bar = next(b for b in out["bars"] if b["metric"] == "readoff_spread")
    assert bar["n"] == 0 and bar["ok"] is False


def test_an_unreadable_file_is_a_reason_never_a_traceback(world, tmp_path):
    """The scorer's own contract: a constraint file with a header and no rows made `backcast.run E1` die
    with a traceback; it is a day that was not scored, with the reason, and the rung fails."""
    root = copy(world, tmp_path)
    rewrite(the_file(root, "dam-constraints", D0), lambda ls: [])
    code, out = scorer("E1", "--root", str(root), "--day", D0.isoformat())
    assert code == 1 and out["ok"] is False, out
    assert any("cannot read" in s["reason"] and "no data rows" in s["reason"] for s in out["skipped"]), out["skipped"]


def test_e2_with_no_bids_lists_the_skipped_days_and_says_nothing_was_scored(world, tmp_path, results):
    """`backcast.run E2` on an archive with prices but no bids died with a traceback; with nothing
    scored it must not say ok."""
    root = copy(world, tmp_path)
    shutil.rmtree(root / "bids-gen")
    code, out = scorer("E2", "--root", str(root))
    assert code == 1 and out["ok"] is False, out
    assert {s["day"] for s in out["skipped"]} >= {D0.isoformat(), D1.isoformat()}
    assert any("nothing" in r for r in out["reasons"]), out["reasons"]


def test_e2_with_no_bar_is_not_checked_and_does_not_exit_as_a_pass(world, tmp_path, results):
    """The three-valued `ok`: E2 has no bar, so it is not checked; the report carries null, leads with "not
    checked", and the command does not exit 0 as if it passed."""
    code, out = scorer("E2", "--root", str(world.root), "--day", D0.isoformat())
    assert out["ok"] is None and code == 1, out
    assert out["notes"][0].startswith("not checked"), out["notes"][:2]


# ---- every E0 check counts, and no bar that cannot fail -----------------------------------------
def test_an_e0_report_reason_fails_the_scorer(world, tmp_path):
    """E0 report reasons went to notes and only the identity bar decided ok. Here the day-ahead constraint
    file lacks the 09:00 hour, so that hour's posted congestion sits in an interval with nothing binding: the shared
    E0 says so, and `backcast.run` said ok true."""
    root = copy(world, tmp_path)
    rewrite(the_file(root, "dam-constraints", D0), lambda ls: [x for x in ls if not x.startswith("07/14/2026 09:00")])
    code, out = scorer("E0", "--root", str(root), "--day", D0.isoformat())
    assert all(b["ok"] for b in out["bars"]), out["bars"]  # every identity bar passes: the reason is E0's own
    assert code == 1 and out["ok"] is False, out
    assert any("unconstrained" in r and "damlbmp_gen" in r and D0.isoformat() in r for r in out["reasons"]), out["reasons"]


def test_a_real_time_stamp_missing_from_the_constraint_list_is_not_read_as_unconstrained(world, tmp_path):
    """The other side, as real files show: NYISO's real-time constraint list skips stamps and RTD-CAM
    intervals while the prices carry the congestion, so an interval with no row says nothing there
    (`ladder.CONSTRAINTS_COMPLETE`). Dropping real-time rows fails nothing; the day-ahead list stays complete."""
    root = copy(world, tmp_path)
    rewrite(the_file(root, "rt-constraints", D0), lambda ls: ls[::2])
    code, out = scorer("E0", "--root", str(root), "--day", D0.isoformat())
    assert code == 0 and out["ok"] is True, out["reasons"]
    assert any("not complete in real time" in n for n in out["notes"]), out["notes"]
    for source in ("realtime_gen", "realtime_zone"):
        assert R.e0_spec(R.market_module.MARKET, source).constraints_complete is False
    assert R.e0_spec(R.market_module.MARKET, "damlbmp_gen").constraints_complete is True


def test_real_time_e0_does_not_read_the_constraint_list_it_does_not_use(world, tmp_path):
    """The real-time list is not complete, so E0 does not read it: an unreadable one fails nothing on prices."""
    root = copy(world, tmp_path)
    rewrite(the_file(root, "rt-constraints", D0), lambda ls: [])
    code, out = scorer("E0", "--root", str(root), "--day", D0.isoformat())
    assert code == 0 and out["ok"] is True, out["reasons"]


def test_a_day_cut_to_a_fraction_of_its_hours_fails_e0(world, tmp_path):
    """The shared E0 coverage (`check_e0(..., day=)`): a generator file cut to its first eleven hours passed
    every bar, because the rows left still met the identity and min_n."""
    root = copy(world, tmp_path)
    rewrite(the_file(root, "dam-lbmp-gen", D0), lambda ls: [x for x in ls if int(x[11:13]) < 11])
    code, out = scorer("E0", "--root", str(root), "--day", D0.isoformat())
    assert code == 1 and out["ok"] is False, out
    assert any("coverage" in r and "damlbmp_gen" in r for r in out["reasons"]), out["reasons"]


def test_two_reference_prices_in_one_interval_fail_e0(world, tmp_path):
    """A second, different reference price at one stamp is refused, never scored as one price."""
    root = copy(world, tmp_path)

    def twice(lines):
        ref = next(x for x in lines if ",NYISO_LBMP_REFERENCE," in x)
        cells = ref.rstrip("\n").split(",")
        cells[3] = f"{float(cells[3]) + 5:.2f}"
        return lines + [",".join(cells) + "\n"]

    rewrite(the_file(root, "dam-lbmp-gen", D0), twice)
    code, out = scorer("E0", "--root", str(root), "--day", D0.isoformat())
    assert code == 1 and out["ok"] is False, out
    assert any("NYISO_LBMP_REFERENCE" in r and "twice" in r for r in out["reasons"]), out["reasons"]


def test_e0_claims_no_bar_that_cannot_fail():
    """The energy metric is the reference row's price broadcast to every row of its interval, so it is zero by
    construction; it is not a verified bar (one reference price per interval is the reader's check)."""
    from chatlmp_nyiso import market as mk

    assert "energy" not in L.TERMS["E0"]["verified"]
    e0 = next(r for r in mk.MARKET.ladder if r.id == "E0").config
    assert "energy" not in e0["bars"]
    assert all("energy" not in (s.get("bars") or {}) for s in e0["sources"])


# ---- a zonal bar counts zone rows ------------------------------------------------------------------------
def test_a_zonal_bar_counts_zone_rows_only(world, tmp_path):
    """A zonal source's identity bar counted the generator rows read beside it, so a zone file of one data row
    passed min_n 24."""
    root = copy(world, tmp_path)
    rewrite(the_file(root, "dam-lbmp-zone", D0), lambda ls: ls[:1])
    code, out = scorer("E0", "--root", str(root), "--day", D0.isoformat())
    bar = next(b for b in out["bars"] if b["metric"] == "identity:damlbmp_zone")
    assert bar["n"] == 1 and bar["ok"] is False, bar
    full = scorer("E0", "--root", str(world.root), "--day", D0.isoformat())[1]
    zone_rows = len(arc.Archive(world.root).table("dam-lbmp-zone", D0).records)
    assert next(b for b in full["bars"] if b["metric"] == "identity:damlbmp_zone")["n"] == zone_rows


# ---- the read-off rows ---------------------------------------------------------------------------
def test_the_real_time_read_off_is_scored_without_the_day_ahead_filter():
    """Real time's read-off pairs were filtered by the day-ahead bar's rounding bound, which removed every pair
    whose spread varied, so it reported 0.0."""
    ro = pd.DataFrame({"constraint": ["c", "c", "d"], "location": ["a", "b", "a"], "n": [3, 3, 1],
                       "spread": [0.0, 0.05, 0.2], "bound": [0.0001, 0.03, 0.0]})  # invented values
    da = R._readoff_pairs(ro, "da")
    rt = R._readoff_pairs(ro, "rt")
    assert list(da.spread) == [0.0]  # the bar's pairs: read twice, rounding cannot exceed the bar
    assert sorted(rt.spread) == [0.0, 0.05] and "bound" in rt  # every pair read twice, with its bound beside it


def test_read_off_rows_of_a_flagged_day_never_enter_the_bar(world, monkeypatch):
    """Read-off rows were classed `normal` whatever the day, so a day in the flagged window counted in the
    bar."""
    real = R._classifier

    def flagged_classifier(rung):
        clf = real(rung)
        return type(clf)(**{**clf.__dict__, "flagged": ((D0, W.FALL),)})

    base = R.run("E1", root=world.root)
    n = next(b for b in base["scoreboard"].bars if b.bar.metric == "readoff_spread").n
    assert n > 0
    monkeypatch.setattr(R, "_classifier", flagged_classifier)
    rep = R.run("E1", root=world.root)
    bar = next(b for b in rep["scoreboard"].bars if b.bar.metric == "readoff_spread")
    assert bar.n == 0 and bar.ok is False, bar
    t = rep["scoreboard"].table
    assert set(t[t.metric == "readoff_spread"].hour_class) <= {"flagged", "all"}


# ---- no constraint file ----------------------------------------------------------------------------------
def test_without_the_constraint_file_hours_are_not_all_uncongested(world, tmp_path):
    """With no day-ahead constraint file every hour was classed uncongested, with no note."""
    root = copy(world, tmp_path)
    shutil.rmtree(root / "dam-constraints" / D0.isoformat())
    rep = R.run("E0", root=root, days=[D0])
    t = rep["scoreboard"].table
    rows = t[(t.metric == "identity:damlbmp_gen") & (t.hour_class != "all")]
    assert set(rows.hour_class) - {"uncongested"}, set(rows.hour_class)
    assert any("constraint" in n and "posted congestion" in n for n in rep["scoreboard"].notes), rep["scoreboard"].notes


# ---- report-only E1 checks ------------------------------------------------------------------------------
def test_e1_residual_checks_are_report_only_through_the_shared_switch():
    """NYISO's E1 residuals are report-only (`TERMS`), but `markets.backcast` failed on the shared default
    bars; the shared switch `E1Spec.report_only` now says so in one place."""
    from chatlmp_markets.backcast import e1_spec
    from chatlmp_nyiso import market as mk

    for source in ("damlbmp_gen", "realtime_gen"):
        assert set(e1_spec(mk.MARKET, source).report_only) == {"congestion", "losses"}


def test_a_large_held_out_residual_is_reported_not_failed_by_markets_backcast(world, tmp_path):
    """The same where an agent meets it: a constraint left out of the day-ahead file leaves its congestion in the
    held-out residual; `markets.backcast --rung E1` reports it and does not fail on it."""
    root = copy(world, tmp_path)
    second = W.CONSTRAINTS[1][0]  # it binds with the first at 17:00 and 18:00, so those hours stay constrained
    rewrite(the_file(root, "dam-constraints", D0),
            lambda ls: [x for x in ls if not (second in x and x[11:13] in ("17", "18"))])
    code, out = op(env_for(tmp_path, root), "markets", "backcast", "--market", "nyiso", "--rung", "E1",
                   "--start", D0.isoformat(), "--days", "1")  # one calendar day (interface v4: `--days` counts days)
    held = next(s for s in out["scores"] if s["metric"] == "congestion_heldout" and s["hour_class"] == "all")
    assert held["max"] > 0.05, held  # the residual is there, and scored
    assert out["ok"] is not False and not any("congestion" in r for r in out["reasons"]), out["reasons"]
