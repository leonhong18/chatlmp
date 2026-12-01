"""Sweeps: designs, a sweep run on the worker pool, the cache on rerun, DuckDB results, summaries, cancel and resume."""
import json
import shutil
import time
from pathlib import Path

import duckdb
import numpy as np
import pytest
from scipy.stats import norm

from chatlmp.agent import designs, jobs, store
from chatlmp.agent import sweep as S
from chatlmp.agent.errors import AgentError
from chatlmp.agent.ops import registry, run_op


@pytest.fixture(scope="module", autouse=True)
def two_workers():
    """Exercise the pool path on two workers, for this module only. The pool is one per process, sized when it starts,
    so it is stopped before (a pool another module started has its own size) and after (a two-worker pool would
    outlive the setting)."""
    from chatlmp.engine import parallel as par

    par.shutdown()
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("CHATLMP_WORKERS", "2")
        yield
    par.shutdown()


def _params(d: dict):
    return designs.parse_params(d)


# ---- designs -------------------------------------------------------------------------------------------
def test_grid_is_the_product_in_order():
    pts = designs.points(_params({"a": {"values": [1, 2, 3]}, "b": {"range": [0.0, 1.0], "steps": 2}}), "grid")
    assert len(pts) == 6
    assert pts[:3] == [{"a": 1, "b": 0.0}, {"a": 1, "b": 1.0}, {"a": 2, "b": 0.0}]


def test_lhs_is_reproducible_and_stratified():
    ps = _params({"u": {"uniform": [10, 20]}, "z": {"normal": [1.0, 0.1]}, "c": {"choice": ["a", "b", "c", "d"]}})
    n = 8
    a, b = designs.points(ps, "lhs", n, seed=3), designs.points(ps, "lhs", n, seed=3)
    assert a == b
    assert a != designs.points(ps, "lhs", n, seed=4)
    u = np.array([p["u"] for p in a])
    assert sorted(np.floor((u - 10) / 10 * n).astype(int)) == list(range(n))  # one point per stratum
    z = np.array([p["z"] for p in a])
    assert sorted(np.floor(norm.cdf(z, 1.0, 0.1) * n).astype(int)) == list(range(n))
    assert sorted(p["c"] for p in a) == ["a", "a", "b", "b", "c", "c", "d", "d"]


def test_sampling_designs_need_a_seed():
    for design in ("random", "montecarlo", "lhs"):
        with pytest.raises(AgentError) as e:
            designs.points(_params({"x": {"uniform": [0, 1]}}), design, 4)
        assert e.value.code == "invalid_input" and "seed" in e.value.fix


def test_a_distribution_in_a_grid_is_invalid():
    with pytest.raises(AgentError) as e:
        designs.points(_params({"x": {"normal": [1, 0.1]}}), "grid")
    assert e.value.code == "invalid_input" and "lhs" in e.value.fix


def _spec(**kw):
    base = {"case": "ieee118", "command": "dc", "edits": [{"op": "load_scale", "area": 1, "factor": "$f"}],
            "parameters": {"f": {"values": [1.0, 1.05]}}, "metrics": ["branch.p[7]"]}
    return {**base, **kw}


def test_unused_and_undeclared_parameters_are_invalid():
    with pytest.raises(AgentError) as e:
        S.load_spec(_spec(parameters={"f": {"values": [1.0]}, "g": {"values": [2]}}))
    assert e.value.code == "invalid_input" and "g" in e.value.message
    with pytest.raises(AgentError) as e:
        S.load_spec(_spec(parameters={}))
    assert e.value.code == "invalid_input" and "$f" in e.value.message


def test_spec_from_a_yaml_file(tmp_path):
    p = tmp_path / "s.yaml"
    p.write_text("case: ieee118\ncommand: dc\nedits:\n  - {op: branch_status, branch: 7, on: $on}\n"
                 "parameters:\n  on: {values: [true, false]}\nmetrics:\n  - branch.p[8]\n")
    spec = S.load_spec(str(p))
    assert spec["edits"][0] == {"op": "branch_status", "branch": 7, "on": "$on"}  # `on` stays a key, not a boolean
    assert spec["parameters"]["on"] == {"values": [True, False]}


# ---- running -------------------------------------------------------------------------------------------
@pytest.fixture(scope="module")
def grid_run(ieee118):
    spec = _spec(edits=[{"op": "load_scale", "area": 1, "factor": "$f"}, {"op": "gen_p", "gen": 4, "mw": "$p"}],
                 parameters={"f": {"values": [0.95, 1.0, 1.05]}, "p": {"values": [400, 450, 500]}},
                 metrics=["branch.p[7]", "absmax(branch.p)", "sum(gen.p)"], name="ieee118-grid")
    out, done = jobs.submit("sweep.run", {"spec": spec})
    assert done
    return spec, out


def test_grid_sweep_runs_every_scenario(grid_run):
    _, out = grid_run
    assert out["run"].startswith("sw-") and out["job"]["state"] == "done"
    assert (out["scenarios"], out["ok"], out["failed"]) == (9, 9, 0)
    assert out["columns"] == {"branch.p[7]": "branch_p_7", "absmax(branch.p)": "absmax_branch_p",
                              "sum(gen.p)": "sum_gen_p"}
    table = f"read_parquet('{Path(out['job']['dir']) / 'scenarios.parquet'}')"
    rows = duckdb.sql(f"select * from {table} order by scenario").fetchall()
    assert len(rows) == 9
    cols = [c[0] for c in duckdb.sql(f"describe select * from {table}").fetchall()]
    assert cols[:3] == ["scenario", "f", "p"] and {"status", "error", "hash", "state", "cached", "ms"} <= set(cols)
    assert len({r[cols.index("branch_p_7")] for r in rows}) == 9  # every scenario is a different solve
    assert (Path(out["job"]["dir"]) / "sweep.json").is_file()


def test_rerun_is_the_same_run_and_all_cache_hits(grid_run):
    spec, first = grid_run
    again, _ = jobs.submit("sweep.run", {"spec": spec})
    assert again["run"] == first["run"]
    d = Path(first["job"]["dir"])
    q = f"select branch_p_7, sum_gen_p from read_parquet('{d / 'scenarios.parquet'}') order by scenario"
    before = duckdb.sql(q).fetchall()
    shutil.rmtree(d)  # the run is gone; each scenario's solve is still cached by its own hash
    redo, _ = jobs.submit("sweep.run", {"spec": spec})
    assert redo["run"] == first["run"]
    assert redo["cache_hits"] == redo["scenarios"] == 9
    after = duckdb.sql(q).fetchall()
    assert after == before


def test_results_sql(grid_run):
    _, out = grid_run
    r = run_op("sweep.results", {"id": out["run"], "sql": "select f, count(*) n, avg(branch_p_7) p7 from scenarios "
                                                           "group by f order by f"})
    assert r["columns"] == ["f", "n", "p7"] and r["row_count"] == 3
    assert [x["n"] for x in r["rows"]] == [3, 3, 3]
    assert "scenarios" in r["tables"]
    with pytest.raises(AgentError) as e:
        run_op("sweep.results", {"id": out["run"], "sql": "select nope from scenarios"})
    assert e.value.code == "invalid_input" and "branch_p_7" in e.value.fix
    with pytest.raises(AgentError) as e:  # the connection is sandboxed to the run directory
        run_op("sweep.results", {"id": out["run"], "sql": "select * from read_csv('/etc/hosts')"})
    assert e.value.code == "invalid_input"


def test_results_sql_is_one_read_only_query(grid_run):
    """The query tool reads the run's Parquet results and nothing else: it cannot write a file into the run
    directory, replace its results or rewrite `job.json` (which `jobs resume` trusts)."""
    _, out = grid_run
    d = Path(out["job"]["dir"])
    before = {p.name: p.read_bytes() for p in d.iterdir() if p.is_file()}
    q = str(d).replace("'", "''")
    attempts = [f"copy (select 1 as x) to '{q}/probe.csv'",
                f"copy (select 1 as scenario) to '{q}/scenarios.parquet' (format parquet)",
                f"copy (select 'n1' as command) to '{q}/job.json'",
                "select 1; select 2",
                f"attach '{q}/x.db' as x",
                f"select * from read_text('{q}/job.json')",
                # EXPLAIN ANALYZE runs the statement it wraps; without a temporary file the COPY would land in place
                f"explain analyze copy (select 99 as scenario) to '{q}/scenarios.parquet' "
                "(format parquet, use_tmp_file false)",
                "explain select * from scenarios",
                f"select * from read_parquet('{q}/scenarios.parquet')"]
    for sql in attempts:
        with pytest.raises(AgentError) as e:
            run_op("sweep.results", {"id": out["run"], "sql": sql})
        assert e.value.code == "invalid_input", sql
    assert {p.name: p.read_bytes() for p in d.iterdir() if p.is_file()} == before
    assert run_op("sweep.results", {"id": out["run"], "sql": "describe scenarios"})["row_count"] > 0


def test_resume_refuses_a_job_whose_command_does_not_match_its_id(tmp_path):
    d = tmp_path / "sw-0123456789ab"
    d.mkdir()
    (d / "job.json").write_text(json.dumps({"id": d.name, "state": "cancelled", "command": "n1",
                                            "inputs": {"case": "ieee118"}, "created": 0, "updated": 0}))
    with pytest.raises(AgentError) as e:
        jobs.resume(d)
    assert e.value.code == "invalid_input" and "sweep.run" in e.value.message


def test_opf_sweep_summarize_finds_where_prices_move(texas):
    spec = {"name": "t2k-corridor", "case": "texas2k", "command": "opf",
            "edits": [{"op": "branch_rating", "branch": 2947, "mva": "$rating"}],
            "parameters": {"rating": {"values": [400, 550, 700]}}, "metrics": ["opf.lambda", "bus.lmp[1891]"],
            "record": ["bus.lmp"]}
    out, _ = jobs.submit("sweep.run", {"spec": spec})
    assert out["ok"] == 3
    s = run_op("sweep.summarize", {"id": out["run"], "limit": 5})
    rec = s["records"][0]
    assert rec["record"] == "bus.lmp" and rec["elements"] == texas.nb and rec["moving"] > 0
    top = rec["top"][0]
    assert top["range"] > 0.5 and top["name"] and top["vs"]["rating"]["slope"] is not None
    m = {x["metric"]: x for x in s["metrics"]}
    assert m["bus.lmp[1891]"]["vs"]["rating"]["slope"] > 0  # relieving the corridor lifts the price behind it
    lmp = run_op("sweep.results", {"id": out["run"], "sql": "select count(*) n from bus_lmp"})
    assert lmp["rows"][0]["n"] == 3 * texas.nb


def test_cancel_and_resume_keeps_every_scenario_once(texas):
    spec = {"name": "t2k-cancel", "case": "texas2k", "command": "opf",
            "edits": [{"op": "load_scale", "area": 1, "factor": "$f"}],
            "parameters": {"f": {"uniform": [0.97, 1.03]}}, "design": "random", "samples": 120, "seed": 11,
            "metrics": ["opf.lambda"]}
    h, done = jobs.submit("sweep.run", {"spec": spec}, detach=True)
    assert not done
    d = store.find_run(h["job"])
    end = time.time() + 120
    while time.time() < end:
        doc = jobs.status(d)
        if (doc.get("progress") or {}).get("done", 0) >= 1 or doc["state"] not in jobs.ACTIVE:
            break
        time.sleep(0.05)
    run_op("sweep.cancel", {"id": h["job"]})
    while jobs.status(d)["state"] in jobs.ACTIVE and time.time() < end:
        time.sleep(0.1)
    assert jobs.status(d)["state"] == "cancelled"
    part = run_op("sweep.results", {"id": h["job"], "sql": "select count(*) n from scenarios"})["rows"][0]["n"]
    assert 0 < part < 120
    out, finished = jobs.resume(d, detach=False)
    assert finished and not out["partial"] and out["resumed"] == part
    r = run_op("sweep.results", {"id": h["job"], "sql": "select count(*) n, count(distinct scenario) u, "
                                                      "min(scenario) lo, max(scenario) hi from scenarios"})["rows"][0]
    assert r == {"n": 120, "u": 120, "lo": 0, "hi": 119}


def test_list_and_status(grid_run):
    _, out = grid_run
    lst = run_op("sweep.list", {})
    assert out["run"] in [x["run"] for x in lst["sweeps"]]
    st = run_op("sweep.status", {"id": out["run"]})
    assert st["state"] == "done" and any("summarize" in n for n in st["next"])


def test_scenarios_solve_on_the_kernel_unless_they_ask(ieee118, monkeypatch):
    """Sweep and tune workers (`scenario.run_scenario`) solve on the kernels even where the process default is
    PyPSA: ten pool workers each holding a PyPSA solve copy of the physical case would take about 70 GB. A scenario
    that sets `engine` keeps it."""
    from chatlmp.agent.scenario import run_scenario

    monkeypatch.setenv("CHATLMP_ENGINE", "pypsa")
    task = {"command": "dc", "case": "ieee118", "edits": [{"op": "load_scale", "area": 1, "factor": 1.01}],
            "metrics": ["branch.p[7]"], "use_cache": True}  # the cache is the probe: the engine is in the hash
    for inputs, want in (({}, "kernel"), ({"engine": None}, "kernel"), ({"engine": "pypsa"}, "pypsa")):
        out = run_scenario({**task, "inputs": inputs})
        assert out["status"] == "ok", out["error"]
        frame = store.cache_get("ieee118", out["hash"])
        assert frame.scalars["_prov"]["engine"]["name"] == want


def test_records_from_a_listing_table_are_keyed_by_their_element(ieee118):
    """`binding` lists constraints, not one row per element: each recorded row is its branch (case row and key),
    so two scenarios binding different branches are two elements, never one merged by row position."""
    spec = {"name": "binding-record", "case": "ieee118", "command": "opf",
            "edits": [{"op": "branch_rating", "branch": "$which", "mva": 250}],
            "parameters": {"which": {"values": [6, 7]}}, "metrics": ["opf.lambda"], "record": ["binding.mu"]}
    out, _ = jobs.submit("sweep.run", {"spec": spec})
    assert out["ok"] == 2
    r = run_op("sweep.results", {"id": out["run"], "sql": "select scenario, branch, key from binding_mu "
                                                           "order by scenario"})
    assert [(x["scenario"], x["branch"]) for x in r["rows"]] == [(0, 6), (1, 7)]
    s = run_op("sweep.summarize", {"id": out["run"], "limit": 5})
    assert sorted(e["branch"] for e in s["records"][0]["top"]) == [6, 7]


def test_an_opf_scenario_that_relaxed_limits_is_counted_apart_and_left_out_of_the_statistics(ieee118):
    """A dispatch that balances only by relaxing a limit at its penalty (branch 10 rated 1 MVA) is "relaxed", never a
    plain "ok": its row keeps the count and the OPF's own status, the run counts it apart, and `sweep summarize`'s
    statistics and the Runs page's chart, read over ok scenarios, leave its penalty λ out and say so."""
    from chatlmp.agent import runs

    spec = {"name": "relaxed", "case": "ieee118", "command": "opf",
            "edits": [{"op": "branch_rating", "branch": 10, "mva": "$mva"}],
            "parameters": {"mva": {"values": [1, 5000]}}, "metrics": ["opf.lambda"]}
    out, _ = jobs.submit("sweep.run", {"spec": spec})
    assert (out["ok"], out["relaxed"], out["failed"]) == (1, 1, 0), out
    assert any("relaxed" in n for n in out["notes"])
    rows = run_op("sweep.results", {"id": out["run"], "sql": "select scenario, status, relaxed_limits, status_label "
                                                            "from scenarios order by scenario"})["rows"]
    assert rows[0]["status"] == "relaxed" and rows[0]["relaxed_limits"] == 1
    assert rows[0]["status_label"] == "Optimal (1 limit relaxed at penalty)"
    assert rows[1]["status"] == "ok" and rows[1]["relaxed_limits"] == 0 and rows[1]["status_label"] == "Optimal"
    s = run_op("sweep.summarize", {"id": out["run"]})
    assert (s["ok"], s["relaxed"]) == (1, 1) and "relaxed" in s["note"]
    lam = run_op("sweep.results", {"id": out["run"], "sql": "select opf_lambda from scenarios where status = 'ok'"})
    m = s["metrics"][0]
    assert m["n"] == 1 and m["mean"] == pytest.approx(lam["rows"][0]["opf_lambda"], rel=1e-5)  # no penalty λ in it
    detail = runs.show_run(out["run"])["sweep"]
    assert detail["relaxed"] == 1 and "relaxed branch limits" in detail["note"]
    assert {r["status"] for r in detail["scenarios"]} == {"ok", "relaxed"}
    assert next(r for r in detail["scenarios"] if r["status"] == "relaxed")["status_label"].startswith("Optimal (1 limit")


def test_a_diverged_ac_scenario_is_diverged_with_null_metrics(ieee118):
    """A diverged AC frame has no element columns: an element metric must read null with status diverged (and a
    tune applies its penalty), not fail the scenario on a missing column."""
    from chatlmp.agent.scenario import run_scenario

    r = run_scenario({"command": "ac", "case": "ieee118", "metrics": ["min(bus.vm)", "branch.p[7]"],
                      "record": ["bus.vm"], "edits": [{"op": "load_scale", "area": 1, "factor": 3.0}]})
    assert r["status"] == "diverged", r["error"]
    assert r["metrics"] == {"min(bus.vm)": None, "branch.p[7]": None} and r["records"] == {}


def test_a_sweeps_id_follows_what_decides_its_results(ieee118, monkeypatch):
    """Listing the parameters in another order lays out other points (an LHS draws them by position), so it is
    another sweep; the name, the cache switch and the scenario cap are not."""
    from chatlmp.agent.commands import scale
    from chatlmp.agent.ops import get, validate

    def sid(**kw):
        spec = {"name": "ids", "case": "ieee118", "command": "dc", "design": "lhs", "samples": 4, "seed": 1,
                "edits": [{"op": "gen_p", "gen": 3, "mw": "$a"}, {"op": "load_scale", "area": 1, "factor": "$b"}],
                "parameters": {"a": {"uniform": [0, 100]}, "b": {"uniform": [0.9, 1.1]}},
                "metrics": ["summary.max_loading"], **kw}
        return jobs.job_id(get("sweep.run"), validate(get("sweep.run"), {"spec": spec}))

    base = sid()
    flipped = sid(parameters={"b": {"uniform": [0.9, 1.1]}, "a": {"uniform": [0, 100]}})
    assert flipped != base
    assert sid(name="other") == sid(cache=False) == sid(max_scenarios=10) == base

    stamp = {"vintage": 1}
    monkeypatch.setattr(get("dc"), "hash_extra", lambda inp: dict(stamp))
    first = sid()
    stamp["vintage"] = 2  # the swept command's own data changed (a plug-in's archive, say)
    assert sid() != first


# every command that writes beyond its result (`side_effects`, the plug-ins' too: a rebuild of their cases, say), and
# the ones that start or steer other runs
UNSWEPT = sorted({"snapshot.create", "cases.export", "edit", "runs.open", "sweep.run", "tune.run", "jobs.cancel"}
                 | {o.name for o in registry().values() if o.side_effects})


@pytest.mark.parametrize("command", UNSWEPT)
def test_only_solves_are_swept_or_tuned(command):
    """A sweep runs its scenarios side by side on the pool: four concurrent rebuilds of shared cases, or a tune writing
    snapshots and exports at every step, are never what a design means."""
    from chatlmp.agent import tune

    with pytest.raises(AgentError) as e:
        S.plan(S.load_spec({"name": "x", "case": "ieee118", "command": command,
                            "edits": [{"op": "gen_p", "gen": 3, "mw": "$z"}], "parameters": {"z": {"values": [1, 2]}}}))
    assert e.value.code == "invalid_input" and "cannot be swept" in e.value.message, command
    with pytest.raises(AgentError) as e:
        tune.load_spec({"name": "x", "case": "ieee118", "command": command,
                        "edits": [{"op": "gen_p", "gen": 3, "mw": "$z"}], "parameters": {"z": {"bounds": [1, 2]}},
                        "objective": {"minimize": "summary.max_loading"}})
    assert e.value.code == "invalid_input" and "cannot tune over" in e.value.message, command


def test_unrated_records_are_null_and_summarize_works(ieee118):
    """IEEE 118 has no ratings, so every loading is NaN: stored as NULL (DuckDB ranks NaN above every number), and
    summarize reports them rather than failing in stddev_pop."""
    spec = {"name": "nan-record", "case": "ieee118", "command": "dc",
            "edits": [{"op": "load_scale", "area": 1, "factor": "$f"}], "parameters": {"f": {"values": [1.0, 1.1]}},
            "metrics": ["summary.losses_mw"], "record": ["branch.loading", "branch.p"]}
    out, _ = jobs.submit("sweep.run", {"spec": spec})
    r = run_op("sweep.results", {"id": out["run"], "sql": "select count(*) n, count(value) finite, max(value) m "
                                                           "from branch_loading"})
    assert r["rows"][0]["finite"] == 0 and r["rows"][0]["m"] is None and r["rows"][0]["n"] > 0
    s = run_op("sweep.summarize", {"id": out["run"], "limit": 3})
    assert {x["record"] for x in s["records"]} >= {"branch.p"}


@pytest.mark.parametrize("field,selector", [("metrics", "summary.nonexistent"), ("record", "bus.lmp")])
def test_a_selector_the_results_lack_fails_after_one_scenario(ieee118, field, selector):
    """A metric or record the command does not give (a DC solve has no LMPs) is found on the first scenario, not
    after the whole design has been solved and every scenario marked failed."""
    spec = {"name": f"bad-{field}", "case": "ieee118", "command": "dc",
            "edits": [{"op": "load_scale", "area": 1, "factor": "$f"}],
            "parameters": {"f": {"range": [0.9, 1.1], "steps": 40}}, "metrics": ["summary.losses_mw"],
            field: [selector] + (["summary.losses_mw"] if field == "metrics" else [])}
    with pytest.raises(AgentError) as e:
        jobs.submit("sweep.run", {"spec": spec})
    assert e.value.code == "invalid_input" and e.value.message.startswith("scenario 0:"), e.value.message


def test_a_parameter_named_like_a_record_column_summarizes(ieee118):
    """A parameter called `branch` with `record: [branch.p]` made summarize fail: 'Ambiguous reference to column'."""
    spec = {"name": "param-branch", "case": "ieee118", "command": "dc",
            "edits": [{"op": "load_scale", "area": 1, "factor": "$branch"}],
            "parameters": {"branch": {"values": [1.0, 1.1]}}, "metrics": ["summary.losses_mw"], "record": ["branch.p"]}
    out, _ = jobs.submit("sweep.run", {"spec": spec})
    s = run_op("sweep.summarize", {"id": out["run"], "limit": 3})
    assert s["records"][0]["top"] and "branch" in s["records"][0]["top"][0]["vs"]


def test_interrupted_consolidation_never_duplicates_rows(ieee118):
    """A crash after consolidation wrote its files but before it removed the parts left every row twice for good."""
    out, _ = jobs.submit("sweep.run", {"spec": _spec(name="consolidate", record=["bus.va"])})
    d = Path(out["job"]["dir"])
    q = {"id": out["run"], "sql": "select count(*) n from bus_va"}
    before = run_op("sweep.results", q)["rows"][0]["n"]
    (d / "parts").mkdir(exist_ok=True)
    for f in d.glob("*.parquet"):  # the parts consolidation had not yet removed
        shutil.copy(f, d / "parts" / f"{f.stem}-1.parquet")
    try:
        assert run_op("sweep.results", q)["rows"][0]["n"] == before
        assert run_op("sweep.results", {"id": out["run"], "sql": "select count(*) n from scenarios"})["rows"][0]["n"] == 2
    finally:
        shutil.rmtree(d / "parts", ignore_errors=True)


def test_a_resume_retries_failed_scenarios(ieee118, tmp_path):
    """Failed scenarios counted as finished, so a resume never retried them; a retried one replaces its failure."""
    pl = S.plan(S.load_spec({"name": "retry", "case": "ieee118", "command": "dc",
                             "edits": [{"op": "load_scale", "area": 1, "factor": "$f"}],
                             "parameters": {"f": {"values": [1.0, 1.1]}}, "metrics": ["summary.losses_mw"]}))
    d = tmp_path / "sw-retry"
    d.mkdir()
    sink = S._Sink(d, pl)
    sink.existing()  # as a run does first: it numbers the next part
    ok = {"status": "ok", "error": None, "hash": "h", "cached": False, "metrics": {"summary.losses_mw": 0.0},
          "records": {}, "state": "s", "ms": 1.0}
    failed = {**ok, "status": "failed", "error": {"code": "solve_failed", "message": "x"}, "metrics": {}}
    sink.add([(0, ok), (1, failed)])
    sink.flush(force=True)
    assert S._Sink(d, pl).existing() == {0}
    again = S._Sink(d, pl)
    again.existing()
    again.add([(1, ok)])
    again.flush(force=True)
    S.consolidate(d)
    con, _ = S.connect(d)
    assert con.execute("select scenario, status from scenarios order by scenario").fetchall() == [(0, "ok"), (1, "ok")]


def test_cache_false_writes_no_cache_entries(ieee118):
    from chatlmp.agent import store

    spec = {"name": "no-cache-writes", "case": "ieee118", "command": "dc", "cache": False,
            "edits": [{"op": "load_scale", "area": 1, "factor": "$f"}], "parameters": {"f": {"values": [1.013, 1.017]}},
            "metrics": ["summary.losses_mw"]}
    root = store.runs_dir("ieee118") / "cache"
    count = lambda: sum(1 for _ in root.rglob("*")) if root.is_dir() else 0  # noqa: E731
    before = count()
    jobs.submit("sweep.run", {"spec": spec})
    assert count() == before


def test_a_sweep_scenario_has_its_own_directory_and_the_sweeps_cancel(ieee118, tmp_path, monkeypatch):
    """A time-series scenario in a sweep wrote its hourly tables into the directory a standalone job with the same
    inputs uses, and could not be cancelled; a scenario cut short by the cancel is not kept as solved."""
    from chatlmp.agent.frame import Frame
    from chatlmp.agent.ops import get
    from chatlmp.agent.scenario import run_scenario

    seen = {}

    def fake(inp, ctx):
        seen.update(dir=ctx.run_dir, cancelled=ctx.cancelled())
        return Frame({"partial": ctx.cancelled(), "_prov": {}}, {})

    monkeypatch.setattr(get("dc"), "fn", fake)
    # the stand-in frame is no dc result: kept out of the result cache, where an ieee118 dc run of any later test (a
    # sweep scenario hashes as the plain command does) would read it back
    monkeypatch.setattr("chatlmp.agent.store.cache_put", lambda *a, **k: None)
    job = tmp_path / "sw-abc"
    job.mkdir()
    task = {"command": "dc", "case": "ieee118", "edits": [], "metrics": [], "use_cache": False,
            "dir": str(job / "scenarios" / "3"), "job": str(job)}
    r = run_scenario(task)
    assert str(seen["dir"]) == task["dir"] and seen["cancelled"] is False and r["status"] == "ok"
    (job / "cancel").touch()
    r = run_scenario(task)
    assert seen["cancelled"] is True and r["status"] == "cancelled"


def test_an_n1_scenario_that_starts_after_the_sweeps_cancel_is_cut_short(ieee118, tmp_path):
    """N-1 looked at the cancel only every 0.3 s, so a scenario that started after it (one a worker had already
    picked up) still ran to the end, and a short one always counted as solved."""
    from chatlmp.agent.scenario import run_scenario

    job = tmp_path / "sw-abc"
    job.mkdir()
    (job / "cancel").touch()
    task = {"command": "n1", "case": "ieee118", "edits": [], "inputs": {"ac_top_k": 2}, "metrics": ["n1.ac_confirmed"],
            "use_cache": False, "write_cache": False, "dir": str(job / "scenarios" / "0"), "job": str(job)}
    assert run_scenario(task)["status"] == "cancelled"


def test_a_parameter_may_be_named_filename(ieee118):
    """The results views once read their files with DuckDB's `filename` column, which collided with a parameter of
    that name: the sweep solved every scenario, then failed as internal."""
    spec = _spec(name="param-filename", edits=[{"op": "load_scale", "area": 1, "factor": "$filename"}],
                 parameters={"filename": {"range": [0.9, 1.1], "steps": 2}})
    out, _ = jobs.submit("sweep.run", {"spec": spec})
    assert out["ok"] == 2
    r = run_op("sweep.results", {"id": out["run"], "sql": "select filename from scenarios order by scenario"})
    assert [x["filename"] for x in r["rows"]] == [0.9, 1.1]


def test_no_cache_re_solves_and_refreshes_the_cache(ieee118):
    """`--no-cache` skips reading the cache and still writes each scenario's frame; only `cache: false` writes none."""
    from chatlmp.agent import store

    spec = {"name": "no-cache-refresh", "case": "ieee118", "command": "dc",
            "edits": [{"op": "load_scale", "area": 1, "factor": "$f"}], "parameters": {"f": {"values": [0.93, 0.97]}},
            "metrics": ["summary.losses_mw"]}
    out, _ = jobs.submit("sweep.run", {"spec": spec, "no_cache": True})
    hashes = run_op("sweep.results", {"id": out["run"], "sql": "select hash from scenarios"})["rows"]
    assert hashes and all(store.cache_path("ieee118", r["hash"]).is_file() for r in hashes)


# ---- a cancel that lands mid-solve, a resume, a re-run ---------------------------------------------------------
def _cut_short(monkeypatch, at: int | None):
    """Scenarios one at a time in this process (one worker), with the sweep's cancel landing while call `at` solves:
    that scenario comes back cut short (a partial frame), as a long command's does. Returns the call log."""
    from chatlmp.agent.frame import Frame
    from chatlmp.agent.ops import get
    from chatlmp.engine import parallel as par

    monkeypatch.setattr(par, "workers", lambda: 1)
    op = get("dc")
    real = getattr(op.fn, "real", op.fn)
    calls = []

    def fn(inp, ctx):
        calls.append(ctx.run_dir)
        if len(calls) == at:
            (Path(ctx.run_dir).parent.parent / "cancel").touch()  # the run's own cancel, as `jobs cancel` makes it
            return Frame({"partial": True, "_prov": {}}, {})
        return real(inp, ctx)

    fn.real = real
    monkeypatch.setattr(op, "fn", fn)
    return calls


def _rows(d: Path) -> list[tuple]:
    return duckdb.sql(f"select scenario, f, status, summary_losses_mw, branch_p_7 from read_parquet('{d / 'scenarios.parquet'}') "
                      "order by scenario").fetchall()


def _cut_spec(name: str, values: list[float]) -> dict:
    return {"name": name, "case": "ieee118", "command": "dc", "cache": False,
            "edits": [{"op": "load_scale", "area": 1, "factor": "$f"}], "parameters": {"f": {"values": values}},
            "metrics": ["summary.losses_mw", "branch.p[7]"]}


def test_a_cancel_that_cuts_the_last_scenario_short_is_cancelled_and_resumes_only_it(ieee118, monkeypatch):
    """The cut-short scenario counted as solved, so the sweep read `done`, `partial` was false and resume answered from
    the finished job without solving it; every row it kept reads as if the cancel never happened."""
    spec = _cut_spec("cut-short", [0.931, 0.933, 0.937])
    calls = _cut_short(monkeypatch, at=3)  # the last scenario: nothing is left to skip
    out, finished = jobs.submit("sweep.run", {"spec": spec})
    d = Path(out["job"]["dir"])
    assert finished and out["job"]["state"] == "cancelled" and jobs.status(d)["state"] == "cancelled"
    assert out["partial"] is True and (out["done"], out["cancelled"], out["ok"]) == (2, 1, 2)
    assert jobs.handle(jobs.status(d), d)["next"][-1].endswith(f"jobs resume {d.name}")

    calls = _cut_short(monkeypatch, at=None)
    again, finished = jobs.resume(d, detach=False)
    assert finished and again["job"]["state"] == "done" and again["run"] == out["run"]
    assert again["partial"] is False and again["resumed"] == 2 and (again["done"], again["cancelled"]) == (3, 0)
    assert [Path(c).name for c in calls] == ["2"]  # exactly the missing row was solved
    resumed = _rows(d)

    calls = _cut_short(monkeypatch, at=None)
    whole, _ = jobs.submit("sweep.run", {"spec": spec, "no_cache": True})  # the same run, uninterrupted
    assert len(calls) == 3 and whole["run"] == out["run"] and not whole["partial"]
    assert _rows(d) == resumed and [r[2] for r in resumed] == ["ok"] * 3
    assert {k: whole[k] for k in ("scenarios", "done", "ok", "cancelled")} == \
           {k: again[k] for k in ("scenarios", "done", "ok", "cancelled")}


def test_a_resume_after_the_engine_changed_is_refused(ieee118, monkeypatch):
    """A resume kept the old id after any source edit: its old rows and the rest, solved by the new engine, mixed
    under one run, while a fresh submit of the same spec got a different id."""
    from chatlmp.agent import ops

    spec = _cut_spec("cut-then-edit", [0.941, 0.943])
    _cut_short(monkeypatch, at=2)
    out, _ = jobs.submit("sweep.run", {"spec": spec})
    d = Path(out["job"]["dir"])
    assert jobs.status(d)["state"] == "cancelled"
    real = ops.engine_fingerprint()
    monkeypatch.setattr(ops, "engine_fingerprint", lambda: real + "-edited")
    _cut_short(monkeypatch, at=None)
    with pytest.raises(AgentError) as e:
        jobs.resume(d, detach=False)
    fresh = jobs.job_id(ops.get("sweep.run"), ops.validate(ops.get("sweep.run"), {"spec": spec}))
    assert e.value.code == "invalid_input" and fresh != d.name and fresh in e.value.message
    assert jobs.status(d)["state"] == "cancelled"  # nothing was run under the old id
    new, _ = jobs.submit("sweep.run", {"spec": spec})
    assert new["run"] == fresh and new["job"]["state"] == "done" and new["done"] == 2


def test_an_interrupted_re_run_never_serves_the_previous_runs_result(ieee118, monkeypatch):
    """`--no-cache` kept the finished run's result.json, so a re-run interrupted at once answered `jobs results` with
    the old counts under "these are the results so far"."""
    spec = _cut_spec("rerun-interrupted", [0.951, 0.953])
    _cut_short(monkeypatch, at=None)
    first, _ = jobs.submit("sweep.run", {"spec": spec})
    d = Path(first["job"]["dir"])
    assert first["done"] == 2 and (d / "result.json").is_file()

    from chatlmp.agent.ops import get

    def interrupted(inp, ctx):
        raise KeyboardInterrupt

    monkeypatch.setattr(get("dc"), "fn", interrupted)
    with pytest.raises(KeyboardInterrupt):
        jobs.submit("sweep.run", {"spec": spec, "no_cache": True})
    assert jobs.status(d)["state"] == "cancelled" and not (d / "result.json").is_file()
    with pytest.raises(AgentError) as e:
        jobs.results(d)
    assert e.value.code == "not_found" and "before any result" in e.value.message


CRASH_MID_WRITE = """
import os, sys
from chatlmp.agent import jobs, store
from chatlmp.agent.ops import get
from chatlmp.engine import parallel
parallel.workers = lambda: 1
spec = {"name": "crash", "case": "ieee118", "command": "dc", "cache": False,
        "edits": [{"op": "load_scale", "area": 1, "factor": "$f"}], "parameters": {"f": {"values": [0.961, 0.963]}},
        "metrics": ["summary.losses_mw"]}
if sys.argv[1] == "crash":
    real = store.atomic_write
    def dies(path, text):
        if path.name == "result.json":  # the process dies with the result half-written
            open(path.with_name(".result.json.tmp"), "w").write(text[: len(text) // 2])
            os._exit(9)
        real(path, text)
    store.atomic_write = dies
out, _ = jobs.submit("sweep.run", {"spec": spec, "no_cache": sys.argv[1] == "crash"})
print(out["job"]["dir"])
"""


def test_a_crash_mid_write_leaves_no_done_state(ieee118, env, tmp_path):
    """A finished run, then a forced re-run whose process dies while it writes its result: the job is not `done`, its
    results are not the previous run's, and a resume finishes it."""
    import subprocess
    import sys

    script = tmp_path / "crash.py"
    script.write_text(CRASH_MID_WRITE)
    ok = subprocess.run([sys.executable, str(script), "first"], env=env, capture_output=True, text=True, timeout=300)
    assert ok.returncode == 0, ok.stderr[-2000:]
    d = Path(ok.stdout.strip().splitlines()[-1])
    assert jobs.status(d)["state"] == "done"
    dead = subprocess.run([sys.executable, str(script), "crash"], env=env, capture_output=True, text=True, timeout=300)
    assert dead.returncode == 9, dead.stderr[-2000:]
    doc = jobs.read(d)
    assert doc["state"] == "running" and not (d / "result.json").is_file()
    doc["updated"] = 0  # as a status read more than 3 s later finds it
    (d / "job.json").write_text(json.dumps(doc))
    assert jobs.status(d)["state"] == "lost"
    with pytest.raises(AgentError) as e:
        jobs.results(d)
    assert e.value.code == "cancelled"  # its process died (exit 7), as `jobs wait` says
    out, finished = jobs.resume(d, detach=False)
    assert finished and out["job"]["state"] == "done" and out["done"] == 2 and not out["partial"]
