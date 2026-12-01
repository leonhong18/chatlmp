"""The hourly time-series runner (docs/timeseries.md) on an inputs file: the bundled synthetic Texas2k day
(examples/timeseries/texas2k-day.csv). A plug-in's own inputs provider is tested in its own suite.

- the inputs file: its format, how it maps onto a case (areas, the system, wind and solar regions), its errors;
- every hour is the SCOPF of its own inputs and topology (no coupling), and warm starts (shared LU and prepared
  contingency model, the previous hour's rows as seeds) give the cold result; the worker pool gives the serial one;
- an outage window changes only its hours' topology;
- the `timeseries` command: Parquet per hour, the run cache, an edited file is a new run, a day the file lacks;
- the API: start from a session, read an hour, the inputs listing and an uploaded file.
"""
import datetime as dt
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from chatlmp.engine.network import topology
from chatlmp.engine.scopf import ScopfOptions, prepare, solve_scopf
from chatlmp.model.case import BUS_AREA, PD
from chatlmp.session import Session
from chatlmp.timeseries import provider as P
from chatlmp.timeseries.files import FileInputs, parse
from chatlmp.timeseries.runner import TimeseriesOptions, plan_run, run

EXAMPLE = (Path(__file__).resolve().parents[1] / "examples" / "timeseries" / "texas2k-day.csv").resolve()  # the solver's bundled file (examples/ links to it)
D = dt.date(2026, 10, 10)


def opts(**kw) -> TimeseriesOptions:
    return TimeseriesOptions(inputs=str(EXAMPLE), **kw)


def _priced(case) -> np.ndarray:
    has_gen = np.zeros(case.nb, bool)
    has_gen[case.gen_bus] = True
    return (case.bus[:, PD] != 0) | has_gen


def _csv(tmp_path, text: str, name="in.csv") -> Path:
    f = tmp_path / name
    f.write_text(text)
    return f


# ---- the inputs file --------------------------------------------------------------------------------------------
def test_the_bundled_day_on_texas2k(texas):
    src = FileInputs(EXAMPLE)
    cov = src.coverage()
    assert cov["first"] == "2026-10-10T01" and cov["last"] == "2026-10-10T24" and cov["hours"] == 24
    assert src.default_start() == D and cov["installed"]["wind:SYSTEM"] == 40000
    prof = src.profile(texas)
    assert prof.kind == "area" and prof.basis == "shape"
    names = {int(a): n for a, n in texas.area_names.items()}
    assert all(prof.region[b] == names[int(texas.bus[b, BUS_AREA])] for b in range(0, texas.nb, 97))
    wind = np.asarray(texas.gen_fuel) == "wind"
    assert set(prof.wind_region[wind]) <= {"NCENT+EAST", "NORTH+WEST+FWEST", "COAST+SCENT+SOUTH"}
    hs = [src.hour_inputs(D, he) for he in (3, 17)]
    mean = {z: float(np.mean([src.zone_mw(h, prof.kind)[z] for h in hs])) for z in names.values()}
    p17, _ = src.bus_load(texas, prof, hs[1], mean)
    coast = prof.region == "COAST"
    base = texas.bus[coast, PD]
    assert p17[coast & (texas.bus[:, PD] > 0)].sum() == pytest.approx(
        base[base > 0].sum() * hs[1].load["COAST"] / mean["COAST"])
    av, cf = src.availability(texas, prof, hs[1], src.installed())
    assert np.isfinite(av[wind]).all() and np.isnan(av[~wind]).all()
    nameplate = np.asarray(texas.meta["pmax_nameplate"], float)
    g = np.flatnonzero(wind & (prof.wind_region == "NORTH+WEST+FWEST"))[0]
    assert av[g] == pytest.approx(nameplate[g] * hs[1].wind["NORTH+WEST+FWEST"] / 27000)
    assert cf["SYSTEM"] == pytest.approx(hs[1].wind["SYSTEM"] / 40000) and 0 < cf["SOLAR"] <= 1
    assert hs[1].src == {"load": "file", "wind": "file", "solar": "file"}


def test_a_case_whose_areas_the_file_does_not_name_follows_the_system(ieee118):
    """IEEE 118's areas are not Texas2k's: the case follows load:SYSTEM, and every wind unit wind:SYSTEM."""
    src = FileInputs(EXAMPLE)
    prof = src.profile(ieee118)
    assert prof.kind == "system" and set(prof.region) == {""}
    assert set(prof.wind_region) == {"SYSTEM"}
    h = src.hour_inputs(D, 17)
    assert src.zone_mw(h, prof.kind) == {"": h.load["SYSTEM"]}


def test_area_numbers_regions_and_the_absolute_basis(ieee118, tmp_path):
    areas = sorted(int(a) for a in np.unique(ieee118.bus[:, BUS_AREA]))
    cols = ",".join(f"load:{a}" for a in areas)
    vals = ",".join(str(100.0 * (k + 1)) for k in range(len(areas)))
    f = _csv(tmp_path, f"date,he,{cols},wind:{'+'.join(map(str, areas[:1]))}\ninstalled,{',' * (len(areas) + 1)}50\n"
                       f"2026-10-10,1,{vals},25\n")
    src = FileInputs(f)
    prof = src.profile(ieee118, "absolute")
    assert prof.kind == "area" and prof.basis == "absolute"
    pd_, _ = src.bus_load(ieee118, prof, src.hour_inputs(D, 1))
    a0 = ieee118.bus[:, BUS_AREA].astype(int) == areas[0]
    assert pd_[a0 & (ieee118.bus[:, PD] > 0)].sum() == pytest.approx(100.0)


@pytest.mark.parametrize("text, msg", [
    ("date,he,load:A\n", "has no hours"),
    ("date,he,lode:A\n2026-10-10,1,5\n", "unknown column 'lode:A'"),
    ("date,load:A\n2026-10-10,5\n", "needs a `date` and an `he`"),
    ("date,he,wind:SYSTEM\n2026-10-10,1,5\n", "has no load:<zone> column"),
    ("date,he,load:A,wind:SYSTEM\n2026-10-10,1,5,3\n", "needs its installed MW"),
    ("date,he,load:A,wind:SYSTEM\ninstalled,,,10\n2026-10-10,1,5,3\n2026-10-10,1,5,3\n", "appears twice"),
    ("date,he,load:A\n2026-10-10,25,5\n", "is not 1-24"),
    ("date,he,load:A\n10/10/2026,1,5\n", "is not YYYY-MM-DD"),
    ("date,he,load:A\n2026-10-10,1,\n", "must be MW"),
    ("date,he,load:A,wind:SYSTEM+A\ninstalled,,,10\n2026-10-10,1,5,3\n", "SYSTEM is a region of its own"),
])
def test_file_errors(text, msg):
    with pytest.raises(P.InputsError) as e:
        parse(text.encode(), "in.csv")
    assert msg in e.value.message and "docs/timeseries.md" in e.value.fix


def test_a_file_that_does_not_fit_the_case(texas, tmp_path):
    f = _csv(tmp_path, "date,he,load:COAST,load:EAST\n2026-10-10,1,5,6\n")
    with pytest.raises(P.InputsError, match="has no load for the case's areas"):
        FileInputs(f).profile(texas)
    g = _csv(tmp_path, "date,he,load:SYSTEM,wind:COAST,wind:COAST+EAST\ninstalled,,,1,1\n2026-10-10,1,5,1,1\n", "g.csv")
    with pytest.raises(P.InputsError, match="in two wind regions"):
        FileInputs(g).profile(texas)


def test_parquet_reads_as_csv(tmp_path):
    df = pd.read_csv(EXAMPLE, comment="#", dtype={"date": str})
    df.to_parquet(tmp_path / "day.parquet", index=False)
    a, b = FileInputs(EXAMPLE), FileInputs(tmp_path / "day.parquet")
    assert a.coverage() | {"file": "", "sha": ""} == b.coverage() | {"file": "", "sha": ""}
    assert a.hour_inputs(D, 17).load == b.hour_inputs(D, 17).load


def test_choosing_the_inputs(monkeypatch, tmp_path):
    assert TimeseriesOptions(inputs=P.SAMPLE).inputs == str(EXAMPLE)  # resolved, so any process finds the file
    assert isinstance(P.resolve(P.SAMPLE), FileInputs)
    with pytest.raises(ValueError, match="no inputs file"):
        TimeseriesOptions(inputs=str(tmp_path / "nothing.csv"))
    monkeypatch.setattr(P, "default", lambda: None)  # the public core alone: no archive
    with pytest.raises(P.InputsError) as e:
        P.resolve(None)
    assert "--inputs" in e.value.fix and P.SAMPLE in e.value.fix
    with pytest.raises(P.InputsError, match="no `source` or `as_of`"):
        FileInputs(EXAMPLE).hour_inputs(D, 1, "forecast")


# ---- the runner -------------------------------------------------------------------------------------------------
def test_hours_independent_warm_equals_cold(texas):
    s = Session("texas2k")
    o = opts(hours=[3, 4, 17], chain=3)
    plan = plan_run(s, o)
    assert plan.opts.start == D and plan.notes["inputs"] == "file" and plan.notes["inputs_file"] == EXAMPLE.name
    warm = run(plan, None, parallel=False)
    cold = run(plan.__class__(**{**plan.__dict__, "opts": plan.opts.model_copy(update={"warm": False})}), None,
               parallel=False)
    m = _priced(texas)
    assert warm["complete"] and all(r["certified"] for r in warm["hours"])
    assert any(r["seeded"] for r in warm["hours"][1:])  # the chain's later hours start from the earlier ones' rows
    sopts = o.scopf(texas)
    assert sopts.monitor_min_kv == 345
    for hp in plan.hours:
        w, c = warm["results"][hp.i], cold["results"][hp.i]
        assert w["objective"] == pytest.approx(c["objective"], rel=1e-9)
        assert np.allclose(w["lmp"][m], c["lmp"][m], atol=1e-6, rtol=1e-9)
        # no coupling: the hour is exactly the SCOPF of its own inputs
        topo = topology(texas, hp.branch_on, hp.gen_on)
        r = solve_scopf(texas, topo, hp.pd, s.gencost(), hp.pmax, hp.pmin, sopts)
        assert w["objective"] == pytest.approx(r.objective, rel=1e-9)
        assert np.allclose(w["lmp"][m], r.lmp[m], atol=1e-6, rtol=1e-9)
    assert warm["hours"][2]["load_mw"] > warm["hours"][0]["load_mw"]  # the afternoon peak
    assert warm["hours"][2]["load_src"] == "file" and warm["hours"][2]["wind_cf"] > 0


def test_pool_equals_serial(texas):
    s = Session("texas2k")
    plan = plan_run(s, opts(hours=[5, 18], chain=1, contingencies="none"))
    a = run(plan, None, parallel=False)
    b = run(plan, None, parallel=True)
    for i in a["results"]:
        assert np.allclose(a["results"][i]["lmp"], b["results"][i]["lmp"], equal_nan=True, atol=1e-9)


def test_outage_window_changes_only_its_hours(texas):
    s = Session("texas2k")
    base = opts(start=D, hours=[3, 17])
    p0 = plan_run(s, base)
    r0 = run(p0, None, parallel=False)
    k = int(r0["results"][1]["pairs"][0]["branch"])  # the 17:00 run's most binding monitored branch
    out = base.model_copy(update={"outages": [{"branch": k, "start": dt.datetime(2026, 10, 10, 17), "end": None}]})
    out = TimeseriesOptions.model_validate(out.model_dump())
    p1 = plan_run(s, out)
    assert p1.hours[0].branch_on[k] and not p1.hours[1].branch_on[k]
    assert p1.hours[1].info["switching"]["opened"] == 1 and p1.hours[0].info["switching"]["opened"] == 0
    r1 = run(p1, None, parallel=False)
    assert r1["hours"][0]["topology"] == r0["hours"][0]["topology"] != r1["hours"][1]["topology"]
    assert r1["results"][0]["objective"] == pytest.approx(r0["results"][0]["objective"], rel=1e-12)
    hp = p1.hours[1]
    r = solve_scopf(texas, topology(texas, hp.branch_on, hp.gen_on), hp.pd, s.gencost(), hp.pmax, hp.pmin,
                    out.scopf(texas))
    assert r1["results"][1]["objective"] == pytest.approx(r.objective, rel=1e-9)


def test_seeded_and_prepared_scopf_is_exact(texas):
    """The engine half of the warm start, on its own: seeds and a reused prepared model change nothing."""
    s = Session("texas2k")
    st = s.state
    pmin = np.minimum(texas.gen[:, 9], st.pmax)
    o = ScopfOptions(monitor_min_kv=345)
    a = solve_scopf(texas, s.topo, s.pd, s.gencost(), st.pmax, pmin, o)
    prep = prepare(texas, s.topo, o)
    seed = [(p.element, p.ctg, p.direction) for p in a.pairs if p.mu]
    b = solve_scopf(texas, s.topo, s.pd * 0.97, s.gencost(), st.pmax, pmin, o, prepared=prep)
    c = solve_scopf(texas, s.topo, s.pd * 0.97, s.gencost(), st.pmax, pmin, o, prepared=prep, seed=seed)
    assert c.counts["seeded"] == len(seed) and c.counts["prepared_reused"]
    assert len(c.iterations) <= len(b.iterations)
    assert c.objective == pytest.approx(b.objective, rel=1e-10)
    m = _priced(texas)
    assert np.allclose(c.lmp[m], b.lmp[m], atol=1e-6)
    with pytest.raises(ValueError):
        solve_scopf(texas, s.topo, s.pd, s.gencost(), st.pmax, pmin, ScopfOptions(monitor_min_kv=0), prepared=prep)


# ---- the command and the API ------------------------------------------------------------------------------------
def test_the_sample_day_runs_on_any_case(ieee118):
    """A case the file's areas do not name follows its system shape: the sample day runs on IEEE 118 too (the case CI
    has)."""
    from chatlmp.agent.ops import run_op

    out = run_op("timeseries", {"case": "ieee118", "inputs": P.SAMPLE, "hours": [4, 17], "contingencies": "none"})
    assert out["status"] == "done" and out["summary"]["solved"] == 2 and out["notes"]["profile"] == "system"
    assert out["hours"][1]["load_mw"] > out["hours"][0]["load_mw"]  # the afternoon peak, on the case's own size


def test_command_parquet_cache_and_file_hash(texas, tmp_path):
    from chatlmp.agent import jobs
    from chatlmp.agent.errors import AgentError
    from chatlmp.agent.ops import run_op

    args = {"case": "texas2k", "inputs": P.SAMPLE, "hours": [16, 17], "limit": 5}
    out = run_op("timeseries", args)
    assert out["status"] == "done" and out["summary"]["solved"] == 2 and out["summary"]["certified"] == 2
    assert out["notes"]["profile"] == "area" and "No coupling" in out["notes"]["coupling"]
    h17 = out["hours"][1]
    assert h17["penalty_load_share"] == 0 and h17["lmp_median"] == pytest.approx(h17["lambda"], rel=0.5)
    d = out["dir"]
    hours = pd.read_parquet(f"{d}/hours.parquet")
    assert list(hours.ts) == ["2026-10-10T16", "2026-10-10T17"]
    bus = pd.read_parquet(f"{d}/hours/2026-10-10T17/bus.parquet")
    assert len(bus) == texas.nb and np.isclose(bus.lmp, bus.energy + bus.congestion, equal_nan=True).all()
    br = pd.read_parquet(f"{d}/hours/2026-10-10T17/branch.parquet")  # positions, with case rows and names beside
    assert list(br.columns[:3]) == ["branch", "row", "key"] and (br.row == br.branch).all() and br.key[0] == "1-1874-1"
    assert hours.set_index("ts").loc["2026-10-10T17", "lambda"] == pytest.approx(out["hours"][1]["lambda"], abs=1e-3)
    first, done = jobs.submit("timeseries", args)
    again, done2 = jobs.submit("timeseries", args)  # the same work finds the same job: the stored run
    assert done and done2 and again["job"]["id"] == first["job"]["id"] and again["provenance"]["cached"]
    assert again["provenance"]["run"] == out["provenance"]["run"]
    assert again["hours"][1]["lambda"] == pytest.approx(out["hours"][1]["lambda"], abs=1e-9)
    # the file's content is in the run hash: an edited copy at the same path is a new run
    f = tmp_path / "day.csv"
    text = EXAMPLE.read_text()
    f.write_text(text)
    one = {**args, "inputs": str(f), "hours": [17]}
    r1 = run_op("timeseries", one)
    f.write_text(text.replace("2026-10-10,17,", "2026-10-10,17,1"))
    r2 = run_op("timeseries", one)
    assert r2["provenance"]["run"] != r1["provenance"]["run"]
    with pytest.raises(AgentError) as e:
        run_op("timeseries", {**args, "start": "2026-10-11"})
    assert e.value.code == "not_found" and "covers 2026-10-10T01..2026-10-10T24" in e.value.message
    with pytest.raises(AgentError) as e:
        run_op("timeseries", {**args, "inputs": str(tmp_path / "missing.csv")})
    assert e.value.code == "invalid_input" and "no inputs file" in e.value.message


def test_api_run_hour_and_inputs(texas, monkeypatch):
    from fastapi.testclient import TestClient

    from chatlmp.agent import jobs
    from chatlmp.api.app import app

    real = jobs.submit
    monkeypatch.setattr(jobs, "submit", lambda name, inputs, **kw: real(name, inputs, **{**kw, "detach": False}))
    c = TestClient(app, base_url="http://127.0.0.1")
    listed = c.get("/api/timeseries/inputs").json()
    assert listed["sample"]["inputs"] == P.SAMPLE and listed["sample"]["days"] == ["2026-10-10"]
    sid = c.post("/api/sessions", json={"case": "texas2k", "mode": "dc"}).json()["network"]["session"]
    c.post(f"/api/sessions/{sid}/edit", json={"op": "load_scale", "area": 7, "factor": 1.05})
    r = c.post(f"/api/sessions/{sid}/timeseries/jobs", json={"inputs": P.SAMPLE, "start": "2026-10-10", "hours": [17, 18],
                                                              "contingencies": "none"})
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["job"]["state"] == "done" and j["job"]["id"].startswith("ts-")
    assert j["job"]["target"]["edits"][0]["op"] == "load_scale" and j["job"]["inputs"]["inputs"] == str(EXAMPLE)
    res = j["result"]
    assert len(res["hours"]) == 2 and res["summary"]["solved"] == 2 and res["notes"]["inputs"] == "file"
    h = c.get(f"/api/timeseries/jobs/{j['job']['id']}/hours/2026-10-10T17").json()
    assert len(h["lmp"]) == texas.nb and len(h["p"]) == texas.nl
    assert c.get(f"/api/timeseries/jobs/{j['job']['id']}/hours/2026-10-10T03").status_code == 404
    # an uploaded file: stored by content under the data directory, then run like any other
    up = c.post("/api/timeseries/inputs?name=mine.csv", content=EXAMPLE.read_bytes())
    assert up.status_code == 200, up.text
    u = up.json()
    assert u["name"] == "mine.csv" and u["hours"] == 24 and Path(u["inputs"]).is_file()
    again = c.post("/api/timeseries/inputs?name=other.csv", content=EXAMPLE.read_bytes()).json()
    assert again["inputs"] == u["inputs"]
    r = c.post(f"/api/sessions/{sid}/timeseries/jobs", json={"inputs": u["inputs"], "hours": [17], "contingencies": "none"})
    assert r.status_code == 200 and r.json()["result"]["summary"]["solved"] == 1
    bad = c.post("/api/timeseries/inputs", content=b"date,he\n")
    assert bad.status_code == 400 and "load:<zone>" in bad.json()["detail"]
    r = c.post(f"/api/sessions/{sid}/timeseries/jobs", json={"inputs": "no-such.csv", "hours": [17]})
    assert r.status_code == 422


def test_a_second_owner_of_a_provider_name_is_refused():
    from chatlmp import plugins

    class Fake(P.Base):
        id, title = "test-fake", "a test provider"

    try:
        with plugins.acting(plugins.Plugin("one")):
            P.register(Fake())
        with pytest.raises(plugins.PluginError, match="registered by both plug-in 'one' and plug-in 'two'"):
            with plugins.acting(plugins.Plugin("two")):
                P.register(Fake())
        assert P.resolve("test-fake").title == "a test provider"
    finally:
        P._REG.pop("test-fake", None)
        P._IDS.release("test-fake")
