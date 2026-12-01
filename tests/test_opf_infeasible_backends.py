"""An OPF with no feasible dispatch is `OPFError` (the API's 409) on every LP backend: the linopy backend read the
solution before the termination condition and raised AttributeError, a bare 500."""
import pytest
from fastapi.testclient import TestClient

from chatlmp.engine.network import topology
from chatlmp.engine.opf import OPFError, solve_dc_opf
from chatlmp.model.case import PD


@pytest.mark.parametrize("backend", ["highs", "linopy"])
def test_an_infeasible_dispatch_is_an_opf_error_on_each_backend(ieee118, backend):
    pd = ieee118.bus[:, PD] * 3.0  # three times the load: more than every unit can make
    with pytest.raises(OPFError, match="no feasible dispatch"):
        solve_dc_opf(ieee118, topology(ieee118), pd=pd, backend=backend)


def test_the_api_answers_409_on_the_linopy_backend(ieee118):
    from chatlmp.api.app import app

    c = TestClient(app, base_url="http://127.0.0.1", raise_server_exceptions=False)
    r = c.post("/api/sessions", json={"case": "ieee118", "edits": [{"op": "load_scale", "area": 1, "factor": 3}]})
    assert r.status_code == 200, r.text
    sid = r.json()["network"]["session"]
    for backend in ("highs", "linopy"):
        r = c.post(f"/api/sessions/{sid}/opf", json={"backend": backend})
        assert r.status_code == 409, (backend, r.status_code, r.text[:300])
        assert "no feasible dispatch" in r.json()["detail"]
