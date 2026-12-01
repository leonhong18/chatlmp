"""A transfer nothing limits names no limiting branch (ptdf and otdf, agent op and API alike), and the solve summary
counts rated branches beside its violations, not among them."""
import json

import pytest
from fastapi.testclient import TestClient

from chatlmp.agent.cli import main
from chatlmp.api.app import app

pytestmark = pytest.mark.cases("ieee118", "texas2k")

NONE = {"branch": None, "key": None, "label": None, "mw": None}


def cli(capsys, *args) -> dict:
    code = main(list(args))
    out = json.loads(capsys.readouterr().out)
    assert code == 0, out
    return out


@pytest.mark.parametrize("args", [
    ["ptdf", "--case", "ieee118", "--source", "bus:10", "--sink", "bus:80"],
    ["otdf", "--case", "ieee118", "--source", "bus:10", "--sink", "bus:80", "--outage", "8-30-1"],
])
def test_an_unrated_case_has_no_limiting_branch(capsys, ieee118, args):
    lim = cli(capsys, *args, "--no-cache")["limit"]
    assert {k: lim.get(k) for k in NONE} == NONE, lim
    assert lim["skipped_overloaded"] == 0


def test_the_transfer_tool_names_no_limiter_on_an_unrated_case(ieee118):
    with TestClient(app, base_url="http://127.0.0.1") as client:
        sid = client.post("/api/sessions", json={"case": "ieee118", "mode": "dc"}).json()["network"]["session"]
        r = client.post(f"/api/sessions/{sid}/ptdf",
                        json={"source": {"kind": "bus", "id": 10}, "sink": {"kind": "bus", "id": 80}})
    assert r.status_code == 200
    lim = r.json()["limit"]
    assert lim["mw"] is None and lim["branch"] is None and lim["label"] is None, lim


def test_a_rated_transfer_still_names_its_limiter(capsys, texas):
    lim = cli(capsys, "ptdf", "--case", "texas2k", "--source", "area:7", "--sink", "area:4", "--no-cache")["limit"]
    assert lim["mw"] > 0 and isinstance(lim["branch"], int) and lim["label"] and lim["key"]


@pytest.mark.parametrize("case,rated", [("texas2k", 3043), ("ieee118", 0)])
def test_the_summary_counts_rated_branches_outside_violations(capsys, texas, ieee118, case, rated):
    s = cli(capsys, "dc", "--case", case, "--no-cache")["summary"]
    assert set(s["violations"]) == {"overloads", "voltage"}
    assert s["rated_branches"] == rated
