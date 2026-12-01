"""The first run with no data: `chatlmp cases fetch` downloads the public cases from an installed tool,
which has no `scripts/fetch_cases.py`, and every message about a missing case names that command.

Nothing here reaches the network: the download is replaced by a copy of the session sandbox's own case file (whose
checksum is the published one), in this process and, through a sitecustomize, in the CLI processes.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from chatlmp import brand
from chatlmp.agent.cli import main
from chatlmp.agent.errors import EXIT
from chatlmp.cases import fetch as F

# The CLI processes' "network": urllib's opener serves a URL's file from $FIX_F_FILES by its basename, or fails as an
# offline machine does when $FIX_F_OFFLINE is set. Nothing else is patched, so the module's own download runs.
OPENER = """\
import io, os, urllib.error, urllib.request
from email.message import Message

class _Opener:
    addheaders = []
    def open(self, url, timeout=None):
        if os.environ.get("FIX_F_OFFLINE"):
            raise urllib.error.URLError("network unreachable (test)")
        body = open(os.path.join(os.environ["FIX_F_FILES"], url.rsplit("/", 1)[-1]), "rb").read()
        r = io.BytesIO(body)
        r.headers = Message()
        r.headers["Content-Type"] = "text/plain"
        return r

urllib.request.build_opener = lambda *a, **k: _Opener()
"""


@pytest.fixture
def case118(ieee118) -> Path:
    from chatlmp.config import CASES_DIR

    return CASES_DIR / "ieee118" / "case118.m"


def _copy_from(src: Path):
    def download(url: str, dest: Path) -> None:
        dest.write_bytes(src.read_bytes())
    return download


def test_fetch_writes_the_case_and_its_source(tmp_path, monkeypatch, case118):
    monkeypatch.setattr(F, "download", _copy_from(case118))
    out = F.fetch("ieee118", data=tmp_path)
    d = tmp_path / "cases" / "ieee118"
    assert out["dir"] == str(d) and out["sha256"] == F.CASES["ieee118"]["sha256"]
    assert sorted(p.name for p in d.iterdir()) == ["SOURCE.txt", "case118.m"] == sorted(out["files"])
    assert (d / "case118.m").read_bytes() == case118.read_bytes()
    src = (d / "SOURCE.txt").read_text()
    assert f"sha256={out['sha256']}" in src and F.CASES["ieee118"]["url"] in src and "BSD-3-Clause" in src
    assert [p.name for p in (tmp_path / "cases").iterdir()] == ["ieee118"]  # no temporary folder left behind


def test_a_bad_download_leaves_no_case(tmp_path, monkeypatch, case118):
    """A checksum mismatch (a cut-short or changed download) writes nothing a provider would take as built, and an
    earlier good copy stays as it was."""
    bad = tmp_path / "bad.m"
    bad.write_text(case118.read_text()[:1000])
    monkeypatch.setattr(F, "download", _copy_from(bad))
    with pytest.raises(F.FetchError) as e:
        F.fetch("ieee118", data=tmp_path / "data")
    assert e.value.kind == "checksum"
    assert list((tmp_path / "data" / "cases").iterdir()) == []
    # over an existing case: untouched
    monkeypatch.setattr(F, "download", _copy_from(case118))
    F.fetch("ieee118", data=tmp_path / "data")
    monkeypatch.setattr(F, "download", _copy_from(bad))
    with pytest.raises(F.FetchError):
        F.fetch("ieee118", data=tmp_path / "data")
    d = tmp_path / "data" / "cases" / "ieee118"
    assert (d / "case118.m").read_bytes() == case118.read_bytes()
    assert sorted(p.name for p in (tmp_path / "data" / "cases").iterdir()) == ["ieee118"]


def test_the_script_is_a_wrapper_with_the_same_command_line(tmp_path, monkeypatch, case118, capsys):
    import importlib.util

    spec = importlib.util.spec_from_file_location("fetch_cases_script",
                                                  Path(__file__).resolve().parents[1] / "scripts" / "fetch_cases.py")
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    monkeypatch.setattr(F, "download", _copy_from(case118))
    monkeypatch.setattr("chatlmp.config.DATA", tmp_path)  # what the script writes into: the configured directory
    assert script.main(["ieee118"]) == 0
    assert (tmp_path / "cases" / "ieee118" / "case118.m").is_file()
    assert "[ieee118] ok" in capsys.readouterr().out
    with pytest.raises(SystemExit, match="unknown case 'nope'"):
        script.main(["nope"])
    # a case that fails (ieee300 gets ieee118's file: a checksum mismatch) stops none of the others, and the exit says
    (tmp_path / "cases" / "ieee118" / "case118.m").unlink()
    assert script.main(["ieee300", "ieee118"]) == 1
    out = capsys.readouterr()
    assert "[ieee118] ok" in out.out and "[ieee300] checksum mismatch" in out.err and "not fetched: ieee300" in out.err
    assert (tmp_path / "cases" / "ieee118" / "case118.m").is_file() and not (tmp_path / "cases" / "ieee300").exists()


def _sub(env, tmp_path: Path, *args: str, **extra: str) -> tuple[int, dict]:
    site = tmp_path / "site"
    site.mkdir(exist_ok=True)
    (site / "sitecustomize.py").write_text(OPENER)
    e = dict(env, CHATLMP_DATA=str(tmp_path / "data"), CHATLMP_AGENT_DATA=str(tmp_path / "agent"),
             PYTHONPATH=os.pathsep.join(p for p in (str(site), env.get("PYTHONPATH")) if p), **extra)
    p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", *args], capture_output=True, text=True, env=e,
                       cwd=tmp_path, timeout=300, stdin=subprocess.DEVNULL)
    lines = [x for x in p.stdout.splitlines() if x.strip()]
    assert len(lines) == 1, p.stdout[-2000:] + p.stderr[-2000:]
    return p.returncode, json.loads(lines[0])


def test_an_empty_install_is_told_to_fetch_and_the_fetch_works(env, tmp_path, case118):
    """From no data: doctor (exit 4) names `cases fetch`, the command downloads ieee118 into CHATLMP_DATA, and the
    case is then available. Offline, the refusal names the offline routes."""
    c = brand.COMMAND
    (tmp_path / "files").mkdir()
    (tmp_path / "files" / "case118.m").write_bytes(case118.read_bytes())
    files = {"FIX_F_FILES": str(tmp_path / "files")}
    code, doc = _sub(env, tmp_path, "doctor", "--no-ui", **files)
    assert code == EXIT["unavailable"] and f"`{c} cases fetch`" in doc["error"]["fix"], doc
    assert f"`{c} cases import <file>`" in doc["error"]["fix"] and "fetch_cases.py" not in json.dumps(doc)

    code, doc = _sub(env, tmp_path, "cases", "fetch", "ieee118", **files, FIX_F_OFFLINE="1")
    assert code == EXIT["unavailable"], doc
    # ieee118's own offline route (its file, saved where the case reads it), never Texas2k's --from-zip
    fix = doc["error"]["fix"]
    assert "--from-zip" not in fix and f"{c} cases import <file>" in fix, fix
    assert F.CASES["ieee118"]["url"] in fix and str(tmp_path / "data" / "cases" / "ieee118" / "case118.m") in fix, fix
    assert not (tmp_path / "data" / "cases" / "ieee118").exists()

    # a case that fails stops none of the others: ieee300 is not served here, ieee118 after it still lands
    code, doc = _sub(env, tmp_path, "cases", "fetch", "ieee300", "ieee118", **files)
    assert code == EXIT["unavailable"], doc
    assert [x["case"] for x in doc["error"]["details"]["failed"]] == ["ieee300"], doc
    assert [x["case"] for x in doc["error"]["details"]["fetched"]] == ["ieee118"], doc
    assert "(ieee118 fetched)" in doc["error"]["message"] and "--from-zip" not in doc["error"]["fix"], doc
    assert (tmp_path / "data" / "cases" / "ieee118" / "case118.m").is_file()
    assert not (tmp_path / "data" / "cases" / "ieee300").exists()

    code, doc = _sub(env, tmp_path, "cases", "fetch", "ieee118", **files)
    assert code == 0, doc
    assert doc["command"] == "cases.fetch" and doc["data_dir"] == str(tmp_path / "data")
    [row] = doc["fetched"]
    assert row["case"] == "ieee118" and row["dir"] == str(tmp_path / "data" / "cases" / "ieee118")
    assert row["sha256"] == F.CASES["ieee118"]["sha256"] and "BSD-3-Clause" in row["terms"]
    assert f"{c} dc --case ieee118" in doc["next"]
    code, doc = _sub(env, tmp_path, "cases", "list", **files)
    assert {r["id"]: r["available"] for r in doc["cases"]}["ieee118"] is True


def test_fetch_refuses_an_unknown_case_and_is_not_an_mcp_tool(capsys):
    code = main(["cases", "fetch", "ieee118", "nope"])
    err = json.loads(capsys.readouterr().out)["error"]
    assert code == EXIT["invalid_input"] and "'nope'" in err["message"]
    assert all(cid in err["fix"] for cid in F.CASES)
    from chatlmp.agent.mcp import shell_only

    assert "cases fetch" in shell_only()  # it reaches the internet: the MCP server stays local-only


def test_a_missing_case_says_how_to_get_it(tmp_path, monkeypatch):
    """The reason an unbuilt case gives, and doctor's two messages (no data directory, no case), name the command an
    installed tool has."""
    from chatlmp import cases, config
    from chatlmp.agent.errors import AgentError
    from chatlmp.agent.ops import run_op
    from chatlmp.cases.builtin import MatpowerProvider

    c = brand.COMMAND
    p = MatpowerProvider("ieee118", "IEEE 118", "case118.m", "test")
    p.path = tmp_path / "cases" / "ieee118" / "case118.m"
    ok, why = p.available()
    assert not ok and f"`{c} cases fetch`" in why and f"`{c} cases import <file>`" in why

    monkeypatch.setattr(cases, "providers", lambda: [p])
    monkeypatch.setattr(config, "DATA", tmp_path / "missing")
    with pytest.raises(AgentError) as e:
        run_op("doctor", {"ui": False})
    assert e.value.code == "unavailable" and f"`{c} cases fetch`" in e.value.fix
    problems = e.value.details["problems"]
    assert any("does not exist" in m and f"`{c} cases fetch`" in m for m in problems), problems
    assert not any("fetch_cases.py" in m for m in problems)
