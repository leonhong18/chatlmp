"""PJM's back-cast ladder on a synthetic world with a known answer (`fixtures/backcast_world.py`, in PJM's file formats):
E0 and E1 from files to a scoreboard, E2 with composite offers and inferred commitment, the runs and passes on the
clearing core, and the same rungs through the shared op as a process. Rungs on recorded data skip with the reason when
`$CHATLMP_PJM_ARCHIVE` is unset (they run the real days and assert the hard bars when it is set). Nothing reaches a
host: the world is written into a temporary folder, and no real PJM file is committed.
"""
from __future__ import annotations

import json
import math
import shutil
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent / "fixtures"))

import backcast_world as world  # noqa: E402
from chatlmp_markets.clearing import Curve  # noqa: E402
from chatlmp_markets.clearing.constraints import Row  # noqa: E402
from chatlmp_markets.clearing.passes import Demand  # noqa: E402
from chatlmp_markets.clearing.problem import AreaSpec, Node, Offer, Problem  # noqa: E402
from chatlmp_markets.clearing.curves import ThreePart  # noqa: E402

from chatlmp_pjm import market as pm  # noqa: E402
from chatlmp_pjm.backcast import ladder, runner  # noqa: E402
from chatlmp_pjm.backcast.e2 import PjmE2Model, PjmE2Source  # noqa: E402
from chatlmp_pjm.backcast.provider import ARCHIVE_ENV, RESULTS_ENV, PjmData  # noqa: E402
from chatlmp_pjm.backcast.runs import pass_graph  # noqa: E402
from chatlmp_pjm.rules import fast_start as fs_rule  # noqa: E402

from conftest import PLUGINS, sandbox_env  # noqa: E402


@pytest.fixture(scope="module")
def plain(tmp_path_factory):
    root = tmp_path_factory.mktemp("pjm_world")
    return root, world.write(root)


@pytest.fixture(scope="module")
def data(plain):
    return PjmData(plain[0])


@pytest.fixture(scope="module")
def truth(plain):
    return plain[1]


# ---- E0 and E1 -------------------------------------------------------------------------------------------------------
def test_e0_is_exact_on_the_synthetic_world_and_recomputes_every_aggregate(data):
    rep = runner.rung("E0", world.DAYS, data=data)
    assert rep.without == [] and len(rep.reports) == len(world.DAYS)
    for r in rep.reports.values():
        assert r.ok, r.reasons
        assert {x.id for x in r.aggregates} == {"hub.ALPHA", "hub.BRAVO", "zone.AECO", "interface.MISO"}
    assert rep.frame.error.abs().max() <= 0.01 + 1e-9
    assert {f for f in rep.frame.metric} >= {"identity", "energy", "aggregate:hub.ALPHA", "aggregate:zone.AECO"}
    # E0's own checks ran and passed; no PJM bar is hard, so the scoreboard alone checks nothing (interface v3: None)
    assert rep.ok is True and rep.reasons == [] and rep.scoreboard.ok is None and rep.targets.ok is True


def test_e1_identifies_shift_factors_and_loss_sensitivities(data, truth):
    rep = runner.rung("E1", world.DAYS, data=data)
    assert rep.without == []
    for day, r in rep.reports.items():
        assert r.ok, r.reasons
        sf = r.shift_factors()
        got = {(row.location, row.constraint): row.sf for row in sf.itertuples()}
        for i, (pid, *_) in enumerate(world.PNODES):
            for k, (mon, con) in enumerate(world.CONSTRAINTS):
                assert got[(str(pid), f"{mon} | {con}")] == pytest.approx(truth.sf[i, k], abs=0.01)
        ell = dict(zip(r.losses.locations, r.losses.ell))
        for i, (pid, *_) in enumerate(world.PNODES):
            assert ell[str(pid)] == pytest.approx(truth.loss[i], abs=0.003)
    assert rep.frame[rep.frame.metric == "congestion_heldout"].error.abs().max() < 0.02
    # E1's congestion check had held-out congestion to test and passed; the scoreboard has no hard bar (None)
    assert rep.ok is True and rep.scoreboard.ok is None and rep.targets.ok is True


def test_e0_and_e1_run_on_a_real_time_source(data):
    day = world.DAYS[0]
    e0 = runner.rung("E0", [day], data=data, source="rt_fivemin_hrl_lmps")
    e1 = runner.rung("E1", [day], data=data, source="rt_fivemin_hrl_lmps")
    assert e0.reports[day].ok and e1.reports[day].ok, (e0.reports[day].reasons, e1.reports[day].reasons)
    assert not e1.without


def test_hourly_real_time_prices_are_not_read_against_five_minute_constraints(data):
    day = world.DAYS[0]
    assert runner.rung("E0", [day], data=data, source="rt_hrl_lmps").reports[day].ok
    e1 = runner.rung("E1", [day], data=data, source="rt_hrl_lmps")
    assert not e1.reports and "no binding constraints" in e1.without[0][1]
    assert any("every 5 minutes and rt_hrl_lmps every 60" in i for i in e1.issues), e1.issues


def test_a_day_without_prices_is_reported_with_the_reason(data):
    rep = runner.rung("E0", [date(2026, 2, 2)], data=data)
    assert rep.days == [] and "no da_hrl_lmps rows" in rep.without[0][1]


# ---- E2: composite offers, commitment, masked supply -------------------------------------------------------------------
def _model(data, truth, **kw):
    return PjmE2Model(PjmE2Source(data), given=truth.on, **kw)


def test_e2_with_the_true_commitment_reproduces_the_hand_cleared_prices(data, truth, monkeypatch, tmp_path):
    monkeypatch.setenv(RESULTS_ENV, str(tmp_path))
    model = _model(data, truth)
    for day in world.DAYS:
        rows = model.run_hours("given", day, model.hours(day))
        for r in rows:
            h = int(r["hour"])
            assert r["solve_status"] == "Optimal"
            assert r["lam:PJM"] == pytest.approx(truth.smp[(day, h)], abs=1e-6), f"{day} HE{h} pricing"
            assert r["lam_dispatch:PJM"] == pytest.approx(truth.dispatch_smp[(day, h)], abs=1e-6), f"{day} HE{h} dispatch"
    # the composite offer sets the pricing-run price in the evening; the dispatch run prices the increment
    composites = [v for (d, h), v in truth.smp.items() if v in (145.0, 150.0)]
    assert composites
    assert truth.dispatch_smp[(world.DAYS[0], 17)] == 70.0 and truth.smp[(world.DAYS[0], 17)] == 145.0


def test_e2_inferred_commitment_scores_near_the_truth_by_hour_class(data, truth, tmp_path, monkeypatch):
    monkeypatch.setenv(RESULTS_ENV, str(tmp_path))
    rep = runner.rung("E2", world.DAYS, data=PjmData(data.root()), force=True)
    assert rep.without == []
    rows = rep.reports
    assert (rows["solve_status"] == "Optimal").all() and set(rows["commitment_status"]) == {"Optimal"}
    lam = rep.frame[rep.frame.metric == "lambda:PJM"]
    assert set(lam.hour_class) == {"uncongested", "normal", "peak", "scarcity"}
    assert lam.error.abs().max() == pytest.approx(0.0, abs=1e-6)  # every hour matches the hand-cleared price
    # E2 has no hard bar for PJM: not checked (None), never a pass (interface v3)
    assert rep.ok is None and rep.reasons == [] and rep.scoreboard.ok is None
    targets = {b.bar.metric: b for b in rep.targets.bars}
    assert targets["lambda:PJM"].ok  # the report-only target, on synthetic hours
    # generation:PJM and the cleared synchronized reserve echo inputs of the plate (published generation is the cleared
    # demand; free headroom fills the requirement), so they are not scored at all
    assert not rep.frame.metric.str.contains("generation:|reserves:", regex=True).any()
    assert (rows["generation:PJM"] - rows["pub:generation:PJM"]).abs().max() <= 1e-6  # the stored columns stay


def test_e2_all_on_control_differs_from_the_inferred_run(data, tmp_path, monkeypatch):
    monkeypatch.setenv(RESULTS_ENV, str(tmp_path))
    inferred = runner.rung("E2", world.DAYS, data=PjmData(data.root()), variant="inferred", force=True).reports
    control = runner.rung("E2", world.DAYS, data=PjmData(data.root()), variant="all_on", force=True).reports
    assert (inferred["lam:PJM"].to_numpy() != control["lam:PJM"].to_numpy()).any()


def test_masked_codes_are_opaque_relabelling_changes_nothing(tmp_path, monkeypatch):
    a, b = tmp_path / "a", tmp_path / "b"
    world.write(a, prefix="M2")
    world.write(b, prefix="ZZ")
    monkeypatch.setenv(RESULTS_ENV, str(tmp_path / "res"))
    day = world.DAYS[0]
    ma, mb = PjmE2Model(PjmE2Source(PjmData(a))), PjmE2Model(PjmE2Source(PjmData(b)))
    la = [r["lam:PJM"] for r in ma.run_hours("inferred", day, ma.hours(day))]
    lb = [r["lam:PJM"] for r in mb.run_hours("inferred", day, mb.hours(day))]
    assert la == pytest.approx(lb, abs=1e-6)
    stack = PjmE2Source(PjmData(a)).masked(day)
    assert all(o.area is None for o in stack.offers)  # no location, by construction


def test_e2_runs_on_a_daylight_saving_day(tmp_path, monkeypatch):
    fall = date(2025, 11, 2)
    tr = world.write(tmp_path / "w", days=(fall,))
    monkeypatch.setenv(RESULTS_ENV, str(tmp_path / "res"))
    d = PjmData(tmp_path / "w")
    model = PjmE2Model(PjmE2Source(d), given=tr.on)
    assert model.hours(fall) == list(range(1, 26))
    rows = model.run_hours("given", fall, model.hours(fall))
    assert len(rows) == 25
    assert all(r["lam:PJM"] == pytest.approx(tr.smp[(fall, int(r["hour"]))], abs=1e-6) for r in rows)
    assert runner.rung("E0", [fall], data=d).reports[fall].ok


def test_flagged_windows_never_enter_a_bar(data, truth, monkeypatch, tmp_path):
    monkeypatch.setenv(RESULTS_ENV, str(tmp_path))
    monkeypatch.setattr(ladder, "FLAGGED", (("2026-08-04", "2026-08-04", "synthetic window"),))
    model = PjmE2Model(PjmE2Source(data))
    assert {r["hour_class"] for r in model.run_hours("inferred", world.DAYS[0], model.hours(world.DAYS[0]))} == {"flagged"}


# ---- runs and passes on the clearing core --------------------------------------------------------------------------------
def _plate(status="free"):
    p = Problem()
    p.add_area(AreaSpec("PJM"))
    p.add_node(Node("PJM", "PJM"))
    p.add_node(Node("b", "PJM"))
    p.add_offer(Offer("g1", "PJM", curve=Curve.blocks([(100, 20.0)]), max_mw=100, three_part=ThreePart(0, 0, 0, status=status)))
    p.add_offer(Offer("g2", "b", curve=Curve.blocks([(100, 60.0)]), max_mw=100, three_part=ThreePart(0, 0, 0, status=status)))
    return p


def test_the_day_ahead_runs_carry_the_dispatch_and_pricing_penalty_pair():
    m = pm.on_day(world.DAYS[0])
    p = _plate()
    # 150 MW at bus b; only g2 (100 MW) can reach it across the constraint, which is violated by 50 MW and priced
    p.add_row(Row("line", {"b": -1.0}, 40.0, cls="internal"))
    graph = pass_graph(m, "da", world.DAYS[0])
    res = graph.backcast(p, {"bids": Demand(fixed={"PJM": 0.0, "b": 150.0})}, {"g1": 1, "g2": 1}, provenance="fixed")
    assert res.ok, res[res.setter].status
    dispatch, pricing = res.result["da_spd"], res.result["da_pricing"]
    assert dispatch.mu["line"] == pytest.approx(30000.0) and pricing.mu["line"] == pytest.approx(2000.0)
    assert res.prices()["b"]["lmp"] == pytest.approx(pricing.lam["PJM"] + 2000.0)


def test_runs_and_passes_of_the_market_all_build_on_the_clearing_core():
    day = world.DAYS[0]
    m = pm.on_day(day)
    da = pass_graph(m, "da", day)
    rt = pass_graph(m, "rt", day)
    p = _plate()
    demand = Demand(fixed={"PJM": 120.0})
    gr = da.solve(p, {"bids": demand, "forecast_avg": demand})
    assert gr.ok and gr.setter == "da_market" and gr["rac"].commitments["g1"] == 1
    assert "not_modelled" in gr.result.notes["da_rsc"]
    # real-time: IT SCED honours the day-ahead commitment through Pass.carry_da
    prior = {"da_market": {"g1": 1, "g2": 0}, "rac": {"g1": 1, "g2": 0}, "intraday_rac": {"g1": 1, "g2": 0}}
    out = rt.solve(p, {"forecast_avg": demand}, prior=prior)
    assert out.ok and out["it_sced"].commitments["g1"] == 1
    assert out.setter == "rt_sced"


def test_composite_offer_day_ahead_and_real_time():
    day = world.DAYS[0]
    # M11 §2.7.1: 15 + 100 / (10 MW x 30 min rounded run time) + 50 / 10 = $40 in real time, $30 day ahead (one hour)
    assert fs_rule.composite_offer(None, day, 15, 100, 50, 10, 26 / 60) == pytest.approx(40.0)
    assert fs_rule.da_composite_offer(None, day, 15, 100, 50, 10) == pytest.approx(30.0)
    assert world.composite(world.UNITS[5]) == pytest.approx(145.0)
    # PJM's own rule and the fixture's truth agree on what E2's pricing run produced
    assert fs_rule.da_composite_offer(None, day, 70, 7200, 1800, 120) == pytest.approx(145.0)


# ---- the ladder config -----------------------------------------------------------------------------------------------
def test_every_pjm_target_is_inferred_so_no_bar_is_hard_yet():
    assert {t.status for t in ladder.TARGETS} == {"inferred"}
    for rung in pm.MARKET.ladder:
        assert not rung.config.get("bars")
        if rung.id != "E3":
            assert "report-only" in rung.bar
    assert ladder.report_bars("E2")[0].classes == ("uncongested",)


def test_a_measured_target_turns_into_a_hard_bar(monkeypatch):
    from dataclasses import replace

    measured = replace(ladder.TARGETS[0], status="verified")
    monkeypatch.setattr(ladder, "TARGETS", (measured,) + ladder.TARGETS[1:])
    assert "identity" in ladder.hard_bars("E0")
    assert not ladder.report_bars("E0") or "identity" not in {b.metric for b in ladder.report_bars("E0")}


# ---- through the shared op, as a process ------------------------------------------------------------------------------
def _cli(env, *args):
    p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", *args], capture_output=True, text=True, env=env,
                       stdin=subprocess.DEVNULL, timeout=300)
    assert p.returncode == 0, (p.stdout[-2000:], p.stderr[-2000:])
    return json.loads(p.stdout)


@pytest.mark.parametrize("rung", ["E0", "E1", "E2"])
def test_each_rung_runs_through_markets_backcast(plain, tmp_path, rung):
    root, _ = plain
    env = sandbox_env(CHATLMP_PLUGINS=PLUGINS, **{ARCHIVE_ENV: str(root), RESULTS_ENV: str(tmp_path / "res")})
    doc = _cli(env, "markets", "backcast", "--market", "pjm", "--rung", rung, "--start", world.DAYS[0].isoformat(),
               "--days", str(len(world.DAYS)))
    res = doc.get("result", doc)
    # E0 and E1 have checks of their own, which pass; E2 has none and no PJM bar is hard, so it is not checked (None):
    # an agent is told so first, never that E2 passed (interface v3)
    assert res["rung"] == rung and res["ok"] is (None if rung == "E2" else True) and res["bars"] == []
    if rung == "E2":
        assert res["notes"][0].startswith("not checked") and "never a pass" in res["notes"][0]
    assert len(res["days"]) == len(world.DAYS) and not res["days_without_data"]
    assert res["scores"]


def _edited_demand(plain, tmp_path, edit):
    """A copy of the world whose `hrl_dmd_bids.csv` rows pass through `edit(rows)`, and the environment to run it in."""
    root = tmp_path / "w"
    shutil.copytree(plain[0], root)
    f = root / "hrl_dmd_bids.csv"
    head, *rows = f.read_text().splitlines()
    f.write_text("\n".join([head, *edit(rows)]) + "\n")
    return sandbox_env(CHATLMP_PLUGINS=PLUGINS, **{ARCHIVE_ENV: str(root), RESULTS_ENV: str(tmp_path / "res")})


def test_an_hour_with_no_demand_row_is_unpriced_and_the_others_still_score(plain, tmp_path):
    """An hour with no demand is never cleared as 0 MW: it is a missing-input hour (interface v3, the shared
    `E2Model._row`), named in one reason, and the other hours still score."""
    env = _edited_demand(plain, tmp_path, lambda rows: rows[1:])
    res = _cli(env, "markets", "backcast", "--market", "pjm", "--rung", "E2", "--start", world.DAYS[0].isoformat(), "--days", "1")
    assert res["ok"] is False and len(res["days"]) == 1 and res["scores"]
    assert any("1 of 24 hours have a missing input" in r and "demand:PJM" in r for r in res["reasons"]), res["reasons"]


def test_an_hour_that_does_not_solve_is_left_unpriced_rather_than_ending_the_day(plain, truth, tmp_path, monkeypatch):
    _edited_demand(plain, tmp_path, lambda rows: [rows[0].rsplit(",", 1)[0] + ",0.0", *rows[1:]])  # committed floors, 0 MW
    monkeypatch.setenv(RESULTS_ENV, str(tmp_path / "res"))
    model = PjmE2Model(PjmE2Source(PjmData(tmp_path / "w")), given=truth.on)
    day = world.DAYS[0]
    rows = model.run_hours("given", day, model.hours(day))
    assert rows[0]["solve_status"] != "Optimal" and math.isnan(rows[0]["lam:PJM"])
    assert all(r["solve_status"] == "Optimal" and math.isfinite(r["lam:PJM"]) for r in rows[1:])


def test_a_day_with_no_demand_at_all_is_a_day_without_inputs(plain, tmp_path):
    d = world.DAYS[0]
    ept = f"{d.month}/{d.day}/{d.year} "  # the feed's second column, the hour's beginning in EPT
    env = _edited_demand(plain, tmp_path, lambda rows: [r for r in rows if not r.split(",")[1].startswith(ept)])
    res = _cli(env, "markets", "backcast", "--market", "pjm", "--rung", "E2", "--start", world.DAYS[0].isoformat(), "--days", "1")
    assert res["days"] == [] and res["days_without_data"] and "no inputs" in res["days_without_data"][0]["reason"]


def test_markets_backcast_says_what_is_missing_without_data():
    env = sandbox_env(CHATLMP_PLUGINS=PLUGINS)
    env.pop(ARCHIVE_ENV, None)
    p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", "markets", "backcast", "--market", "pjm"],
                       capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL, timeout=120)
    assert p.returncode == 4, (p.stdout, p.stderr)
    assert "published prices" in p.stdout


# ---- on recorded days: skipped with the reason until data arrives -----------------------------------------------------------
RECORDED = PjmData()


def _recorded_days(need: str) -> list[date]:
    if RECORDED.root() is None:
        pytest.skip(f"no saved PJM data: ${ARCHIVE_ENV} is unset (download Data Miner 2 exports yourself and point it "
                    "at their folder, or file them with `chatlmp pjm import`)")
    days = list(RECORDED.price_days())[-5:]
    if not days:
        pytest.skip(f"${ARCHIVE_ENV} is set but holds no da_hrl_lmps files")
    if need == "E2" and RECORDED.hour_model() is None:
        pytest.skip(f"no hour model on the recorded folder ({need})")
    return days


@pytest.mark.parametrize("rung", ["E0", "E1", "E2"])
def test_recorded_day_scoreboard_against_the_hard_bars(rung):
    days = _recorded_days(rung)
    rep = runner.rung(rung, days, data=RECORDED)
    print(f"recorded {rung}:", rep.days, "without", rep.without)
    print("report-only targets:", [(b.bar.metric, b.bar.stat, b.value, b.ok) for b in rep.targets.bars])
    if not rep.days:
        pytest.skip(f"no recorded day in the window had what {rung} needs: {rep.without}")
    # three-valued (interface v3): no hard bar is None, which is not a failure; the bars it rests on are printed
    print("hard bars:", [(b.bar.metric, b.bar.stat, b.value, b.ok) for b in rep.scoreboard.bars])
    assert rep.scoreboard.ok is not False, rep.scoreboard.bars
