"""The app reaches nothing beyond this machine unless a command says it fetches (docs/security.md "Local only").

Two ways it did: reading a PyPSA file (an upload's import, any netCDF network) ran PyPSA's release check, a request to
api.github.com with no timeout, because PyPSA's `general.allow_network_requests` was left on; and the API's `/docs`
and `/redoc` pages load their scripts and styles from cdn.jsdelivr.net, scripts that then run on the API's own origin,
where the Origin check cannot tell them from the UI. The pages are off unless `CHATLMP_API_DOCS=1` asks for them.
"""
from __future__ import annotations

import subprocess
import sys

import pytest

# every host looked up is recorded and, unless it is this machine, refused: nothing leaves it
WATCH = """
import socket, sys
seen = []
real = socket.getaddrinfo
def lookup(host, *a, **k):
    seen.append(host)
    if host in ("127.0.0.1", "localhost", "::1"):
        return real(host, *a, **k)
    raise socket.gaierror("blocked by the test: " + str(host))
socket.getaddrinfo = lookup
"""


def test_reading_a_pypsa_file_makes_no_outside_request(env, tmp_path):
    pytest.importorskip("pypsa")
    from chatlmp.agent.ops import run_op

    nc = tmp_path / "net.nc"
    run_op("cases.export", {"case": "ieee118", "to": "pypsa", "path": str(nc)})
    code = WATCH + """
from chatlmp.agent.ops import run_op
from chatlmp.cases import uploads as U
out = run_op("cases.import", {"files": [sys.argv[1]], "title": "outbound"})
U.delete(out["case"]["id"].removeprefix(U.PREFIX))
from chatlmp.pypsa_model import pypsa
print("hosts", sorted(set(seen)), "allow", pypsa().options.general.allow_network_requests)
"""
    r = subprocess.run([sys.executable, "-c", code, str(nc)], env=env, capture_output=True, text=True, timeout=600)
    assert r.returncode == 0, r.stderr[-3000:]
    assert "hosts [] allow False" in r.stdout, r.stdout


def test_the_api_serves_no_page_that_loads_scripts_from_elsewhere():
    from fastapi.testclient import TestClient

    from chatlmp.api.app import app

    c = TestClient(app, base_url="http://127.0.0.1")
    for path in ("/docs", "/redoc"):
        r = c.get(path)
        assert r.status_code == 404 or "cdn.jsdelivr.net" not in r.text, path
    assert c.get("/openapi.json").status_code == 200  # the schema itself stays (docs/reference/openapi.json)


def test_the_api_explorer_is_there_when_asked_for(env):
    code = ("from fastapi.testclient import TestClient; from chatlmp.api.app import app; "
            "c = TestClient(app, base_url='http://127.0.0.1'); print(c.get('/docs').status_code)")
    r = subprocess.run([sys.executable, "-c", code], env=dict(env, CHATLMP_API_DOCS="1"), capture_output=True,
                       text=True, timeout=300)
    assert r.returncode == 0 and r.stdout.strip() == "200", r.stderr[-3000:]
