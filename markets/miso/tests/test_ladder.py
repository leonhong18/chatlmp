"""Rungs E0, E1 and E2 end to end on a synthetic MISO with a known answer: MISO-format files in the archive's layout,
through `MisoData`, the shared rungs and the scoreboard (`tests/fixtures/miso_world.py`)."""
from __future__ import annotations

import datetime as dt
import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from conftest import PLUGINS, sandbox_env

import miso_world as W
from chatlmp_markets.backcast import E2Model, check_e0, e0_spec, e1_spec
from chatlmp_markets.backcast.e2 import copper_plate
from chatlmp_markets.backcast.masked import MaskedError, SupplyMap
from chatlmp_miso.backcast import ladder as L
from chatlmp_miso.backcast import masked as M
from chatlmp_miso.backcast.data import MisoData
from chatlmp_miso.backcast.e2 import AREAS, MisoE2Source, REGIONS, model as e2_model
from chatlmp_miso.backcast.run import run_rung
from chatlmp_miso.data._meta import TERMS_CODE
from chatlmp_miso.market import market_on
from chatlmp_miso.tables import Unresolved, table

CLI = Path(sys.executable).with_name("chatlmp")
RDT = "RDT_MW_SO"


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    root = tmp_path_factory.mktemp("miso-world")
    w = W.build()
    W.write(w, root / "archive", root / "masked")
    return w, MisoData(root / "archive", root / "masked", root / "results")


# ---- E0 ------------------------------------------------------------------------------------------------------------
def test_e0_runs_every_source_and_meets_the_hard_bars(world):
    w, d = world
    res = run_rung("E0", data=d)
    assert res.board.ok, res.board.reasons
    assert res.days == w.dates
    # the hard bar: one MEC per interval (the identity is true by construction: reported, never a bar)
    assert {b.bar.metric for b in res.board.bars} == {"energy"}
    assert {r.source for r in res.reports} == set(L.ALL_SOURCES) - {"rt_lmp_prelim", "rt_5min_expost_lmp"}
    assert all(r.ok is True for r in res.reports), [r.reasons for r in res.reports]
    assert res.board.stat("E0", "energy", stat="max") <= 0.005 + 1e-6
    assert res.board.stat("E0", f"aggregate:{W.HUB}", stat="max") <= 0.0101  # the hub, equal-weight, member by member
    assert any(f"aggregate:{W.HUB}" == m for m in res.board.table.metric)


def test_e0_finds_a_broken_decomposition(world, tmp_path):
    w, d = world
    day = w.dates[0]
    root = tmp_path / "archive"
    import shutil

    shutil.copytree(d.root(), root)
    f = next((root / "da_exante_lmp" / day.isoformat()).glob("*.csv"))
    lines = f.read_text().splitlines()
    i = next(k for k, l in enumerate(lines) if l.startswith("SYN.N00,Gennode,LMP"))
    cells = lines[i].split(",")
    cells[3] = f"{float(cells[3]) + 0.25:.2f}"  # one node's HE 1 LMP is 25 cents off
    lines[i] = ",".join(cells)
    f.write_text("\n".join(lines) + "\n")
    broken = MisoData(root, d.masked_root(), tmp_path / "results")
    result = run_rung("E0", days=[day], data=broken, sources=(L.SCORING_SOURCE,))
    assert not result.board.ok
    assert any("energy" in r for r in result.board.reasons)
    assert any("more than one energy price" in r for rep in result.reports for r in rep.reasons)


def test_mlsf_is_exact_by_division_and_mec_is_one_value(world):
    w, d = world
    day = w.days[0]
    rep = check_e0(market_on(day.day), e0_spec(market_on(day.day)), d.price_frame(day.day, L.SCORING_SOURCE))
    assert rep.energy.groups == 24 and rep.energy.ok
    canon = rep.canonical
    node = canon[canon.location == "SYN.N00"].sort_values("interval_end")
    assert (node["loss"] / node["energy"]).round(2).unique().tolist() == pytest.approx([-w.mlsf[0]], abs=0.01)


# ---- E1 ------------------------------------------------------------------------------------------------------------
def test_e1_recovers_the_network_at_the_point_and_rdt_duals_sit_in_mcc(world):
    w, d = world
    res = run_rung("E1", data=d)
    assert res.days == w.dates
    e1s = [r for r in res.reports if type(r).__name__ == "E1Report"]
    # E1 is report-only: no reason on any day, and "not checked" (None) rather than a pass; the residuals
    # below are the known answer
    assert e1s and all(r.ok is None and not r.reasons for r in e1s), [r.reasons for r in e1s]
    assert all(any("report-only" in n for n in r.notes) for r in e1s)
    assert res.board.stat("E1", "congestion_heldout", stat="median") <= 0.01
    assert res.board.stat("E1", "loss_heldout", stat="median") <= 0.01
    assert res.board.stat("E1", "congestion_heldout", stat="p99") <= 0.05
    # the fitted shift factors are the world's, RDT included: north/central nodes side - weight, south nodes -weight
    e1 = e1s[0]
    sf = e1.shift_factors().set_index(["location", "constraint"])["sf"]
    node = w.nodes[0][0]
    assert sf[(node, W._CONSTRAINTS[0][0])] == pytest.approx(w.sf[0, 0], abs=0.02)
    assert sf[(node, RDT)] == pytest.approx(w.side[0] - w.w_nc, abs=0.02)
    south = next(i for i, (_, region) in enumerate(w.nodes) if region == "South")
    assert sf[(w.nodes[south][0], RDT)] == pytest.approx(-w.w_nc, abs=0.02)


def test_e1_refuses_a_wrong_shadow_sign(world):
    w, d = world
    from chatlmp_markets.backcast import check_e1

    day = w.dates[0]
    m = market_on(day)
    rep = check_e0(m, e0_spec(m), d.price_frame(day, L.SCORING_SOURCE))
    spec = e1_spec(m)
    from dataclasses import replace

    wrong = check_e1(m, replace(spec, shadow_sign=1), rep, d.constraint_frame(day))
    assert wrong.ok is False and any("shadow prices" in r and "shadow_sign" in r for r in wrong.reasons)


def test_constraints_carry_the_rdt_and_the_penalty_flag(world):
    w, d = world
    day = w.days[0]
    c = d.constraint_frame(day.day)
    assert set(c.constraint) >= {RDT}
    at_penalty = c[c.penalty_priced]
    assert len(at_penalty) == 1 and at_penalty.iloc[0].shadow_price == -700.0
    rdt_rows = c[c.constraint == RDT].sort_values("interval_end")
    assert (rdt_rows.shadow_price < 0).all()
    assert len(rdt_rows) == int((day.eta_ns > 0).sum()) and (rdt_rows.kind == "power_balance").all()
    assert d.vintage("constraints", day.day) and d.vintage("prices", day.day)


# ---- E2 ------------------------------------------------------------------------------------------------------------
@pytest.fixture(scope="module")
def e2(world):
    w, d = world
    return w, d, run_rung("E2", days=w.dates, data=d)


def test_e2_recovers_the_hidden_mec_on_a_masked_regional_stack(e2):
    w, d, res = e2
    assert res.days == w.dates
    rows = res.reports
    assert len(rows) == 24 * len(w.dates)
    assert set(rows.solve_status) == {"Optimal"} and set(rows.supply_mode) == {"attributed"}
    assert set(rows.commitment_status) <= {"Optimal", "Time limit reached"}
    board = res.board
    for area in AREAS:
        assert board.stat("E2", f"lambda:{area}", stat="median") < 3.0, area
    # published aggregates are scored by hour class; capacity is fitted, so it lands close
    assert board.stat("E2", "capacity_available:north", stat="mae") < 150.0
    assert board.stat("E2", "generation:south", stat="median") < 400.0


def test_e2_prices_split_at_the_rdt_and_match_where_it_does_not_bind(e2):
    w, d, res = e2
    rows = res.reports
    rdt_hours = rows[(rows.hour >= 16) & (rows.hour <= 21)]
    other = rows[(rows.hour < 16) | (rows.hour > 21)]
    assert (rdt_hours["pub_lam:south"] - rdt_hours["pub_lam:north"] > 10.0).all()
    assert (other["pub_lam:south"] == other["pub_lam:north"]).all()
    assert (rdt_hours["lam:south"] > rdt_hours["lam:north"]).all()


def test_e2_hour_classes_flag_elmp_hours_and_keep_them_out_of_the_headline(e2):
    w, d, res = e2
    rows = res.reports
    flagged = rows[rows.hour_class == "flagged"]
    assert sorted(set(flagged.hour)) == sorted(W.ELMP_HOURS)
    assert "scarcity" in set(rows.hour_class)  # the hour a penalty priced a constraint
    assert "uncongested" in set(rows.hour_class)
    all_row = res.board.table[(res.board.table.metric == "lambda:north") & (res.board.table.hour_class == "all")].iloc[0]
    assert all_row.n == len(rows) - len(flagged)  # flagged hours never enter the headline


def test_with_the_hidden_commitment_the_plate_recovers_every_regional_price(world):
    """The known answer: on the true commitment the copper plate reproduces the merit-order prices, RDT included."""
    w, d = world
    day = w.days[0]
    source = MisoE2Source(d)
    stack = source.masked(day.day)
    supply = SupplyMap.of(AREAS, None, stack, source.areas_of())
    for h in W.HOURS:
        hour = source.hour(day.day, h)
        on = {key: flag for (key, hh), flag in day.truth_on.items() if hh == h}
        p, meta = copper_plate(hour, stack, supply, on)
        sol = p.solve()
        assert meta["mode"] == "attributed" and sol.ok
        for a in AREAS:
            assert sol.lam[a] == pytest.approx(day.hours_truth[h].price[a], abs=0.05), (h, a)
        # the published regional price rebuilt from MEC and the published RDT dual
        for a in AREAS:
            assert hour.published_lambda[a] == pytest.approx(day.hours_truth[h].price[a], abs=0.02), (h, a)


def test_e2_never_scores_against_ex_post(world):
    w, d = world
    source = MisoE2Source(d)
    with pytest.raises(ValueError, match="ex-post"):
        source.published_mec(w.dates[0], "da_expost_lmp")
    assert L.SCORING_SOURCE in L.EX_ANTE_SOURCES and "da_expost_lmp" in L.EX_POST_SOURCES


def test_masked_offers_stay_masked_and_are_placed_only_by_published_region(world, tmp_path):
    w, d = world
    day = w.dates[0]
    source = MisoE2Source(d)
    stack = source.masked(day)
    assert {o.area for o in stack.offers} == set(REGIONS)
    # a blank region is spread by the public fleet's shares, never by anything about the code
    assert source.areas_of() == dict(REGIONS)
    from chatlmp_markets.backcast import FleetUnit

    with pytest.raises(MaskedError, match="does not carry"):
        p = tmp_path / day.isoformat() / M.OFFERS
        p.parent.mkdir(parents=True)
        df = (d.masked_root() / day.isoformat() / M.OFFERS).read_text().splitlines()
        df[0] += ",cpnode"
        df[1:] = [row + ",HIDDEN.NODE" for row in df[1:]]
        p.write_text("\n".join(df) + "\n")
        (tmp_path / day.isoformat() / M.AGGREGATES).write_text(
            (d.masked_root() / day.isoformat() / M.AGGREGATES).read_text())
        M.read_stack(tmp_path, day)
    assert not hasattr(stack.offers[0], "node") and not hasattr(FleetUnit, "code")


def test_a_fleet_table_with_a_code_column_is_refused(world, tmp_path):
    """A table that would join a masked code to a unit or a place is refused by its columns (the
    shared guard covers the matcher; MISO has no matcher and reads masked supply through backcast/masked.py): offers.csv
    with a node column (above), and fleet.csv, the public fleet, with a code column. Unknown columns are denied by
    default in all three tables, so a new column cannot slip a code in."""
    w, d = world
    day = w.dates[0]
    folder = tmp_path / day.isoformat()
    folder.mkdir(parents=True)
    (folder / M.FLEET).write_text("id,source,capacity_mw,area,code\nU1,eia860,100,north,MSK0001\n")
    with pytest.raises(MaskedError, match="carries no code"):
        M.read_placement(tmp_path, day, AREAS)
    (folder / M.AGGREGATES).write_text("hour,area,demand,unit\n1,north,10,U1\n")
    with pytest.raises(MaskedError, match="unknown columns"):
        M.read_aggregates(tmp_path, day)


def test_a_blank_region_is_spread_by_the_fleet_or_pools(world, tmp_path):
    w, d = world
    day = w.days[0]
    import shutil

    from chatlmp_markets.backcast import FleetUnit, MaskedDay, MaskedOffer

    root = tmp_path / "masked"
    shutil.copytree(d.masked_root() / day.day.isoformat(), root / day.day.isoformat())
    stack = M.read_stack(root, day.day)
    blank = next(o for o in stack.offers if o.area == "South")
    code = blank.code
    offers = tuple(MaskedOffer(o.code, o.hour, o.curve, seq=o.seq, area=None if o.code == code else o.area,
                               eco_min=o.eco_min, eco_max=o.eco_max, status=o.status) for o in stack.offers)
    aggs = M.read_aggregates(root, day.day)
    M.write_day(root, MaskedDay(day.day, stack.hours, offers), aggs)
    data = MisoData(d.root(), root, tmp_path / "results")
    source = MisoE2Source(data)
    assert source.placement(day.day) is None
    mixed = source.masked(day.day)
    assert SupplyMap.of(AREAS, None, mixed, source.areas_of()).pooled  # no fleet table: nowhere to put it, one pool
    M.write_day(root, MaskedDay(day.day, stack.hours, offers), aggs,
                fleet=(FleetUnit("a", "eia860", 600, area="north"), FleetUnit("b", "market_list", 300, area="south")))
    placement = source.placement(day.day)
    assert dict(placement.shares) == {"north": pytest.approx(2 / 3), "south": pytest.approx(1 / 3)}
    supply = SupplyMap.of(AREAS, placement, mixed, source.areas_of())
    assert not supply.pooled and supply.shares_for(None) == dict(placement.shares)


def test_a_day_without_a_package_has_no_e2_inputs_and_a_scored_row_refuses_nothing(world, tmp_path):
    w, d = world
    day = w.dates[0]
    no_masks = MisoData(d.root(), tmp_path / "empty", tmp_path / "results")
    model = e2_model(no_masks)
    assert model.days() == []
    assert model.inputs_key("inferred", day) is None


def test_the_all_on_control_overstates_committed_capacity(world):
    w, d = world
    model: E2Model = e2_model(d)
    day = w.dates[0]
    rows = model.run_hours("all_on", day, [5])
    assert rows[0]["solve_status"] == "Optimal"
    assert rows[0]["capacity_available:north"] > rows[0]["pub:capacity_available:north"] + 1000.0


def test_a_positive_rdt_post_is_read_by_its_magnitude_and_noted(world, tmp_path):
    """The RDT rows' posted sign is unverified (docs/guide/miso.md, `miso.rdt`), and `miso.rdt` reads the dual
    as |posted| and notes a positive post. E2 read -posted, so one positive post gave regional_prices a negative mu and
    the ValueError ended the whole E2 job. Now E2 reads the magnitude, as `miso.rdt` does, and the read notes the hour."""
    import shutil

    w, d = world
    day = w.dates[0]
    root = tmp_path / "archive"
    shutil.copytree(d.root(), root)
    pbc = next((root / "da_pbc").rglob(f"{(day - dt.timedelta(days=1)):%Y%m%d}_da_pbc.csv"))
    lines = pbc.read_text().split("\n")
    flipped = next(i for i, line in enumerate(lines) if ",RDT_" in line and ",-" in line)
    cells = lines[flipped].split(",")
    hour_stamp, cells[2] = cells[0], cells[2].lstrip("-")
    lines[flipped] = ",".join(cells)
    pbc.write_text("\n".join(lines))
    positive = MisoData(root, d.masked_root(), tmp_path / "results")
    same, pos = MisoE2Source(d), MisoE2Source(positive)
    for h in W.HOURS:
        assert pos.hour(day, h).published_lambda == same.hour(day, h).published_lambda, (h, hour_stamp)
    issues = positive.constraints(day).issues
    assert any("positive" in str(i) and "RDT" in str(i) for i in issues), issues
    assert any("magnitude" in x for x in e2_model(positive).inferred_inputs)


def test_a_day_before_the_rule_rows_is_noted_and_the_others_still_scored(world):
    """A filed day may be older than most rule rows (2024-09-30), and resolving the market on it raises: run_rung notes
    that day and skips it, and still scores the others."""
    w, d = world
    early = dt.date(2024, 3, 3)
    for rung in ("E0", "E1"):
        res = run_rung(rung, [early, *w.dates], data=d)
        assert res.days == w.dates
        assert any(n.startswith(f"{early}:") and "2024-09-30" in n for n in res.notes), res.notes


def test_e2_skips_a_day_before_the_rule_rows_and_notes_it(world, monkeypatch):
    """Rung E2: a masked package filed for a day before 2024-09-30 reached hour(), which reads the RDT limits
    and VOLL for that day and raised, ending the job. The source now has no hours to clear that day, and run_rung notes
    it and scores the rest."""
    import chatlmp_miso.backcast.e2 as e2mod

    w, d = world
    early = dt.date(2024, 3, 3)
    assert MisoE2Source(d).hours(early) == []
    real_days = e2mod.MisoE2Source.days
    monkeypatch.setattr(e2mod.MisoE2Source, "days", lambda self: [early, *real_days(self)])
    res = run_rung("E2", [early, *w.dates], data=d)
    assert res.days == w.dates
    assert any(n.startswith(f"{early}:") and "2024-09-30" in n for n in res.notes), res.notes


def test_a_table_gap_on_a_day_the_tables_cover_is_not_skipped(world, monkeypatch):
    """The guard is for days before the rule rows only: a missing value on a later day is a table error and raises."""
    import chatlmp_miso.backcast.run as runmod
    from chatlmp_markets.params import MissingParam

    w, d = world

    def gap(day):
        raise MissingParam("miso", "x", day, True)

    monkeypatch.setattr(runmod, "_on_day", gap)
    with pytest.raises(MissingParam):
        run_rung("E0", list(w.dates), data=d)


def test_e2_refuses_missing_prices_rather_than_guessing(world, tmp_path):
    w, d = world
    empty = MisoData(tmp_path / "no-archive", d.masked_root(), tmp_path / "results")
    source = MisoE2Source(empty)
    assert source.days() == []
    with pytest.raises(Unresolved, match="no da_exante_lmp file"):
        source.published_mec(w.dates[0])


# ---- the ladder config ----------------------------------------------------------------------------------------------
def test_hard_and_report_only_bars_are_named_and_labelled():
    bars = L.bars()
    for rung in ("E0", "E1", "E2"):
        for metric, b in bars[rung].items():
            assert b["kind"] in (L.HARD, L.REPORT_ONLY) and b["label"]
    # only what is labelled verified, and can fail, is hard; the hard bars are the ladder's `bars`. The identity is
    # true by construction (MEC is the derived remainder), so it is reported, never a bar.
    assert {m for m, b in bars["E0"].items() if b["kind"] == L.HARD} == {"energy"}
    assert L.report_only("E0")["identity"]["label"] == "by construction"
    m = market_on(dt.date(2026, 3, 2))
    rungs = {r.id: r for r in m.ladder}
    assert set(rungs["E0"].config["bars"]) == {"energy"}
    assert rungs["E1"].config["bars"] == {} and rungs["E2"].config["bars"] == {}
    assert set(L.report_only("E2")) == {"lambda:*"} and L.report_only("E2")["lambda:*"]["label"] == "inferred"
    # E1's config holds only what E1Spec reads
    assert e1_spec(m).shadow_sign == -1
    assert L.FLAGGED_WINDOWS == () and L.ELMP_FLAG_USD > 0


def test_every_source_reads_through_the_market_definition():
    from chatlmp_miso.market import PRICE_SOURCES

    assert set(L.ALL_SOURCES) == set(PRICE_SOURCES)
    assert set(L.EX_POST_SOURCES) <= set(L.ALL_SOURCES) and L.SCORING_SOURCE in L.EX_ANTE_SOURCES


def test_data_reads_the_weekly_five_minute_file_for_its_day(tmp_path):
    """The five-minute file is found by the days its rows hold (read through the column mapping), not by its name."""
    from conftest import SYNTHETIC

    from conftest import invented_archive

    name = "20260309_5MIN_LMP.zip"
    folder = invented_archive(tmp_path) / "rt_5min_expost_lmp" / "2026-03-09"  # an invented file
    folder.mkdir(parents=True)
    (folder / name).write_bytes((SYNTHETIC / name).read_bytes())
    d = MisoData(tmp_path, tmp_path / "m", tmp_path / "r")
    f = d.price_frame(dt.date(2026, 3, 4), "rt_5min_expost_lmp")
    assert len(f) == 5 * 288 and "MEC" in f.columns
    assert d.price_frame(dt.date(2026, 2, 1), "rt_5min_expost_lmp") is None
    assert d.price_days("rt_5min_expost_lmp") == [dt.date(2026, 3, 2) + dt.timedelta(days=k) for k in range(7)]


# ---- the op -----------------------------------------------------------------------------------------------------------
def _op(world, *args, env=None) -> dict:
    w, d = world
    e = sandbox_env(CHATLMP_PLUGINS=PLUGINS, CHATLMP_MISO_ARCHIVE=str(d.root()), CHATLMP_MISO_MASKED=str(d.masked_root()),
                    **(env or {}))
    p = subprocess.run([str(CLI), "markets", *args], env=e, capture_output=True, text=True, timeout=600)
    assert p.returncode in (0,), f"{p.stdout}\n{p.stderr}"
    return json.loads(p.stdout)


@pytest.mark.parametrize("rung", ["E0", "E1"])
def test_the_op_runs_the_rung_over_the_files(world, rung):
    w, d = world
    out = _op(world, "backcast", "--market", "miso", "--rung", rung, "--start", w.dates[0].isoformat(), "--days", "2")
    assert out["days"] == [x.isoformat() for x in w.dates]
    # E0 passes its hard bar; E1 is report-only, so with no failed check it is "not checked", never a pass
    assert out["ok"] is (True if rung == "E0" else None), out["reasons"]
    assert not out["reasons"]
    assert {b["metric"] for b in out["bars"]} == ({"energy"} if rung == "E0" else set())
    assert out["scores"], out
    assert any(TERMS_CODE in n for n in out["market_notes"])  # the terms code travels with the result


def test_the_op_runs_e2_end_to_end_through_the_harness(world):
    w, d = world
    out = _op(world, "backcast", "--market", "miso", "--rung", "E2", "--start", w.dates[0].isoformat(), "--days", "2",
              env={"CHATLMP_DATA": str(d.root().parent / "op-data")})
    assert out["days"] == [x.isoformat() for x in w.dates]
    assert out["variant"] == "inferred"
    assert any(s["metric"] == "lambda:north" for s in out["scores"])
