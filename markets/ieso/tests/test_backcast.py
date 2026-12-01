"""The ladder end to end on a synthetic IESO world: files in IESO's exact formats to a scoreboard, against a known truth.

Rung E0 and E1 on every price source through the harness entry (`backcast.run`) and through the real
`chatlmp markets backcast`; rung E2 refusing with no inputs (`test_fundamental.py` holds E2 itself); hour classes,
flagged windows and the hard and report-only bars. The recorded-data tests are in `test_backcast_recorded.py`.
"""
from __future__ import annotations

import json
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pytest
from chatlmp_markets.backcast import HourClassifier

from chatlmp_ieso import market
from chatlmp_ieso.backcast import e2, ladder
from chatlmp_ieso.backcast.e2 import RungRefused
from chatlmp_ieso.backcast.run import run
from chatlmp_ieso.data.market_data import IesoData
from conftest import sandbox_env
import kit
import synthetic_backcast as W

PLUGINS = "chatlmp_markets.plugin,chatlmp_ieso.plugin"
DAYS = list(W.DAYS)


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    root = tmp_path_factory.mktemp("ieso-files")
    return root, W.write(root)


@pytest.fixture(scope="module")
def data(world):
    return IesoData(world[0])


@pytest.mark.parametrize("source", ["da_lmp", "rt_lmp", "da_intertie_lmp"])
def test_e0_on_every_source_scores_the_identity(data, source):
    r = run("E0", data, source=source)
    assert r.days == DAYS and not r.without
    assert r.board.ok, r.board.bars
    all_row = next(x for x in r.board.table.to_dict("records") if x["metric"] == "identity" and x["hour_class"] == "all")
    assert all_row["max"] <= 0.02 + 1e-9
    for rep in r.reports:
        assert not rep.reasons, rep.reasons  # identity, one PRef per hour, the bounds


def test_e0_flags_the_clipped_rows_and_reads_one_reference_price_per_hour(world, data):
    _, w = world
    rep = run("E0", data, source="da_lmp").reports[0]  # the first day holds the hour above the cap
    energy = rep.energy_series.set_index("interval_end")["energy"]
    assert energy.max() == W.CAP  # the published reference price is clipped to the cap
    assert rep.clipped.sum() == len(W.LOCATIONS)  # the whole hour is at the bound; E1 leaves it out
    hours = {IesoData.hour_ending(t) for t in energy.index}
    assert hours == set(range(1, 25))
    assert rep.bounds.ok and rep.bounds.clipped == len(W.LOCATIONS)
    assert w.pref[W.ABOVE_CAP] > W.CAP


def test_e0_finds_a_broken_file(tmp_path):
    w = W.write(tmp_path)
    p = tmp_path / f"PUB_DAHourlyEnergyLMP_{W.DAYS[0]:%Y%m%d}_v1.csv"
    p.write_bytes(p.read_bytes().replace(b",0.00", b",9.99", 1))
    r = run("E0", IesoData(tmp_path), source="da_lmp", days=[W.DAYS[0]])
    assert not r.board.ok and any("identity" in x.reason for x in r.board.bars if not x.ok)
    assert w is not None


def test_e0_refuses_an_unparsable_day_and_scores_the_rest(tmp_path):
    W.write(tmp_path)
    (tmp_path / f"PUB_DAHourlyEnergyLMP_{W.DAYS[0]:%Y%m%d}_v1.csv").write_text("garbage\n", encoding="utf-8")
    r = run("E0", IesoData(tmp_path), source="da_lmp")
    assert list(r.without) == [W.DAYS[0]] and "did not parse" in r.without[W.DAYS[0]]
    assert r.days == list(W.DAYS[1:]) and r.board.ok


@pytest.mark.parametrize("source", ["da_lmp", "rt_lmp"])
def test_e1_recovers_the_known_shift_factors(world, data, source):
    _, w = world
    r = run("E1", data, source=source)
    assert r.days == DAYS and r.board.ok, r.board.bars
    fit = r.reports[0].fit
    assert set(fit.keys) == set(W.KEYS)
    for i, loc in enumerate(fit.locations):
        for j, key in enumerate(fit.keys):
            assert fit.sf[i, j] == pytest.approx(w.sf[loc][W.KEYS.index(key)], abs=2e-3), (loc, key)
    assert r.report_only["loss_heldout"] < 0.02


def test_a_loss_factor_that_moves_is_reported_and_does_not_fail_the_rung(tmp_path):
    """IESO's loss factors follow the flow pattern, so a constant misses them on held-out hours. The ladder calls that
    target report-only: `ok` stays with the hard bars, through the harness and the command line, and the miss stays visible."""
    root = tmp_path / "files"
    W.write(root, W.World(loss_swing=0.6))
    r = run("E1", IesoData(root), source="da_lmp")
    assert r.board.ok, r.board.bars
    assert not r.reports[0].reasons, r.reports[0].reasons
    assert r.report_only["loss_heldout"] > ladder.REPORT_ONLY["E1"]["loss_heldout"]["le"]
    p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", "markets", "backcast", "--market", "ieso", "--rung", "E1",
                        "--start", DAYS[0].isoformat(), "--days", "3"], capture_output=True, text=True, stdin=subprocess.DEVNULL,
                       env=kit.env(root, CHATLMP_AGENT_DATA=str(tmp_path / "agent")), timeout=300)
    out = json.loads(p.stdout.strip().splitlines()[-1])
    assert p.returncode == 0 and out["ok"] and not out["reasons"], out
    assert any(s["metric"] == "loss_heldout" and s["p99"] > 0.05 for s in out["scores"]), out["scores"]


def test_markets_losses_reports_the_opposite_sign_of_a_marginal_loss_factor(tmp_path):
    """`notes.STATEMENTS["loss_sign"]`: the shared op's `ell` is -loss / reference, IESO's factor is loss / reference."""
    root = tmp_path / "files"
    w = W.write(root)
    p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", "markets", "losses", "--market", "ieso", "--limit", "25"],
                       capture_output=True, text=True, env=kit.env(root, CHATLMP_AGENT_DATA=str(tmp_path / "agent")),
                       stdin=subprocess.DEVNULL, timeout=120)
    out = json.loads(p.stdout.strip().splitlines()[-1])
    assert p.returncode == 0, out
    read = {x["location"]: x["ell"] for x in out["locations"]}
    assert len(read) == len(W.LOCATIONS)
    for loc, ell in read.items():
        assert ell == pytest.approx(-w.mlf[loc], abs=1e-3), loc


def test_e1_pools_days_and_excludes_clipped_hours(data):
    out = run("E1", data, source="da_lmp").reports[0]
    assert out.intervals == 72 and not out.reasons, out.reasons
    assert out.identifiability.ok


def test_e1_says_which_days_wait_for_shadow_prices(tmp_path):
    W.write(tmp_path, shadow=False)
    r = run("E1", IesoData(tmp_path), source="da_lmp")
    assert not r.days and all("at least 5 calendar days" in v for v in r.without.values())


def test_rung_e2_without_its_inputs_refuses_with_the_reason(data):
    with pytest.raises(RungRefused) as e:
        run("E2", data)
    for words in ("never publishes offers", "fundamental reference-price model (feature F13)", "never a re-clear",
                  "CHATLMP_IESO_FUNDAMENTAL"):
        assert words in str(e.value)


def test_e2_module_has_no_masked_path():
    """IESO has no offers to mask, and no masked offer is ever attributed: the module uses no supply-stack input."""
    source = e2.__doc__ + open(e2.__file__, encoding="utf-8").read().split('"""', 2)[2]
    assert "infer_commitment" not in source and "MaskedOffer" not in source and "E2Model" not in source


def test_the_ladder_states_which_bars_are_hard(table):
    m = market.build(DAYS[0], table)
    rungs = {r.id: r for r in m.ladder}
    assert set(rungs["E0"].config["bars"]) == set(ladder.HARD["E0"]) == {"identity"}
    assert set(rungs["E1"].config["bars"]) == set(ladder.HARD["E1"]) == {"congestion_heldout"}
    assert "loss_heldout" in ladder.REPORT_ONLY["E1"] and ladder.REPORT_ONLY["E2"]["lambda:ONT"]["evidence"] == "inferred"
    assert all(b["evidence"].startswith("chosen") for rung in ladder.HARD.values() for b in rung.values())
    assert rungs["E2"].config["mode"] == "fundamental reference price (F13)" and "refused" not in rungs["E2"].config
    assert "E2" not in ladder.HARD  # an inferred target is not a hard bar


def test_flagged_windows_and_hour_classes(table):
    m = market.build(DAYS[0], table)
    cfg = {r.id: r for r in m.ladder}["E0"].config
    da = HourClassifier.from_config(cfg["sources"][0]["classifier"])
    rt = HourClassifier.from_config(next(s for s in cfg["sources"] if s["source"] == "rt_lmp")["classifier"])
    assert da.is_flagged(date(2025, 5, 2)) and da.is_flagged(date(2025, 5, 8)) and not da.is_flagged(date(2025, 5, 9))
    assert not da.is_flagged(date(2025, 8, 1)) and rt.is_flagged(date(2025, 8, 1))  # administered RT intervals only
    assert da.scarcity_price == table.value("caps.mmcp", DAYS[0])
    from datetime import datetime, timezone

    he18 = datetime(2026, 11, 9, 23, tzinfo=timezone.utc)  # Monday, EST hour-ending 18
    assert da.classify(he18, binding=1, energy=50.0) == "peak"
    assert da.classify(he18, binding=0, energy=50.0) == "uncongested"
    assert da.classify(he18, binding=1, energy=2000.0) == "scarcity"
    assert da.classify(he18 + timedelta(days=5), binding=1, energy=50.0) == "normal"  # Saturday


def test_e2_published_aggregates_by_hour_class(world, data):
    """The published totals E2's demand comes from, with a known answer."""
    table = e2.published_aggregates(data, DAYS[0])
    assert list(table.columns) == ["hour", "area", "generation", "demand", "hour_class"]
    assert table["hour"].tolist() == list(range(1, 25))
    assert table.loc[table.hour == 7, "demand"].iloc[0] == 14000 + 120 * 7
    assert table.loc[table.hour == 7, "generation"].iloc[0] == pytest.approx(14000 + 120 * 7 + 300.4)
    assert set(table["hour_class"]) <= {"uncongested", "normal", "peak", "scarcity", "flagged"}
    assert e2.published_aggregates(IesoData(world[0] / "nowhere"), DAYS[0]) is None


def test_the_data_provider_says_what_it_has(world, data):
    assert data.price_days() == DAYS
    frame = data.prices(DAYS[0], "da_lmp")
    assert (frame["area"] == "ONT").all() and frame["Reference Price"].notna().all()
    rt = data.prices(DAYS[0], "rt_lmp")
    assert rt["interval_end"].nunique() == 288
    inter = data.prices(DAYS[0], "da_intertie_lmp")
    assert set(inter["area"]) == {"XASI", "XBSI"} and inter["Reference Price"].notna().all()
    assert data.constraints(DAYS[0])["shadow_price"].lt(0).all()  # IESO's posted sign
    assert data.constraints(DAYS[0], price_source="rt_lmp")["interval_end"].nunique() > 1
    assert data.constraints(DAYS[0], price_source="da_intertie_lmp") is None  # no list of its own
    assert data.price_days(price_source="rt_lmp") == DAYS and data.price_days(price_source="da_intertie_lmp") == DAYS
    empty = IesoData(world[0] / "nowhere")
    assert empty.price_days() == [] and empty.prices(DAYS[0], "da_lmp") is None and empty.constraints(DAYS[0]) is None


def _cli(*args, files):
    env = sandbox_env(CHATLMP_PLUGINS=PLUGINS, CHATLMP_IESO_FILES=str(files))
    cli = Path(sys.executable).with_name("chatlmp")
    return subprocess.run([str(cli), "markets", "backcast", "--market", "ieso", *args],
                          capture_output=True, text=True, env=env, timeout=300)


@pytest.mark.parametrize("rung", ["E0", "E1"])
def test_the_real_op_runs_the_ladder(world, rung):
    p = _cli("--rung", rung, "--start", DAYS[0].isoformat(), "--days", "3", files=world[0])
    assert p.returncode == 0, p.stdout + p.stderr
    out = json.loads(p.stdout)
    assert out["ok"] and out["market"] == "ieso" and out["days"] == [d.isoformat() for d in DAYS]
    assert out["bars"] and all(b["ok"] for b in out["bars"]) and not out["days_without_data"]


def test_the_real_op_refuses_e2_without_its_inputs(world):
    p = _cli("--rung", "E2", files=world[0])
    assert p.returncode == 4, p.stdout + p.stderr
    assert "fundamental reference-price model (feature F13)" in p.stdout and "never publishes offers" in p.stdout


def test_clipping_is_applied_when_the_clip_rule_holds_on_published_numbers():
    """The clip identity the synthetic world relies on: post-clip components sum to the published LMP."""
    w = W.World()
    for hour in (W.ABOVE_CAP, W.BELOW_FLOOR):
        for loc in W.LOCATIONS:
            lmp, p, loss, cong = w.components(*hour, loc)
            assert lmp == pytest.approx(p + loss + cong) and W.FLOOR <= lmp <= W.CAP
    assert np.isclose(w.components(*W.ABOVE_CAP, W.REFERENCE)[1], W.CAP)
