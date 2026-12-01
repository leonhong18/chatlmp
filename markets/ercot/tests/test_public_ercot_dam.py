"""The DAM back-cast and the day-ahead forecast from your own ERCOT reports, on invented files written at test time
(never real ERCOT or EIA data). Every path the modules write is redirected into the test's temporary folder."""
from __future__ import annotations

import datetime as dt
import zipfile

import numpy as np
import pandas as pd
import pytest

OD = dt.date(2026, 9, 20)  # an invented Operating Day (after RTC+B)


@pytest.fixture
def work(tmp_path, monkeypatch):
    """Report folders and every derived path under tmp_path."""
    from chatlmp_market_ercot import reports
    from chatlmp_market_ercot.backcast import asdemand, disclosure, headroom, model
    from chatlmp_market_ercot.forecast import binding, board, tables

    rep, w = tmp_path / "reports", tmp_path / "work"
    rep.mkdir()
    (rep / "SYNTHETIC").write_text("Invented values in ERCOT's and EIA's report layouts, for tests only.\n")
    monkeypatch.setenv("CHATLMP_MARKET_ERCOT_REPORTS", str(rep))
    monkeypatch.setenv("CHATLMP_MARKET_ERCOT_EIA930", str(tmp_path / "no-eia930"))
    for mod, attr, val in ((reports, "WORK", w), (disclosure, "CACHE", w / "backcast" / "disclosure"),
                           (headroom, "PATH", w / "backcast" / "headroom.parquet"),
                           (model, "RESULTS", w / "backcast" / "results"),
                           (asdemand, "PLAN_PATH", w / "backcast" / "as_plan.parquet"),
                           (tables, "TABLES", w / "forecast" / "tables"), (board, "CACHE", w / "forecast" / "cache"),
                           (binding, "STORE", w / "forecast" / "constraints"), (binding, "_PANEL", None)):
        monkeypatch.setattr(mod, attr, val)
    monkeypatch.setattr(disclosure, "_INDEX", {"files": (), "map": {}})
    model._published_at.cache_clear()
    asdemand.archived.cache_clear()
    asdemand.plan.cache_clear()
    return rep


def _zip(folder, name, frame):
    """An ERCOT-style download: a zip holding one CSV."""
    p = folder / f"{name}.zip"
    with zipfile.ZipFile(p, "w") as z:
        z.writestr(name.replace("_csv", ".csv"), frame.to_csv(index=False))
    return p


def _mis(stamp: str, token: str) -> str:
    return f"cdr.00099999.0000000000000000.{stamp}.{token}_csv"


# ---- the report index and readers ----------------------------------------------------------------------------------
def test_files_are_recognised_by_report_token_in_any_layout(work):
    from chatlmp_market_ercot import reports

    (work / "a" / "b").mkdir(parents=True)
    lam = pd.DataFrame({"DeliveryDate": ["09/20/2026"], "HourEnding": ["1:00"], "SystemLambda": ["20.5"],
                        "DSTFlag": ["N"]})
    _zip(work / "a" / "b", "123__" + _mis("20260919.124721326", "DAMSYSLAMBDANP4523"), lam)
    _zip(work, _mis("20260919.124722324", "DAMSPNP4190"), pd.DataFrame({"x": [1]}))
    (work / "venv").mkdir()
    _zip(work / "venv", _mis("20260919.124722324", "DAMSPNP4190"), pd.DataFrame({"x": [1]}))  # skipped folder
    (work / "notes.zip").write_bytes(b"not a report")
    idx = reports.index(refresh=True)
    assert [p.parent.name for p in idx["dam_lambda"]] == ["b"] and len(idx["dam_spp"]) == 1
    assert reports.posted(idx["dam_lambda"][0].name) == "2026-09-19T12:47:21"
    d = {x["family"]: x for x in reports.describe()}
    assert d["dam_lambda"]["files"] == 1 and d["dam_lambda"]["report"] == "NP4-523-CD"
    assert "/" not in str(d["dam_lambda"]["newest_posted"])  # no paths in the description


def test_lambda_reader_takes_the_newest_posting_and_drops_the_repeated_hour(work):
    from chatlmp_market_ercot import reports

    def f(price, dst="N"):
        return pd.DataFrame({"DeliveryDate": ["11/01/2026"] * 2, "HourEnding": ["01:00", "02:00"],
                             "SystemLambda": [price, "99"], "DSTFlag": ["N", "Y"]})
    _zip(work, _mis("20261031.124700000", "DAMSYSLAMBDANP4523"), f("21.0"))
    _zip(work, _mis("20261031.150000000", "DAMSYSLAMBDANP4523"), f("22.0"))  # a later re-posting of the same day
    reports.index(refresh=True)
    lam = reports.dam_lambda()
    assert lam[["he", "price"]].values.tolist() == [[1, 22.0]]


def test_hub_prices_take_daily_files_over_the_yearly_workbook(work):
    pytest.importorskip("openpyxl")
    from chatlmp_market_ercot import reports

    yearly = pd.DataFrame({"Delivery Date": ["09/19/2026", "09/20/2026"], "Hour Ending": ["01:00", "01:00"],
                           "Repeated Hour Flag": ["N", "N"], "Settlement Point": ["HB_NORTH", "HB_NORTH"],
                           "Settlement Point Price": [10.0, 11.0]})
    xlsx = work / "DAMLZHBSPP_2026.xlsx"
    with pd.ExcelWriter(xlsx, engine="openpyxl") as w:
        yearly.to_excel(w, sheet_name="Sep", index=False)
    with zipfile.ZipFile(work / "DAMLZHBSPP_2026.zip", "w") as z:
        z.write(xlsx, xlsx.name)
    xlsx.unlink()
    daily = pd.DataFrame({"DeliveryDate": ["09/20/2026"], "HourEnding": ["01:00"], "SettlementPoint": ["HB_NORTH"],
                          "SettlementPointPrice": [" 12.50"], "DSTFlag": ["N"]})
    _zip(work, _mis("20260919.124722324", "DAMSPNP4190"), daily)
    reports.index(refresh=True)
    got = reports.dam_hub_prices(["HB_NORTH"]).set_index("date")["price"]
    assert got[pd.Timestamp("2026-09-19")] == 10.0 and got[pd.Timestamp("2026-09-20")] == 12.5


# ---- an invented 60-Day DAM Disclosure package ---------------------------------------------------------------------
def _package(folder, od=OD):
    """INVENTED: two generators (A: 0-100 MW from $10 to $20; B: 0-100 MW at $30) and one energy bid curve of 150 MW at
    $100, in the 60-Day DAM Disclosure's layout, every hour the same. The copper plate clears A fully and B at 50 MW:
    λ = $30."""
    day = od.strftime("%m/%d/%Y")
    hours = [f"{h:02d}:00" for h in range(1, 25)]
    gen = []
    for name, sp, q, p, aw in (("GEN_A", "SP_A", (0, 100), (10, 20), 100), ("GEN_B", "SP_B", (0, 100), (30, 30), 50)):
        for he in hours:
            gen.append({"Delivery Date": day, "Hour Ending": he, "Resource Name": name, "Resource Type": "SCGT90",
                        "QSE": "QX", "Settlement Point Name": sp, "Resource Status": "ON", "HSL": 100, "LSL": 0,
                        "Start Up Hot": "", "Awarded Quantity": aw, "Energy Settlement Point Price": 30.0,
                        "RegUp Awarded": 0, "RegUp MCPC": 0.5, "QSE submitted Curve-MW1": q[0],
                        "QSE submitted Curve-Price1": p[0], "QSE submitted Curve-MW2": q[1],
                        "QSE submitted Curve-Price2": p[1]})
    eb = [{"Delivery Date": day, "Hour Ending": he, "QSE Name": "QY", "Settlement Point": "LZ_X",
           "Energy Only Bid ID": "B1", "Block/Curve indicator": "C", "Multi-Hour Block Indicator": "N",
           "Energy Only Bid MW1": 0, "Energy Only Bid Price1": 100, "Energy Only Bid MW2": 150,
           "Energy Only Bid Price2": 100} for he in hours]
    eb_aw = [{"Delivery Date": day, "Hour Ending": he, "QSE Name": "QY", "Settlement Point": "LZ_X",
              "Energy Only Bid ID": "B1", "Energy Only Bid Award in MW": -150, "Settlement Point Price": 30.0}
             for he in hours]
    tag = (od + dt.timedelta(days=60)).strftime("%d-%b-%y").upper()
    name = f"ext.00013051.0000000000000000.{(od + dt.timedelta(days=60)).strftime('%Y%m%d')}.053201191.60_Day_DAM_Disclosure.zip"
    with zipfile.ZipFile(folder / name, "w") as z:
        z.writestr(f"60d_DAM_Gen_Resource_Data-{tag}.csv", pd.DataFrame(gen).to_csv(index=False))
        z.writestr(f"60d_DAM_EnergyBids-{tag}.csv", pd.DataFrame(eb).to_csv(index=False))
        z.writestr(f"60d_DAM_EnergyBidAwards-{tag}.csv", pd.DataFrame(eb_aw).to_csv(index=False))
    return folder / name


def _published(folder, od=OD):
    """INVENTED: the day's System λ (NP4-523-CD) and hub prices (NP4-190-CD), all hubs at $30.02, λ $30.01."""
    day = od.strftime("%m/%d/%Y")
    stamp = (od - dt.timedelta(days=1)).strftime("%Y%m%d") + ".124721326"
    lam = pd.DataFrame({"DeliveryDate": day, "HourEnding": [f"{h}:00" for h in range(1, 25)], "SystemLambda": 30.01,
                        "DSTFlag": "N"})
    _zip(folder, _mis(stamp, "DAMSYSLAMBDANP4523"), lam)
    pts = ["HB_HOUSTON", "HB_NORTH", "HB_SOUTH", "HB_WEST", "HB_PAN", "HB_BUSAVG"]
    spp = pd.DataFrame([{"DeliveryDate": day, "HourEnding": f"{h:02d}:00", "SettlementPoint": p,
                         "SettlementPointPrice": 30.02, "DSTFlag": "N"} for h in range(1, 25) for p in pts])
    _zip(folder, _mis(stamp, "DAMSPNP4190"), spp)


def test_package_is_found_by_its_delivery_date_and_parsed_once(work):
    from chatlmp_market_ercot import reports
    from chatlmp_market_ercot.backcast import disclosure as D

    _package(work)
    reports.index(refresh=True)
    assert D.operating_days() == [OD]
    assert D.package_id(OD).endswith(".60_Day_DAM_Disclosure.zip:" + str((work / D._index()[OD].name).stat().st_size))
    assert D.hours(OD) == list(range(1, 25))
    T = D.load(OD, which=D.CLEARING_TABLES)
    assert len(T["gen"]) == 48 and T["gen_as"].empty and T["esr"].empty
    assert D.settlement_point_prices(T).price.eq(30.0).all()


def test_the_copper_plate_clears_the_invented_hour_at_the_marginal_offer(work):
    from chatlmp_market_ercot import reports
    from chatlmp_market_ercot.backcast import disclosure as D
    from chatlmp_market_ercot.backcast.clear import HourInputs, Options, clear

    _package(work)
    reports.index(refresh=True)
    H = D.hour(D.load(OD, which=D.CLEARING_TABLES), 9)
    r = clear(HourInputs(9, H, as_req=dict.fromkeys(D.PRODUCTS, 0.0)), Options(cap="curve"))
    assert r.status == "Optimal" and r.lam == pytest.approx(30.0, abs=0.01)
    mw = r.energy.set_index("resource").mw
    assert mw["GEN_A"] == pytest.approx(100.0, abs=0.01) and mw["GEN_B"] == pytest.approx(50.0, abs=0.01)


def test_harness_stores_stamped_rows_scores_them_and_resumes(work):
    from chatlmp_markets.backcast import check_model

    from chatlmp_market_ercot import reports
    from chatlmp_market_ercot.backcast import ladder, model as M

    _package(work)
    _published(work)
    reports.index(refresh=True)
    assert check_model(M.ErcotDamModel()) == []
    src = M.ErcotDamModel().engine_sources()
    assert any(k.endswith("backcast/clear.py") for k in src) and any(k.endswith("engine/asdc.py") for k in src)
    assert not any("ladder" in k for k in src)  # scoring is not a clearing input
    h = M.harness(pool=False)
    rows = h.run({OD: [9, 10]}, "curve")
    assert sorted(rows.he) == [9, 10] and rows.stamp.nunique() == 1
    assert h.todo({OD: [9, 10]}, "curve") == {}  # stored and current: nothing left to clear
    got = M.load("curve", [OD]).set_index("he")
    assert got.lam[9] == pytest.approx(30.0, abs=0.01) and got.pub_lambda[9] == 30.01
    assert got.hub_range[9] == 0 and M.hour_class(got.reset_index().iloc[0].to_dict()) == "uncongested"
    assert got.res_mae[9] == pytest.approx(0.0, abs=0.01)
    assert np.isfinite(got.frozen_h_mae[10]) and np.isnan(got.frozen_h_mae[9])  # hour-to-hour needs the hour before
    sb, summary = ladder.scoreboard("curve", write=True)
    assert summary["hours"] == 2 and summary["publishable"] is False and "E3" in summary["not_run"]
    assert summary["notice"] == reports.NOTICE and reports.TERMS_NOTE in summary["citation"]
    assert sb.stat("E2", "lambda:published", "uncongested", "median") == pytest.approx(0.01, abs=0.011)
    assert (reports.WORK / "backcast" / "scoreboard-curve.json").is_file()
    assert reports.NOTICE in (reports.WORK / "backcast" / "scoreboard-curve.md").read_text()


def test_e3_is_declared_unavailable_with_its_reason():
    from chatlmp_market_ercot.backcast import ladder

    e3 = next(r for r in ladder.RUNGS if r.id == "E3")
    assert e3.config["available"] is False and "station" in e3.config["why"]


def test_asof_vintage_is_the_newest_posting_before_the_issue(work):
    """The physical simulation's wind and solar: the newest STWPF posting at or before 09:00 the day before."""
    from chatlmp_market_ercot import reports

    def wind(value):
        return pd.DataFrame({"DELIVERY_DATE": ["11/02/2026"] * 2 + ["11/01/2026"], "HOUR_ENDING": ["01", "02", "01"],
                             "STWPF_SYSTEM_WIDE": [value, value + 1, 5.0], "DSTFlag": ["N", "N", "N"]})
    _zip(work, _mis("20261101.075500000", "WPPHRLYAVGACTGEONP4742"), wind(100.0))
    _zip(work, _mis("20261101.085500000", "WPPHRLYAVGACTGEONP4742"), wind(200.0))
    _zip(work, _mis("20261101.095500000", "WPPHRLYAVGACTGEONP4742"), wind(300.0))  # after the issue: not seen
    reports.index(refresh=True)
    v, pub = reports.asof_column("wind", "STWPF_SYSTEM_WIDE", dt.date(2026, 11, 2), "2026-11-01T09:00:00")
    assert pub == "2026-11-01T08:55:00" and v[:2].tolist() == [200.0, 201.0] and np.isnan(v[2:]).all()
    v, pub = reports.asof_column("wind", "STWPF_SYSTEM_WIDE", dt.date(2026, 11, 3), "2026-11-02T09:00:00")
    assert pub is None and np.isnan(v).all()


# ---- the forecast --------------------------------------------------------------------------------------------------
def test_ridge_forecasts_are_as_of(tmp_path):
    """Overwriting the target day and every later day with garbage changes no forecast up to and including it."""
    from chatlmp_market_ercot.forecast import ridge

    rng = np.random.default_rng(3)
    n = 500
    days = np.arange(np.datetime64("2024-01-01"), np.datetime64("2024-01-01") + n)
    base = 30 + 10 * np.sin(np.arange(24) / 24 * 2 * np.pi)
    A = base[None, :] + rng.normal(0, 3, (n, 24)) + np.linspace(0, 5, n)[:, None]
    lf = 50000 + 1000 * rng.normal(size=(n, 24))
    test = np.arange(400, n)
    ref = ridge.run(A, None, days, lf, test)
    k = 450
    A2, lf2 = A.copy(), lf.copy()
    A2[k:] = 1e4
    lf2[k + 1:] = -1.0
    got = ridge.run(A2, None, days, lf2, test)
    for m in ridge.METHODS:
        np.testing.assert_allclose(got[m][400:k + 1], ref[m][400:k + 1], equal_nan=True)
    assert np.isfinite(ref["ridge_lf"][420]).all() and np.isfinite(ref["ridge"][420]).all()


def _invented_prices(work, start, n):
    """INVENTED: n days of hub and load-zone DAM prices in one NP4-190-CD-shaped file."""
    from chatlmp_market_ercot.forecast import tables

    rows = [{"DeliveryDate": (start + dt.timedelta(days=i)).strftime("%m/%d/%Y"), "HourEnding": f"{h:02d}:00",
             "SettlementPoint": p, "SettlementPointPrice": 20 + h + j + (i % 7), "DSTFlag": "N"}
            for i in range(n) for h in range(1, 25) for j, p in enumerate(tables.POINTS)]
    _zip(work, _mis((start + dt.timedelta(days=n - 1)).strftime("%Y%m%d") + ".124722324", "DAMSPNP4190"), pd.DataFrame(rows))


def test_constraint_layer_scores_only_reported_days(work):
    """INVENTED DAM shadow prices: pair A binds HE17-20 every day (chronic), pair B at HE10 every other day; one day's
    file is missing, so that day is unknown, never scored as a day nothing bound."""
    from chatlmp_market_ercot import reports
    from chatlmp_market_ercot.forecast import binding as B, layerb, tables

    start, n = dt.date(2026, 9, 1), 24
    _invented_prices(work, start, n)
    for i in range(n):
        d = start + dt.timedelta(days=i)
        if i == 18:
            continue  # no file for this day
        rows = [{"DeliveryDate": d.strftime("%m/%d/%Y"), "HourEnding": f"{h:02d}:00", "ConstraintID": 1,
                 "ConstraintName": "ELEM_A", "ContingencyName": "SCONT1", "ConstraintLimit": 100, "ConstraintValue": 100,
                 "ViolationAmount": 0, "ShadowPrice": 12.5, "FromStation": "STA1", "ToStation": "STA2",
                 "FromStationkV": 345, "ToStationkV": 345, "DeliveryTime": "", "DSTFlag": "N"} for h in range(17, 21)]
        if i % 2 == 0:
            rows.append(rows[0] | {"HourEnding": "10:00", "ConstraintName": "ELEM_B", "ShadowPrice": 3.0})
        _zip(work, _mis((d - dt.timedelta(days=1)).strftime("%Y%m%d") + ".124939276", "DASPBCNP4191"),
             pd.DataFrame(rows))
    reports.index(refresh=True)
    tables.build(verbose=False)
    p = B.panel()
    assert len(p.days) == n and len(p.keys) == 2 and not p.observed[18].any() and p.observed[17].all()
    assert (B.STORE / "dam_constraints.parquet").is_file()  # the history outlives the files
    out = layerb.run(log=lambda *_: None, write=False)
    assert out["window"]["days"] == n - layerb.TEST_FROM - 1  # the missing day is not scored
    pers = out["binding"]["regimes"]["chronic"]["persistence"]
    assert pers["recall"] == pytest.approx(1.0) and pers["precision"] == pytest.approx(1.0)
    assert out["panel"]["zones_known"] == 0 and out["publishable"] is False and out["notice"] == reports.NOTICE
    assert "ELEM_A" not in str(out)  # the board holds aggregates, no constraint name
    fc = layerb.forecast()
    assert {r["pair"] for r in fc} >= {"ELEM_A | SCONT1"} and {r["he"] for r in fc if r["pair"].startswith("ELEM_A")} \
        == {17, 18, 19, 20}


def test_tables_and_a_forecast_from_invented_daily_files(work):
    from chatlmp_market_ercot import reports
    from chatlmp_market_ercot.forecast import board, tables

    start = dt.date(2026, 6, 1)
    pts = tables.POINTS
    rows = []
    for i in range(45):
        d = start + dt.timedelta(days=i)
        for h in range(1, 25):
            for j, p in enumerate(pts):
                rows.append({"DeliveryDate": d.strftime("%m/%d/%Y"), "HourEnding": f"{h:02d}:00",
                             "SettlementPoint": p, "SettlementPointPrice": 20 + h + j + (i % 7), "DSTFlag": "N"})
    _zip(work, _mis("20260716.124722324", "DAMSPNP4190"), pd.DataFrame(rows))
    reports.index(refresh=True)
    meta = tables.build(verbose=False)
    assert meta["dam"]["first"] == "2026-06-01" and meta["lambda"]["days"] == 0 and meta["gas"] is None
    m = tables.load_market()
    assert m.gas is None and m.days[-1] == np.datetime64("2026-07-16")  # the next operating day after the last
    fc = board.forecast()
    assert fc["target"] == "2026-07-16" and "published" not in fc["series"]["HB_NORTH"]
    assert fc["notice"] == reports.NOTICE
    assert fc["series"]["HB_NORTH"]["naive_w1"][0] == 20 + 1 + 0 + ((44 - 6) % 7)
    replay = board.forecast("2026-07-10")
    assert replay["series"]["HB_NORTH"]["published"][0] == 20 + 1 + 0 + (39 % 7)
    sc = board.score("full", m, gas=False)
    assert sc["notice"] == reports.NOTICE and reports.TERMS_NOTE in sc["citation"]


def test_every_documented_command_explains_what_is_missing_on_a_clean_install(work, capsys):
    """With no report file at all, each command of docs/dam.md either runs (`reports`) or says what is missing and
    stops with exit status 1: never a traceback."""
    from chatlmp_market_ercot.backcast.__main__ import run as backcast
    from chatlmp_market_ercot.forecast.__main__ import run as forecast

    assert backcast(["reports"]) == 0
    for argv in (["flags"], ["cache"], ["day", "2026-09-15", "--hours", "9-10"], ["run", "--plan", "lambda"],
                 ["score"]):
        assert backcast(argv) == 1, argv
        assert "60-Day DAM Disclosure" in capsys.readouterr().err
    for argv in (["build"], ["backtest"], ["day"], ["constraints"], ["constraints-day"], ["physical"]):
        assert forecast(argv) == 1, argv
        err = capsys.readouterr().err
        assert "NP4-180-ER" in err or "NP4-190-CD" in err, (argv, err)


def test_the_physical_simulation_with_no_day_to_simulate_says_so_without_a_traceback(work, tmp_path, capsys):
    """A wind forecast file posted after your last DAM day leaves no day to simulate: one error line and exit status
    1, never a traceback; the score of no rows is an empty score."""
    from chatlmp_market_ercot import reports
    from chatlmp_market_ercot.forecast import physical, tables
    from chatlmp_market_ercot.forecast.__main__ import run as forecast

    start = dt.date(2026, 6, 1)  # INVENTED: 45 days of DAM hub prices
    rows = [{"DeliveryDate": (start + dt.timedelta(days=i)).strftime("%m/%d/%Y"), "HourEnding": f"{h:02d}:00",
             "SettlementPoint": p, "SettlementPointPrice": 20 + h + j, "DSTFlag": "N"}
            for i in range(45) for h in range(1, 25) for j, p in enumerate(tables.POINTS)]
    _zip(work, _mis("20260716.124722324", "DAMSPNP4190"), pd.DataFrame(rows))
    _zip(work, _mis("20270101.090000000", "WPPHRLYAVGACTNP4732"), pd.DataFrame({"x": ["not a forecast"]}))
    reports.index(refresh=True)
    tables.build(verbose=False)
    case = tmp_path / "case"  # INVENTED: present, never read (no day reaches the solve)
    case.mkdir()
    for f in ("case.npz", "case.json"):
        (case / f).write_bytes(b"")
    assert forecast(["physical", "--case", str(case), "--no-gas"]) == 1
    err = capsys.readouterr().err
    assert "no day to simulate" in err and "Traceback" not in err
    s = physical.score(pd.DataFrame(), gas=False)
    assert s["hours"] == 0 and s["unsolved_hours"] == 0 and s["publishable"] is False


def test_a_solve_with_relaxed_limits_never_reads_as_plain_optimal():
    from chatlmp_market_ercot.forecast.physical import status_text

    assert status_text("Optimal", 0) == "Optimal"
    assert status_text("Optimal", 3) == "Optimal only with 3 branch limits relaxed at their penalty"
