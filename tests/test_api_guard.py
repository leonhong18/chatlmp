"""The local API's guard (docs/security.md): a foreign Host is refused everywhere, a foreign Origin on every
state-changing route and WebSocket handshake; the UI, the CLI and scripts (no browser headers) still pass."""
import re

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from chatlmp.api import guard
from chatlmp.api.app import app
from chatlmp.session import new_id

UI = {"host": "127.0.0.1:5180", "origin": "http://127.0.0.1:5180"}  # the UI through Vite's proxy
EVIL_ORIGIN = {"origin": "https://evil.example"}
EVIL_HOST = {"host": "rebind.evil.example:8770"}  # a DNS-rebound page names its own host
FOREIGN = [
    EVIL_ORIGIN,
    {"origin": "null"},  # a sandboxed frame or a file:// page
    {"origin": "http://127.0.0.1:9999"},  # another local server's page
    {"origin": "http://127.0.0.1.evil.example:5180"},
    {"origin": "https://127.0.0.1:5180"},  # not the UI's scheme
    {"sec-fetch-site": "cross-site"},
    {"sec-fetch-site": "same-site"},  # another port on 127.0.0.1
]


@pytest.fixture(scope="module")
def client():
    with TestClient(app, base_url="http://127.0.0.1") as c:
        yield c


def _routes(changing: bool):
    """(method, path) of every API route (from the OpenAPI schema, which lists the included routers' routes), path
    parameters filled with a placeholder: the guard answers before a handler runs, so a refused request never reaches
    one."""
    for path, ops in app.openapi()["paths"].items():
        for m in sorted(ops):
            if (m.upper() not in guard.SAFE_METHODS or path in guard.WORKING_GETS) == changing:
                yield m.upper(), re.sub(r"\{[^}]+\}", "x", path)


def test_every_state_changing_route_refuses_a_foreign_origin(client):
    routes = list(_routes(changing=True))
    assert {"POST", "PUT", "DELETE"} <= {m for m, _ in routes} and len(routes) > 30
    # every guarded GET the loaded plug-ins declare (Plugin.guarded_gets: GETs that start work) is checked like a state
    # change, and no other GET is (a plug-in's own suite checks its own)
    assert {p for m, p in routes if m == "GET"} == set(guard.working_gets())
    for m, path in routes:
        for h in FOREIGN:
            r = client.request(m, path, headers=h)
            assert r.status_code == 403, (m, path, h, r.status_code)
            assert "CHATLMP_ALLOWED_ORIGINS" in r.json()["detail"]
    # the built frontend's mount and any unknown path are guarded too
    assert client.post("/", headers=EVIL_ORIGIN).status_code == 403
    assert client.post("/no/such/route", headers=EVIL_ORIGIN).status_code == 403


def test_every_route_refuses_a_foreign_host(client):
    for changing in (True, False):
        for m, path in _routes(changing):
            r = client.request(m, path, headers=EVIL_HOST)
            assert r.status_code == 400, (m, path, r.status_code)
            assert m == "HEAD" or "not allowed" in r.json()["detail"]
    assert client.get("/", headers=EVIL_HOST).status_code == 400
    assert client.get("/api/uploads", headers={"host": "testserver"}).status_code == 400


def test_a_repeated_host_or_origin_is_refused():
    def scope(*pairs, method="GET"):  # raw ASGI headers: TestClient's client merges a repeated one
        return {"type": "http", "method": method, "path": "/api/health", "scheme": "http",
                "headers": [(k.encode(), v.encode()) for k, v in pairs]}

    for order in (("rebind.evil.example:8770", "127.0.0.1:8770"), ("127.0.0.1:8770", "rebind.evil.example:8770")):
        assert guard.check(scope(("host", order[0]), ("host", order[1])))[0] == 400
    two_origins = scope(("host", "127.0.0.1:8770"), ("origin", "https://evil.example"),
                        ("origin", "http://127.0.0.1:5180"), method="POST")
    assert guard.check(two_origins)[0] == 400
    assert guard.check(scope(("host", "127.0.0.1:8770"), ("origin", "http://127.0.0.1:5180"), method="POST")) is None


@pytest.mark.cases("texas2k", "ieee118")
def test_the_websocket_refuses_a_foreign_origin_or_host(client):
    sid = client.post("/api/sessions", json={"case": "ieee118", "mode": "dc"}).json()["network"]["session"]
    for h in FOREIGN + [EVIL_HOST, {**UI, **EVIL_HOST}]:
        with pytest.raises(WebSocketDisconnect) as e:
            with client.websocket_connect(f"/api/sessions/{sid}/ws", headers={"host": "127.0.0.1:8770", **h}):
                pass
        assert e.value.code == 1008, h
    # nothing reached the session
    assert client.get(f"/api/sessions/{sid}/state").json()["history"]["undo"] == []
    # the UI (through the proxy), the API's own page, localhost, and a client sending no Origin all connect
    for h in (UI, {"host": "127.0.0.1:8770", "origin": "http://127.0.0.1:8770"},
              {"host": "localhost:5180", "origin": "http://localhost:5180"}, {"host": "127.0.0.1:8770"}):
        with client.websocket_connect(f"/api/sessions/{sid}/ws", headers=h) as ws:
            ws.send_json({"type": "ping"})
            assert ws.receive_json()["type"] == "pong"


def test_allowed_clients_pass(client):
    # the UI through the proxy, the API's own page on another port (the production build), and no browser headers
    for h in (UI, {"host": "127.0.0.1:9123", "origin": "http://127.0.0.1:9123"},
              {"host": "[::1]:8770", "origin": "http://[::1]:8770"}, {"sec-fetch-site": "same-origin"},
              {"sec-fetch-site": "none"}, {}):
        r = client.put("/api/sessions/no-such/approximations", json={}, headers=h)
        assert r.status_code == 404, (h, r.status_code)  # past the guard, to the handler
    # reads stay open to any origin (a foreign page cannot read the answer: no CORS headers)
    r = client.get("/api/cases", headers=EVIL_ORIGIN)
    assert r.status_code == 200 and "access-control-allow-origin" not in r.headers


def test_extra_origins_come_from_the_environment(client, monkeypatch):
    h = {"host": "studio.lan:8080", "origin": "http://studio.lan:8080"}
    assert client.post("/api/sessions/x/undo", headers=h).status_code == 400
    monkeypatch.setenv("CHATLMP_ALLOWED_ORIGINS", "http://studio.lan:8080, https://other.example")
    assert client.post("/api/sessions/x/undo", headers=h).status_code == 404  # its host and origin are allowed
    assert client.post("/api/sessions/x/undo", headers={**h, "origin": "http://studio.lan:9090"}).status_code == 403
    assert client.post("/api/sessions/x/undo", headers={**UI, "origin": "https://other.example"}).status_code == 404


def test_configured_ports_set_the_ui_origin(client, monkeypatch):
    h = {"host": "127.0.0.1:8770", "origin": "http://127.0.0.1:5999"}  # a UI on another port, proxying the API
    assert client.post("/api/sessions/x/undo", headers=h).status_code == 403
    monkeypatch.setenv("CHATLMP_UI_PORT", "5999")
    assert client.post("/api/sessions/x/undo", headers=h).status_code == 404


@pytest.mark.cases("texas2k", "ieee118")
def test_session_ids_are_random(client):
    ids = {new_id() for _ in range(1000)}
    assert len(ids) == 1000 and all(re.fullmatch(r"s-[A-Za-z0-9_-]{22}", i) for i in ids)
    a, b = (client.post("/api/sessions", json={"case": "ieee118"}).json()["network"]["session"] for _ in range(2))
    assert a != b and re.fullmatch(r"s-[A-Za-z0-9_-]{22}", a)
    assert any(s["id"] == a for s in client.get("/api/sessions").json()["sessions"])
