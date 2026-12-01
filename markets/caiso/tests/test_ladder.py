"""The exactness ladder on synthetic worlds with a known answer, through the package's entry and the generic op, and
the same rungs as scored tests on recorded days, which skip with the reason when no recorded data is present."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import date

import numpy as np
import pandas as pd
import pytest

from chatlmp_markets.backcast import E1Report
from chatlmp_markets.clearing import AreaSpec, Node, Offer, Problem, Row
from chatlmp_markets.clearing.curves import Curve
from chatlmp_markets.data import unread
from chatlmp_markets.model.dated import resolve

from pathlib import Path

from conftest import ROOT, sandbox_env
import caiso_world as CW
import synthetic_caiso as W

from chatlmp_caiso.backcast import clearing, ladder
from chatlmp_caiso.backcast.provider import CONSTRAINT_PRODUCT, CaisoData
from chatlmp_caiso.backcast.run import scoreboard
from chatlmp_caiso.market import MARKET, build_on
from chatlmp_caiso.rules import reader
from chatlmp_caiso.tables import table

CLI = Path(sys.executable).with_name("chatlmp")
ARCHIVE = os.environ.get("CHATLMP_CAISO_REAL_FILES", "").strip()
RECORDED = CaisoData(ARCHIVE) if ARCHIVE else None
RECORDED_DAYS = RECORDED.price_days() if RECORDED is not None else []
NO_RECORDED = ("no real CAISO files: $CHATLMP_CAISO_REAL_FILES names no folder of your own OASIS downloads "
               "(nothing is fetched here)")


@pytest.fixture
def world_e0(tmp_path):
    w = W.energy_world()
    W.write_prices(tmp_path, w)
    W.write_constraints(tmp_path, w)
    return tmp_path, w


def _data(root, **kw):
    return CaisoData(root, results=root / "results", **kw)


# ---- E0 and E1, synthetic -----------------------------------------------------------------------------------------
def test_e0_runs_from_oasis_files_to_a_scoreboard(world_e0):
    root, world = world_e0
    d = _data(root, weights=lambda day: {"TH_SYN_GEN": W.HUB_WEIGHTS})
    rep = scoreboard(d, "E0", days=1)
    assert rep.days == (W.DAY,) and rep.ok, rep.hard.reasons
    assert rep.hard.stat("E0", "identity", stat="max") <= 2e-5
    # the known answer: components add up to the cent everywhere, one MEC per BAA-interval, the hub recomputes
    assert rep.hard.stat("E0", "identity", stat="median") == pytest.approx(0, abs=1e-9)
    assert rep.report_only.stat("E0", "energy", stat="max") == pytest.approx(0, abs=1e-5)
    assert rep.report_only.stat("E0", "aggregate:TH_SYN_GEN", stat="max") <= 0.01
    frame, found = unread(d.prices(W.DAY, "dam_lmp"))
    assert set(frame.area) == {"CISO", "PACW", "PACE"} and not (frame.location == "AZPS_SYN_1").any()  # WEIM-only: $0, dropped
    assert frame.groupby(["area", "interval_end"])["LMP_ENE_PRC"].nunique().max() == 1
    assert any("WEIM-only" in m for m in found) and any("WEIM-only" in m for m in rep.issues)
    assert frame[frame.location == "PACE_SYN_1"].area.eq("PACE").all()


def test_e0_flags_a_broken_identity_and_a_weim_price(tmp_path):
    w = W.energy_world()
    bad = dict(w["comps"][("ALDER_1_N001", 3)], LMP=99.0)
    comps = {**w["comps"], ("ALDER_1_N001", 3): bad, ("AZPS_SYN_1", 3): {"MCE": 5.0, "MCC": 0.0, "MCL": 0.0, "MGHG": 0.0, "LMP": 5.0}}
    W.write_prices(tmp_path, {**w, "comps": comps})
    d = _data(tmp_path)
    rep = scoreboard(d, "E0", days=1)
    assert not rep.ok and "identity" in " ".join(rep.hard.reasons)
    assert any("AZPS" in m and "nonzero" in m for m in unread(d.prices(W.DAY))[1])


def test_e0_fails_a_node_hour_posted_twice(world_e0):
    """The stricter E0: a repeated location-interval is a failure with its reason, never scored as if it were one row."""
    root, _ = world_e0

    class Twice(CaisoData):
        def prices(self, day, source=None):
            f = unread(super().prices(day, source))[0]
            return pd.concat([f, f.iloc[:1]], ignore_index=True)

    rep = scoreboard(Twice(root, results=root / "results"), "E0", days=1)
    assert not rep.ok and "duplicates" in " ".join(rep.reasons), rep.reasons
    assert rep.hard.ok  # the identity bar alone passes: only the day's own check saw it


def test_e0_fails_a_constraint_posted_twice(world_e0):
    root, _ = world_e0

    class Twice(CaisoData):
        def constraints(self, day):
            c = unread(super().constraints(day))[0]
            return pd.concat([c, c.iloc[:1]], ignore_index=True)

    rep = scoreboard(Twice(root, results=root / "results"), "E0", days=1)
    assert not rep.ok and "posted more than once" in " ".join(rep.reasons), rep.reasons


def test_a_real_time_source_is_report_only_and_has_no_constraints_read(tmp_path):
    day = date(2026, 3, 8)  # the day of the real-time fixture
    CW._zip(tmp_path, "rtd-lmp-apnodes", day, "PRC_INTVL_LMP")
    d = _data(tmp_path)
    assert d.price_days("rtd_lmp") == [day] and d.price_days() == []
    rep = scoreboard(d, "E0", days=1, source="rtd_lmp")
    assert rep.days == (day,) and rep.ok and rep.hard.bars == [], rep.reasons
    assert rep.report_only.stat("E0", "identity", stat="max") is not None  # measured and shown, gating nothing
    e1 = scoreboard(d, "E1", days=1, source="rtd_lmp")
    assert e1.without_data == ((day, "binding constraints are read for dam_lmp only, not rtd_lmp"),)


def test_a_window_with_nothing_to_score_is_not_ok(tmp_path):
    rep = scoreboard(_data(tmp_path), "E0", days=1)
    assert not rep.ok and "nothing scored" in " ".join(rep.reasons)


def test_e1_recovers_the_known_shift_and_loss_factors(world_e0):
    root, _ = world_e0
    rep = scoreboard(_data(root), "E1", days=1)
    assert rep.days == (W.DAY,)
    e1: E1Report = rep.e1[0]
    assert e1.intervals == 24 and e1.constraints == 2
    assert e1.congestion["median"] <= 1e-4 and e1.loss["median"] <= 1e-4  # below the target; exact up to rounding
    sf = e1.shift_factors().set_index(["location", "constraint"])["sf"]
    for n in W.CISO_NODES + W.PACW_NODES:
        for k, true in zip((W.K1, W.K2), W.SF[n]):
            assert sf[(n, k)] == pytest.approx(true, abs=1e-3), (n, k)
    assert rep.report_only.stat("E1", "congestion_heldout") <= 0.01
    # no hidden constraint here: the visibility report flags nothing
    assert all(not g.flagged for g in rep.visibility)


def test_e1_flags_the_visibility_gap_at_an_edam_baa(tmp_path):
    w = W.energy_world(hidden_at_pace=3.0)  # congestion at PACE no published constraint explains
    W.write_prices(tmp_path, w)
    W.write_constraints(tmp_path, w)
    rep = scoreboard(_data(tmp_path), "E1", days=1)
    flagged = {g.area for g in rep.visibility if g.flagged}
    assert flagged == {"PACE"}, rep.visibility
    pace = next(g for g in rep.visibility if g.area == "PACE")
    assert "H14" in pace.why and pace.p99 > 1.0


# ---- the op -------------------------------------------------------------------------------------------------------
def _op(root, *args) -> dict:
    env = sandbox_env(CHATLMP_PLUGINS="chatlmp_markets.plugin,chatlmp_caiso.plugin",
                      CHATLMP_CAISO_FILES=str(root), CHATLMP_CAISO_BACKCAST=str(root / "results"))
    out = subprocess.run([str(CLI), *args], capture_output=True, text=True, env=env, cwd=ROOT, timeout=240)
    if out.returncode != 0:
        pytest.fail(f"{args}: {out.stdout[-800:]}\n{out.stderr[-800:]}")
    d = json.loads(out.stdout)
    return d.get("result", d) if isinstance(d.get("result"), dict) else d


@pytest.mark.parametrize("rung", ["E0", "E1"])
def test_markets_backcast_runs_e0_and_e1_end_to_end(world_e0, rung):
    root, _ = world_e0
    out = _op(root, "markets", "backcast", "--market", "caiso", "--rung", rung, "--days", "5")
    assert out["days"] == [W.DAY.isoformat()] and not out["days_without_data"]
    metrics = {r["metric"] for r in out["scores"]}
    assert ("identity" if rung == "E0" else "congestion_heldout") in metrics
    if rung == "E0":
        assert out["ok"] and [b["metric"] for b in out["bars"]] == ["identity"]


def test_doctor_lists_the_market_and_the_ops_see_its_data(world_e0):
    root, _ = world_e0
    out = _op(root, "markets", "list")
    caiso = next(m for m in out["markets"] if m["id"] == "caiso")
    assert caiso["has"]["prices"] and caiso["has"]["constraints"] and caiso["has"]["backcast"]


def test_a_day_with_no_files_is_no_data_not_an_error(tmp_path):
    d = _data(tmp_path)
    assert d.price_days() == [] and d.prices(W.DAY) is None and d.constraints(W.DAY) is None
    assert scoreboard(d, "E0", days=3).days == ()


# ---- the recorded days ---------------------------------------------------------------------------------------------
@pytest.mark.parametrize("rung", ["E0", "E1"])
def test_recorded_days_meet_the_hard_bars(rung):
    if not RECORDED_DAYS:
        pytest.skip(NO_RECORDED)
    if rung == "E1" and not [d for d in RECORDED_DAYS if RECORDED.files(CONSTRAINT_PRODUCT, d)]:
        pytest.skip(f"no {CONSTRAINT_PRODUCT} file recorded")
    rep = scoreboard(RECORDED, rung, days=30)
    assert rep.days, f"no recorded day had what {rung} needs: {rep.without_data}"
    # E0's own checks must pass too; E1 has no hard bar yet, and its residual is report-only
    assert rep.hard.ok if rung == "E1" else rep.ok, rep.reasons


def test_recorded_days_score_e2():
    if RECORDED is None or not RECORDED.hour_model().days():
        pytest.skip(NO_RECORDED + "; E2 also needs pub-bid-dam, load-forecast-dam and dam-lmp-grp on the same day")
    rep = scoreboard(RECORDED, "E2", days=1)
    assert rep.days and rep.hard.table is not None


# ---- E2, synthetic ------------------------------------------------------------------------------------------------
@pytest.fixture
def world_e2(tmp_path):
    w = W.market_world()
    W.write_market(tmp_path, w)
    return tmp_path, w


def _e2_rows(root, variant="inferred", **kw):
    d = _data(root, **kw)
    model = d.hour_model()
    return d, model, model.run_hours(variant, W.DAY, list(model.hours(W.DAY)))


def test_the_fall_back_day_runs_with_he25_on_the_clock(tmp_path):
    day = date(2026, 11, 1)  # 25 hours: HE25 is the repeated 01:00, the third hour
    w = W.market_world(day=day, scarcity=False)
    W.write_market(tmp_path, w)
    d = _data(tmp_path)
    model = d.hour_model()
    assert model.hours(day)[:3] == [1, 2, 25]
    rows = model.run_hours("inferred", day, list(model.hours(day)))
    assert len(rows) == 25
    assert all(r["lam:CISO"] == pytest.approx(w["hours"][r["hour"]]["lam"], abs=1e-6) for r in rows)
    e = W.energy_world(day=day)
    W.write_prices(tmp_path / "e0", e)
    d0 = _data(tmp_path / "e0")
    rep = scoreboard(d0, "E0", days=1)
    assert rep.ok, rep.hard.reasons
    assert unread(d0.prices(day, "dam_lmp"))[0].interval_end.nunique() == 25


def test_e2_recovers_the_known_mec_in_every_hour(world_e2):
    root, w = world_e2
    d, model, rows = _e2_rows(root)
    assert {r["supply_mode"] for r in rows} == {"aggregate"} and {r["commitment_status"] for r in rows} == {"Optimal"}
    for r in rows:
        truth = w["hours"][r["hour"]]["lam"]
        for a in W.BAAS:
            assert r[f"lam:{a}"] == pytest.approx(truth, abs=1e-6), (r["hour"], a)
            assert r[f"pub_lam:{a}"] == pytest.approx(truth, abs=1e-6)
        assert r[f"generation:pool"] == pytest.approx(min(w["hours"][r["hour"]]["total"], 1400.0), abs=1e-3)
    # the published aggregates, by hour class
    classes = {r["hour"]: r["hour_class"] for r in rows}
    assert classes[W.SCARCE_HE] == "scarcity" and classes[3] == "uncongested"


def test_e2_prices_scarcity_at_the_pricing_parameter_not_the_scheduling_penalty(world_e2):
    root, _ = world_e2
    d, model, rows = _e2_rows(root)
    scarce = next(r for r in rows if r["hour"] == W.SCARCE_HE)
    assert scarce["lam:CISO"] == pytest.approx(1000.0) and scarce["pub_lam:CISO"] == pytest.approx(1000.0)
    assert scarce["lam:CISO"] != pytest.approx(4900.0)
    # the regime is the two-run chain's, not a price cap written into the hour
    assert reader(W.DAY).number("penalty.ifm.energy_balance.scheduling.cap1000") == 4900


def test_e2_inference_beats_the_all_on_control_or_matches_it(world_e2):
    root, w = world_e2
    d, model, inferred = _e2_rows(root)
    _, _, control = _e2_rows(root, "all_on")
    err = lambda rows: np.mean([abs(r["lam:CISO"] - r["pub_lam:CISO"]) for r in rows])  # noqa: E731
    assert err(inferred) <= err(control) + 1e-9


def test_e2_spreads_masked_offers_by_public_fleet_shares_only(tmp_path):
    w = W.market_world()
    W.write_market(tmp_path, w)
    d = _data(tmp_path, fleet=W.fleet_rows())
    model = d.hour_model()
    stack = model.source.masked(W.DAY)
    assert all(o.area is None for o in stack.offers)  # never attributed: PUB_BID publishes no BAA
    rows = model.run_hours("inferred", W.DAY, list(model.hours(W.DAY)))
    assert {r["supply_mode"] for r in rows} == {"placed"}
    assert all(r["lam:PACE"] == pytest.approx(r["lam:CISO"], abs=1e-6) for r in rows if r["hour"] != W.SCARCE_HE)
    frag = model.source.placement(W.DAY).shares
    assert frag["CISO"] == pytest.approx(0.5) and frag["PGE"] == pytest.approx(1 / 6)
    hour3 = next(r for r in rows if r["hour"] == 3)
    assert hour3["generation:CISO"] > 0 and hour3["generation:PACE"] > 0


def test_e2_clears_masked_reserves_and_scores_the_published_as_price(tmp_path):
    w = W.market_world(scarcity=False)
    W.write_market(tmp_path, w)
    W.write_reserves(tmp_path, w)
    d = _data(tmp_path, fleet=W.fleet_rows())
    model = d.hour_model()
    # the control keeps every offer on, so the reserve offers are there to clear; the inferred variant (no reserve
    # target is fitted yet) may leave their resource off, and then the hour has no reserve supply
    rows = model.run_hours("all_on", W.DAY, list(model.hours(W.DAY)))
    assert rows[0]["commitment_status"] == ""
    for r in rows:
        assert r["mcp:reg_up@CISO"] == pytest.approx(W.RES_PRICE["RU"], abs=1e-3), r["hour"]
        assert r["pub_mcp:spin@CISO"] == pytest.approx(W.RES_PRICE["SR"], abs=1e-6)
        assert r["mcp:spin@CISO"] == pytest.approx(r["pub_mcp:spin@CISO"], abs=1e-3)
    assert model.source.aggregates(W.DAY)["generation"].notna().all()


def test_markets_backcast_runs_e2_end_to_end_and_scores_the_aggregates(world_e2):
    root, w = world_e2
    out = _op(root, "markets", "backcast", "--market", "caiso", "--rung", "E2", "--days", "1", "--limit", "500")
    assert out["days"] == [W.DAY.isoformat()]
    by = {(r["metric"], r["hour_class"]): r for r in out["scores"]}
    assert by[("lambda:CISO", "uncongested")]["median"] == pytest.approx(0.0, abs=1e-6)
    assert by[("lambda:CISO", "scarcity")]["max"] == pytest.approx(0.0, abs=1e-6)
    # generation is what the inference was fitted to: scored as the fit, under its fitted: name
    assert by[("fitted:generation:pool", "uncongested")]["median"] == pytest.approx(0.0, abs=1e-3)
    assert ("generation:pool", "uncongested") not in by
    assert out["ok"] is None and out["notes"][0].startswith("not checked")  # no hard E2 bar yet: never a pass
    # a second run reads the stamped store
    again = _op(root, "markets", "backcast", "--market", "caiso", "--rung", "E2", "--days", "1", "--stored")
    assert again["days"] == [W.DAY.isoformat()]


def test_e2_is_reported_only_when_the_bars_are_inferred(world_e2):
    root, _ = world_e2
    rep = scoreboard(_data(root), "E2", days=1)
    assert rep.hard.bars == [] and rep.report_only.bars  # the "a few dollars" bar is stated, not gating
    assert rep.report_only.stat("E2", "lambda:CISO", "uncongested") == pytest.approx(0.0, abs=1e-6)


# ---- the two runs on the shared core -------------------------------------------------------------------------------
def test_ifm_scheduling_relaxes_at_the_penalty_and_prices_at_the_parameter():
    """A CAISO-shaped toy: a must-take generator pushes 150 MW over a 100 MW line. The scheduling run relaxes the line
    at $5,000; the pricing run keeps the slack and prices the line at the $1,000 parameter."""
    m = resolve(build_on(W.DAY), table(), W.DAY)
    p = Problem()
    p.add_area(AreaSpec("CISO", 0.0, 4900.0, -150.0))
    p.add_node(Node("a", "CISO", load=0.0))
    p.add_node(Node("b", "CISO", load=200.0))
    p.add_offer(Offer("must_take", "a", Curve(((300.0, 30.0),), "block"), min_mw=150.0, max_mw=300.0))
    p.add_offer(Offer("g", "b", Curve(((300.0, 60.0),), "block"), max_mw=300.0))
    p.add_row(Row("line", {"a": 1.0, "b": 0.0}, 100.0, cls="transmission_branch_corridor_nomogram"))
    res = clearing.chain(m, "ifm", W.DAY).solve(p)
    assert res.ok
    sched, price = res["ifm.scheduling"], res["ifm.pricing"]
    assert sched.dispatch["must_take"] == pytest.approx(150.0) and sched.mu["line"] == pytest.approx(5000.0)
    assert sched.dispatch["g"] == pytest.approx(50.0)  # the scheduling penalty
    assert price.mu["line"] == pytest.approx(1000.0)  # the pricing parameter: the published shadow price
    assert any(v for (kind, rid), v in price.penalty_priced.items() if rid == "line")


def test_a_bid_above_the_soft_cap_switches_to_the_hard_regime():
    m = resolve(build_on(W.DAY), table(), W.DAY)
    p = Problem()
    p.add_area(AreaSpec("CISO", 0.0, 4900.0, -150.0))
    p.add_node(Node("a", "CISO", load=120.0))
    p.add_offer(Offer("low", "a", Curve(((100.0, 30.0),), "block"), max_mw=100.0))
    p.add_offer(Offer("dear", "a", Curve(((100.0, 1500.0),), "block"), max_mw=100.0))
    res = clearing.chain(m, "ifm", W.DAY).solve(p)
    assert res.notes["ifm.pricing"]["regime"] == "hard" and res["ifm.pricing"].lam["CISO"] == pytest.approx(1500.0)


def test_every_pass_and_run_resolves_on_the_core():
    m = resolve(build_on(W.DAY), table(), W.DAY)
    for process in ("da", "ruc", "hasp", "fmm", "rtd"):
        g = clearing.graph(m, process, W.DAY)
        assert g.setter == m.price_setter(process).id
    assert clearing.graph(m, "hasp", W.DAY).passes["hasp"].carry_da == ("ifm", "ruc")


# ---- the ladder config ----------------------------------------------------------------------------------------------
def test_the_ladder_says_which_bars_are_hard():
    r = reader()
    specs = ladder.bar_specs(r)
    assert {b.rung for b in specs if b.hard} == {"E0"} and {b.metric for b in specs if b.hard} == {"identity"}
    assert {b.rung for b in specs if not b.hard} == {"E0", "E1", "E2"}
    assert all(b.status in ("verified", "inferred") and b.evidence for b in specs)
    assert ladder.FLAGGED == ()  # no window has been measured
    assert MARKET.ladder[2].config["classifier"]["base"] == "PT"
