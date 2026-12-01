"""The e2e sandbox (tests/e2e/sandbox.py, docs/testing.md "The e2e sandbox"): the smoke test refuses dev servers that
keep their data, agent runs or any plug-in's store in shared data, or that link into it, and fails on any write to
shared data while it ran; a sandbox it makes is clones and fresh directories, never links, laid out as the app says
(`plugins.layout()`). Here a made-up plug-in store, `notes`, stands in for a plug-in's; what an installed plug-in
adds is tested in that plug-in's own suite."""
import importlib.util
import json
import os
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

E2E = Path(__file__).resolve().parent / "e2e"


def _load(name: str):
    sys.path.insert(0, str(E2E))  # smoke.py imports sandbox.py as its neighbour
    try:
        spec = importlib.util.spec_from_file_location(f"_e2e_{name}", E2E / f"{name}.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = mod  # as an import would: dataclasses look their module up
        spec.loader.exec_module(mod)
        return mod
    finally:
        sys.path.remove(str(E2E))


sb = _load("sandbox")


@pytest.fixture
def shared(tmp_path):
    """A stand-in for the real data directory: a case, a plug-in's store and a link inside it."""
    d = tmp_path / "shared"
    (d / "cases" / "ieee118").mkdir(parents=True)
    (d / "cases" / "ieee118" / "case118.m").write_text("function mpc = case118\n")
    (d / "notes" / "inputs").mkdir(parents=True)
    (d / "notes" / "inputs" / "source.parquet").write_bytes(b"PAR1")
    (d / "notes" / "notes.csv").write_text("bus,note\n")
    (d / "archive" / "results").mkdir(parents=True)
    (d / "archive" / "results" / "day.parquet").write_bytes(b"PAR1")
    (d / "cache" / "derived").mkdir(parents=True)
    (d / "cache" / "derived" / "results").symlink_to(d / "archive" / "results")  # absolute, into the data itself
    return d


def _server(data: Path, notes: Path | None = None) -> dict:
    return {"data": str(data), "agent_data": str(data), "notes": str(notes or data / "notes")}


@pytest.fixture
def own(tmp_path, monkeypatch):
    """A disposable data directory, named as one in CHATLMP_E2E_SANDBOX (as a CI runner's would be)."""
    d = tmp_path / "own"
    (d / "notes").mkdir(parents=True)
    monkeypatch.setenv(sb.OPT_IN, str(d))
    return d


def test_refuses_servers_on_shared_data(shared, own):
    roots = [shared.resolve()]
    with pytest.raises(sb.SandboxError, match="data directory .* is protected shared data"):
        sb.Guard("", server=_server(shared), roots=roots)
    # a sandbox whose plug-in store (its own variable) is still the real one
    with pytest.raises(sb.SandboxError, match="notes directory"):
        sb.Guard("", server=_server(own, shared / "notes"), roots=roots)
    # an API that does not say where a store is cannot be trusted with that store's check
    with pytest.raises(sb.SandboxError, match="does not report its notes"):
        sb.Guard("", server={**_server(own), "notes": None}, roots=roots)
    sb.Guard("", server=_server(own), roots=roots)  # a directory of its own passes


def test_shared_data_outside_the_protected_list_is_refused_too(shared, monkeypatch):
    """Allowed by proof, not by a deny-list: real data the app does not resolve by default (exported in
    CHATLMP_DATA, the default somewhere else) is not protected, and still no e2e run may drive it."""
    monkeypatch.delenv(sb.OPT_IN, raising=False)
    with pytest.raises(sb.SandboxError, match="is not a sandbox"):
        sb.Guard("", server=_server(shared), roots=[])
    # a sandbox.json beside it that names another directory proves nothing
    (shared.parent / sb.MARKER).write_text(json.dumps({"data": str(shared.parent / "elsewhere"), "source": "x"}))
    with pytest.raises(sb.SandboxError, match="is not a sandbox"):
        sb.Guard("", server=_server(shared), roots=[])


def test_a_store_outside_the_sandbox_is_refused(own, tmp_path):
    scratch = tmp_path / "scratch-notes"
    scratch.mkdir()
    with pytest.raises(sb.SandboxError, match="notes directory .* is outside their sandbox"):
        sb.Guard("", server=_server(own, scratch), roots=[])


def test_refuses_a_sandbox_that_links_into_shared_data(shared, own):
    """The old recipe linked the "read-only" folders, and a page that writes its results wrote through the link."""
    (own / "cases").symlink_to(shared / "cases")
    (own / "archive").symlink_to(shared / "archive")
    with pytest.raises(sb.SandboxError, match="links out of the sandbox") as e:
        sb.Guard("", server=_server(own), roots=[shared.resolve()])
    assert "archive" in str(e.value) and "cases" in str(e.value)


def test_refuses_links_and_hard_links_in_a_plugin_store(shared, own):
    """A link into shared data from a plug-in's store, or a hard link (a second name for a shared file), passes no
    better than one in the data directory."""
    (own / "notes" / "notes.csv").symlink_to(shared / "notes" / "notes.csv")
    with pytest.raises(sb.SandboxError, match="notes.csv links out of the sandbox"):
        sb.Guard("", server=_server(own), roots=[shared.resolve()])
    (own / "notes" / "notes.csv").unlink()
    os.link(shared / "notes" / "notes.csv", own / "notes" / "notes.csv")
    with pytest.raises(sb.SandboxError, match="another hard link"):
        sb.Guard("", server=_server(own), roots=[shared.resolve()])


def test_a_run_that_raises_still_names_its_leaks(shared, own, capsys):
    g = sb.Guard("", server=_server(own), roots=[shared.resolve()])
    time.sleep(0.05)
    with pytest.raises(TimeoutError):
        with g:
            (shared / "notes" / "notes.csv").write_text("bus,note\n1001,checked\n")
            raise TimeoutError("a wait timed out")
    assert "notes.csv" in capsys.readouterr().err


def test_leaks_lists_writes_to_shared_data_only(shared, own, monkeypatch):
    monkeypatch.delenv("CHATLMP_LEAK_GUARD", raising=False)
    time.sleep(0.05)  # the fixture's own writes are before the guard opens
    g = sb.Guard("", server=_server(own), roots=[shared.resolve()])
    time.sleep(0.05)
    assert g.leaks() == []
    (own / "anything").write_text("the sandbox's own")
    assert g.leaks() == []
    (shared / "notes" / "notes.csv").write_text("bus,note\n1001,checked\n")
    leaked = g.leaks()
    assert str(shared.resolve() / "notes" / "notes.csv") in leaked
    monkeypatch.setenv("CHATLMP_LEAK_GUARD", "0")  # another process's writes: the after-run check can be skipped
    assert sb.Guard("", server=_server(own), roots=[shared.resolve()]).leaks() == []


def test_protected_includes_the_default_the_sandbox_source_and_named_paths(shared, tmp_path, monkeypatch):
    default = sb.default_data()
    assert default != Path(os.environ["CHATLMP_DATA"])  # resolved as if nothing pointed the app elsewhere
    env = sb.make(tmp_path / "e2e", shared)
    other = tmp_path / "other"
    monkeypatch.setenv("CHATLMP_SHARED_DATA", str(other))
    roots = sb.protected(Path(env["CHATLMP_DATA"]))
    assert Path(os.path.realpath(default)) in roots and shared.resolve() in roots and other.resolve() in roots


def test_the_settings_file_names_the_real_stores(shared, own, tmp_path, monkeypatch):
    """The real data is named in the per-user settings file (config.py), not by the app's built-in default: the guard
    protects the data directory and agent store that file gives, even when this shell exports a sandbox as
    CHATLMP_DATA and CHATLMP_AGENT_DATA, and refuses servers there. (A plug-in's store the file names: that plug-in's
    own tests.)"""
    agent = tmp_path / "real-agent"
    agent.mkdir()
    settings = tmp_path / "settings.env"
    settings.write_text(f"CHATLMP_DATA={shared}\nCHATLMP_AGENT_DATA={agent}\n")
    monkeypatch.setenv("CHATLMP_SETTINGS", str(settings))
    monkeypatch.setenv("CHATLMP_DATA", str(own))
    monkeypatch.setenv("CHATLMP_AGENT_DATA", str(own))
    roots = sb.protected()
    assert shared.resolve() in roots and agent.resolve() in roots
    assert sb.default_data() == shared
    with pytest.raises(sb.SandboxError, match="data directory .* is protected shared data"):
        sb.Guard("", server=_server(shared), roots=roots)
    with pytest.raises(sb.SandboxError, match="agent_data directory .* is protected shared data"):
        sb.Guard("", server={**_server(own), "agent_data": str(agent)}, roots=roots)
    sb.Guard("", server=_server(own), roots=roots)


# a layout as a plug-in with a store of its own gives it (plugins.State): its notes start empty, its inputs stay
LAYOUT = {"fresh": ["uploads", "runs", "notes"], "keep": ["notes/inputs"], "env": {"CHATLMP_NOTES": "notes"}}


def test_make_clones_and_never_links(shared, tmp_path):
    env = sb.make(tmp_path / "e2e", shared, LAYOUT)
    data = Path(env["CHATLMP_DATA"])
    assert env["CHATLMP_NOTES"] == str(data / "notes") and env["CHATLMP_AGENT_DATA"] == str(data)
    assert json.loads((tmp_path / "e2e" / "sandbox.json").read_text())["source"] == str(shared.resolve())
    link = data / "cache" / "derived" / "results"  # a link the clone carried is re-pointed at the clone
    assert os.path.realpath(link) == os.path.realpath(data / "archive" / "results")
    assert not [p for p in data.rglob("*") if p.is_symlink() and shared.resolve() in Path(os.path.realpath(p)).parents]
    assert (data / "cases" / "ieee118" / "case118.m").is_file()
    assert (data / "notes" / "inputs" / "source.parquet").is_file()  # the plug-in's inputs stay
    assert not (data / "notes" / "notes.csv").exists()  # its state starts empty
    assert (data / "uploads").is_dir() and (data / "runs").is_dir()
    (data / "archive" / "results" / "day.parquet").write_bytes(b"changed")
    assert (shared / "archive" / "results" / "day.parquet").read_bytes() == b"PAR1"
    sb.Guard("", server=_server(data), roots=sb.protected(data))  # what it makes passes the guard
    with pytest.raises(sb.SandboxError, match="exists"):
        sb.make(tmp_path / "e2e", shared, LAYOUT)
    with pytest.raises(sb.SandboxError, match="inside the data directory"):
        sb.make(shared / "sandbox", shared, LAYOUT)


def test_the_core_layout_freshens_uploads_and_runs_only(shared, tmp_path):
    core = {"fresh": ["uploads", "runs"], "keep": [], "env": {}}
    env = sb.make(tmp_path / "e2e", shared, core)
    data = Path(env["CHATLMP_DATA"])
    assert set(env) == {"CHATLMP_DATA", "CHATLMP_AGENT_DATA"}
    assert (data / "notes" / "notes.csv").is_file()  # no plug-in says it is state: a plain clone


def test_the_guard_checks_every_store_the_server_names(own, tmp_path):
    """A plug-in's store is checked by its name in GET /api/agent `stores`, whatever it is called."""
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    with pytest.raises(sb.SandboxError, match="pjm_queue directory .* is outside their sandbox"):
        sb.Guard("", server={"data": str(own), "agent_data": str(own), "pjm_queue": str(scratch)}, roots=[])
    with pytest.raises(sb.SandboxError, match="does not report its pjm_queue"):
        sb.Guard("", server={"data": str(own), "agent_data": str(own), "pjm_queue": None}, roots=[])
    sb.Guard("", server={"data": str(own), "agent_data": str(own)}, roots=[])  # the core alone: two stores


def test_the_api_reports_where_it_keeps_state():
    from chatlmp import plugins
    from chatlmp.api.app import app

    with TestClient(app, base_url="http://127.0.0.1") as c:
        a = c.get("/api/agent").json()
    assert a["data"] == os.environ["CHATLMP_DATA"] and a["agent_data"] == os.environ["CHATLMP_AGENT_DATA"]
    assert a["stores"][:2] == ["data", "agent_data"] and all(a[k] for k in a["stores"])
    assert {k: a[k] for k in a["stores"]} == plugins.stores()
    assert a["sandbox"] == plugins.layout() and {"uploads", "runs"} <= set(a["sandbox"]["fresh"])


def test_smoke_refuses_before_it_drives_the_browser(monkeypatch):
    pytest.importorskip("playwright")
    smoke = _load("smoke")

    def shared_server(url):
        raise sb.SandboxError("shared")

    def browser():
        raise AssertionError("the browser started before the sandbox check")

    monkeypatch.setattr(smoke, "Guard", shared_server)
    monkeypatch.setattr(smoke, "sync_playwright", browser)
    with pytest.raises(sb.SandboxError):
        smoke.run(quick=True)
