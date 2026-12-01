"""Discovery, case and snapshot commands: `cases show --case`, `cases import` path errors, `snapshot pull`'s
`--api` checks and foreign servers, `snapshot create` on an existing snapshot, `schema mcp`, and `cases export`'s
format names and next step."""
from __future__ import annotations

import io
import json
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from chatlmp import brand
from chatlmp.agent.cli import main
from chatlmp.agent.errors import EXIT, AgentError
from chatlmp.agent.ops import run_op


def cli(capsys, *args) -> tuple[int, dict]:
    code = main(list(args))
    return code, json.loads(capsys.readouterr().out)


# ---- cases show --case -------------------------------------------------------------------------------------------
def test_cases_show_takes_case_like_every_other_command(capsys, ieee118):
    code, doc = cli(capsys, "cases", "show", "--case", "ieee118")
    assert code == 0 and doc["case"]["id"] == "ieee118"
    code, same = cli(capsys, "cases", "show", "ieee118", "--case", "ieee118")
    assert code == 0 and same["case"] == doc["case"]
    code, doc = cli(capsys, "cases", "show", "ieee118", "--case", "ieee300")
    assert code == EXIT["invalid_input"] and "two cases" in doc["error"]["message"]


# ---- cases import paths ------------------------------------------------------------------------------------------
def test_cases_import_names_the_path_problem(capsys, tmp_path):
    code, doc = cli(capsys, "cases", "import", str(tmp_path / "missing.raw"))
    err = doc["error"]
    assert code == EXIT["not_found"] and "missing.raw" in err["message"]
    assert "check the path" in err["fix"] and "cases list" not in err["fix"]
    (tmp_path / "csv").mkdir()
    code, doc = cli(capsys, "cases", "import", str(tmp_path / "csv"))
    err = doc["error"]
    assert code == EXIT["invalid_input"] and "a directory" in err["message"] and "no such file" not in err["message"]
    assert f"{tmp_path / 'csv'}/*.csv" in err["fix"]


# ---- snapshot pull -----------------------------------------------------------------------------------------------
@pytest.mark.parametrize("api", ["notaurl", "https://127.0.0.1:9301", "ftp://127.0.0.1/x", "http://127.0.0.1:99999",
                                 "127.0.0.1:9301"])
def test_pull_refuses_a_malformed_api_as_invalid_input(api, monkeypatch):
    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: pytest.fail("nothing is requested"))
    with pytest.raises(AgentError) as e:
        run_op("snapshot.pull", {"api": api})
    assert e.value.code == "invalid_input" and e.value.exit_code == 2, e.value.message
    assert "http://127.0.0.1" in e.value.fix


@pytest.mark.parametrize("api", ["http://example.com:8770", "https://example.com", "http://user:pw@127.0.0.1:8770"])
def test_pull_still_refuses_another_machine(api, monkeypatch):
    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: pytest.fail("nothing is requested"))
    with pytest.raises(AgentError) as e:
        run_op("snapshot.pull", {"api": api})
    assert e.value.code == "refused"


def _answer(status: int, body: bytes, sessions=None):
    """urlopen as a server on the port answers: the session list for GET, `status` and `body` for the rest."""
    def urlopen(req, timeout=None):
        url = req if isinstance(req, str) else req.full_url
        if isinstance(req, str) and sessions is not None:
            return io.BytesIO(json.dumps(sessions).encode())
        raise urllib.error.HTTPError(url, status, "Not Found", {}, io.BytesIO(body))
    return urlopen


@pytest.mark.parametrize("body,sessions", [
    (b"<html><body>404 page</body></html>", None),  # a web server's page for every path
    (b'{"detail": "Not Found"}', None),  # another FastAPI app: no such route
    (b'{"detail": "Not Found"}', {"sessions": [{"id": "s1"}]}),  # the list answers, the snapshot route does not
], ids=["html", "other-api", "no-snapshot-route"])
def test_pull_tells_another_server_apart(body, sessions, monkeypatch):
    monkeypatch.setattr(urllib.request, "urlopen", _answer(404, body, sessions))
    with pytest.raises(AgentError) as e:
        run_op("snapshot.pull", {"api": "http://127.0.0.1:9302"})
    assert f"not the {brand.DISPLAY_NAME} API" in e.value.message and "--session" not in e.value.fix
    assert "--api" in e.value.fix


def test_pull_says_a_list_that_is_not_a_session_list_is_another_server(monkeypatch):
    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: io.BytesIO(b'{"hello": "world"}'))
    with pytest.raises(AgentError) as e:
        run_op("snapshot.pull", {"api": "http://127.0.0.1:9302"})
    assert e.value.code == "unavailable" and f"not the {brand.DISPLAY_NAME} API" in e.value.message


def test_pull_keeps_this_apis_own_missing_session(monkeypatch):
    body = b"{\"detail\": \"no session 's9'; create one with POST /api/sessions\"}"
    monkeypatch.setattr(urllib.request, "urlopen", _answer(404, body))
    with pytest.raises(AgentError) as e:
        run_op("snapshot.pull", {"api": "http://127.0.0.1:9302", "session": "s9"})
    assert e.value.code == "not_found" and "no session 's9'" in e.value.message and "--session" in e.value.fix


def test_pull_with_nothing_running_does_not_assume_a_checkout(monkeypatch):
    def refused(*a, **k):
        raise urllib.error.URLError(ConnectionRefusedError(61, "Connection refused"))
    monkeypatch.setattr(urllib.request, "urlopen", refused)
    with pytest.raises(AgentError) as e:
        run_op("snapshot.pull", {"api": "http://127.0.0.1:9302"})
    assert e.value.code == "unavailable" and "could not reach" in e.value.message
    assert "in a checkout" in e.value.fix and "--api" in e.value.fix


# ---- snapshot create on an existing snapshot ---------------------------------------------------------------------
def test_snapshot_create_says_the_first_label_was_kept(ieee118):
    edit = ["load_scale area=1 factor=1.0123"]
    first = run_op("snapshot.create", {"case": "ieee118", "edits": edit, "label": "first"})
    again = run_op("snapshot.create", {"case": "ieee118", "edits": edit, "label": "second"})
    assert again["snapshot"] == first["snapshot"] and again["label"] == "first"
    assert "existing" not in first and "note" not in first
    assert again["existing"] is True and "'first' was kept" in again["note"] and again["snapshot"] in again["note"]


def test_snapshot_create_on_a_new_target_has_no_note(ieee118):
    out = run_op("snapshot.create", {"case": "ieee118", "edits": ["load_scale area=1 factor=1.0321"], "label": "x"})
    assert "existing" not in out and "note" not in out


def test_the_apis_snapshot_says_the_first_label_was_kept(ieee118):
    from fastapi.testclient import TestClient

    from chatlmp.api.app import app

    with TestClient(app, base_url="http://127.0.0.1") as c:
        sid = c.post("/api/sessions", json={"case": "ieee118"}).json()["network"]["session"]
        assert c.post(f"/api/sessions/{sid}/edit?solve=none",
                      json={"op": "load_scale", "area": 1, "factor": 1.0456}).status_code == 200
        a = c.post(f"/api/sessions/{sid}/snapshot", json={"label": "ui first"}).json()
        b = c.post(f"/api/sessions/{sid}/snapshot", json={"label": "ui second"}).json()
    assert "existing" not in a
    assert b["snapshot"] == a["snapshot"] and b["label"] == "ui first" and b["existing"] is True
    assert "'ui first' was kept" in b["note"]


# ---- schema mcp, cases export ------------------------------------------------------------------------------------
def test_schema_mcp_says_what_mcp_is(capsys):
    code, doc = cli(capsys, "schema", "mcp")
    err = doc["error"]
    assert code == 2 and "unknown command" not in err["message"] and "MCP server" in err["message"]
    assert f"{brand.COMMAND} mcp --help" in err["fix"]
    code, doc = cli(capsys, "commands")
    row = next(r for r in doc["commands"] if r["command"] == "mcp")
    assert "not a command with a schema" in row["summary"]


@pytest.mark.parametrize("to,fmt,suffix", [("matpower", "m", ".m"), ("psse", "raw", ".raw"), ("m", "m", ".m"),
                                            ("raw", "raw", ".raw")])
def test_export_takes_the_summarys_format_names_and_says_what_next(capsys, tmp_path, ieee118, to, fmt, suffix):
    path = tmp_path / f"out{suffix}"
    code, doc = cli(capsys, "cases", "export", "--case", "ieee118", "--to", to, "--path", str(path))
    assert code == 0, doc
    assert doc["format"] == fmt and path.is_file()
    assert doc["next"] and f"{brand.COMMAND} cases import {path}" in doc["next"][0]
    head = path.read_text()[:200]
    assert ("mpc.version" in head) if fmt == "m" else ("mpc.version" not in head)


def test_export_help_lists_the_aliases(capsys):
    assert main(["cases", "export", "--help"]) == 0
    text = capsys.readouterr().out
    assert "matpower" in text and "psse" in text
