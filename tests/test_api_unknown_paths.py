"""Unknown API paths: an agent that calls a wrong `/api/...` path gets the API's JSON error, with or without a built
frontend mounted at `/` (`api/app.py`, `Frontend`)."""
import pytest
from fastapi.testclient import TestClient


@pytest.fixture(params=["no frontend", "built frontend"])
def client(request, tmp_path, monkeypatch):
    from chatlmp.api import app as A

    monkeypatch.setattr(A.app.router, "routes", [r for r in A.app.router.routes if getattr(r, "name", "") != "frontend"])
    if request.param == "built frontend":
        dist = tmp_path / "dist"
        dist.mkdir()
        (dist / "index.html").write_text("<!doctype html><title>Chat LMP</title>")
        A.mount_frontend(A.app, dist)
    with TestClient(A.app, base_url="http://127.0.0.1") as c:
        c.layout = request.param
        yield c


@pytest.mark.parametrize("method", ["GET", "POST", "PUT", "DELETE"])
@pytest.mark.parametrize("path", ["/api/no-such-thing", "/api/sessions/x/no-such-tool", "/api",
                                  "/api/uploads/x/files/..%2Fupload.json"])
def test_an_unmatched_api_path_gets_the_json_404(client, method, path):
    """With `frontend/dist` built, the static mount answered every unmatched `/api/...` request: a plain-text 404, or
    a 405 for anything but GET (Starlette decodes `..%2F` to `/`, so that DELETE matched no route either)."""
    r = client.request(method, path)
    assert r.status_code == 404, (client.layout, r.status_code, r.text)
    assert r.headers["content-type"].startswith("application/json") and r.json() == {"detail": "Not Found"}


def test_a_route_called_with_another_method_gets_the_json_405(client):
    r = client.delete("/api/cases")
    assert r.status_code == 405 and r.json() == {"detail": "Method Not Allowed"}, (client.layout, r.text)
    assert "GET" in r.headers["allow"]


def test_the_built_frontend_is_still_served(client):
    r = client.get("/")
    if client.layout == "built frontend":
        assert r.status_code == 200 and "Chat LMP" in r.text
    else:
        assert r.status_code == 404
