"""REST + WebSocket API: every endpoint the UI uses, with the compact payload shapes."""
import time

import pytest
from fastapi.testclient import TestClient

from chatlmp.api.app import app

pytestmark = pytest.mark.cases("texas2k", "ieee118")  # every test here opens a built case

UI = {"host": "127.0.0.1:5180", "origin": "http://127.0.0.1:5180"}  # what the UI sends through Vite's proxy


def recv(ws, want=lambda m: True, seconds: float = 60):
    """The next socket message `want` accepts, within `seconds`: a message that never comes fails the test instead of
    hanging the suite (the test client's own receive has no timeout; it waits through the session's portal)."""
    import json

    import anyio
    from starlette.websockets import WebSocketDisconnect

    async def within(left: float):
        with anyio.fail_after(left):
            return await ws._send_rx.receive()

    end = time.monotonic() + seconds
    while True:
        left = end - time.monotonic()
        if left <= 0:
            raise AssertionError(f"no matching socket message within {seconds} s")
        try:
            msg = ws.portal.call(within, left)
        except TimeoutError:
            raise AssertionError(f"no matching socket message within {seconds} s") from None
        if msg["type"] == "websocket.close":
            raise WebSocketDisconnect(msg.get("code", 1000))
        m = json.loads(msg["text"])
        if want(m):
            return m


@pytest.fixture(scope="module")
def client():
    with TestClient(app, base_url="http://127.0.0.1") as c:
        yield c


@pytest.fixture(scope="module")
def sess(client):
    r = client.post("/api/sessions", json={"case": "texas2k", "mode": "dc"})
    assert r.status_code == 200
    return r.json()


def test_health_and_cases(client):
    assert client.get("/api/health").json()["ok"]
    cases = {c["id"]: c for c in client.get("/api/cases").json()["cases"]}
    assert cases["texas2k"]["available"] and cases["ieee118"]["available"]
    from chatlmp import cases as C
    from chatlmp.cases.uploads import PREFIX

    assert set(cases) == {p.id for p in C.providers()}  # every registered case, built or not (and the plug-ins' too)
    # every case lists its declared notice, null for the core's own cases (a plug-in's: tests/test_plugins.py); an
    # upload declares the notice its file carried, so an exported case opened again keeps it (tests/test_agent_contract.py)
    assert all("notice" in c for c in cases.values())
    assert all(c["notice"] is None for c in cases.values()
               if C.owner(c["id"]) == "core" and not c["id"].startswith(PREFIX))
    tools = [t["id"] for t in client.get("/api/tools").json()["tools"]]
    assert tools[:6] == ["solve", "outage", "transfer", "hosting", "contingency", "opf"]


def test_session_payload(sess):
    net = sess["network"]
    assert len(net["buses"]["lon"]) == 2007 and len(net["branches"]["f"]) == 3043
    assert net["case"]["geo"] and net["case"]["transformers"] == 562
    assert net["case"]["notice"] is None  # a case without a notice (one with: tests/test_plugins.py)
    res = sess["result"]
    assert res["mode"] == "dc" and len(res["branch"]["p"]) == 3043
    assert res["summary"]["load_mw"] == pytest.approx(49775.5, abs=0.1)
    assert sess["approximations"]


def test_the_network_payload_carries_the_credit_its_data_asks_for(client, sess, monkeypatch):
    """A case built from OpenStreetMap sends the ODbL's credit as `case.attribution`, which the map shows with or
    without a basemap (its own credit is only on the basemap); one whose terms credit OpenStreetMap sends those; a case
    without either sends null."""
    from chatlmp.api.app import store
    from chatlmp.osm_region import ATTRIBUTION

    assert sess["network"]["case"]["attribution"] is None
    sid = client.post("/api/sessions", json={"case": "ieee118", "mode": "dc"}).json()["network"]["session"]
    meta = store.get(sid).case.meta  # the shared case's: restored when the test ends
    terms = "Topology © OpenStreetMap contributors (ODbL 1.0); generators from public records"
    monkeypatch.setitem(meta, "terms", terms)
    assert client.get(f"/api/sessions/{sid}/network").json()["case"]["attribution"] == terms
    monkeypatch.setitem(meta, "attribution", ATTRIBUTION)
    assert client.get(f"/api/sessions/{sid}/network").json()["case"]["attribution"] == ATTRIBUTION


def test_solve_ac(client, sess):
    sid = sess["network"]["session"]
    r = client.post(f"/api/sessions/{sid}/solve", json={"mode": "ac"}).json()
    assert r["converged"] and r["summary"]["iterations"] > 0
    assert r["summary"]["losses_mw"] == pytest.approx(1044, abs=2)
    assert len(r["bus"]["vm"]) == 2007 and r["diagnostics"]["history"]


def test_outage_resolves_fast(client, sess):
    sid = sess["network"]["session"]
    net = sess["network"]
    client.post(f"/api/sessions/{sid}/solve", json={"mode": "dc"})
    k = next(i for i, (kv, kind) in enumerate(zip(net["branches"]["kv"], net["branches"]["kind"])) if kv == 345 and kind == "l")
    t0 = time.perf_counter()
    r = client.post(f"/api/sessions/{sid}/edit", json={"op": "branch_status", "branch": k, "on": False}).json()
    dt = time.perf_counter() - t0
    assert dt < 1.0
    assert r["result"]["branch"]["p"][k] == 0
    assert r["state"]["branch_on"][k] == 0
    r = client.post(f"/api/sessions/{sid}/undo").json()
    assert r["state"]["branch_on"][k] == 1 and r["history"]["redo"]
    r = client.post(f"/api/sessions/{sid}/redo").json()
    assert r["state"]["branch_on"][k] == 0
    client.post(f"/api/sessions/{sid}/undo")


def test_bad_edit_is_400(client, sess):
    sid = sess["network"]["session"]
    assert client.post(f"/api/sessions/{sid}/edit", json={"op": "nope"}).status_code == 400
    assert client.post("/api/sessions/s999/solve", json={"mode": "dc"}).status_code == 404


def test_ptdf_and_lodf(client, sess):
    sid = sess["network"]["session"]
    r = client.post(f"/api/sessions/{sid}/ptdf", json={"source": {"kind": "area", "id": 6}, "sink": {"kind": "area", "id": 7}}).json()
    assert len(r["ptdf"]) == 3043 and 0 < r["max_abs"] <= 1
    assert r["limit"]["mw"] and r["limit"]["mw"] > 0
    bus_a, bus_b = sess["network"]["buses"]["id"][10], sess["network"]["buses"]["id"][1600]
    r = client.post(f"/api/sessions/{sid}/ptdf", json={"source": {"kind": "bus", "id": bus_a}, "sink": {"kind": "bus", "id": bus_b}})
    assert r.status_code == 200
    r = client.get(f"/api/sessions/{sid}/lodf/2885").json()
    assert len(r["lodf"]) == 3043 and r["lodf"][2885] == -1


def test_contingency_dc_and_ac(client, sess):
    sid = sess["network"]["session"]
    r = client.post(f"/api/sessions/{sid}/contingency", json={"ac_top_k": 10, "limit": 20}).json()
    assert r["screened"] == 3043 and r["ac_confirmed"] == 10
    assert len(r["items"]) == 20
    top = r["items"][0]
    assert top["ac"] is not None and "overloads" in top["dc"]


@pytest.mark.slow
def test_contingency_background_job(client, sess):
    """Full AC N-1 as a job: returns at once with the DC ranking, streams AC results, ends exact."""
    sid = sess["network"]["session"]
    est = client.get(f"/api/sessions/{sid}/contingency/estimate").json()
    assert est["outages"] == 3043 and est["ac"] and est["full_s"] > 0
    r = client.post(f"/api/sessions/{sid}/contingency/jobs", json={"limit": 30}).json()
    assert r["job"]["mode"] == "full" and r["job"]["total"] == r["screened"] == 3043
    assert r["job"]["state"] in ("screening", "running", "done")
    t0 = time.time()
    while r["job"]["state"] in ("screening", "running") and time.time() - t0 < 120:
        time.sleep(0.3)
        r = client.get(f"/api/sessions/{sid}/contingency/jobs/current?limit=30").json()
    assert r["job"]["state"] == "done" and r["ac_confirmed"] == 3043 and not r["job"]["stale"]
    assert len(r["items"]) == 30 and all(it["ac"] is not None for it in r["items"])
    blocking = client.post(f"/api/sessions/{sid}/contingency", json={"limit": 30}).json()
    assert [it["branch"] for it in blocking["items"]] == [it["branch"] for it in r["items"]]
    assert blocking["with_violations"] == r["with_violations"]
    assert r["with_new_violations"] == r["with_violations"]  # Texas2k's base case has no violations


def test_contingency_job_cancel_and_stale(client, sess):
    sid = sess["network"]["session"]
    client.post(f"/api/sessions/{sid}/contingency/jobs", json={"limit": 5})
    r = client.delete(f"/api/sessions/{sid}/contingency/jobs/current").json()
    t0 = time.time()
    while r["job"]["state"] in ("screening", "running") and time.time() - t0 < 60:
        time.sleep(0.2)
        r = client.get(f"/api/sessions/{sid}/contingency/jobs/current").json()
    assert r["job"]["state"] in ("cancelled", "done")
    if r["job"]["state"] == "cancelled":
        assert r["ac_confirmed"] < r["job"]["total"]
    # an edit makes the run stale (and cancels it if it is still running)
    client.post(f"/api/sessions/{sid}/edit?solve=none", json={"op": "renewables", "fraction": 0.7})
    assert client.get(f"/api/sessions/{sid}/contingency/jobs/current").json()["job"]["stale"]
    client.post(f"/api/sessions/{sid}/undo")


def test_opf(client, sess):
    sid = sess["network"]["session"]
    client.post(f"/api/sessions/{sid}/edit?solve=none", json={"op": "renewables", "fraction": 0.8})
    r = client.post(f"/api/sessions/{sid}/opf", json={}).json()
    assert r["solver_status"] == "Optimal" and r["binding"]
    # within every limit: the plain status, and nothing relaxed (one that relaxes some says so: tests/test_opf.py)
    assert r["status"] == "Optimal" and r["summary"]["relaxed_limits"] == 0 and r["summary"]["relaxed_mw"] == 0
    assert r["summary"]["lmp_max"] > r["summary"]["lmp_min"]
    assert all(b["mu"] > 0 for b in r["binding"])
    client.post(f"/api/sessions/{sid}/undo")


def test_approximation_toggles(client, sess):
    sid = sess["network"]["session"]
    a = client.get(f"/api/sessions/{sid}/approximations").json()
    assert a["settings"]["ac_method"] in ("nr", "fdxb")
    b = client.put(f"/api/sessions/{sid}/approximations", json={"ac_method": "fdxb"}).json()
    assert b["settings"]["ac_method"] == "fdxb"
    client.put(f"/api/sessions/{sid}/approximations", json={"ac_method": "nr"})
    assert client.put(f"/api/sessions/{sid}/approximations", json={"bogus": 1}).status_code == 400


def test_websocket_edit_roundtrip(client, sess):
    sid = sess["network"]["session"]
    with client.websocket_connect(f"/api/sessions/{sid}/ws", headers=UI) as ws:
        ws.send_json({"type": "ping"})
        assert recv(ws)["type"] == "pong"
        ws.send_json({"type": "edit", "op": "branch_status", "branch": 100, "on": False})
        msg = recv(ws, lambda m: m["type"] == "edited")
        assert msg["state"]["branch_on"][100] == 0
    client.post(f"/api/sessions/{sid}/undo")


def test_basemap_range(client):
    r = client.get("/tiles/basemap.pmtiles", headers={"Range": "bytes=0-99"})
    if r.status_code == 404:
        pytest.skip("no basemap archive")
    assert r.status_code == 206 and len(r.content) == 100
    assert r.content[:7] == b"PMTiles"


def test_ieee_session(client):
    r = client.post("/api/sessions", json={"case": "ieee118", "mode": "ac"}).json()
    assert r["result"]["converged"] and not r["network"]["case"]["geo"]


def test_diverged_ac_payload_has_no_arrays(client):
    """Wind at full nameplate collapses West Texas voltages with reactive limits on: the API must say so
    instead of shipping the last Newton iterate."""
    sid = client.post("/api/sessions", json={"case": "texas2k", "mode": "dc"}).json()["network"]["session"]
    r = client.post(f"/api/sessions/{sid}/edit?solve=ac", json={"op": "renewables", "fraction": 1.0}).json()
    res = r["result"]
    assert res["converged"] is False
    assert res["branch"] is None and res["bus"] is None
    assert res["diagnostics"]["message"]
    # DC still solves the same state
    dc = client.post(f"/api/sessions/{sid}/solve", json={"mode": "dc"}).json()
    assert dc["converged"] and dc["summary"]["max_loading"] > 100


def test_unrated_case_reports_no_loading(client):
    r = client.post("/api/sessions", json={"case": "ieee300", "mode": "dc"}).json()
    assert r["result"]["summary"]["max_loading"] is None
    assert r["result"]["summary"]["max_loading_branch"] == -1


def test_zone_transfer_and_glyph_fallback(client):
    sid = client.post("/api/sessions", json={"case": "ieee118", "mode": "dc"}).json()["network"]["session"]
    r = client.post(f"/api/sessions/{sid}/ptdf", json={"source": {"kind": "zone", "id": 1}, "sink": {"kind": "bus", "id": 69}})
    assert r.status_code == 200
    assert client.get("/fonts/th-med/0-255.pbf").status_code == 200
    miss = client.get("/fonts/th-med/40960-41215.pbf")
    assert miss.status_code == 200 and miss.content == b""
    assert client.get("/fonts/..%2Fsecret/0-255.pbf").status_code == 404


def test_post_outage_flows_radial_and_restore(client):
    """Outaging the slack's step-up moves its whole output elsewhere (the old LODF overlay missed it)."""
    sid = client.post("/api/sessions", json={"case": "texas2k", "mode": "dc"}).json()["network"]["session"]
    base = client.post(f"/api/sessions/{sid}/solve", json={"mode": "dc"}).json()["branch"]["p"]
    po = client.get(f"/api/sessions/{sid}/post-outage/0").json()
    assert po["radial"] and po["p"][0] == 0
    assert max(abs(a - b) for a, b in zip(po["p"], base)) > 500
    client.post(f"/api/sessions/{sid}/edit", json={"op": "branch_status", "branch": 5, "on": False})
    client.post(f"/api/sessions/{sid}/edit", json={"op": "gen_p", "gen": 3, "mw": 100})
    r = client.post(f"/api/sessions/{sid}/edit", json={"op": "restore_branches"}).json()
    assert r["state"]["branch_on"][5] == 1 and r["state"]["pg"][3] == 100  # dispatch kept
    assert r["edit"].startswith("Restore 1 branch")


def test_infeasible_opf_is_409(client):
    sid = client.post("/api/sessions", json={"case": "ieee118", "mode": "dc"}).json()["network"]["session"]
    client.post(f"/api/sessions/{sid}/edit?solve=none", json={"op": "load_scale", "area": 1, "factor": 3.0})
    r = client.post(f"/api/sessions/{sid}/opf", json={})
    assert r.status_code == 409 and "feasible" in r.json()["detail"]


def test_scopf_blocking_job_flows_and_schema(client):
    sid = client.post("/api/sessions", json={"case": "texas2k", "mode": "dc"}).json()["network"]["session"]
    body = {"monitor_min_kv": 345, "reserves": "fixed", "limit": 5}
    r = client.post(f"/api/sessions/{sid}/scopf", json=body).json()
    assert r["mode"] == "opf" and r["kind"] == "scopf" and len(r["bus"]["lmp"]) == 2007
    sc = r["scopf"]
    assert sc["certified"] and sc["binding_pairs"] >= 3 and len(sc["pairs"]) <= 5
    assert r["binding"] and r["binding"][0]["mu"] > 0  # the map's per-branch shadow prices
    assert set(sc["reserves"]["mcpc"]) == {"REGUP", "REGDN", "RRS", "ECRS", "NSPIN"}
    client.post(f"/api/sessions/{sid}/scopf/jobs", json=body)
    for _ in range(200):
        j = client.get(f"/api/sessions/{sid}/scopf/jobs/current?limit=5").json()
        if j["job"]["state"] != "running":
            break
        time.sleep(0.05)
    assert j["job"]["state"] == "done" and j["job"]["iterations"]
    assert j["result"]["scopf"]["inputs_hash"] == sc["inputs_hash"]  # deterministic
    pair = sc["pairs"][0]
    f = client.get(f"/api/sessions/{sid}/scopf/flows/{pair['contingency_id']}").json()
    assert f["p"][pair["outaged_branches"][0]] == 0.0
    assert abs(abs(f["p"][pair["branch"]]) - pair["limit"]) < 0.2  # the monitored element sits at its limit
    assert client.post(f"/api/sessions/{sid}/scopf", json={"contingencies": "imported"}).status_code == 400
    assert "reserves" in client.get("/api/scopf/schema").json()["properties"]


def _raw_edit(client, sid, body, solve="none"):
    """An edit body as any API client may send it: NaN is valid in Python's JSON, so it reaches the server."""
    import json

    return client.post(f"/api/sessions/{sid}/edit?solve={solve}", content=json.dumps(body),
                       headers={"content-type": "application/json"})


BAD_EDITS = [
    {"op": "gen_p", "gen": 3, "mw": float("nan")},
    {"op": "load_scale", "area": 1, "factor": float("nan")},
    {"op": "gen_v", "gen": 3, "pu": float("inf")},
    {"op": "gen_p", "gen": 3, "mw": [1, 2]},
    {"op": "load_scale", "area": 1, "factor": None},
    {"op": "transfer", "source": "x", "sink": "y", "mw": 10},
    {"op": "gen_p", "gen": 3, "mw": 10, "bogus": 1},
    {"op": "renewables", "fraction": 1.5},
    {"op": "branch_status", "branch": 5, "on": "maybe"},
]


@pytest.mark.parametrize("body", BAD_EDITS, ids=lambda b: f"{b['op']}-{sorted(b)[-1]}")
def test_rest_edits_are_validated_like_the_cli(client, body):
    """REST edits go through the CLI's validator (`agent/target.parse_edit`): a bad one is a 400 that changes nothing,
    never a 200 that the snapshot hand-off then refuses, nor a 500."""
    sid = client.post("/api/sessions", json={"case": "ieee118"}).json()["network"]["session"]
    r = _raw_edit(client, sid, body)
    assert r.status_code == 400, (r.status_code, r.text)
    assert client.get(f"/api/sessions/{sid}/state").json()["history"]["undo"] == []


def test_rest_edits_are_stored_normalised_so_the_snapshot_matches_the_session(client):
    """`on: "false"` is read as false (not as a true string), stored as false, and the snapshot of the session sees the
    same open branch as the session."""
    sid = client.post("/api/sessions", json={"case": "ieee118"}).json()["network"]["session"]
    r = _raw_edit(client, sid, {"op": "branch_status", "branch": 5, "on": "false"}, solve="dc")
    assert r.status_code == 200, r.text
    assert r.json()["state"]["branch_on"][5] == 0
    assert r.json()["history"]["undo"][-1]["op"]["on"] is False
    snap = client.post(f"/api/sessions/{sid}/snapshot", json={})
    assert snap.status_code == 200, snap.text
    s2 = client.post("/api/sessions", json={"snapshot": snap.json()["snapshot"], "mode": "dc"}).json()
    assert s2["state"]["branch_on"][5] == 0 and s2["result"]["branch"]["p"][5] == r.json()["result"]["branch"]["p"][5]


def test_websocket_edits_are_validated_like_the_cli(client):
    sid = client.post("/api/sessions", json={"case": "ieee118"}).json()["network"]["session"]
    with client.websocket_connect(f"/api/sessions/{sid}/ws", headers=UI) as ws:
        ws.send_json({"type": "edit", "op": "gen_p", "gen": 3, "mw": 10, "bogus": 1})
        m = recv(ws, lambda m: m["type"] in ("error", "edited"))
        assert m["type"] == "error" and "bogus" in m["message"], m
        ws.send_json({"type": "edit", "op": "load_scale", "area": 1, "factor": None})
        m = recv(ws, lambda m: m["type"] in ("error", "edited"))
        assert m["type"] == "error", m
    assert client.get(f"/api/sessions/{sid}/state").json()["history"]["undo"] == []


@pytest.mark.parametrize("body", [{"ac_warm_start": "false"}, {"n1_ac_top_k": "abc"}, {"n1_ac_top_k": -5},
                                  {"as_dict": 1}, {"ac_method": "foo"}, {"opf_backend": "cplex"},
                                  {"ptdf_threshold": float("nan")}, {"ac_controls": 1}, {"ac_method": None}])
def test_approximation_settings_are_typed(client, body):
    """Each setting takes only its own type and values: no string read as a boolean, no unknown method that silently
    falls back to Newton, no 500. A refused body changes nothing."""
    import json

    sid = client.post("/api/sessions", json={"case": "ieee118"}).json()["network"]["session"]
    before = client.get(f"/api/sessions/{sid}/approximations").json()["settings"]
    r = client.put(f"/api/sessions/{sid}/approximations", content=json.dumps(body),
                   headers={"content-type": "application/json"})
    assert r.status_code == 400, (r.status_code, r.text)
    assert client.get(f"/api/sessions/{sid}/approximations").json()["settings"] == before


def test_approximation_update_covers_every_setting():
    from dataclasses import fields

    from chatlmp import approx

    assert set(approx.ApproxUpdate.model_fields) == {f.name for f in fields(approx.ApproxSettings)} | {"engine"}


def test_post_outage_uses_the_ac_base_only_for_the_state_it_solved(client):
    """After an edit that was not re-solved in AC (`?solve=none`, or an AC solve that diverged), the last AC solution
    describes another state: post-outage flows start from the current state's DC flows instead, and say so."""
    sid = client.post("/api/sessions", json={"case": "ieee118", "mode": "ac"}).json()["network"]["session"]
    a = client.get(f"/api/sessions/{sid}/post-outage/10").json()
    assert a["base"] == "ac"
    assert client.post(f"/api/sessions/{sid}/edit?solve=none", json={"op": "branch_status", "branch": 5, "on": False}).status_code == 200
    b = client.get(f"/api/sessions/{sid}/post-outage/10").json()
    assert b["base"] == "dc" and b["p"][5] == 0.0, b["p"][5]


def test_eviction_closes_the_least_recently_used_session_and_cancels_its_jobs(monkeypatch):
    """The store keeps the most recently used sessions; the one it lets go is closed: its background jobs stop and
    its sockets are told."""
    from chatlmp import session as S

    store = S.SessionStore()
    monkeypatch.setattr(S.SessionStore, "MAX_SESSIONS", 2)
    told: list = []
    store.on_close = lambda s: told.append(s.id)
    a, b = store.create("ieee118"), store.create("ieee118")
    def work(j):
        while not j.cancelled():
            time.sleep(0.01)

    job = b.start_task("atc", work)
    store.get(a.id)  # a is used again, so b is the least recently used
    c = store.create("ieee118")
    assert set(store.sessions) == {a.id, c.id} and told == [b.id]
    for _ in range(200):
        if job.state != "running":
            break
        time.sleep(0.01)
    assert job.state == "cancelled"


def test_a_session_drops_its_background_jobs_on_request(client):
    """The UI leaves a session behind on every case switch: `DELETE …/jobs` stops what it was running."""
    sid = client.post("/api/sessions", json={"case": "ieee118"}).json()["network"]["session"]
    assert client.post(f"/api/sessions/{sid}/contingency/jobs", json={}).status_code == 200
    r = client.delete(f"/api/sessions/{sid}/jobs")
    assert r.status_code == 200 and set(r.json()["cancelled"]) <= {"contingency"}, r.text
    for _ in range(500):  # a cancel is cooperative: the job stops at its next check
        j = client.get(f"/api/sessions/{sid}/contingency/jobs/current").json()["job"]
        if j["state"] not in ("pending", "screening", "running"):
            break
        time.sleep(0.01)
    assert j["state"] == ("cancelled" if r.json()["cancelled"] else "done"), (j, r.json())
    gone = client.delete("/api/sessions/no-such-session/jobs")  # closed or evicted: nothing to stop, not an error
    assert gone.status_code == 200 and gone.json() == {"cancelled": [], "session": None}


def test_scopf_job_iterations_reach_the_listener_set_before_it_starts():
    """Every constraint-generation iteration reaches the listener: it is set before the job's thread starts, so the
    first iterations cannot slip past it."""
    from chatlmp.session import Session

    s = Session("texas2k")
    seen: list = []
    job = s.start_scopf(None, on_iteration=seen.append)
    for _ in range(2000):
        if job.state != "running":
            break
        time.sleep(0.01)
    assert job.state == "done" and len(job.iterations) >= 1 and len(seen) == len(job.iterations)


def test_scopf_job_progress_is_broadcast(client):
    sid = client.post("/api/sessions", json={"case": "texas2k", "mode": "dc"}).json()["network"]["session"]
    with client.websocket_connect(f"/api/sessions/{sid}/ws", headers=UI) as ws:
        client.post(f"/api/sessions/{sid}/scopf/jobs", json={"monitor_min_kv": 345, "limit": 5})
        progress = []
        while True:
            m = recv(ws, seconds=180)  # the job's end comes even when no progress does
            if m["type"] == "progress" and m["tool"] == "scopf":
                progress.append(m["iteration"])
            if m["type"] == "scopf" and m["state"] != "running":
                break
    j = client.get(f"/api/sessions/{sid}/scopf/jobs/current").json()["job"]
    assert progress and len(progress) == len(j["iterations"]), (progress, j["iterations"])


def test_a_session_opens_with_edits_replayed(client):
    """`POST /api/sessions {case, edits}`: the UI reopens a session the server lost (a restart, an eviction) from its
    history's ops, which name elements by case row as the CLI does; each edit lands in the undo history."""
    sid = client.post("/api/sessions", json={"case": "ieee118"}).json()["network"]["session"]
    client.post(f"/api/sessions/{sid}/edit?solve=none", json={"op": "branch_status", "branch": 5, "on": False})
    client.post(f"/api/sessions/{sid}/edit?solve=none", json={"op": "gen_p", "gen": 3, "mw": 50})
    ops = [h["op"] for h in client.get(f"/api/sessions/{sid}/state").json()["history"]["undo"]]
    r = client.post("/api/sessions", json={"case": "ieee118", "edits": ops})
    assert r.status_code == 200, r.text
    assert r.json()["state"]["branch_on"][5] == 0 and r.json()["state"]["pg"][3] == 50
    assert [h["op"] for h in r.json()["history"]["undo"]] == ops
    bad = client.post("/api/sessions", json={"case": "ieee118", "edits": [{"op": "gen_p", "gen": 3, "mw": "x"}]})
    assert bad.status_code == 400, bad.text


def test_hot_routes_skip_fastapis_encoder(client, monkeypatch):
    """The session routes hand their payloads straight to orjson (`FastJSON`): FastAPI's `jsonable_encoder` walks every
    value of a plain dict first, which holds the event loop for a noticeable time on a large case's network."""
    import fastapi.routing

    calls: list = []
    real = fastapi.routing.jsonable_encoder
    monkeypatch.setattr(fastapi.routing, "jsonable_encoder", lambda *a, **k: calls.append(1) or real(*a, **k))
    sid = client.post("/api/sessions", json={"case": "ieee118"}).json()["network"]["session"]
    client.post(f"/api/sessions/{sid}/edit", json={"op": "branch_status", "branch": 5, "on": False})
    client.post(f"/api/sessions/{sid}/undo")
    client.post(f"/api/sessions/{sid}/redo")
    client.post(f"/api/sessions/{sid}/solve", json={"mode": "ac"})
    client.get(f"/api/sessions/{sid}/network")
    client.get(f"/api/sessions/{sid}/state")
    client.get(f"/api/sessions/{sid}/post-outage/10")
    assert not calls, f"{len(calls)} responses went through jsonable_encoder"


def test_fastjson_writes_what_the_encoder_path_wrote(client):
    """Skipping the encoder changes no byte: NaN and ∞ are null either way, numpy values are numbers."""
    from fastapi.encoders import jsonable_encoder

    from chatlmp.api.app import store
    from chatlmp.api.serialize import FastJSON, network_payload, result_payload, state_payload

    for case in ("ieee118", "texas2k"):
        sid = client.post("/api/sessions", json={"case": case, "mode": "ac"}).json()["network"]["session"]
        s = store.get(sid)
        for payload in (network_payload(s), state_payload(s), result_payload(s, s.solve("ac"))):
            assert FastJSON(payload).body == FastJSON(jsonable_encoder(payload)).body


def test_every_edit_undo_and_redo_is_pushed_to_the_sockets(client):
    """`{"type": "edit"}` reaches a session's sockets after an edit, undo or redo from any client: REST or a socket."""
    sid = client.post("/api/sessions", json={"case": "ieee118"}).json()["network"]["session"]

    def next_edit(ws):
        return recv(ws, lambda m: m["type"] == "edit")

    with client.websocket_connect(f"/api/sessions/{sid}/ws", headers=UI) as ws:
        client.post(f"/api/sessions/{sid}/edit?solve=none", json={"op": "branch_status", "branch": 5, "on": False})
        assert next_edit(ws)["label"].startswith("Open")
        client.post(f"/api/sessions/{sid}/undo?solve=none")
        assert next_edit(ws)["version"] == 2
        client.post(f"/api/sessions/{sid}/redo?solve=none")
        assert next_edit(ws)["version"] == 3
        ws.send_json({"type": "edit", "op": "gen_p", "gen": 3, "mw": 40})
        assert next_edit(ws)["label"].startswith("Gen")


def test_a_session_in_use_over_its_websocket_is_not_evicted(client):
    """Socket messages count as use: a session edited over its WebSocket while twelve newer sessions open stays open
    (the store closes the least recently used one, never one in use)."""
    sid = client.post("/api/sessions", json={"case": "ieee118"}).json()["network"]["session"]
    with client.websocket_connect(f"/api/sessions/{sid}/ws", headers=UI) as ws:
        for k in range(12):
            client.post("/api/sessions", json={"case": "ieee118"})
            ws.send_json({"type": "edit", "op": "gen_p", "gen": 3, "mw": 40 + k})
            assert recv(ws, lambda m: m["type"] in ("edited", "error", "closed"))["type"] == "edited"
    assert client.get(f"/api/sessions/{sid}/state").status_code == 200
