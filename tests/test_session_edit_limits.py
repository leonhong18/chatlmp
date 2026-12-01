"""Edits that must stay inside what the session allows: a unit's dispatch within the Pmax the working state gives it
(a renewables what-if curtails wind and solar below the case's Pmax), and a solve mode the session knows."""
import numpy as np
import pytest
from fastapi.testclient import TestClient

from chatlmp.model.case import PMAX
from chatlmp.session import Session


@pytest.fixture(scope="module")
def curtailed(texas):
    """Texas2k at 20% renewables: a wind unit whose working Pmax is now below the case's."""
    s = Session("texas2k")
    s.apply({"op": "renewables", "fraction": 0.2})
    below = np.flatnonzero(s.state.pmax < s.case.gen[:, PMAX] - 1.0)
    assert len(below), "the what-if curtails no unit"
    return s, int(below[0])


def test_gen_p_stays_within_the_curtailed_pmax(curtailed):
    s, g = curtailed
    cap, case_pmax = float(s.state.pmax[g]), float(s.case.gen[g, PMAX])
    label = s.apply({"op": "gen_p", "gen": g, "mw": case_pmax}).label
    assert s.state.pg[g] == pytest.approx(cap)  # was the case's Pmax: more wind than the scenario allows
    assert "clipped" in label and f"{cap:g}" in label, label
    s.undo()


def test_set_gen_p_stays_within_the_curtailed_pmax(curtailed):
    s, g = curtailed
    cap, case_pmax = float(s.state.pmax[g]), float(s.case.gen[g, PMAX])
    label = s.apply({"op": "set", "gen": g, "p": case_pmax}).label
    assert s.state.pg[g] == pytest.approx(cap)
    assert "clipped" in label, label
    s.undo()


def test_an_unknown_solve_mode_is_refused_and_not_kept(ieee118):
    s = Session("ieee118")
    s.solve("ac")
    with pytest.raises(ValueError, match="solve mode"):
        s.solve("xyz")
    assert s.mode == "ac"


def test_the_edit_route_refuses_an_unknown_solve_mode_before_editing(ieee118):
    from chatlmp.api.app import app
    from chatlmp.api.deps import store

    c = TestClient(app, base_url="http://127.0.0.1", raise_server_exceptions=False)
    sid = c.post("/api/sessions", json={"case": "ieee118", "mode": "ac"}).json()["network"]["session"]
    r = c.post(f"/api/sessions/{sid}/edit?solve=xyz", json={"op": "gen_p", "gen": 0, "mw": 10})
    assert r.status_code == 400 and "solve" in r.json()["detail"], r.text[:300]
    s = store.get(sid)
    assert s.mode == "ac" and not s.history
    assert c.post(f"/api/sessions/{sid}/edit?solve=dc", json={"op": "gen_p", "gen": 0, "mw": 10}).status_code == 200
    assert c.post(f"/api/sessions/{sid}/undo?solve=none").status_code == 200
