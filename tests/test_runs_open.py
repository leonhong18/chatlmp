"""Opening runs: a snapshot's command line solves what its run solved, `runs open` echoes the scenario it opened and
refuses a scenario for a run that has none, and saving a snapshot that already exists says so."""
import pytest

from chatlmp.agent import jobs
from chatlmp.agent.errors import AgentError
from chatlmp.agent.runs import list_runs, open_run, show_run

SWEEP = {"name": "g5-open", "case": "ieee118", "command": "dc",
         "edits": [{"op": "load_scale", "area": 1, "factor": "$f"}], "parameters": {"f": {"values": [0.93, 0.97]}},
         "metrics": ["summary.load_mw"]}
TUNE = {"name": "g5-tune", "case": "ieee118", "command": "dc", "inputs": {"engine": "kernel"},
        "edits": [{"op": "load_scale", "area": 1, "factor": "$f"}],
        "parameters": {"f": {"bounds": [0.6, 1.4]}}, "objective": {"match": [{"metric": "branch.p[7]", "target": 41}]},
        "max_evals": 8}


@pytest.fixture(scope="module")
def made(ieee118):
    sweep, done = jobs.submit("sweep.run", {"spec": SWEEP})
    assert done
    tune, done = jobs.submit("tune.run", {"spec": TUNE})
    assert done
    return {"sweep": sweep["run"], "tune": tune["run"], "tune_best": tune["best"]["snapshot"]}


def test_a_tunes_best_point_replays_the_tuned_command(made):
    """The best point of a `dc` tune listed as `opf --snapshot …`: the command it gives now is the one the tune
    solved, with the tune's own inputs."""
    sid = made["tune_best"]
    row = next(r for r in list_runs(limit=1000)["runs"] if r["id"] == sid)
    assert row["cli"].startswith(f"chatlmp dc --snapshot {sid}") and "--engine kernel" in row["cli"], row["cli"]
    assert "opf" not in row["cli"]
    o = open_run(made["tune"])
    assert o["snapshot"] == sid and o["cli"] == row["cli"]
    assert show_run(sid)["cli"] == row["cli"]


def test_open_echoes_the_scenario_it_opened_and_its_command(made):
    o = open_run(made["sweep"])
    assert o["scenario"] == 0 and o["edits"][0]["factor"] == 0.93
    assert o["cli"] == f"chatlmp dc --snapshot {o['snapshot']}", o["cli"]
    assert open_run(made["sweep"], scenario=1)["scenario"] == 1


def test_a_scenario_for_a_run_without_scenarios_is_refused(made):
    for rid in (made["tune"], made["tune_best"]):
        with pytest.raises(AgentError) as e:
            open_run(rid, scenario=99)
        assert e.value.code == "invalid_input" and "scenario" in e.value.message, e.value.message


def test_the_api_refuses_a_scenario_for_a_run_without_scenarios(made):
    from fastapi.testclient import TestClient

    from chatlmp.api.app import app

    with TestClient(app, base_url="http://127.0.0.1") as c:
        r = c.post(f"/api/runs/{made['tune']}/open", json={"scenario": 99})
        assert r.status_code == 400, r.text


def test_saving_a_snapshot_that_exists_says_so(ieee118):
    from chatlmp.agent.target import make_snapshot, resolve

    r = resolve({"case": "ieee118", "edits": [{"op": "load_scale", "area": 1, "factor": 0.917}]})
    first = make_snapshot(r, "first label")
    assert first.existing is False
    again = make_snapshot(r, "second label")
    assert again.existing is True and again["label"] == "first label" and again["id"] == first["id"]
    assert again == first and "existing" not in again  # the document itself is the stored one
