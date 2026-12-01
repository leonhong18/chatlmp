"""Time-series caller errors and the documented `examples/...` paths.

- an `examples/...` path resolves from any directory, and a refusal names the bundled day's absolute path;
- the API refuses what a run would only fail on later (no inputs, hours out of range, a day the file lacks, an
  unknown outage branch, an unknown field) before any job is made, in the API's own words;
- the CLI refuses a run with no inputs before it makes a job.
"""
import json
import subprocess
import sys
from pathlib import Path

import pytest

from chatlmp.agent import bundled_examples
from chatlmp.timeseries import provider as P
from chatlmp.timeseries.runner import TimeseriesOptions

EXAMPLE = (Path(__file__).resolve().parents[1] / "examples" / "timeseries" / "texas2k-day.csv").resolve()


def _no_provider(monkeypatch):
    """The public core: no plug-in's default provider (whatever plug-ins this suite loaded)."""
    monkeypatch.setattr(P, "default", lambda: None)


# ---- M2: examples/... from another directory ---------------------------------------------------------------------
def test_an_examples_path_resolves_outside_the_checkout(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    got = bundled_examples.resolve(Path(P.SAMPLE))
    assert got is not None and got.resolve() == EXAMPLE
    assert TimeseriesOptions(inputs=P.SAMPLE).inputs == str(EXAMPLE)
    # a path relative to the current directory still wins when it exists
    mine = tmp_path / "examples" / "timeseries" / "texas2k-day.csv"
    mine.parent.mkdir(parents=True)
    mine.write_text(EXAMPLE.read_text())
    assert bundled_examples.resolve(Path(P.SAMPLE)).resolve() == mine.resolve()
    assert bundled_examples.resolve(Path("examples/timeseries/none.csv")) is None


def test_a_missing_inputs_file_names_the_sample_absolute_path(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ValueError) as e:
        TimeseriesOptions(inputs="day.csv")
    assert str(EXAMPLE) in str(e.value)


def test_the_cli_runs_the_documented_example_from_another_directory(tmp_path, env, texas):
    r = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", "timeseries", "--case", "texas2k", "--inputs",
                        P.SAMPLE, "--hours", "17", "--contingencies", "none"], cwd=tmp_path, capture_output=True,
                       text=True, timeout=300, env={**env, "CHATLMP_AGENT_DATA": str(tmp_path / "agent")})
    assert r.returncode == 0, r.stdout + r.stderr
    out = json.loads(r.stdout)
    assert out["summary"]["solved"] == 1 and out["notes"]["inputs_file"] == EXAMPLE.name


# ---- M11 (E): refused before a job is made ------------------------------------------------------------------------
def _jobs(root: Path) -> list[str]:
    d = root / "runs"
    return sorted(p.name for p in d.iterdir() if p.name.startswith("ts-")) if d.is_dir() else []


def test_the_cli_refuses_a_run_with_no_inputs_before_making_a_job(tmp_path, env, texas):
    agent = tmp_path / "agent"
    r = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", "timeseries", "--case", "texas2k"], cwd=tmp_path,
                       capture_output=True, text=True, timeout=300,
                       env={**env, "CHATLMP_PLUGINS": "", "CHATLMP_AGENT_DATA": str(agent)})
    assert r.returncode == 2, r.stdout + r.stderr
    err = json.loads(r.stdout)["error"]
    assert err["message"].startswith("no hourly inputs") and "--inputs" in err["fix"]
    assert "job" not in (err.get("details") or {}) and _jobs(agent) == []


@pytest.fixture()
def api(texas):
    from fastapi.testclient import TestClient

    from chatlmp.api.app import app

    c = TestClient(app, base_url="http://127.0.0.1", raise_server_exceptions=False)
    sid = c.post("/api/sessions", json={"case": "texas2k", "mode": "dc"}).json()["network"]["session"]
    return c, f"/api/sessions/{sid}/timeseries/jobs"


def _no_new_job(before: list[str]) -> None:
    from chatlmp.agent import store

    assert _jobs(store.agent_root()) == before


def test_the_api_refuses_a_run_with_no_inputs(api, monkeypatch):
    from chatlmp.agent import store

    _no_provider(monkeypatch)
    c, url = api
    before = _jobs(store.agent_root())
    r = c.post(url, json={})
    assert r.status_code == 400, r.text
    detail = r.json()["detail"]
    assert detail.startswith("no hourly inputs") and "`inputs`" in detail and "--" not in detail
    _no_new_job(before)


@pytest.mark.parametrize("body, status, words", [
    ({"inputs": P.SAMPLE, "hours": [0, 25, 99]}, 422, "hours ending run from 1 to 24"),
    ({"inputs": P.SAMPLE, "start": "2026-10-11", "hours": [17]}, 400, "covers 2026-10-10T01..2026-10-10T24"),
    ({"inputs": P.SAMPLE, "hours": [17], "outages": [{"branch": 999999}]}, 400, "no branch 999999"),
    ({"inputs": P.SAMPLE, "hours": [17], "bogus": 1}, 422, "bogus"),
])
def test_the_api_refuses_caller_errors_before_a_job(api, body, status, words):
    from chatlmp.agent import store

    c, url = api
    before = _jobs(store.agent_root())
    r = c.post(url, json=body)
    assert r.status_code == status, r.text
    assert words in r.text and "--" not in json.dumps(r.json()["detail"])
    _no_new_job(before)


def test_hours_are_hours_ending():
    with pytest.raises(ValueError, match="hours ending run from 1 to 24"):
        TimeseriesOptions(inputs=str(EXAMPLE), hours=[0, 17])
    assert TimeseriesOptions(inputs=str(EXAMPLE), hours=[1, 24]).hours == [1, 24]
