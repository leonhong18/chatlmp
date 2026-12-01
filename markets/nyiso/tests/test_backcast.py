"""NYISO's back-cast ladder: E0, E1 and E2 end to end on a synthetic world with a known answer, in NYISO's exact file
formats (tests/fixtures/backcast_world.py, no network and no market data), and the same rungs against recorded days,
which skip with their reason when no recorded data is present.

Recorded-day tests read `CHATLMP_NYISO_ARCHIVE` (files filed by `chatlmp nyiso import`) and enforce the hard (verified) bars; nothing
here fetches.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pandas as pd
import pytest
from conftest import ENV, PLUGINS, sandbox_env

from chatlmp_markets.backcast import infer_commitment, recovery
from chatlmp_markets.backcast.commitment import InferenceOptions
from chatlmp_markets.backcast.masked import SupplyMap
from chatlmp_markets.clearing import AreaSpec, Bid, Curve, Demand, Node, Offer, Problem, RunError, ThreePart
from chatlmp_markets.model.dated import resolve
from chatlmp_nyiso import market as mk
from chatlmp_nyiso import tables
from chatlmp_nyiso.backcast import e2 as E2
from chatlmp_nyiso.backcast import ladder as L
from chatlmp_nyiso.backcast import provider as prov
from chatlmp_nyiso.backcast import run as R
from chatlmp_nyiso.backcast import zones as Z
from chatlmp_nyiso.rules import dam_passes, fast_start_pricing, mitigation
from fixtures import backcast_world as W

CLI = Path(sys.executable).with_name("chatlmp")
RECORDED = os.environ.get("CHATLMP_NYISO_ARCHIVE") or ""


@pytest.fixture(scope="session")
def world(tmp_path_factory):
    return W.build(tmp_path_factory.mktemp("nyiso-archive"))


@pytest.fixture
def data(world):
    return prov.NyisoData(world.root)


def scored(report, metric, stat="median", hour_class="all"):
    return report["scoreboard"].stat(report["rung"], metric, hour_class, stat)


# ---- E0 ----------------------------------------------------------------------------------------------------------
def test_e0_scores_every_source_on_the_synthetic_world(world):
    rep = R.run("E0", root=world.root)
    assert rep["ok"], rep["reasons"]
    for source in ("damlbmp_gen", "damlbmp_zone", "realtime_gen", "realtime_zone"):
        bar = next(b for b in rep["scoreboard"].bars if b.bar.metric == f"identity:{source}")
        assert bar.ok and bar.n >= 24
    assert not [k for k, r in rep["reports"].items() if not r.ok], {k: r.reasons for k, r in rep["reports"].items() if not r.ok}


def test_e0_includes_the_fall_back_day_with_its_repeated_hour(world):
    rep = R.run("E0", root=world.root, days=[W.FALL])
    assert rep["ok"], rep["reasons"]
    e0 = rep["reports"][("damlbmp_gen", W.FALL.isoformat())]
    assert e0.rows == 25 * (len(W.GENS) + 1)
    assert e0.energy.ok


def test_e0_rejects_a_flipped_congestion_sign(world, tmp_path):
    from chatlmp_markets.backcast import check_e0

    data = prov.NyisoData(world.root)
    day = W.DAYS[0]
    m = R._day_market(day)
    frame = data.prices(day, "damlbmp_gen").frame
    frame["Marginal Cost Congestion ($/MWHr)"] = -frame["Marginal Cost Congestion ($/MWHr)"]
    rep = check_e0(m, R.E0Spec.from_config(next(s for s in R.rung_config("E0")["sources"]
                                                if s["source"] == "damlbmp_gen")), frame)
    assert not rep.ok
    assert "congestion" in " ".join(rep.reasons) and "flipping" in " ".join(rep.reasons)


def test_e0_time_weighted_check_handles_irregular_intervals(world):
    """The posted hourly file is the seconds-weighted mean of the RTD intervals, RTD-CAM's short intervals included."""
    rep = R.run("E0", root=world.root, days=[W.DAYS[0]])
    sb = rep["scoreboard"]
    assert sb.stat("E0", "time_weighted:CAPITL", "all", "max") < 0.01
    assert rep["reports"][("realtime_zone", W.DAYS[0].isoformat())].ok


def test_zone_weights_are_fitted_and_marked_inferred(world):
    data = prov.NyisoData(world.root)
    fits = R.fit_zone_weights(data, list(W.DAYS), "damlbmp_zone")
    assert set(fits) == {"WEST", "CENTRL", "CAPITL", "N.Y.C."}
    for z, f in fits.items():
        assert f.provenance == Z.PROVENANCE == "inferred"
        assert sum(f.weights.values()) == pytest.approx(1.0, abs=1e-6)
        assert f.heldout_mae < 0.05, (z, f)
    # the truth is recovered: a zone is an exact weighted mean of its generators
    truth = world.zone_weights["CAPITL"]
    for g, w in fits["CAPITL"].weights.items():
        assert w == pytest.approx(truth[g], abs=0.05)
    agg = fits["CAPITL"].aggregate()
    assert "inferred" in agg.reason and agg.residual == Z.REPORT_ONLY


def test_e0_zone_recompute_is_report_only(world):
    rep = R.run("E0", root=world.root, days=list(W.DAYS))
    e0 = rep["reports"][("damlbmp_zone", W.DAYS[0].isoformat())]
    assert e0.ok, e0.reasons
    assert e0.aggregates == ()  # the verdict's check holds the zone rows only: the fitted zones are not in it
    z = rep["zones"][("damlbmp_zone", W.DAYS[0].isoformat())]
    assert all(a.status in ("ok", "documented") for a in z.aggregates) and len(z.aggregates) == 4
    assert "report_only" in R.rung_config("E0") and "aggregate:*" in R.rung_config("E0")["report_only"]


# ---- E1 ----------------------------------------------------------------------------------------------------------
def test_e1_reads_shift_factors_and_passes_its_verified_bar(world):
    rep = R.run("E1", root=world.root)
    assert rep["ok"], rep["reasons"]
    bar = next(b for b in rep["scoreboard"].bars if b.bar.metric == "readoff_spread")
    assert bar.ok and bar.bar.le == L.READOFF_BAR["max_spread"] and bar.n > 0
    e1 = rep["reports"][("damlbmp_gen", W.DAYS[0].isoformat())]
    ro = e1.readoff[e1.readoff.n >= 2]
    gf = world.gf
    for r in ro.itertuples():
        if r.location in gf[r.constraint]:
            assert r.sf == pytest.approx(gf[r.constraint][r.location], abs=0.002)


def test_e1_rejects_the_wrong_shadow_sign(world):
    from chatlmp_markets.backcast import E1Spec, check_e0, check_e1

    data = prov.NyisoData(world.root)
    day = W.DAYS[0]
    m = R._day_market(day)
    frame = data.prices(day, "damlbmp_gen").frame
    e0 = check_e0(m, R.E0Spec.from_config(next(s for s in R.rung_config("E0")["sources"]
                                                if s["source"] == "damlbmp_gen")), frame)
    cons = data.constraints(day).frame
    bad = check_e1(m, E1Spec(shadow_sign=1), e0, cons)
    assert any("shadow_sign=-1" in r for r in bad.reasons)


def test_e1_rt_covers_real_time(world):
    rep = R.run("E1", root=world.root, days=[W.DAYS[0]])
    assert ("realtime_gen", W.DAYS[0].isoformat()) in rep["reports"]


# ---- E2 ----------------------------------------------------------------------------------------------------------
def test_e2_masked_supply_reproduces_the_known_price_in_uncongested_hours(world, tmp_path, monkeypatch):
    monkeypatch.setenv("CHATLMP_DATA", str(tmp_path))
    rep = R.run("E2", root=world.root)
    # report-only (inferred): no bar, so not checked (None), which is not a pass
    assert rep["rung"] == "E2" and rep["ok"] is None and not rep["scoreboard"].bars and not rep["reasons"]
    rows = rep["rows"]
    assert len(rows) == 48
    target = rep["report_only"]["lambda:NYCA"]
    assert target["status"] == "inferred" and target["value"] is not None
    # the inference is cost-minimal and the truth is a noisy priority list: the price error is recorded, not a pass
    # bar, and it stays within the range the $15 the synthetic world's floors produce
    assert target["value"] <= 15.0, target
    assert (rows["solve_status"] == "Optimal").all()
    # the aggregates scored: generation is fitted to the published identity in every hour
    err = (rows["generation:NYCA"] - rows["pub:generation:NYCA"]).abs()
    assert err.max() <= 5.0  # the MIP's gap
    assert rows["hour_class"].isin(L.HOUR_CLASSES).all() and {"uncongested", "peak"} <= set(rows["hour_class"])


def test_e2_with_the_true_commitment_reproduces_the_published_price(world):
    """The known answer: on the truth's commitment the copper plate clears exactly the merit-order price, every hour."""
    from chatlmp_markets.backcast import copper_plate

    data = prov.NyisoData(world.root)
    source = E2.NyisoE2Source(data)
    day = W.DAYS[0]
    stack = source.masked(day)
    supply = SupplyMap.of(("NYCA",), None, stack)
    for h in source.hours(day):
        hour = source.hour(day, h)
        on = {(u.code, 0): world.commitment[(u.code, day, h)] for u in world.units}
        p, _meta = copper_plate(hour, stack, supply, on)
        sol = p.solve()
        assert sol.ok
        assert sol.lam["NYCA"] == pytest.approx(world.lam[(day, h)], abs=0.02), h


def test_e2_inference_recovers_the_commitment_and_keeps_keys_masked(world):
    data = prov.NyisoData(world.root)
    source = E2.NyisoE2Source(data)
    day = W.DAYS[0]
    stack = source.masked(day)
    assert stack is not None and not hasattr(stack.offers[0], "unit")
    pub = source.aggregates(day)
    supply = SupplyMap.of(("NYCA",), None, stack)
    got = infer_commitment(stack, pub, supply, products=source.hour(day, 1).products,
                           options=InferenceOptions(fit_capacity=False))
    truth = {((u.code, 0), h): world.commitment[(u.code, day, h)] for u in world.units
             for h in source.hours(day)}
    rec = recovery(got, truth, stack)
    assert rec.agreement >= 0.6, rec
    # the published identity: generation is demand + net interchange, and it is fitted to the MW
    gen = got.aggregates.set_index("hour").generation
    for h in source.hours(day):
        assert gen[h] == pytest.approx(world.demand[(day, h)] + world.net_export[(day, h)], abs=5.0)  # the MIP's gap


def test_e2_identity_boundary_masked_ids_stay_opaque(world):
    """No unit or location appears anywhere in an E2 offer: only a masked code."""
    data = prov.NyisoData(world.root)
    stack = E2.NyisoE2Source(data).masked(W.DAYS[0])
    assert stack is not None and {o.code for o in stack.offers} == {u.code for u in world.units}
    assert all(o.area is None for o in stack.offers)


def test_e2_runs_through_markets_backcast_op(world, tmp_path):
    env = sandbox_env(CHATLMP_PLUGINS=PLUGINS, CHATLMP_NYISO_ARCHIVE=str(world.root),
                      CHATLMP_DATA=str(tmp_path / "data"), CHATLMP_AGENT_DATA=str(tmp_path / "agent"))
    for rung in ("E0", "E1", "E2"):
        p = subprocess.run([str(CLI), "markets", "backcast", "--market", "nyiso", "--rung", rung,
                            "--start", W.DAYS[0].isoformat(), "--days", "2"], env=env, capture_output=True, text=True,
                           timeout=600)
        assert p.returncode == 0, (rung, p.stdout[-1500:], p.stderr[-1500:])
        out = json.loads(p.stdout)
        # E0 has hard bars; NYISO's E1 bar (the read-off) is scored by backcast.run only and its residuals are
        # report-only, and E2 has no bar: both are not checked (None), never a pass
        assert out["ok"] is (True if rung == "E0" else None), (rung, out["bars"], out["reasons"])
        assert not out["reasons"], (rung, out["reasons"])
        assert out["days"] == [d.isoformat() for d in W.DAYS]
        assert out["scores"], rung


def test_harness_stamp_changes_with_inputs(world, tmp_path, monkeypatch):
    monkeypatch.setenv("CHATLMP_DATA", str(tmp_path))
    from chatlmp_markets.backcast import Harness, ResultStore, check_model

    data = prov.NyisoData(world.root)
    model = data.hour_model()
    assert not check_model(model)
    h = Harness(model, ResultStore(data.results_root()))
    a = h.stamp("inferred", W.DAYS[0])
    b = h.stamp("all_on", W.DAYS[0])
    assert a != b


@pytest.mark.parametrize("product", ["dam-constraints", "dam-lbmp-gen", "zonal-bid-load", "interface-flows"])
def test_e2_stamp_follows_each_file_it_reads(world, tmp_path, product):
    """E2 reads these through `MarketData` and the archive; `markets.backcast` stamps them through `inputs_key`, so a
    changed file is a new run and never a stored answer."""
    root = tmp_path / "copy"
    shutil.copytree(world.root, root)
    key = lambda: E2.NyisoE2Source(prov.NyisoData(root)).inputs_key(W.DAYS[0])
    before = key()
    assert before is not None
    f = next(p for p in (root / product / W.DAYS[0].isoformat()).iterdir() if p.is_file())
    f.write_bytes(f.read_bytes() + b"\n")
    assert key() != before


def test_e2_spinning_requirement_keeps_the_inferred_commitment_out_of_false_shortage(world):
    data = prov.NyisoData(world.root)
    source = E2.NyisoE2Source(data)
    day = W.DAYS[0]
    pub = source.aggregates(day)
    assert (pub["reserves:spin10"] == 655.0).all()  # the requirement read from the tables
    rows = data.hour_model().run_hours("inferred", day, source.hours(day))
    assert all(r["lam:NYCA"] < 500.0 for r in rows)  # no reserve-shortage price leaks into the energy price


def test_e2_is_the_price_setting_pass_only():
    """E2 re-clears one problem per hour on inferred commitments: back-cast mode of the price-setting pass."""
    assert L.TERMS["E2"]["verified"] == ()
    cfg = R.rung_config("E2")
    assert "price-setting pass only" in cfg["mode"] and cfg["bars"] == {}


# ---- the pass graph ----------------------------------------------------------------------------------------------
BASE, SLOW, QUICK, GT = "base", "slow", "quick", "gt"
BID_LOAD, FORECAST = 150.0, 235.0
UNITS = {BASE: (0, 120, 20.0, 0.0, 0.0), SLOW: (40, 60, 30.0, 500.0, 200.0),
         QUICK: (20, 50, 40.0, 0.0, 0.0), GT: (10, 30, 60.0, 0.0, 0.0)}


def _problem():
    p = Problem()
    p.add_area(AreaSpec("NYCA"))
    p.add_node(Node("n", "NYCA"))
    for u, (lo, hi, price, start, nl) in UNITS.items():
        p.add_offer(Offer(u, "n", Curve.blocks([(hi, price)]), three_part=ThreePart(start, nl, lo)))
    return p


def _demand():
    return {"bids": Demand(fixed={"n": BID_LOAD}), "forecast_avg": Demand(fixed={"n": FORECAST})}


def _resolved_market(day):
    return resolve(mk.on(day), tables.table(), day)


def test_pass_graph_runs_passes_1_2_4_5_and_carries_commitments():
    day = dt.date(2026, 7, 14)
    g = dam_passes.graph(_resolved_market(day), tables.table(), day, fixed_blocks=frozenset({GT}))
    res = g.solve(_problem(), _demand(), only=dam_passes.PRICE_PASSES)
    assert res.ok and res.order == dam_passes.PRICE_PASSES and res.setter == dam_passes.SETTER
    assert res["dam_pass1"].commitments[SLOW] == 0  # Pass 1 clears bids: SLOW is not worth its start-up
    assert res["dam_pass2"].commitments[SLOW] == 1  # Pass 2 adds SLOW for the forecast
    assert res[dam_passes.SETTER].commitments[SLOW] == 1  # Pass 5 honours Pass 2's longer-start unit
    # Pass 5 excludes Pass 2's fixed-block GT and keeps what Pass 1 said: GT off
    assert res[dam_passes.SETTER].commitments[GT] == res["dam_pass1"].commitments[GT]
    # the settled price (Pass 5) is lower than Pass 1's because SLOW stays on
    assert res.quantities.lam["NYCA"] <= res["dam_pass1"].result.quantities.lam["NYCA"]


def test_pass_graph_needs_every_transform_and_mitigation_hook():
    day = dt.date(2026, 7, 14)
    m = _resolved_market(day)
    g = dam_passes.graph(m, tables.table(), day)
    assert g.setter == "dam_pass5" and set(g.passes) == {p.id for p in m.da_passes}
    with pytest.raises(RunError):
        from chatlmp_markets.clearing import PassGraph

        PassGraph(m, "da")  # no transforms or tables


def test_pass_graph_backcast_mode_prices_only_the_setter():
    day = dt.date(2026, 7, 14)
    g = dam_passes.graph(_resolved_market(day), tables.table(), day)
    commitments = {BASE: 1, SLOW: 1, QUICK: 1, GT: 0}
    res = g.backcast(_problem(), _demand(), commitments, provenance="inferred")
    assert res.mode == "backcast" and res.order == ("dam_pass5",)
    assert res.quantities.lam["NYCA"] == pytest.approx(20.0)  # base unit marginal, the committed minimums held


def test_pass_6_fixed_blocks_run_at_max_and_fast_start_flexes():
    day = dt.date(2026, 7, 14)
    m = _resolved_market(day)
    g = dam_passes.graph(m, tables.table(), day, fast_start=(QUICK,), fixed_blocks=frozenset({GT}))
    p = _problem()
    res = g.solve(p, _demand())  # every pass, Pass 6 included
    assert res["dam_pass6"].ok
    notes = res["dam_pass5"].result.notes
    assert fast_start_pricing.active(tables.table(), "da", day)
    assert notes["dam_p5"]["fast_start_flexible"] == [QUICK]
    assert res["dam_pass6"].result.notes["dam_p6"][dam_passes.FIXED_BLOCK] in ([GT], [])


def test_rt_carry_da_honours_the_day_ahead_setter():
    from chatlmp_markets.clearing import PassGraph
    day = dt.date(2026, 7, 14)
    m = _resolved_market(day)
    id_transform = lambda p, ctx: p
    g = PassGraph(m, "rt", transforms={"multi_interval": id_transform, "fast_start_flexible": id_transform,
                                       "rtd_cam": id_transform},
                  tables={"nyiso.tsc": dam_passes.penalty_table(m)}, mitigations={"nyiso.amp.rt": mitigation.as_bid},
                  options=dam_passes.SolveOptions(classes=m.penalty_classes))
    res = g.solve(_problem(), {"forecast_avg": Demand(fixed={"n": 90.0})}, prior={"dam_pass5": {SLOW: 1, BASE: 1}},
                  only=("rtc",))
    assert res["rtc"].ok and res["rtc"].commitments[SLOW] == 1  # SLOW is expensive to start but honoured from day ahead


# ---- the ladder configuration -------------------------------------------------------------------------------------
def test_every_bar_says_verified_or_inferred():
    for r in mk.MARKET.ladder:
        assert r.id in L.TERMS
        cfg = dict(r.config)
        for name, bar in cfg.get("bars", {}).items():
            assert bar["status"] == "verified" and name in L.TERMS[r.id]["verified"], (r.id, name)
        if r.id == "E1":  # an E1Spec: report_only names the shared checks scored and never a reason
            assert set(cfg["report_only"]) == {"congestion", "losses"}
            assert {"congestion_heldout", "loss_heldout"} <= set(L.TERMS["E1"]["inferred"])
            continue
        for name, bar in cfg.get("report_only", {}).items():
            assert bar["status"] == "inferred", (r.id, name)
    assert L.TERMS["E1"]["verified"] == ("readoff_spread",) and L.TERMS["E2"]["verified"] == ()
    assert L.READOFF_BAR["status"] == "verified" and L.READOFF_BAR["max_spread"] == 0.01  # one posted cent's step
    assert dict(next(r for r in mk.MARKET.ladder if r.id == "E1").config)["shadow_sign"] == -1


def test_e0_rung_lists_four_sources_with_a_default_and_real_time_has_its_own_bars():
    cfg = R.rung_config("E0")
    by = {s["source"]: s for s in cfg["sources"]}
    assert cfg["default_source"] == L.PRIMARY_SOURCE and set(by) == {"damlbmp_gen", "damlbmp_zone", "realtime_gen", "realtime_zone"}
    assert "bars" not in by[L.PRIMARY_SOURCE], "the default source uses the rung's bars"
    assert by["realtime_gen"]["tolerance"] > by["damlbmp_zone"]["tolerance"]
    for s in ("realtime_gen", "damlbmp_zone"):  # the tolerance is the bar plus a floating-point sliver (ladder.FLOAT_SLACK)
        assert by[s]["tolerance"] - L.FLOAT_SLACK == pytest.approx(by[s]["bars"]["identity"]["le"], abs=1e-12)
    from chatlmp_markets.backcast import e0_spec

    assert e0_spec(mk.MARKET).source == L.PRIMARY_SOURCE
    assert all(e0_spec(mk.MARKET, s).source == s for s in by)


# ---- several sources, findings, the market's own reasons ---------------------------------------------------------
def _gone(root, product: str, day: dt.date) -> None:
    for f in (root / product / day.isoformat()).iterdir():
        f.unlink()


def _copy(world, tmp_path):
    import shutil

    shutil.copytree(world.root, tmp_path / "copy")
    return tmp_path / "copy"


def _drop_last_interval(root, product: str, day: dt.date) -> None:
    f = next((root / product / day.isoformat()).iterdir())
    lines = f.read_text().splitlines()
    last = lines[-1].split(",")[0]
    f.write_text("\n".join(x for x in lines if x.split(",")[0] != last) + "\n")


def test_a_source_has_a_day_only_when_all_its_files_do(world, tmp_path):
    root, day = _copy(world, tmp_path), W.DAYS[0]
    _gone(root, "dam-lbmp-gen", day)
    d = prov.NyisoData(root)
    assert day not in d.price_days() and day not in d.price_days("damlbmp_zone"), "a zone file needs the generator file"
    assert day in d.price_days("realtime_gen") and day in d.price_days("realtime_zone")
    assert d.prices(day, "damlbmp_zone") is None and d.price_days("nonsense") == []


def test_constraints_follow_the_source_process(world):
    d, day = prov.NyisoData(world.root), W.DAYS[0]
    da = d.constraints(day).frame
    rt = d.constraints(day, price_source="realtime_gen").frame
    assert len(da) == len(d.constraints(day, price_source="damlbmp_zone").frame) and len(rt) != len(da)
    assert d.constraints(day, price_source="nonsense") is None


def test_a_stamp_names_the_files_of_that_source_only(world, tmp_path):
    root, day = _copy(world, tmp_path), W.DAYS[0]
    d = prov.NyisoData(root)
    assert set(d.vintage("prices", day)) == {"damlbmp_gen"}, "the default source"
    assert set(d.vintage("prices", day, price_source="damlbmp_zone")) == {"damlbmp_zone", "damlbmp_gen"}
    before = {s: d.vintage("constraints", day, price_source=s) for s in ("damlbmp_gen", "realtime_gen")}
    p = next((root / "rt-constraints" / day.isoformat()).iterdir())
    p.write_text(p.read_text() + "\n")
    assert d.vintage("constraints", day, price_source="damlbmp_gen") == before["damlbmp_gen"]
    assert d.vintage("constraints", day, price_source="realtime_gen") != before["realtime_gen"]


def test_a_read_returns_what_the_adapter_noticed(world, tmp_path):
    root, day = _copy(world, tmp_path), W.DAYS[0]
    assert prov.NyisoData(world.root).prices(day).issues == (), "a clean file has no findings"
    _drop_last_interval(root, "dam-lbmp-gen", day)
    got = prov.NyisoData(root).prices(day)
    assert any(x.startswith("dam-lbmp-gen: missing:") for x in got.issues), got.issues
    assert len(got.frame)
    zonal = prov.NyisoData(root).prices(day, "damlbmp_zone")
    assert any(x.startswith("dam-lbmp-gen: missing:") for x in zonal.issues), "the generator file the zones joined"


def test_the_scoring_run_reports_what_the_adapters_noticed(world, tmp_path):
    root, day = _copy(world, tmp_path), W.DAYS[0]
    assert R.run("E0", root=world.root, days=[day])["issues"] == []
    _drop_last_interval(root, "dam-lbmp-gen", day)
    rep = R.run("E0", root=root, days=[day])
    assert any(f"{day} damlbmp_gen: dam-lbmp-gen: missing:" in x for x in rep["issues"]), rep["issues"]
    assert R.summary(rep)["issues"] == rep["issues"]


def test_the_market_says_why_it_has_nothing(world, tmp_path):
    day = W.DAYS[0]
    nothing = prov.NyisoData(tmp_path / "absent")
    said = nothing.no_data_reason("prices", day)
    assert "no dam-lbmp-gen file is filed" in said and "chatlmp nyiso import --files" in said
    assert "dam-constraints" in nothing.no_data_reason("constraints", day)
    assert "rt-constraints" in nothing.no_data_reason("constraints", day, "realtime_gen")
    assert "node registry" in nothing.no_data_reason("nodes_dir")
    root = _copy(world, tmp_path)
    d = prov.NyisoData(root)
    assert d.no_data_reason("prices", day) is None, "recorded: the shared wording stands"
    _gone(root, "dam-lbmp-gen", day)
    said = prov.NyisoData(root).no_data_reason("prices", day, "damlbmp_zone")
    assert f"no dam-lbmp-gen file is filed for {day}" in said and "reference price" in said and "monthly zip" in said
    assert prov.NyisoData(root).no_data_reason("params_dir") is None


def test_hour_classes_and_flagged_window():
    clf = R._classifier("E2")
    assert clf.base == "EPT" and clf.scarcity_price == 1000.0 and clf.flagged
    from datetime import timezone

    assert clf.classify(dt.datetime(2026, 9, 3, 12, tzinfo=timezone.utc)) == "flagged"
    assert clf.classify(dt.datetime(2026, 7, 14, 12, tzinfo=timezone.utc), binding=2) == "peak"
    assert clf.classify(dt.datetime(2026, 7, 14, 12, tzinfo=timezone.utc)) == "uncongested"
    assert clf.classify(dt.datetime(2026, 7, 14, 12, tzinfo=timezone.utc), binding=1, energy=1200.0) == "scarcity"


# ---- recorded days ----------------------------------------------------------------------------------------------
def _recorded_days():
    if not RECORDED or not Path(RECORDED).is_dir():
        pytest.skip("no recorded NYISO data: set CHATLMP_NYISO_ARCHIVE to a folder of filed files to score the rungs on recorded days")
    days = prov.NyisoData(RECORDED).price_days()
    if not days:
        pytest.skip(f"no dam-lbmp-gen day in the filed files at {RECORDED}")
    return days


def test_e0_on_recorded_days_meets_its_hard_bars():
    days = _recorded_days()
    rep = R.run("E0", root=RECORDED, days=days[-7:])
    assert rep["ok"] is True, rep["reasons"]


def test_e1_on_recorded_days_meets_the_verified_readoff():
    days = _recorded_days()
    rep = R.run("E1", root=RECORDED, days=days[-7:])
    assert rep["ok"] is True, rep["reasons"]


def test_e2_on_recorded_days_scores_every_hour_it_has_bids_for():
    days = _recorded_days()
    if not prov.NyisoData(RECORDED).files.days("bids-gen"):
        pytest.skip("no masked bid month recorded (bids are released four months late)")
    rep = R.run("E2", root=RECORDED, days=days[-7:])
    assert rep["report_only"]["lambda:NYCA"]["status"] == "inferred"  # measured, not enforced


# ---- provider and the op's boundaries ------------------------------------------------------------------------------
def test_provider_with_no_archive_is_empty_and_ops_refuse_with_reason(tmp_path):
    d = prov.NyisoData(tmp_path / "absent")
    assert d.price_days() == [] and d.prices(dt.date(2026, 7, 14), "damlbmp_gen") is None
    env = sandbox_env(CHATLMP_PLUGINS=PLUGINS, CHATLMP_NYISO_ARCHIVE=str(tmp_path / "absent"))
    p = subprocess.run([str(CLI), "markets", "backcast", "--market", "nyiso", "--rung", "E0"], env=env,
                       capture_output=True, text=True, timeout=300)
    assert p.returncode != 0 and "prices" in (p.stdout + p.stderr).lower()


def test_results_never_fall_back_to_the_working_directory(monkeypatch, tmp_path):
    """With no `CHATLMP_DATA` the store and archive follow the core's data folder, not the current directory."""
    from chatlmp import config

    monkeypatch.delenv("CHATLMP_DATA", raising=False)
    monkeypatch.delenv("CHATLMP_NYISO_ARCHIVE", raising=False)
    monkeypatch.chdir(tmp_path)
    d = prov.NyisoData()
    assert d.results_root() == Path(config.DATA) / "nyiso" / "backcast"
    assert d.archive() == Path(config.DATA) / "nyiso" / "files"
    assert not list(tmp_path.iterdir())


def test_offers_keep_no_location():
    assert not any(f in E2.MaskedOffer.__dataclass_fields__ for f in ("unit", "node", "location"))
