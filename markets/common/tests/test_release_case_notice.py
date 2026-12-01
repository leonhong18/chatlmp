"""A release case's notice reaches every surface that presents the case, as the core's own notice test proves for its
fixture plug-in (the core's `tests/test_plugins.py`, "the case notice"), here for a market's `ReleaseCase`: the
release's notice for the asset (its sources named in the asset's ATTRIBUTION.md, "Not <market>'s model") and the
market's verification line.

The cases are the invented asset `toy` (`fixtures/release_toy.py`, every figure made up), written where
`release.case_dir` finds it in a sandbox's data folder and registered by the fixture plug-in `release_toy`, which
requires `markets` as a market package does. Plug-ins load once per process, so every check runs in subprocesses with
`CHATLMP_PLUGINS` and the sandbox's variables passed explicitly (`chatlmp_markets.testing.sandbox_env`)."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

import conftest as C
import release_toy as T
from chatlmp_markets import release
from chatlmp_markets import testing as kit

PLUGINS = "chatlmp_markets.plugin,release_toy"
IDS = ("toy-osm", "toy-ac-osm")
VERIFICATION = {"labels": {"label": "not matched", "matched": False, "verified": False, "blocking": ["G1", "L1"]}}
# the asset's verification (at its top, where the packer puts it) is the market's: both cases quote it
WANT = {cid: f"{release.notice('toy')} Verification: not matched (blocking: G1, L1)." for cid in ("toy-osm", "toy-ac-osm")}


@pytest.fixture(scope="module")
def env(tmp_path_factory) -> dict:
    """A sandbox of its own with the invented asset unpacked in its data folder (a verification at its top)."""
    root = tmp_path_factory.mktemp("release-notice")
    e = kit.sandbox_env(root, PLUGINS, PYTHONPATH=str(C.FIXTURES))
    T.write_asset(Path(e["CHATLMP_DATA"]), verification=VERIFICATION)
    return e


def _cli(env: dict, *args: str) -> tuple[int, dict]:
    p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", *args], env=env, capture_output=True, text=True,
                       timeout=300, stdin=subprocess.DEVNULL)
    assert "Traceback" not in p.stderr, p.stderr[-3000:]
    try:
        return p.returncode, json.loads(p.stdout)
    except ValueError:
        raise AssertionError(f"not JSON (exit {p.returncode}): {p.stdout[-2000:]}\n{p.stderr[-2000:]}") from None


def test_the_wanted_notice_is_the_releases_with_the_ODbL_and_not_the_markets_model_wording():
    for text in WANT.values():
        assert text.startswith("Approximate public reconstruction of the toy transmission network")
        assert "ATTRIBUTION.md" in text and "Not toy's model and not endorsed by toy" in text


def test_the_case_lists_and_doctor_show_the_declared_notice(env):
    """`doctor` and `cases list` load no case: they show the notice the provider declares; `cases show` too."""
    _, doc = _cli(env, "doctor", "--no-ui")
    doc = doc.get("error", {}).get("details", doc)  # doctor answers with its report in an error when something is off
    listed = {c["id"]: c for c in doc["cases"] if c["id"] in IDS}
    assert {i: c["notice"] for i, c in listed.items()} == WANT, listed
    assert all(c["available"] is True and c["plugin"] == "release-toy" for c in listed.values()), listed
    code, out = _cli(env, "cases", "list")
    assert code == 0 and {c["id"]: c["notice"] for c in out["cases"] if c["id"] in IDS} == WANT, out
    for cid, text in WANT.items():
        code, out = _cli(env, "cases", "show", cid)
        assert code == 0 and out.get("notice") == text, out


@pytest.mark.parametrize("args", [("dc", "--case", "toy-osm"), ("dc", "--case", "toy-ac-osm"),
                                  ("opf", "--case", "toy-osm"), ("opf", "--case", "toy-ac-osm")],
                         ids=lambda a: " ".join(a))
def test_a_cli_result_on_the_case_carries_its_notice(env, args):
    code, out = _cli(env, *args, "--limit", "1")
    assert code == 0, out
    assert out["command"] == args[0] and out.get("notice") == WANT[args[2]], out


_SURFACES = """
import io, json
from fastapi.testclient import TestClient
from chatlmp.agent.mcp import Server
from chatlmp.agent.ops import get
from chatlmp.api.app import app
from chatlmp.session import Session
api, mcp = TestClient(app, base_url="http://127.0.0.1"), Server(io.BytesIO(), all_tools=True)
ids = ("toy-osm", "toy-ac-osm")
listing = api.get("/api/cases").json()
listed = {c["id"]: c["notice"] for c in listing["cases"] if c["id"] in ids}
default = [c["id"] for c in listing["cases"] if c["default"]]
opened, terms = {}, {}
for i in ids:
    r = api.post("/api/sessions", json={"case": i, "mode": "dc"})
    assert r.status_code == 200, r.text
    opened[i] = r.json()["network"]["case"]["notice"]
    terms[i] = r.json()["network"]["case"]["terms"]
print(json.dumps({"listed": listed, "default": default, "opened": opened, "terms": terms,
                  "mcp": {i: mcp.call(get("dc"), {"case": i, "limit": 1}).get("notice") for i in ids},
                  "meta": {i: Session(i).case.meta.get("notice") for i in ids}}))
"""


def test_mcp_and_the_api_carry_the_notice(env):
    """The API's case listing and the network payload it opens a session with, an MCP `dc` result, and the case a
    session holds (`meta["notice"]`, through its Network)."""
    p = subprocess.run([sys.executable, "-c", _SURFACES], env=env, capture_output=True, text=True, timeout=300,
                       stdin=subprocess.DEVNULL)
    assert p.returncode == 0, p.stderr[-3000:]
    got = json.loads(p.stdout.splitlines()[-1])
    assert got["listed"] == WANT, got["listed"]
    assert got["default"] == ["toy-osm"]  # a release case is reconstructed: the first one built is the default
    assert got["opened"] == WANT, got["opened"]
    assert got["terms"] == {i: T.TERMS for i in IDS}
    assert got["mcp"] == WANT, got["mcp"]
    assert got["meta"] == WANT, got["meta"]
