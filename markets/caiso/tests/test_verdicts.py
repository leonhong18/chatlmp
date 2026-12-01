"""What a CAISO back-cast result says about pass or fail, on the shared market layer: `ok` is three-valued (None is
"not checked", never a pass), a day that was not scored is a reason, E1's unmeasured residual bars are report-only, and
an E0 source knows its interval length, so a file holding one hour of its day fails rather than passing as the day
(seen where a user meets it).

Synthetic archives only (`synthetic_caiso`, `caiso_world`): OASIS layouts, invented values.
"""
from __future__ import annotations

import json
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

import caiso_world as CW
import synthetic_caiso as W
from conftest import ROOT, sandbox_env

from chatlmp_caiso.backcast import ladder
from chatlmp_caiso.backcast.provider import CaisoData
from chatlmp_caiso.backcast.run import scoreboard
from chatlmp_caiso.market import MARKET
from chatlmp_caiso.rules import reader

CLI = Path(sys.executable).with_name("chatlmp")
RT_DAY = date(2026, 3, 8)  # the real-time fixture's day (23 hours: the spring-forward day)


def _data(root) -> CaisoData:
    return CaisoData(root, results=root / "results")


def _op(root, *args) -> dict:
    env = sandbox_env(CHATLMP_PLUGINS="chatlmp_markets.plugin,chatlmp_caiso.plugin", CHATLMP_CAISO_FILES=str(root),
                      CHATLMP_CAISO_BACKCAST=str(root / "results"))
    out = subprocess.run([str(CLI), *args], capture_output=True, text=True, env=env, cwd=ROOT, timeout=300)
    if out.returncode != 0:
        pytest.fail(f"{args}: {out.stdout[-800:]}\n{out.stderr[-800:]}")
    d = json.loads(out.stdout)
    return d.get("result", d) if isinstance(d.get("result"), dict) else d


# ---- E1's residual bars are report-only, as the ladder says ---------------------------------------------------------
def test_e1_residuals_above_an_unmeasured_bar_are_scored_not_a_failure(tmp_path):
    """Congestion at PACE that no published constraint explains: held-out residuals far above $0.01/$0.05. CAISO's
    ladder marks those bars inferred (report-only), so `markets backcast` E1 must not fail on them: they are scored and
    reported, and E1 is 'not checked' rather than a failure or a pass, as in every market."""
    w = W.energy_world(hidden_at_pace=3.0)
    W.write_prices(tmp_path, w)
    W.write_constraints(tmp_path, w)
    out = _op(tmp_path, "markets", "backcast", "--market", "caiso", "--rung", "E1", "--days", "1")
    assert not [x for x in out["reasons"] if "residual" in x or "congestion" in x.lower()], out["reasons"]
    assert out["ok"] is None, out
    assert any(r["metric"] == "congestion_heldout" for r in out["scores"])
    rep = scoreboard(_data(tmp_path), "E1", days=1)
    assert rep.ok is None and not rep.reasons, rep.reasons
    assert rep.report_only.stat("E1", "congestion_heldout", stat="p99") > 0.05  # shown, gating nothing
    assert {v.area for v in rep.visibility if v.flagged} == {"PACE"}


def test_e1_config_names_its_report_only_checks_from_the_bar_status():
    e1 = next(r for r in MARKET.ladder if r.id == "E1")
    assert tuple(e1.config["report_only"]) == ("congestion", "losses")
    assert ladder.report_only_checks(reader(), "E1") == ("congestion", "losses")


# ---- ok is three-valued ---------------------------------------------------------------------------------------------
def test_e2_with_no_hard_bar_is_not_checked_never_a_pass(tmp_path):
    w = W.market_world(scarcity=False)
    W.write_market(tmp_path, w)
    rep = scoreboard(_data(tmp_path), "E2", days=1)
    assert rep.hard.bars == [] and not rep.reasons and rep.ok is None


def test_a_reason_fails_the_window_even_with_no_hard_bar(tmp_path):
    """A verdict of `hard.ok and not reasons` would give None (not checked) when a reason is there: a failure would read
    as no verdict."""
    w = W.market_world(scarcity=False)
    W.write_market(tmp_path, w, slrs=False)  # every hour lacks its exports: a reason
    rep = scoreboard(_data(tmp_path), "E2", days=1)
    assert rep.reasons and rep.ok is False


def test_a_commitment_that_did_not_solve_fails_the_window_as_the_op_does(tmp_path, monkeypatch):
    """The inference stopped at its time limit and every hour still solved: `markets backcast` gives a reason (its
    prices rest on the solver's last incumbent); the package's scoreboard said nothing (review point)."""
    from chatlmp_caiso.backcast import e2 as E2

    w = W.market_world(scarcity=False)
    W.write_market(tmp_path, w)
    real = E2.CaisoE2Model.run_hours
    monkeypatch.setattr(E2.CaisoE2Model, "run_hours", lambda self, *a: [
        {**r, "commitment_status": "Time limit reached"} for r in real(self, *a)])
    rep = scoreboard(_data(tmp_path), "E2", days=1)
    assert rep.ok is False and any("commitment that did not solve" in x for x in rep.reasons), rep.reasons


def test_a_day_of_the_window_that_was_not_scored_fails_the_window(world_two_days):
    """Two days of prices, the second unreadable: the window must not report ok on the one day scored, as
    `markets backcast` does not."""
    root = world_two_days
    rep = scoreboard(_data(root), "E0", days=2)
    assert [d for d, _ in rep.without_data] == [date(2026, 10, 2)]
    assert rep.ok is False and any("1 of 2 days in the window were not scored" in x for x in rep.reasons), rep.reasons
    out = _op(root, "markets", "backcast", "--market", "caiso", "--rung", "E0", "--days", "2")
    assert out["ok"] is False


@pytest.fixture
def world_two_days(tmp_path):
    w = W.energy_world()
    W.write_prices(tmp_path, w)
    W.write_constraints(tmp_path, w)
    bad = tmp_path / "dam-lmp-grp" / "2026-10-02"
    bad.mkdir(parents=True)
    (bad / "20261002_20261002_DAM_LMP_GRP_N_N_v12_csv.zip").write_bytes(b"not a zip")
    return tmp_path


# ---- E0 sources state their interval length --------------------------------------------------------------------
def test_each_e0_source_states_its_interval_length():
    e0 = next(r for r in MARKET.ladder if r.id == "E0")
    got = {s["source"]: s["interval_minutes"] for s in (*e0.config["sources"], *e0.config["extra_sources"])}
    assert got == {"dam_lmp": 60, "hasp_lmp": 15, "fmm_lmp": 15, "rtd_lmp": 5}


def _first_hour_only(name: str, text: str) -> str:
    lines = text.splitlines(keepends=True)
    first = lines[1].split(",")[1]  # the first row's interval end: keep the rows of its hour
    return lines[0] + "".join(x for x in lines[1:] if x.split(",")[0][:13] == first[:13] or x.split(",")[1] == first)


def test_a_real_time_file_holding_one_hour_is_not_scored_as_its_day(tmp_path):
    """OASIS answers an all-aggregate-node real-time price query with one hour (Interface Specification v5.1.2, the
    PRC_INTVL_LMP note: "query will return only 1 hours' worth of data for all nodes at a time"). Such a file, read as
    the day, must fail E0 rather than pass as a scored day."""
    CW._zip(tmp_path, "rtd-lmp-apnodes", RT_DAY, "PRC_INTVL_LMP", transform=_first_hour_only)
    rep = scoreboard(_data(tmp_path), "E0", days=1, source="rtd_lmp")
    assert rep.ok is False and any("interval" in x for x in rep.reasons), rep.reasons
    out = _op(tmp_path, "markets", "backcast", "--market", "caiso", "--rung", "E0", "--days", "1", "--source", "rtd_lmp")
    assert out["ok"] is False, out


def test_a_whole_real_time_day_still_passes(tmp_path):
    CW._zip(tmp_path, "rtd-lmp-apnodes", RT_DAY, "PRC_INTVL_LMP")
    rep = scoreboard(_data(tmp_path), "E0", days=1, source="rtd_lmp")
    assert rep.ok is True and rep.hard.bars == [], rep.reasons


# ---- the window is calendar days from --start -----------------------------------------------------------------------
def test_the_scoreboard_window_is_calendar_days_from_start_as_markets_backcast():
    """`--start D --days N` is N calendar days from D: a hole in the folder never pulls a later day in, each asked day
    with no data is listed with its reason, and the verdict fails on it. `run.scoreboard` restates `markets.backcast`, so
    both answer the same window: 2026-10-03 is never scored in place of a missing 10-02."""
    import hardening_support as H

    root = H.fresh("calendar-window")
    a = root / "archive"
    W.mark(a)
    for i, day in enumerate((CW.D1, CW.D3)):
        CW.add_day(a, day, seed=7 + i)
    rep = scoreboard(_data(a), "E0", start=CW.D1, days=2)
    assert rep.days == (CW.D1,) and [d for d, _ in rep.without_data] == [CW.D2], rep
    assert "no published prices for this day" in rep.without_data[0][1] and rep.ok is False
    assert any("1 of 2 days in the window were not scored" in x for x in rep.reasons), rep.reasons
    p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", "markets", "backcast", "--market", "caiso", "--rung",
                        "E0", "--start", CW.D1.isoformat(), "--days", "2"], capture_output=True, text=True, timeout=300,
                       stdin=subprocess.DEVNULL, env=H.environment(a, root / "results"), cwd=ROOT)
    out = json.loads(p.stdout)
    assert out["days"] == [CW.D1.isoformat()] and [x["day"] for x in out["days_without_data"]] == [CW.D2.isoformat()]
    assert out["ok"] is False
    # past the newest day: the shared op refuses (not_found); the scoreboard scores nothing and lists every day
    late = scoreboard(_data(a), "E0", start=CW.D3 + (CW.D3 - CW.D2), days=2)
    assert late.days == () and len(late.without_data) == 2 and late.ok is False
    assert "after the newest day with published prices (2026-10-03)" in late.without_data[0][1]
    # without --start: the newest N days with data, as before
    assert scoreboard(_data(a), "E0", days=2).days == (CW.D1, CW.D3)


# ---- the refusal's fix is the market's own remedy -------------------------------------------------------------------
def test_an_e2_with_no_day_names_what_it_needs_and_where_it_comes_from():
    """A package's `no_data_reason` is the refusal's `fix`: `markets backcast --rung E2` on a folder without bids or
    forecasts names the products E2 clears from, the ones missing, and how to add them (never the generic 'chatlmp
    doctor names each loaded market's data inputs')."""
    import hardening_support as H

    root = H.fresh("e2-no-day")
    CW.build_archive(root / "archive")  # prices, constraints, capacity: no bids and no forecasts
    p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", "markets", "backcast", "--market", "caiso", "--rung",
                        "E2", "--days", "1"], capture_output=True, text=True, timeout=300, stdin=subprocess.DEVNULL,
                       env=H.environment(root / "archive", root / "results"), cwd=ROOT)
    assert p.returncode == 4, p.stdout[-1500:] + p.stderr[-1500:]
    err = json.loads(p.stdout)["error"]
    assert err["code"] == "unavailable"
    fix = err["fix"]
    assert "pub-bid-dam, dam-lmp-grp, load-forecast-dam" in fix and "no pub-bid-dam, load-forecast-dam at all" in fix
    assert "chatlmp caiso import" in fix and "doctor" not in fix
    d = _data(root / "archive")
    assert "no pub-bid-dam, load-forecast-dam for 2026-10-01" in d.no_data_reason("hour_model", CW.D1)
