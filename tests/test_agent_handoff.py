"""UI ⇄ agent hand-off: a UI session saved as an agent snapshot, and a snapshot opened as a UI session."""
import pytest
from fastapi.testclient import TestClient

from chatlmp import brand
from chatlmp.agent import ops, target
from chatlmp.api.app import app
from chatlmp.api.deps import store


@pytest.fixture(scope="module")
def client(texas):
    with TestClient(app, base_url="http://127.0.0.1") as c:
        yield c


@pytest.fixture(scope="module")
def handed(client):
    """A Texas2k UI session with a 345 kV line opened and West load scaled, saved as a snapshot."""
    s = client.post("/api/sessions", json={"case": "texas2k"}).json()
    sid, br = s["network"]["session"], s["network"]["branches"]
    k = next(i for i, (kv, kind) in enumerate(zip(br["kv"], br["kind"])) if kv == 345 and kind == "l")
    assert client.post(f"/api/sessions/{sid}/edit?solve=none", json={"op": "branch_status", "branch": k, "on": False}).status_code == 200
    assert client.post(f"/api/sessions/{sid}/edit?solve=none", json={"op": "load_scale", "area": 7, "factor": 1.05}).status_code == 200
    r = client.post(f"/api/sessions/{sid}/snapshot", json={"label": "west +5%"})
    assert r.status_code == 200, r.text
    return {"sid": sid, "branch": k, "snap": r.json()}


def test_snapshot_of_a_ui_session(handed):
    doc = handed["snap"]
    edits = [{"op": "branch_status", "branch": handed["branch"], "on": False},
             {"op": "load_scale", "area": 7, "factor": 1.05}]
    assert doc["case"] == "texas2k" and doc["edits"] == edits and doc["label"] == "west +5%"
    # the agent side computes the same content address for the same case and edits
    assert doc["snapshot"] == target.resolve({"case": "texas2k", "edits": edits}).snapshot_id
    assert doc["ui"].endswith(f"/?snapshot={doc['snapshot']}")
    assert doc["cli"] == f"{brand.COMMAND} opf --snapshot {doc['snapshot']}"


def test_snapshot_opens_as_a_session_with_its_edits_undoable(client, handed):
    snap = handed["snap"]["snapshot"]
    r = client.post("/api/sessions", json={"snapshot": snap, "case": "ieee118"})  # case is ignored
    assert r.status_code == 200, r.text
    p = r.json()
    assert p["network"]["case"]["id"] == "texas2k"
    assert [h["op"]["op"] for h in p["history"]["undo"]] == ["branch_status", "load_scale"]
    a, b = store.get(handed["sid"]).state, store.get(p["network"]["session"]).state
    assert (a.branch_on == b.branch_on).all() and a.area_scale == b.area_scale and (a.pg == b.pg).all()
    new = p["network"]["session"]
    client.post(f"/api/sessions/{new}/undo?solve=none")
    u = client.post(f"/api/sessions/{new}/undo?solve=none").json()
    assert u["state"]["branch_on"][handed["branch"]] == 1
    assert not u["history"]["undo"] and len(u["history"]["redo"]) == 2


def test_sessions_list_newest_first(client, handed):
    snap = handed["snap"]["snapshot"]
    new = client.post("/api/sessions", json={"snapshot": snap}).json()["network"]["session"]
    rows = client.get("/api/sessions").json()["sessions"]
    ids = [r["id"] for r in rows]
    assert ids[0] == new and handed["sid"] in ids
    assert ids.index(new) < ids.index(handed["sid"])
    first = rows[0]
    assert first["case"] == "texas2k" and first["edits"] == 2 and first["title"]
    assert [r["updated"] for r in rows] == sorted((r["updated"] for r in rows), reverse=True)
    # an edit makes a session the most recently used again
    client.post(f"/api/sessions/{handed['sid']}/edit?solve=none", json={"op": "gen_p", "gen": 0, "mw": 10})
    assert client.get("/api/sessions").json()["sessions"][0]["id"] == handed["sid"]
    client.post(f"/api/sessions/{handed['sid']}/undo?solve=none")


def test_unknown_snapshot_is_404(client):
    r = client.post("/api/sessions", json={"snapshot": "000000000000"})
    assert r.status_code == 404 and "no snapshot" in r.json()["detail"]
    assert client.post("/api/sessions/s99999/snapshot").status_code == 404


def test_snapshot_from_another_build_is_409(client, handed):
    doc = target.store.load_snapshot(handed["snap"]["snapshot"])
    stale = {**doc, "id": "0123456789ab", "case_fp": "ffffffffffff"}
    target.store.save_snapshot(stale)
    r = client.post("/api/sessions", json={"snapshot": "0123456789ab"})
    assert r.status_code == 409 and "another build" in r.json()["detail"]


def test_history_past_the_undo_limit_still_hands_over(client):
    """Undo reaches back HISTORY_LIMIT edits, but the edit log keeps every op, so the hand-off is the whole session."""
    from chatlmp.session import HISTORY_LIMIT

    sid = client.post("/api/sessions", json={"case": "texas2k"}).json()["network"]["session"]
    assert client.post(f"/api/sessions/{sid}/snapshot").status_code == 200  # no body, no edits: the case itself
    s = store.get(sid)
    for k in range(HISTORY_LIMIT + 1):
        s.apply({"op": "gen_p", "gen": k % 7, "mw": 10.0 + k})
    assert len(s.history) == HISTORY_LIMIT
    r = client.post(f"/api/sessions/{sid}/snapshot", json={})
    assert r.status_code == 200 and len(r.json()["edits"]) == HISTORY_LIMIT + 1


def test_agent_runs_the_ui_session(client, handed):
    """The agent's DC on the snapshot is the UI's DC on the live session."""
    snap = handed["snap"]["snapshot"]
    agent = ops.run_op("dc", {"snapshot": snap})
    ui = client.post(f"/api/sessions/{handed['sid']}/solve", json={"mode": "dc"}).json()
    assert agent["summary"]["max_loading"] == ui["summary"]["max_loading"]
    assert agent["summary"]["load_mw"] == ui["summary"]["load_mw"]
    assert agent["provenance"]["snapshot"] == snap


@pytest.mark.parametrize("status,code", [(400, "invalid_input"), (404, "not_found")])
def test_snapshot_pull_passes_the_apis_refusal_through(status, code):
    """The API answered (a market-case session has no network to snapshot): that is the API's own refusal, not
    "could not reach the API … start it"."""
    import json
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    from chatlmp.agent.errors import AgentError

    class H(BaseHTTPRequestHandler):
        def _send(self, n, body):
            data = json.dumps(body).encode()
            self.send_response(n)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            self._send(200, {"sessions": [{"id": "s3", "case": "market"}]})

        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            self._send(status, {"detail": "session s3 is a market case: it has no network to snapshot"})

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        with pytest.raises(AgentError) as e:
            ops.run_op("snapshot.pull", {"api": f"http://127.0.0.1:{srv.server_port}"})
    finally:
        srv.shutdown()
    assert e.value.code == code and "no network to snapshot" in e.value.message and "could not reach" not in e.value.message
