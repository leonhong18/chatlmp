"""E2 on the shared market layer: a missing or unreadable input is never cleared as if it were zero, a stored score is
re-cleared when what it depends on changes, and a score says only what the model computed.

Every archive here is synthetic (`synthetic_caiso`, OASIS's layouts, invented values). Each test damages one input
of the known-answer world the way a real file was seen damaged, and checks the row, the package's scoreboard and, where
a user meets it, the `markets backcast` op.
"""
from __future__ import annotations

import io
import json
import math
import os
import shutil
import subprocess
import sys
import zipfile
from datetime import timedelta
from pathlib import Path

import pytest

import synthetic_caiso as W
from conftest import ROOT, sandbox_env

from chatlmp_caiso.backcast import e2 as E2
from chatlmp_caiso.backcast.provider import CaisoData
from chatlmp_caiso.backcast.run import scoreboard
from chatlmp_caiso.data import bids

CLI = Path(sys.executable).with_name("chatlmp")
DAY = W.DAY


def _data(root, **kw) -> CaisoData:
    return CaisoData(root, results=root / "results", **kw)


def _rows(root, variant="inferred", **kw):
    d = _data(root, **kw)
    m = d.hour_model()
    return m, m.run_hours(variant, DAY, list(m.hours(DAY)))


def _rewrite(root: Path, product: str, keep, change=None) -> Path:
    """Rewrite a product's one zip on DAY keeping the CSV rows `keep(row)` accepts (and `change(row)` in place), in
    every member."""
    import csv

    (z,) = sorted((root / product / DAY.isoformat()).glob("*.zip"))
    members = {}
    with zipfile.ZipFile(z) as f:
        for name in f.namelist():
            rows = list(csv.DictReader(io.StringIO(f.read(name).decode())))
            header = list(rows[0])
            members[name] = W._csv(header, [[*(change(r) if change else r).values()] for r in rows if keep(r)])
    W._zip(z, members)
    return z


def _op(root, *args, env_extra=None) -> dict:
    env = sandbox_env(CHATLMP_PLUGINS="chatlmp_markets.plugin,chatlmp_caiso.plugin", CHATLMP_CAISO_FILES=str(root),
                      CHATLMP_CAISO_BACKCAST=str(root / "results"), **(env_extra or {}))
    out = subprocess.run([str(CLI), *args], capture_output=True, text=True, env=env, cwd=ROOT, timeout=300)
    if out.returncode != 0:
        pytest.fail(f"{args}: {out.stdout[-800:]}\n{out.stderr[-800:]}")
    d = json.loads(out.stdout)
    return d.get("result", d) if isinstance(d.get("result"), dict) else d


@pytest.fixture
def world(tmp_path):
    w = W.market_world(scarcity=False)
    W.write_market(tmp_path, w)
    return tmp_path, w


# ---- a missing demand is not zero -----------------------------------------------------------------------------------
def test_an_hour_without_its_demand_forecast_is_not_cleared_and_says_so(world):
    """One hour's forecast rows removed: the hour must not clear (a reader that took the missing demand as zero would
    clear it at lam:CISO -0.0, Optimal)."""
    root, _ = world
    _rewrite(root, "load-forecast-dam", lambda r: r["OPR_HR"] != "5")
    _, rows = _rows(root)
    by = {r["hour"]: r for r in rows}
    assert by[5]["solve_status"] == "missing_input" and math.isnan(by[5]["lam:CISO"])
    assert set(by[5]["missing"].split("; ")) >= {f"demand:{a}" for a in W.BAAS}
    assert not math.isnan(by[5]["pub_lam:CISO"])  # the published columns stay
    assert by[6]["solve_status"] == "Optimal" and by[6]["missing"] == ""


def test_a_forecast_missing_one_baa_leaves_the_hour_unpriced(world):
    """A forecast for only some BAAs: the hour must not solve on the demand that remained."""
    root, _ = world
    _rewrite(root, "load-forecast-dam", lambda r: not (r["TAC_AREA_NAME"] == "PACE" and r["OPR_HR"] == "9"))
    _, rows = _rows(root)
    nine = next(r for r in rows if r["hour"] == 9)
    assert nine["solve_status"] == "missing_input" and nine["missing"] == "demand:PACE"


def test_a_partial_forecast_file_is_scored_only_on_the_hours_it_holds(world):
    """The real SLD_FCST DAM file of 2026-10-01 held hours 1-2 only (third pass): E2 cleared hours 3-24 at -0.0 and
    said ok. Through the op: the 22 hours are not scored, and the verdict says why."""
    root, _ = world
    _rewrite(root, "load-forecast-dam", lambda r: r["OPR_HR"] in ("1", "2"))
    out = _op(root, "markets", "backcast", "--market", "caiso", "--rung", "E2", "--days", "1", "--limit", "500")
    assert out["ok"] is False
    said = " ".join(out["reasons"])
    assert "22 of 24 hours have a missing input" in said and "demand:CISO" in said, out["reasons"]
    rep = scoreboard(_data(root), "E2", days=1)
    assert rep.ok is False and any("22 of 24 hours have a missing input" in x for x in rep.reasons), rep.reasons


def test_without_ene_slrs_the_exports_are_missing_not_zero(tmp_path):
    """No ENE_SLRS on file: the exports that leave the plate are unknown, never held at 0 and cleared."""
    w = W.market_world(scarcity=False)
    W.write_market(tmp_path, w, slrs=False)
    _, rows = _rows(tmp_path)
    assert {r["solve_status"] for r in rows} == {"missing_input"}
    assert "net_interchange:CISO" in rows[0]["missing"].split("; ")


def test_without_ene_slrs_generation_is_unpublished_not_demand(tmp_path):
    """Demand never stands in for the published generation the inference is fitted to."""
    w = W.market_world(scarcity=False)
    W.write_market(tmp_path, w, slrs=False)
    pub = _data(tmp_path).hour_model().source.aggregates(DAY)
    assert "generation" not in pub or pub["generation"].isna().all()
    assert pub["demand"].notna().all()


# ---- the AS region is read from the file, and no match is refused visibly -----------------------------------------
def test_a_requirement_published_for_the_system_region_reaches_the_plate(tmp_path):
    """A published PRC_AS file can carry AS_CAISO only; a reader that matched AS_CAISO_EXP alone would apply no
    requirement and score no price. Here the spin and non-spin requirements and every price are published for
    AS_CAISO (regulation is required in the Expanded System Region only, `reserves.regulation.enforced_region`)."""
    w = W.market_world(scarcity=False)
    W.write_market(tmp_path, w)
    W.write_reserves(tmp_path, w)
    _rewrite(tmp_path, "dam-as-req", lambda r: True,
             lambda r: {**r, "ANC_REGION": "AS_CAISO"} if r["ANC_TYPE"] in ("SR", "NR") else r)
    _rewrite(tmp_path, "dam-as-prices", lambda r: True, lambda r: {**r, "ANC_REGION": "AS_CAISO"})
    src = _data(tmp_path, fleet=W.fleet_rows()).hour_model().source
    inp = src.hour(DAY, 3)
    assert {r.id: r.quantity for r in inp.requirements} == {
        "reg_up.min.as_expanded_system": 30.0, "reg_down.min.as_expanded_system": 0.0, "spin.min.as_system": 40.0,
        "non_spin.min.as_system": 0.0}
    assert inp.published_mcp["spin@CISO"] == pytest.approx(W.RES_PRICE["SR"])
    assert inp.published_mcp["reg_up@CISO"] == pytest.approx(W.RES_PRICE["RU"])
    assert not inp.missing


def test_a_file_with_no_system_wide_region_is_refused_visibly(tmp_path):
    """Requirements only for a sub-region: the plate cannot apply them, and the hour says so instead of clearing with
    no requirement."""
    w = W.market_world(scarcity=False)
    W.write_market(tmp_path, w)
    _rewrite(tmp_path, "dam-as-req", lambda r: True, lambda r: {**r, "ANC_REGION": "AS_SP26"})
    _, rows = _rows(tmp_path)
    assert {r["solve_status"] for r in rows} == {"missing_input"}
    assert "reserve_requirement:spin (AS_REQ holds only ['AS_SP26'])" in rows[0]["missing"].split("; ")


def test_a_regulation_row_in_a_region_the_market_does_not_require_it_says_so(tmp_path):
    """Every AS_REQ row in AS_CAISO: the Market requires regulation in the Expanded System Region only, so Reg Up and
    Reg Down have no requirement the plate can apply. The hour is refused and says which region the file used (the
    review's point: it read as if no file were there)."""
    w = W.market_world(scarcity=False)
    W.write_market(tmp_path, w)
    _rewrite(tmp_path, "dam-as-req", lambda r: True, lambda r: {**r, "ANC_REGION": "AS_CAISO"})
    _, rows = _rows(tmp_path)
    said = rows[0]["missing"].split("; ")
    assert rows[0]["solve_status"] == "missing_input"
    assert ("reserve_requirement:reg_up (AS_REQ gives it in ['AS_CAISO'] only, where the Market has no reg_up "
            "requirement)") in said
    assert not [x for x in said if x.startswith("reserve_requirement:spin")]  # spin's AS_CAISO row is applied


def test_no_as_req_file_is_a_missing_requirement_not_none(tmp_path):
    w = W.market_world(scarcity=False)
    W.write_market(tmp_path, w, as_req=False)
    _, rows = _rows(tmp_path)
    assert {r["solve_status"] for r in rows} == {"missing_input"}
    assert {f"reserve_requirement:{p}" for p in E2.AS_CODES.values()} <= set(rows[0]["missing"].split("; "))


# ---- a price the plate never cleared is not $0 ----------------------------------------------------------------------
def test_a_reserve_nothing_offers_has_no_price_on_the_plate(tmp_path):
    """Pooled, a 50 MW non-spin requirement and no non-spin offer: mcp:non_spin@CISO must not be reported as 0.0 against
    the published price. The product is unmodelled (offline MW could meet it), so its MCP is missing."""
    w = W.market_world(scarcity=False)
    W.write_market(tmp_path, w)
    W.write_as_req(tmp_path, DAY, {"NR": 50.0})
    _, rows = _rows(tmp_path, "all_on")
    assert {r["solve_status"] for r in rows} == {"Optimal"}
    assert all(math.isnan(r["mcp:non_spin@CISO"]) for r in rows)


def test_reg_up_beside_an_offered_spin_is_unmodelled_and_a_spin_shortage_prices_at_its_scarcity_value(tmp_path):
    """Through CAISO's own rows. Spin offers 100 MW (the $80 unit, which runs for no energy here) against a
    200 MW Spin requirement; Reg Up is required (30 MW) with no Reg Up offer. Free headroom on Reg Up would also serve
    Spin, so Reg Up is left out (unmodelled) and its MCP is missing, never reported. Spin is short 100 MW
    and prices at its scarcity value: 10% of the $1,000 soft cap = $100/MW (Tariff 27.1.2.3.5, Scarcity Demand Curve
    Value Tables; params demand_curves.csv `scarcity.spin.pct_of_cap`, `scarcity.cap_basis`)."""
    w = W.market_world(scarcity=False)
    W.write_market(tmp_path, w)
    W.write_reserves(tmp_path, w)  # RU and SR offers on 800005, RU 30 MW and SR 40 MW required
    W.write_as_req(tmp_path, DAY, {"RU": 30.0, "SR": 200.0})
    header, rows = W.bid_rows(DAY, (("900003", "800005", "GENERATOR", "SR", W.published(((100.0, 2.0),)), None),))
    _, span = W._stamp(DAY)
    W._zip(tmp_path / "pub-bid-dam" / DAY.isoformat() / f"{span}_PUB_DAM_GRP_N_N_v3_csv.zip",
           {f"{span}_PUB_BID_DAM_v3.csv": W._csv(header, rows)})
    _, out = _rows(tmp_path, "all_on", fleet=W.fleet_rows())
    three = next(r for r in out if r["hour"] == 3)
    assert three["solve_status"] == "Optimal"
    assert math.isnan(three["mcp:reg_up@CISO"])
    assert three["mcp:spin@CISO"] == pytest.approx(100.0, abs=1e-3)


def test_net_interchange_is_an_input_and_not_scored(world):
    """`net_interchange:pool` was the published exports held fixed, scored against themselves (error 0 always)."""
    root, _ = world
    m = _data(root).hour_model()
    assert not [k for k in m.scored_metrics() if k.startswith("net_interchange:")]
    assert "lambda:CISO" in m.scored_metrics() and "generation:pool" in m.scored_metrics()


def test_a_row_says_when_the_plate_priced_an_area_at_its_cap(tmp_path):
    """The shared `at_cap:<area>` column: the scarcity hour of the known world clears at the $1,000 soft cap."""
    w = W.market_world()
    W.write_market(tmp_path, w)
    _, rows = _rows(tmp_path)
    by = {r["hour"]: r for r in rows}
    assert by[W.SCARCE_HE]["at_cap:CISO"] == 1.0 and by[3]["at_cap:CISO"] == 0.0


# ---- with no constraint file the prices class the hour --------------------------------------------------------------
def test_with_no_constraint_file_a_congested_hour_is_not_uncongested(tmp_path):
    """No PRC_NOMOGRAM on file and HE13 published with $4 of congestion at one node: the hour must not get binding 0 and
    the class 'uncongested', where E2's one bar sits. The published congestion component classes it, as E0 does."""
    w = W.market_world(scarcity=False)
    W.write_market(tmp_path, w)
    _rewrite(tmp_path, "dam-lmp-grp", lambda r: True, lambda r: {**r, "MW": "4"} if (
        r["XML_DATA_ITEM"] == "LMP_CONG_PRC" and r["OPR_HR"] == "13" and r["NODE"] == "PACE_SYN_1") else r)
    assert not (tmp_path / "dam-nomogram").exists()
    _, rows = _rows(tmp_path)
    by = {r["hour"]: r for r in rows}
    assert by[13]["hour_class"] != "uncongested" and by[3]["hour_class"] == "uncongested"


# ---- a blank self-schedule MW is an issue, and the hour's floor is unknown -----------------------------------------
def _self_schedule(day, sc, res, rtype, mw: str, he: int) -> list:
    loc = lambda t: t.astimezone(W.MO.PT).strftime("%Y-%m-%dT%H:%M:%S")  # noqa: E731
    a = next(x for h, x in W.MO.hours(day) if h == he)
    b = a + timedelta(hours=1)
    return [loc(a), loc(b), W.MO.gmt(a), W.MO.gmt(b), f"{day.isoformat()} 00:00:00.0", "DAM", rtype, sc, res, loc(a),
            loc(b), W.MO.gmt(a), W.MO.gmt(b), "", "", "", "EN", mw, "", "", "", "", "", "", "", "", "", ""]


def test_a_blank_self_schedule_mw_is_reported_and_its_hour_is_not_cleared(tmp_path):
    """A published row can carry a self-schedule with an empty SELFSCHEDMW; it must never read as no self-schedule,
    with no issue."""
    w = W.market_world(scarcity=False)
    W.write_market(tmp_path, w)
    header, rows = W.bid_rows(DAY)
    rows.append(_self_schedule(DAY, "900004", "800006", "INTERTIE", "", 7))
    _, span = W._stamp(DAY)
    z = W._zip(tmp_path / "pub-bid-dam" / DAY.isoformat() / f"{span}_PUB_DAM_GRP_N_N_v3_csv.zip",
               {f"{span}_PUB_BID_DAM_v3.csv": W._csv(header, rows)})
    res = bids.parse(z)
    assert [i for i in res.issues if i.kind == "missing" and "SELFSCHEDMW" in i.detail], res.issues
    _, out = _rows(tmp_path)
    by = {r["hour"]: r for r in out}
    assert by[7]["solve_status"] == "missing_input" and "self_schedule_mw" in by[7]["missing"]
    assert by[8]["solve_status"] == "Optimal"


# ---- what a stored row depends on re-clears it ----------------------------------------------------------------------
def test_a_corrected_ene_slrs_file_re_clears_the_stored_day(world):
    """ENE_SLRS (the published generation the inference fits and the exports the plate holds) is in the stamp: after a
    corrected file the op must not serve the stored rows as current, so `--stored` finds none current."""
    root, _ = world
    first = _op(root, "markets", "backcast", "--market", "caiso", "--rung", "E2", "--days", "1")
    assert first["days"] == [DAY.isoformat()]
    _rewrite(root, "dam-slrs", lambda r: True,
             lambda r: {**r, "MW": str(float(r["MW"]) + 5.0)} if r["XML_DATA_ITEM"] == "ISO_TOT_EXP_MW" else r)
    stored = _op(root, "markets", "backcast", "--market", "caiso", "--rung", "E2", "--days", "1", "--stored")
    assert stored["days"] == [] and [x["day"] for x in stored["days_without_data"]] == [DAY.isoformat()], stored


def test_a_file_rewritten_in_place_changes_the_stamp_by_its_content(world):
    """Same name, size and modification time, other bytes: a package id of (name, size, mtime) alone would not move."""
    root, _ = world
    (z,) = sorted((root / "load-forecast-dam" / DAY.isoformat()).glob("*.zip"))
    with zipfile.ZipFile(z) as f:
        (name,) = f.namelist()
        text = f.read(name).decode()

    def stored(body: str) -> None:  # uncompressed, so one changed byte keeps the file's size
        with zipfile.ZipFile(z, "w", zipfile.ZIP_STORED) as f:
            f.writestr(name, body)

    stored(text)
    st = z.stat()
    m = _data(root).hour_model()
    before = m.stamp("inferred", DAY)
    demand = m.source.hour(DAY, 1).demand["CISO"]
    j = text.index("SYS_FCST_DA_MW,3.8,") + len("SYS_FCST_DA_MW,3.8,")  # the first row's MW: CISO, HE1
    assert text[j:].startswith(str(int(demand)))
    stored(text[:j] + ("9" if text[j] != "9" else "8") + text[j + 1:])  # its first digit changed, the length kept
    os.utime(z, ns=(st.st_atime_ns, st.st_mtime_ns))
    assert z.stat().st_size == st.st_size and z.stat().st_mtime_ns == st.st_mtime_ns
    assert m.stamp("inferred", DAY) != before
    # and the live source reads the new bytes, so rows cleared under the new stamp are cleared on them (review point)
    assert m.source.hour(DAY, 1).demand["CISO"] != demand
    assert m.source.hour(DAY, 1).demand == _data(root).hour_model().source.hour(DAY, 1).demand


def test_a_parameter_edit_moves_the_stamp_where_the_tables_are_read(tmp_path, world, monkeypatch):
    """The tables are data files inside the package (`src/chatlmp_caiso/params`), outside what the import graph sees,
    and the model can be built with no market registry (this process): the source names them. A stamp that named only
    the modules and no table would leave a soft-cap correction unseen."""
    root, _ = world
    copy = tmp_path / "params"
    shutil.copytree(ROOT / "src" / "chatlmp_caiso" / "params", copy)
    monkeypatch.setattr(CaisoData, "params_dir", lambda self: copy)
    m = _data(root).hour_model()
    before = m.stamp("inferred", DAY)
    caps = copy / "caps.csv"
    caps.write_text(caps.read_text().replace("bid.energy.soft_cap,1000,", "bid.energy.soft_cap,60,", 1))
    assert m.stamp("inferred", DAY) != before


def test_a_parameter_correction_re_clears_through_the_op(tmp_path, world):
    """The same through the op: the soft cap corrected in the tables, E2 run again. In a copy of the package (never the
    repository's own tables) the stored rows are then not current. With the plug-in loaded the shared stamp reads the
    tables through `MarketData.params_dir()` too: this guards the path a user meets."""
    root, _ = world
    box = ROOT / "sandbox" / "params-edit" / tmp_path.name
    if box.exists():
        shutil.rmtree(box)
    shutil.copytree(ROOT / "src", box / "src")  # the tables come with it (src/chatlmp_caiso/params)
    env = {"PYTHONPATH": str(box / "src")}
    first = _op(root, "markets", "backcast", "--market", "caiso", "--rung", "E2", "--days", "1", env_extra=env)
    assert first["days"] == [DAY.isoformat()]
    caps = box / "src" / "chatlmp_caiso" / "params" / "caps.csv"
    text = caps.read_text()
    row = next(x for x in text.splitlines() if x.startswith("bid.energy.soft_cap,"))
    caps.write_text(text.replace(row, row.replace("bid.energy.soft_cap,1000,", "bid.energy.soft_cap,60,", 1)))
    stored = _op(root, "markets", "backcast", "--market", "caiso", "--rung", "E2", "--days", "1", "--stored",
                 env_extra=env)
    assert stored["days"] == [], stored
    shutil.rmtree(box)


def test_changed_inputs_in_a_live_process_are_inferred_again(world):
    """A commitment cache keyed on (variant, day) alone would let a live process re-clear changed inputs on the old
    commitment. The shared cache is keyed on the day's stamp."""
    root, _ = world
    m = _data(root).hour_model()
    (before,) = m.run_hours("inferred", DAY, [3])
    _rewrite(root, "dam-slrs", lambda r: True,
             lambda r: {**r, "MW": str(float(r["MW"]) * 1.3)} if r["XML_DATA_ITEM"] == "ISO_TOT_GEN_MW" else r)
    (live,) = m.run_hours("inferred", DAY, [3])
    (fresh,) = _data(root).hour_model().run_hours("inferred", DAY, [3])
    assert fresh["pub:generation:pool"] == pytest.approx(1.3 * before["pub:generation:pool"])
    assert fresh["capacity_available:pool"] != pytest.approx(before["capacity_available:pool"])
    for col in ("capacity_available:pool", "pub:generation:pool", "generation:pool", "lam:CISO"):
        assert live[col] == pytest.approx(fresh[col]), col
