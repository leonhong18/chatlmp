"""The Transfer tool's FCITC endpoints and the Hosting tool: blocking runs, background jobs with progress,
click-through flows, and the refusal on a market case."""
import time

import pytest
from fastapi.testclient import TestClient

from chatlmp.api.app import app

pytestmark = pytest.mark.cases("texas2k", "ieee118")  # every test here opens a built case


@pytest.fixture(scope="module")
def client():
    with TestClient(app, base_url="http://127.0.0.1") as c:
        yield c


@pytest.fixture(scope="module")
def sid(client, texas):
    r = client.post("/api/sessions", json={"case": "texas2k", "mode": "dc"})
    assert r.status_code == 200
    return r.json()["network"]["session"]


def _wait(client, url):
    for _ in range(600):
        j = client.get(url).json()
        if j["job"]["state"] != "running":
            return j
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def test_atc_blocking_and_job(client, sid):
    body = {"directions": [{"source": {"kind": "area", "id": 5}, "sink": {"kind": "area", "id": 8}},
                           "area:8>area:5"], "contingency_min_kv": 345, "ac_top": 1, "limit": 5}
    r = client.post(f"/api/sessions/{sid}/atc", json=body)
    assert r.status_code == 200
    p = r.json()
    d0, d1 = p["directions"]
    assert d0["fcitc"] > 0 and d1["fcitc"] > 0 and d0["fcitc"] != d1["fcitc"]
    top = d0["limiters"][0]
    assert top["status"] == "binding" and top["ac"]["status"] in ("converged", "collapse", "not_reached")
    assert {"element", "contingency", "otdf", "ptdf", "headroom", "p0", "limit", "mw"} <= set(top)
    client.post(f"/api/sessions/{sid}/atc/jobs", json=body)
    j = _wait(client, f"/api/sessions/{sid}/atc/jobs/current")
    assert j["job"]["state"] == "done" and not j["job"]["stale"]
    assert j["result"]["directions"][0]["fcitc"] == d0["fcitc"]
    f = client.get(f"/api/sessions/{sid}/atc/flows/0/1").json()
    assert f["p"][top["ctg_branches"][0]] == 0.0
    assert abs(abs(f["p"][top["branch"]]) - top["limit"]) < 0.2  # the limiter sits at its limit at the FCITC
    bad = client.post(f"/api/sessions/{sid}/atc", json={**body, "directions": ["area:99>area:5"]})
    assert bad.status_code == 400


def test_hosting_job_and_site(client, sid):
    body = {"min_kv": 345, "ac_top": 2, "limit": 5}
    client.post(f"/api/sessions/{sid}/hosting/jobs", json=body)
    j = _wait(client, f"/api/sessions/{sid}/hosting/jobs/current")
    assert j["job"]["state"] == "done"
    res = j["result"]
    n = len(res["buses"])
    assert n == 225 and len(res["gen"]["mw"]) == n and len(res["load"]["mw"]) == n
    assert len(res["gen"]["top"]) == 5 and len(res["gen"]["ac"]) == 2
    i = res["gen"]["top"][0]["index"]
    e = str(res["gen"]["element"][i])
    assert res["elements"][e]["element"] == res["gen"]["top"][0]["element"]
    site = client.get(f"/api/sessions/{sid}/hosting/site/{i}?side=gen").json()
    assert site["mw"] == res["gen"]["mw"][i] and site["ac"]["status"]
    # a site's kV is its bus's (every candidate is at 345 kV and above), its limiter's is `limiter_kv`
    for t in [site, *res["gen"]["top"], *res["load"]["top"]]:
        assert t["kv"] >= 345 and ("element" not in t or t["limiter_kv"] > 0)
    assert site["limiter_kv"] == res["elements"][e]["kv"]
    k = site["branch"]
    assert abs(abs(site["flows"]["p"][k]) - site["limit"]) < 0.2  # at the site's capability, the limiter is at its limit
    # an edit marks the result stale (and would cancel a running job)
    client.post(f"/api/sessions/{sid}/edit", json={"op": "load_scale", "area": 1, "factor": 1.01})
    assert client.get(f"/api/sessions/{sid}/hosting/jobs/current").json()["job"]["stale"]


def test_market_case_is_refused(client):
    from chatlmp.testing.cases import have, market_cases

    market = next(filter(have, market_cases()), None)  # a case with no network, if a plug-in registers and built one
    r = client.post("/api/sessions", json={"case": market}) if market else None
    if r is None or r.status_code != 200:
        pytest.skip("no market case is built here")
    s = r.json()["network"]["session"]
    assert client.post(f"/api/sessions/{s}/hosting", json={}).status_code == 400
