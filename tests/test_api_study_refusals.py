"""The Transfer, Hosting and Contingency routes answer a caller's mistake with a 4xx that says what was wrong (never a
500, a bare id or a silent default), and say so when nothing is monitored."""
import pytest
from fastapi.testclient import TestClient

from chatlmp.api.app import app

pytestmark = pytest.mark.cases("ieee118")
BUS = lambda n: {"kind": "bus", "id": n}  # noqa: E731


@pytest.fixture(scope="module")
def client():
    with TestClient(app, base_url="http://127.0.0.1", raise_server_exceptions=False) as c:
        yield c


@pytest.fixture(scope="module")
def sid(client, ieee118):
    r = client.post("/api/sessions", json={"case": "ieee118", "mode": "dc"})
    assert r.status_code == 200
    return r.json()["network"]["session"]


def _detail(r) -> str:
    d = r.json().get("detail")
    return d if isinstance(d, str) else str(d)


@pytest.mark.parametrize("source", [{"kind": "buses", "id": []}, {"kind": "bus", "id": [1, 2]}],
                         ids=["empty-buses", "list-for-bus"])
@pytest.mark.parametrize("route", ["ptdf", "atc", "atc/jobs"])
def test_bad_endpoint_is_a_4xx(client, sid, source, route):
    sink = {"kind": "bus", "id": 80}
    body = {"source": source, "sink": sink} if route == "ptdf" else \
        {"directions": [{"source": source, "sink": sink}], "contingencies": "none", "ac_top": 0}
    r = client.post(f"/api/sessions/{sid}/{route}", json=body)
    assert 400 <= r.status_code < 500, (r.status_code, r.text)
    assert "bus" in _detail(r)


@pytest.mark.parametrize("route", ["hosting", "hosting/jobs"])
def test_hosting_unknown_or_empty_buses(client, sid, route):
    r = client.post(f"/api/sessions/{sid}/{route}", json={"buses": [99999], "ac_top": 0})
    assert r.status_code == 400, (r.status_code, r.text)
    assert _detail(r) == "no bus 99999 in ieee118 (a bus is its external number)"
    r = client.post(f"/api/sessions/{sid}/{route}", json={"buses": [], "ac_top": 0})
    assert r.status_code == 400 and "empty" in _detail(r), (r.status_code, r.text)


def test_unknown_or_bad_bus_id_says_so(client, sid):
    r = client.post(f"/api/sessions/{sid}/ptdf", json={"source": BUS(99999), "sink": BUS(80)})
    assert r.status_code == 400 and _detail(r) == "no bus 99999 in ieee118 (a bus is its external number)"
    r = client.post(f"/api/sessions/{sid}/atc", json={"directions": ["bus:99999>bus:80"], "contingencies": "none"})
    assert r.status_code == 400 and _detail(r) == "no bus 99999 in ieee118 (a bus is its external number)"
    r = client.post(f"/api/sessions/{sid}/ptdf", json={"source": BUS("abc"), "sink": BUS(80)})
    assert r.status_code == 400 and "invalid literal" not in _detail(r) and "abc" in _detail(r)


def test_source_equal_to_sink_is_refused(client, sid):
    for body in ({"source": {"kind": "bus", "id": 10}, "sink": {"kind": "bus", "id": 10}},
                 {"source": {"kind": "area", "id": 1}, "sink": {"kind": "area", "id": 1}}):
        r = client.post(f"/api/sessions/{sid}/ptdf", json=body)
        assert r.status_code == 400 and "same" in _detail(r), r.text
    r = client.post(f"/api/sessions/{sid}/atc", json={"directions": ["area:1>area:1"], "contingencies": "none"})
    assert r.status_code == 400 and "same" in _detail(r), r.text


def test_unlimited_ptdf_names_no_branch(client, sid):
    """ieee118 has no rating: nothing limits the transfer, so no branch is "the limit" (it was row 0)."""
    r = client.post(f"/api/sessions/{sid}/ptdf", json={"source": BUS(10), "sink": BUS(80)})
    assert r.status_code == 200
    lim = r.json()["limit"]
    assert lim["mw"] is None and lim["branch"] is None and lim["label"] is None


def test_cancel_contingency_without_a_job_is_null(client):
    sid = client.post("/api/sessions", json={"case": "ieee118", "mode": "dc"}).json()["network"]["session"]
    r = client.delete(f"/api/sessions/{sid}/contingency/jobs/current")
    assert r.status_code == 200 and r.json() == {"job": None}


def test_unknown_screen_option_is_a_422(client, sid):
    r = client.post(f"/api/sessions/{sid}/atc", json={"directions": ["bus:10>bus:80"], "contingencies": "none",
                                                     "monitored_min_kv": 345})
    assert r.status_code == 422 and "monitored_min_kv" in r.text
    r = client.post(f"/api/sessions/{sid}/hosting", json={"buses": [10], "minkv": 345})
    assert r.status_code == 422 and "minkv" in r.text


def test_direction_string_form_is_named(client, sid):
    r = client.post(f"/api/sessions/{sid}/atc", json={"directions": ["garbage"], "contingencies": "none"})
    assert r.status_code == 422 and "area:5>area:8" in r.text


def test_nothing_monitored_is_said(client, sid):
    note = "no branch in ieee118 has a thermal rating: nothing is monitored"
    r = client.post(f"/api/sessions/{sid}/atc", json={"directions": ["bus:10>bus:80"], "contingencies": "none",
                                                     "ac_top": 0})
    assert r.status_code == 200 and note in r.json()["notes"]
    r = client.post(f"/api/sessions/{sid}/hosting", json={"buses": [10, 80], "ac_top": 0, "contingencies": "none"})
    assert r.status_code == 200 and note in r.json()["notes"]
