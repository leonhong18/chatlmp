"""API shell: the session socket's refusals and bad frames, cost files that parse to nothing, and 404 texts."""
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from chatlmp.api.app import app

UI = {"host": "127.0.0.1:5180", "origin": "http://127.0.0.1:5180"}  # what the UI sends through Vite's proxy


def recv(ws, seconds: float = 30) -> dict:
    """The next socket message within `seconds`, so a socket the server dropped fails the test instead of hanging it
    (the test client's own receive has no timeout). A close raises `WebSocketDisconnect` with its code."""
    import json

    import anyio

    async def within():
        with anyio.fail_after(seconds):
            return await ws._send_rx.receive()

    try:
        msg = ws.portal.call(within)
    except TimeoutError:
        raise AssertionError(f"no socket message within {seconds} s") from None
    if msg["type"] == "websocket.close":
        raise WebSocketDisconnect(msg.get("code", 1000))
    return json.loads(msg["text"])


@pytest.fixture(scope="module")
def client():
    with TestClient(app, base_url="http://127.0.0.1", raise_server_exceptions=False) as c:
        yield c


@pytest.fixture
def sid(client):
    r = client.post("/api/sessions", json={"case": "ieee118", "mode": "dc"})
    assert r.status_code == 200, r.text
    sid = r.json()["network"]["session"]
    return sid


# ---- the session socket ------------------------------------------------------------------------------------------
def test_a_socket_to_an_unknown_session_closes_with_4404():
    """Not an HTTP 403 (a close before accept), which a browser reports as 1006 like a guard refusal: the UI's
    lost-session recovery runs on 4404 only. The test client reports a close before accept as that close's code too,
    so the handshake itself must complete: only a close after accept reaches a browser as 4404."""
    with TestClient(app, base_url="http://127.0.0.1") as c:
        with c.websocket_connect("/api/sessions/s-nope/ws", headers=UI) as ws:  # raises here if refused pre-accept
            with pytest.raises(WebSocketDisconnect) as e:
                recv(ws)
        assert e.value.code == 4404


@pytest.mark.cases("ieee118")
@pytest.mark.parametrize("frame", ["not json", "[1, 2, 3]", "42", '"edit"', "null"])
def test_a_malformed_frame_gets_an_error_and_the_socket_stays_open(client, sid, frame):
    with client.websocket_connect(f"/api/sessions/{sid}/ws", headers=UI) as ws:
        ws.send_text(frame)
        msg = recv(ws)
        assert msg["type"] == "error" and "JSON object" in msg["message"], msg
        ws.send_json({"type": "ping"})
        assert recv(ws)["type"] == "pong"


@pytest.mark.cases("ieee118")
@pytest.mark.parametrize("frame", [{"type": "bogus"}, {"op": "branch_status"}])
def test_an_unknown_frame_type_gets_an_error(client, sid, frame):
    with client.websocket_connect(f"/api/sessions/{sid}/ws", headers=UI) as ws:
        ws.send_json(frame)
        msg = recv(ws)
        assert msg["type"] == "error" and "edit, solve or ping" in msg["message"], msg
        ws.send_json({"type": "ping"})
        assert recv(ws)["type"] == "pong"
    assert client.get(f"/api/sessions/{sid}/state").json()["history"]["undo"] == []


# ---- cost files ---------------------------------------------------------------------------------------------------
@pytest.mark.cases("ieee118")
@pytest.mark.parametrize("name,body", [("x.bin", b"\x00\x01\x02"), ("empty.csv", b""),
                                       ("costs.csv", b"bus,id,cost\n99999,1,10\n99998,1,12\n")])
def test_a_cost_file_that_parses_to_no_generator_cost_is_refused(client, sid, name, body):
    before = client.get(f"/api/sessions/{sid}/state").json()
    r = client.put(f"/api/sessions/{sid}/costs/{name}", content=body)
    assert r.status_code == 422, r.text
    detail = r.json()["detail"]
    assert detail.startswith(f"{name} could not be read as generator costs: no generator cost"), detail
    if name == "costs.csv":  # the reader's own warnings say why
        assert "matches no generator" in detail and "line 2" in detail, detail
    after = client.get(f"/api/sessions/{sid}/state").json()
    assert after["state"]["cost_model"] == before["state"]["cost_model"] != "uploaded"
    assert after["history"]["undo"] == before["history"]["undo"]


@pytest.mark.cases("ieee118")
def test_a_cost_file_that_matches_a_generator_still_loads(client, sid):
    r = client.put(f"/api/sessions/{sid}/costs/costs.csv", content=b"gen,cost\n1,25\n")
    assert r.status_code == 200, r.text
    assert r.json()["cost_model"] == "uploaded" and r.json()["report"]["counts"]["generator costs"] == 1


# ---- 404 texts ----------------------------------------------------------------------------------------------------
def test_an_unknown_case_404_is_plain_text_and_points_at_the_case_list(client):
    r = client.post("/api/sessions", json={"case": "nope"})
    assert r.status_code == 404
    assert r.json()["detail"] == "unknown case 'nope' (GET /api/cases)"


def test_upload_404s_are_plain_text(client):
    missing = "zzzzzzzzzz"  # a well-formed id no upload has
    cases = [("get", f"/api/uploads/{missing}", f"no upload '{missing}'"),
             ("delete", f"/api/uploads/{missing}", f"no upload '{missing}'"),
             ("post", f"/api/uploads/{missing}/import", f"no upload '{missing}'"),
             ("put", f"/api/uploads/{missing}/files/a.m", f"no upload '{missing}'"),
             ("delete", f"/api/uploads/{missing}/files/a.m", f"no upload '{missing}'"),
             ("get", "/api/uploads/BAD-ID", "bad upload id 'BAD-ID'")]
    for method, url, detail in cases:
        kw = {"content": b"x"} if method == "put" else {}
        r = getattr(client, method)(url, **kw)
        assert (r.status_code, r.json()["detail"]) == (404, detail), (method, url, r.text)


def test_a_missing_file_in_an_upload_is_named_plainly(client):
    uid = client.post("/api/uploads", json={"title": "t"}).json()["id"]
    try:
        r = client.delete(f"/api/uploads/{uid}/files/a.m")
        assert (r.status_code, r.json()["detail"]) == (404, f"no file 'a.m' in upload '{uid}'")
    finally:
        client.delete(f"/api/uploads/{uid}")
