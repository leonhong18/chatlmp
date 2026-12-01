"""The published IEEE cases say they carry no ratings, the SCOPF options refuse unknown fields and a non-positive
`limit`, and `sens fd` takes a constant metric as exact."""
import numpy as np
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from chatlmp.agent.commands.sens import _resolution
from chatlmp.agent.ops import run_op
from chatlmp.api.app import app
from chatlmp.engine.scopf import ScopfOptions
from chatlmp.model.case import RATE_A, RATE_B
from chatlmp.timeseries.runner import TimeseriesOptions


@pytest.fixture(scope="module")
def client():
    with TestClient(app, base_url="http://127.0.0.1") as c:
        yield c


def _sid(client, case="ieee118"):
    return client.post("/api/sessions", json={"case": case, "mode": "dc"}).json()["network"]["session"]


# ---- M6: the caveat (the SCOPF's own "nothing monitored" note is tests/test_scopf_notes.py's) ----------------------
@pytest.mark.parametrize("case_id", ["ieee118", "ieee300"])
def test_unrated_ieee_cases_say_so_in_their_caveats(case_id):
    from chatlmp.testing.cases import need

    case = need(case_id)
    assert not (case.branch[:, RATE_A] > 0).any() and not (case.branch[:, RATE_B] > 0).any()  # the claim holds
    caveats = run_op("cases.show", {"id": case_id})["caveats"]
    assert caveats and any("no branch thermal ratings" in c and "not monitored" in c for c in caveats)


def test_texas2k_is_rated_and_has_no_unrated_note(texas):
    assert (texas.branch[:, RATE_A] > 0).all()
    assert not any("thermal ratings" in c for c in (texas.meta.get("caveats") or []))


# ---- unknown SCOPF options and a non-positive limit are refused ----------------------------------------------
@pytest.mark.parametrize("body", [{"zzz": 1}, {"limit": -5}, {"limit": 0}])
@pytest.mark.parametrize("path", ["scopf", "scopf/jobs"])
def test_scopf_api_refuses_unknown_options_and_bad_limits(client, ieee118, body, path):
    r = client.post(f"/api/sessions/{_sid(client)}/{path}", json=body)
    assert r.status_code == 422, r.text


def test_scopf_options_models_forbid_unknown_fields():
    for model in (ScopfOptions, TimeseriesOptions):
        with pytest.raises(ValidationError):
            model(zzz=1)
    assert ScopfOptions(**ScopfOptions().model_dump()) == ScopfOptions()  # a result's own options still round-trip


# ---- a constant metric is exact, not rounded ------------------------------------------------------------------
def test_equal_values_have_no_resolution():
    assert _resolution([1500.0] * 5) == 0.0
    assert _resolution([412.5, 412.5, 412.5]) == 0.0
    assert _resolution([0.0, 0.0]) == 0.0
    assert _resolution([1.2, 3.4, 400000.1]) == 0.1  # values that move keep their inferred rounding
    assert _resolution([550123.0, 7.0]) == 1.0


def test_sens_fd_of_a_constant_metric_converges_to_zero(ieee118):
    # a unit at its limit: the OPF dispatches it at the same MW on both sides of x0
    out = run_op("sens.fd", {"case": "ieee118", "command": "opf", "param": "load_scale area=1 factor=$x", "at": 1,
                             "metrics": ["gen.p[4]"]})
    m = out["metrics"]["gen.p[4]"]
    assert np.isclose(m["derivative"], 0.0) and m["error_estimate"] == 0.0
    assert m["converged"] is True and "resolution" not in m and "note" not in m
