"""`tune`: every evaluation a real solve. Recover a known input, cross-check a root against the analytic PTDF limit,
replay from the cache, and fail early with a fix."""
import os
import shutil
from pathlib import Path

import pyarrow.parquet as pq
import pytest
import yaml

EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "tune"


@pytest.fixture(scope="module", autouse=True)
def agent_data(tmp_path_factory):
    old = {k: os.environ.get(k) for k in ("CHATLMP_AGENT_DATA", "CHATLMP_WORKERS")}
    os.environ["CHATLMP_AGENT_DATA"] = str(tmp_path_factory.mktemp("agent"))
    os.environ["CHATLMP_WORKERS"] = os.environ.get("CHATLMP_WORKERS") or "2"
    yield
    for k, v in old.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v


def _tune(spec, **kw) -> dict:
    from chatlmp.agent import jobs

    out, done = jobs.submit("tune.run", {"spec": spec, **kw})
    assert done
    return out


def _example(name: str) -> dict:
    return yaml.safe_load((EXAMPLES / name).read_text())


def test_recovers_a_known_impedance(texas):
    from chatlmp.agent.scenario import run_scenario

    spec = _example("fit-impedance.yaml")
    k = spec["edits"][0]["branch"]
    sel = f"branch.p[{k}]"
    seen = run_scenario({"command": "dc", "case": "texas2k", "metrics": [sel],
                         "edits": [{"op": "branch_impedance", "branch": k, "x_scale": 1.3}]})
    assert seen["status"] == "ok"
    spec.update(name="recover-1.3", parameters={"xs": {"bounds": [0.5, 2.5]}},
                objective={"match": [{"metric": sel, "target": seen["metrics"][sel]}]})
    out = _tune(spec)
    xs, res = out["best"]["params"]["xs"], out["best"]["residuals"][0]
    print(f"\n[recover] xs={xs:.6f} residual={res['residual']} evals={out['evaluations']} elapsed={out['elapsed_s']} s")
    assert out["method"] == "least_squares" and out["status"] == "converged"
    assert abs(xs - 1.3) < 1e-3
    assert abs(res["residual"]) <= 0.05


def test_first_overload_matches_the_ptdf_limit(texas):
    from chatlmp.agent.ops import run_op

    src, snk = {"kind": "area", "id": 7}, {"kind": "area", "id": 8}
    p = run_op("ptdf", {"case": "texas2k", "source": src, "sink": snk, "full": True})
    k, limit_mw = p["limit"]["branch"], p["limit"]["mw"]
    assert limit_mw is not None and limit_mw > 0
    br = p["tables"]["branch"]
    rating, ptdf = br["rating"][k], br["ptdf"][k]
    base = {"case": "texas2k", "command": "dc", "parameters": {"mw": {"bounds": [0, 2 * limit_mw]}},
            "edits": [{"op": "transfer", "source": src, "sink": snk, "mw": "$mw"}]}
    # loading is |flow| / rating, so 100 % is reached where the flow meets the rating on the side the PTDF pushes to
    by_loading = _tune({**base, "name": "first-overload-loading",
                        "objective": {"root": {"metric": f"branch.loading[{k}]", "target": 100}}})
    by_flow = _tune({**base, "name": "first-overload-flow",
                     "objective": {"root": {"metric": f"branch.p[{k}]", "target": rating * (1 if ptdf > 0 else -1)}}})
    mw, mw_flow = by_loading["best"]["params"]["mw"], by_flow["best"]["params"]["mw"]
    print(f"\n[first overload] branch {k}: root {mw:.2f} MW (loading), {mw_flow:.2f} MW (flow) vs ptdf limit "
          f"{limit_mw} MW; evals {by_loading['evaluations']}+{by_flow['evaluations']}, "
          f"elapsed {by_loading['elapsed_s']}+{by_flow['elapsed_s']} s")
    assert by_loading["method"] == "brentq" and by_loading["status"] == "converged"
    assert abs(mw - limit_mw) <= 0.5
    assert abs(mw_flow - limit_mw) <= 0.5


def test_rerun_replays_and_the_best_point_is_a_snapshot(texas):
    from chatlmp.agent import store

    path = str(EXAMPLES / "first-overload.yaml")
    first = _tune(path)
    # docs/agents.md "Tuning": the transfer that first loads branch 2947 to its rating, and how many solves found it
    assert round(first["best"]["params"]["mw"], 1) == 2806.9 and first["evaluations"] == 6
    again = _tune(_example("first-overload.yaml"))  # the file and its inline copy are one run
    assert again["job"]["id"] == first["job"]["id"] == first["run"]
    assert again["best"] == first["best"]

    shutil.rmtree(first["job"]["dir"])  # the job is gone; its evaluations are still cached
    replay = _tune(path)
    assert replay["evaluations"] == replay["cache_hits"] == first["evaluations"]
    assert replay["best"] == first["best"]

    t = pq.read_table(Path(replay["job"]["dir"]) / "evaluations.parquet").to_pydict()
    assert {"eval", "mw", "objective", "branch_loading_2947", "status", "cached", "ms", "state"} <= set(t)
    assert all(t["cached"]) and len(t["eval"]) == replay["evaluations"]
    snap = store.load_snapshot(replay["best"]["snapshot"])
    assert snap["edits"][0]["mw"] == replay["best"]["params"]["mw"]
    assert replay["best"]["ui"].endswith(f"?snapshot={snap['id']}")

    from chatlmp.agent.ops import run_op

    res = run_op("tune.results", {"id": replay["run"], "limit": 2, "full": True})
    assert len(res["trace"]) == 2 and len(res["evaluations_table"]["eval"]) == replay["evaluations"]


def test_max_evals_returns_the_best_so_far(texas):
    spec = {**_example("fit-impedance.yaml"), "name": "two-evals", "max_evals": 2}
    out = _tune(spec)
    assert out["status"] == "max_evals" and out["evaluations"] == 2 and out["best"]["params"]["xs"] in (1.0, 1.01)


def test_errors_say_what_to_fix(texas):
    from chatlmp.agent import jobs
    from chatlmp.agent.errors import AgentError
    from chatlmp.agent.scenario import run_scenario

    de = {**_example("fit-impedance.yaml"), "name": "de", "method": "differential_evolution"}
    with pytest.raises(AgentError) as e:
        jobs.submit("tune.run", {"spec": de})
    assert e.value.code == "invalid_input" and "seed" in e.value.fix

    spec = {**_example("first-overload.yaml"), "name": "no-crossing", "parameters": {"mw": {"bounds": [0, 100]}}}
    sel = spec["objective"]["root"]["metric"]
    ends = [run_scenario({"command": "dc", "case": "texas2k", "metrics": [sel],
                          "edits": [{**spec["edits"][0], "mw": mw}]})["metrics"][sel] for mw in (0.0, 100.0)]
    with pytest.raises(AgentError) as e:
        jobs.submit("tune.run", {"spec": spec})
    assert e.value.code == "invalid_input" and "widen the bounds" in e.value.fix
    assert all(str(v) in e.value.message for v in ends)


def test_case_snapshot_and_edits_under_inputs_are_refused():
    """They belong at the top level: each evaluation's target overwrites them, so a tune that put its `$param` edit
    under `inputs` would solve the unedited case at every point and report it converged."""
    from chatlmp.agent import tune
    from chatlmp.agent.errors import AgentError

    base = _example("fit-impedance.yaml")
    for key, value in (("edits", base["edits"]), ("case", "ieee118"), ("snapshot", "0123456789ab")):
        spec = {**base, "name": f"inputs-{key}", "inputs": {key: value}}
        if key == "edits":
            spec["edits"] = []
        with pytest.raises(AgentError) as e:
            tune.load_spec(spec)
        assert e.value.code == "invalid_input" and "top level" in e.value.message, key


def test_a_diverged_evaluation_is_a_penalty_for_an_element_metric(ieee118):
    """minimize min(bus.vm) over a load scale that diverges AC at its top: the diverged points are penalties, as for
    a scalar metric, and the tune finishes."""
    spec = {"name": "diverge-penalty", "case": "ieee118", "command": "ac",
            "edits": [{"op": "load_scale", "area": 1, "factor": "$f"}],
            "parameters": {"f": {"bounds": [1.0, 3.0]}}, "objective": {"minimize": "min(bus.vm)"}, "max_evals": 12}
    out = _tune(spec)
    assert out["penalties"] >= 1 and out["best"]["params"]["f"] < 3.0


@pytest.mark.cases("texas2k")
def test_an_inline_spec_is_text_not_a_path():
    """`chatlmp tune run '<json>'` with a long inline spec failed as internal (the OS refused the file name)."""
    import json

    from chatlmp.agent import tune

    spec = {**_example("fit-impedance.yaml"), "name": "n" * 300}
    s = tune.load_spec(json.dumps(spec))
    assert s.name == "n" * 300 and s.command == "dc"
    assert tune.load_spec(yaml.safe_dump(spec)).name == s.name  # YAML text too


@pytest.mark.parametrize("name", ["eval", "objective", "status", "cached", "ms", "state"])
def test_parameter_names_that_are_evaluation_columns_are_refused(name):
    from chatlmp.agent import tune
    from chatlmp.agent.errors import AgentError

    base = _example("fit-impedance.yaml")
    spec = {**base, "name": "reserved", "parameters": {name: base["parameters"]["xs"]},
            "edits": [{**base["edits"][0], "x_scale": f"${name}"}]}
    with pytest.raises(AgentError) as e:
        tune.load_spec(spec)
    assert e.value.code == "invalid_input" and name in e.value.message


def _analytic(monkeypatch, f):
    """Every evaluation answers f(x) for the spec's one parameter (an `mw` edit), without a solve."""
    from chatlmp.agent import tune

    def fake(task):
        x = float(task["edits"][0]["mw"])
        return {"status": "ok", "error": None, "hash": None, "cached": False, "ms": 0.0, "state": None,
                "metrics": {sel: f(x) for sel in task["metrics"]}, "records": {}}

    monkeypatch.setattr(tune, "run_scenario", fake)


def _root_spec(lo, hi, target):
    return {"name": "root", "case": "ieee118", "command": "dc",
            "edits": [{"op": "transfer", "source": {"kind": "area", "id": 1}, "sink": {"kind": "area", "id": 2},
                       "mw": "$x"}], "parameters": {"x": {"bounds": [lo, hi]}},
            "objective": {"root": {"metric": "summary.max_loading", "target": target}}, "max_evals": 60}


def test_root_finds_a_crossing_bounds_that_do_not_bracket_it_hide(monkeypatch):
    """A V-shaped metric above its target at both bounds still crosses it in between: sampling the bracket finds the
    first crossing, where `brentq` alone said "widen the bounds" (widening never helps there)."""
    from chatlmp.agent import tune

    _analytic(monkeypatch, lambda x: abs(x - 1000) / 10)
    tu = tune.Tuner(tune.load_spec(_root_spec(0, 5000, 30)))
    status, _ = tu.run()
    assert status == "converged" and tu.best["params"]["x"] == pytest.approx(700, abs=1e-3)


def test_root_with_no_crossing_says_the_metric_may_not_be_monotone(monkeypatch):
    from chatlmp.agent import tune
    from chatlmp.agent.errors import AgentError

    _analytic(monkeypatch, lambda x: 100 + (x - 2500) ** 2 / 1e4)
    with pytest.raises(AgentError) as e:
        tune.Tuner(tune.load_spec(_root_spec(0, 5000, 30))).run()
    assert "monotone" in e.value.fix and "samples" in e.value.message


def test_root_on_a_step_reports_the_step(monkeypatch):
    """A step metric (an OPF price) has no exact root: the answer is brentq's bracket at the step, not an earlier
    evaluation on the same plateau with the same residual."""
    from chatlmp.agent import tune

    _analytic(monkeypatch, lambda x: 20.0 if x < 1.03669 else 30.0)
    tu = tune.Tuner(tune.load_spec(_root_spec(1.0, 1.1, 26.5)))
    tu.run()
    assert tu.best["params"]["x"] == pytest.approx(1.03669, abs=1e-4)


def _analytic_xy(monkeypatch, f):
    """f(*params) → value, or None for a solve that diverged there (one `mw` edit per parameter)."""
    from chatlmp.agent import tune

    def fake(task):
        v = f(*(float(e["mw"]) for e in task["edits"]))
        return {"status": "ok" if v is not None else "diverged", "error": None, "hash": None, "cached": False,
                "ms": 0.0, "state": None, "metrics": {sel: v for sel in task["metrics"]}, "records": {}}

    monkeypatch.setattr(tune, "run_scenario", fake)


def test_a_gradient_method_steps_off_a_penalty_rather_than_stopping_at_its_start(monkeypatch):
    """L-BFGS-B's finite difference landed on a diverged point: the +inf penalty made the gradient NaN and it stopped
    at its start, reporting converged. A finite penalty points it away; it never says converged at an unmoved start."""
    from chatlmp.agent import tune

    _analytic_xy(monkeypatch, lambda x, y: (x - 1) ** 2 + (y - 1) ** 2 if x <= 2.02 else None)
    spec = {**_root_spec(0, 3, 0), "objective": {"minimize": "summary.max_loading"}, "method": "L-BFGS-B"}
    spec["edits"] = spec["edits"] + [{**spec["edits"][0], "mw": "$y"}]
    spec["parameters"] = {"x": {"bounds": [0, 3], "x0": 2.0}, "y": {"bounds": [0, 2.5], "x0": 1.25}}
    tu = tune.Tuner(tune.load_spec(spec))
    status, _ = tu.run()
    assert tu.penalties >= 1
    assert tu.best["params"]["x"] < 1.9, (status, tu.best["params"])  # it moved toward the minimum at (1, 1)


@pytest.mark.cases("ieee118")
def test_a_match_says_whether_it_met_its_targets(monkeypatch, tmp_path):
    from chatlmp.agent import tune

    _analytic_xy(monkeypatch, lambda x: x)
    spec = {**_root_spec(0, 1, 0), "objective": {"match": [{"metric": "summary.max_loading", "target": 5.0}]}}
    out = tune.run(tune.load_spec(spec), tmp_path / "r", "tu-test")
    assert out["status"] == "converged" and out["met"] is False and out["best"]["params"]["x"] == pytest.approx(1)
    spec["objective"]["match"][0]["target"] = 0.5
    out = tune.run(tune.load_spec(spec), tmp_path / "r2", "tu-test2")
    assert out["met"] is True


@pytest.mark.cases("ieee118")
def test_relaxed_evaluations_are_scored_counted_and_named_on_the_best_point(monkeypatch, tmp_path):
    """An evaluation whose dispatch relaxed limits at their penalty still solved, so it is scored (a match never
    stops on it), but its prices carry the penalty: the tune counts such evaluations apart (`relaxed`), keeps each
    one's count and status in evaluations.parquet, and a best point that is one says so."""
    import pyarrow.parquet as pq

    from chatlmp.agent import tune

    def fake(task):  # below x = 0.5 the dispatch relaxes one limit
        x = float(task["edits"][0]["mw"])
        relaxed = x < 0.5
        return {"status": "relaxed" if relaxed else "ok", "error": None, "hash": None, "cached": False, "ms": 0.0,
                "state": None, "metrics": {s: x for s in task["metrics"]}, "records": {},
                "relaxed_limits": 1 if relaxed else 0,
                "status_label": "Optimal (1 limit relaxed at penalty)" if relaxed else "Optimal"}

    monkeypatch.setattr(tune, "run_scenario", fake)
    spec = {**_root_spec(0, 1, 0), "objective": {"match": [{"metric": "summary.max_loading", "target": 0.25}]}}
    out = tune.run(tune.load_spec(spec), tmp_path / "r", "tu-relaxed")
    assert out["status"] == "converged" and out["relaxed"] >= 1, out
    best = out["best"]
    assert best["params"]["x"] == pytest.approx(0.25, abs=1e-3)
    assert (best["status"], best["relaxed_limits"]) == ("relaxed", 1)
    assert best["status_label"] == "Optimal (1 limit relaxed at penalty)" and "penalty" in out["message"]
    t = pq.read_table(tmp_path / "r" / "evaluations.parquet").to_pydict()
    assert "relaxed" in t["status"] and set(t["relaxed_limits"]) <= {0, 1}
    assert sum(s == "relaxed" for s in t["status"]) == out["relaxed"]


@pytest.mark.cases("texas2k")
def test_a_tune_cancelled_before_its_first_evaluation_is_cancelled(tmp_path):
    from chatlmp.agent import tune

    out = tune.run(tune.load_spec(_example("fit-impedance.yaml")), tmp_path / "r", "tu-cancel", cancelled=lambda: True)
    assert out["status"] == "cancelled" and out["partial"] is True and out["evaluations"] == 0 and out["best"] is None


@pytest.mark.cases("ieee118")
def test_the_best_point_carries_the_inputs_its_snapshot_cannot(monkeypatch, tmp_path):
    """A snapshot holds a case and edits; a parameter used in `inputs` is not in it, so the best point returns the
    filled inputs and a command that reproduces it whole."""
    from chatlmp.agent import tune

    _analytic_xy(monkeypatch, lambda x: (x - 3) ** 2)
    spec = {"name": "inputs-param", "case": "ieee118", "command": "hosting", "edits": [],
            "inputs": {"max_mw": "$x"}, "parameters": {"x": {"bounds": [1, 5]}},
            "objective": {"minimize": "summary.max_loading"}, "max_evals": 30}

    def fake(task):  # the parameter is in the inputs here
        v = (float(task["inputs"]["max_mw"]) - 3) ** 2
        return {"status": "ok", "error": None, "hash": None, "cached": False, "ms": 0.0, "state": None,
                "metrics": {s: v for s in task["metrics"]}, "records": {}}

    monkeypatch.setattr(tune, "run_scenario", fake)
    out = tune.run(tune.load_spec(spec), tmp_path / "r", "tu-inputs")
    best = out["best"]
    assert best["inputs"]["max_mw"] == pytest.approx(best["params"]["x"]) == pytest.approx(3, abs=1e-3)
    assert any("--input" in n and "max_mw" in n and best["snapshot"] in n for n in out["next"]), out["next"]


def test_a_finished_tune_found_again_is_shown_with_this_calls_limit(texas):
    from chatlmp.agent import jobs

    spec = {**_example("fit-impedance.yaml"), "name": "reshow"}
    first, _ = jobs.submit("tune.run", {"spec": spec, "limit": 2})
    assert len(first["trace"]) == 2
    again, _ = jobs.submit("tune.run", {"spec": spec, "limit": 5})
    assert again["provenance"]["cached"] and len(again["trace"]) == min(5, again["evaluations"])


@pytest.mark.cases("ieee118")
def test_a_finished_tune_reads_after_its_case_is_rebuilt():
    """Reading a stored tune used to re-validate its spec against today's case (elements and the snapshot's
    fingerprint), so after a rebuild `tune results` and `jobs results` failed while `tune status` said done. The
    element check runs when a tune runs, never when a stored one is read."""
    import json

    from chatlmp.agent import jobs, store
    from chatlmp.agent.ops import run_op

    snap = run_op("snapshot.create", {"case": "ieee118", "edits": ["branch_rating branch=0 mva=180"]})
    first = _tune({"name": "after-rebuild", "snapshot": snap["snapshot"], "command": "dc",
                   "edits": [{"op": "load_scale", "area": 1, "factor": "$f"}], "parameters": {"f": {"bounds": [0.9, 1.1]}},
                   "objective": {"minimize": "branch.loading[0]"}, "max_evals": 6})
    jid = first["run"]
    p = store.snapshot_path("ieee118", snap["snapshot"])
    doc = json.loads(p.read_text())
    doc["case_fp"] = "rebuilt-since"  # the case was rebuilt after the tune finished
    p.write_text(json.dumps(doc))
    shown = run_op("tune.results", {"id": jid})
    assert shown["run"] == jid and shown["best"] == first["best"]
    assert jobs.results(store.find_run(jid))["run"] == jid
