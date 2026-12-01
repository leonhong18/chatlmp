"""The agent store under concurrent calls, and its ids (docs/agents.md, "Boundaries").

An MCP server runs every `tools/call` on its own thread, and an agent may run several CLI processes at once: a write
must never be lost or torn, and an id must never be a path."""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from chatlmp.agent import store
from chatlmp.agent.cli import main
from chatlmp.agent.commands import edit
from chatlmp.agent.errors import AgentError

ROUNDS = 100


def _edit(i: int, who: str = "a") -> dict:
    return {"op": "branch_status", "branch": i, "on": who == "a"}


def _pause(monkeypatch, s: float = 0.02):
    """Widen every read-modify-write's window: each write waits before it lands."""
    real = store.atomic_write

    def slow(path, text):
        time.sleep(s)
        real(path, text)

    monkeypatch.setattr(store, "atomic_write", slow)


def _together(*fns):
    """Run each function on its own thread, released at one barrier; re-raise the first error."""
    gate, errors = threading.Barrier(len(fns)), []

    def go(fn):
        gate.wait()
        try:
            fn()
        except BaseException as e:  # noqa: BLE001 - reported below
            errors.append(e)

    ts = [threading.Thread(target=go, args=(fn,)) for fn in fns]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    if errors:
        raise errors[0]


# ---- writes ---------------------------------------------------------------------------------------------------
def test_two_threads_writing_one_file_neither_fails_nor_tears(tmp_path):
    """The temp name was one per process, so two threads shared it: one `os.replace` moved the other's half-written
    file into place and the second failed with FileNotFoundError."""
    p = tmp_path / "doc.json"
    short, long = json.dumps({"x": 1}), json.dumps({"x": "y" * 50_000})
    for _ in range(ROUNDS):
        _together(lambda: store.atomic_write(p, short), lambda: store.atomic_write(p, long))
        assert p.read_text() in (short, long)
    assert [q.name for q in tmp_path.iterdir()] == ["doc.json"]  # no temp file left behind


def test_two_threads_appending_lose_no_edit(tmp_path, monkeypatch):
    _pause(monkeypatch)
    p = tmp_path / "plan.json"
    n = 5
    _together(*[lambda w=w: [edit._append(str(p), _edit(i, w)) for i in range(n)] for w in "ab"])
    ops = json.loads(p.read_text())
    assert len(ops) == 2 * n and sorted(map(json.dumps, ops)) == sorted(
        json.dumps(_edit(i, w)) for w in "ab" for i in range(n))


APPENDER = """
import sys, time
from pathlib import Path
from chatlmp.agent import store
from chatlmp.agent.commands import edit
real = store.atomic_write
def slow(path, text):
    time.sleep(0.02)
    real(path, text)
store.atomic_write = slow
path, go, who, n = sys.argv[1], Path(sys.argv[2]), sys.argv[3], int(sys.argv[4])
Path(sys.argv[2] + "." + who).touch()  # ready
while not go.exists():
    time.sleep(0.001)
for i in range(n):
    edit._append(path, {"op": "branch_status", "branch": i, "on": who == "a"})
"""


def test_two_processes_appending_lose_no_edit(tmp_path, env):
    p, go, n = tmp_path / "plan.json", tmp_path / "go", 5
    procs = [subprocess.Popen([sys.executable, "-c", APPENDER, str(p), str(go), w, str(n)], env=env)
             for w in "ab"]
    try:
        end = time.time() + 60
        while not all(Path(f"{go}.{w}").exists() for w in "ab"):
            assert time.time() < end and all(q.poll() is None for q in procs), "an appender did not start"
            time.sleep(0.01)
        go.touch()  # the barrier: both are past their imports
        assert [q.wait(60) for q in procs] == [0, 0]
    finally:
        for q in procs:
            q.kill()
    assert len(json.loads(p.read_text())) == 2 * n


def test_one_snapshot_saved_twice_at_once_keeps_one_label(monkeypatch):
    """The same case and edits are one snapshot: the first stored keeps its label, and both callers are told so."""
    _pause(monkeypatch)
    sid = os.urandom(6).hex()
    docs = [{"id": sid, "case": "ieee118", "case_fp": "x", "edits": [], "label": label, "created": 1.0}
            for label in ("first", "x" * 3000)]
    got: list = [None, None]

    def save(i):
        got[i] = store.save_snapshot(docs[i])

    _together(lambda: save(0), lambda: save(1))
    on_disk = store.load_snapshot(sid)
    assert got[0] == got[1] == on_disk


# ---- ids ------------------------------------------------------------------------------------------------------
SECRET = "content-of-a-file-outside-the-store"


def _outside(tmp_path) -> Path:
    """A JSON document outside the store, shaped like a snapshot."""
    p = tmp_path / "outside" / "planted.json"
    p.parent.mkdir()
    p.write_text(json.dumps({"id": "planted", "case": "ieee118", "edits": [], "case_fp": "x", "label": SECRET}))
    return p


def _rel(target: Path) -> str:
    """`target` (without `.json`) relative to the store's snapshots folder, as a traversal id."""
    snaps = store.agent_root() / "snapshots"
    snaps.mkdir(parents=True, exist_ok=True)  # the traversal needs it, and it exists after any first snapshot
    return os.path.relpath(target.with_suffix(""), snaps)


@pytest.fixture
def bad_ids(tmp_path):
    planted = _outside(tmp_path)
    linked = store.agent_root() / "snapshots" / f"{os.urandom(6).hex()}.json"  # a snapshot id's shape, linked out
    linked.parent.mkdir(parents=True, exist_ok=True)
    linked.symlink_to(planted)
    yield {"traversal": _rel(planted), "absolute": str(planted.with_suffix("")), "symlink": linked.stem,
           "long": "a" * 5000, "dotdot": "../x"}
    linked.unlink()


@pytest.mark.parametrize("kind", ["traversal", "absolute", "symlink", "long", "dotdot"])
def test_a_snapshot_id_is_never_a_path(bad_ids, capsys, kind):
    sid = bad_ids[kind]
    for args in (["snapshot", "show", sid], ["runs", "show", sid], ["ui", sid], ["jobs", "status", sid],
                 ["dc", "--snapshot", sid], ["compare", "--other", sid]):
        code = main(args)
        out = json.loads(capsys.readouterr().out)
        assert code == 2 and out["error"]["code"] == "invalid_input", (args[:2], out)
        assert SECRET not in json.dumps(out)


def test_a_linked_snapshot_is_not_listed(bad_ids, capsys):
    assert main(["snapshot", "list"]) == 0
    assert SECRET not in capsys.readouterr().out


def test_a_run_id_is_never_a_path(capsys):
    for rid in ("../runs/sw-000000000000", "/etc/passwd", "n1-" + "0" * 5000, "x" * 300 + "-000000000000",
                "sw-000000000000/../../x"):
        code = main(["jobs", "status", rid])
        out = json.loads(capsys.readouterr().out)
        assert code == 2 and out["error"]["code"] == "invalid_input", (rid[:40], out)


def test_the_api_refuses_a_path_as_an_id(bad_ids):
    from fastapi.testclient import TestClient

    from chatlmp.api.app import app

    with TestClient(app, base_url="http://127.0.0.1") as c:
        for kind, sid in bad_ids.items():
            r = c.post("/api/sessions", json={"snapshot": sid})
            assert r.status_code == 400 and SECRET not in r.text, (kind, r.status_code, r.text[:200])
        r = c.get("/api/runs/" + "a" * 5000)
        assert r.status_code == 400, r.text[:200]


# ---- the MCP upload seal ---------------------------------------------------------------------------------------
@pytest.fixture
def upload(tmp_path, monkeypatch):
    """One uploaded model's folder (its `upload.json` and one snapshot of it), outside the shared store."""
    from chatlmp.cases import uploads

    monkeypatch.setattr(uploads, "UPLOADS", tmp_path / "uploads")
    d = tmp_path / "uploads" / "709d55d7ea"
    (d / "agent" / "snapshots").mkdir(parents=True)
    (d / "upload.json").write_text(json.dumps({"id": d.name, "case_id": f"upload-{d.name}",
                                                "title": "Licensed utility model", "files": []}))
    (d / "agent" / "snapshots" / "feedbeef0001.json").write_text(json.dumps({
        "id": "feedbeef0001", "case": f"upload-{d.name}", "case_fp": "x", "edits": [], "label": "summer peak",
        "created": 1.0}))
    return d


def test_the_mcp_seal_holds_against_traversal(upload):
    from chatlmp.agent import ops
    from chatlmp.agent.mcp import Server

    sealed = Server(io.BytesIO())
    traversal, absolute = _rel(upload / "upload.json"), str(upload / "upload")
    for name, args in [("snapshot.show", {"id": traversal}), ("snapshot.show", {"id": absolute}),
                       ("runs.show", {"id": traversal}), ("ui", {"id": traversal}),
                       ("dc", {"snapshot": traversal}), ("compare", {"base": traversal, "other": traversal})]:
        with pytest.raises(AgentError) as e:
            sealed.call(ops.get(name), args)
        assert e.value.code in ("invalid_input", "refused"), (name, e.value.code, e.value.message)
        assert "Licensed" not in e.value.message
    with pytest.raises(AgentError) as e:  # a real snapshot of the upload stays sealed
        sealed.call(ops.get("snapshot.show"), {"id": "feedbeef0001"})
    assert e.value.code == "refused"
    assert Server(io.BytesIO(), allow_uploads=True).call(ops.get("snapshot.show"), {"id": "feedbeef0001"})[
        "label"] == "summer peak"


def test_mcp_writes_files_only_under_its_working_directory_or_the_store(tmp_path, monkeypatch):
    """An MCP agent names files the server writes (`edit --edits-file`, `compare --patch-out`): over MCP they stay
    under the server's working directory or the agent store, so a tool call cannot create files anywhere."""
    from chatlmp.agent import ops
    from chatlmp.agent.mcp import Server

    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    server = Server(io.BytesIO())
    cmd = ["add", "load", "name=x", "bus=1", "pd=5"]
    outside = tmp_path / "outside" / "deep" / "plan.json"
    for path in (str(outside), "../outside/plan.json"):
        with pytest.raises(AgentError) as e:
            server.call(ops.get("edit"), {"command": cmd, "edits_file": path})
        assert e.value.code == "refused", (path, e.value.code)
    assert not (tmp_path / "outside").exists()
    (work / "escape").symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(AgentError):
        server.call(ops.get("edit"), {"command": cmd, "edits_file": "escape/plan.json"})
    out = server.call(ops.get("edit"), {"command": cmd, "edits_file": "plans/plan.json"})
    assert json.loads((work / "plans" / "plan.json").read_text()) and out
    with pytest.raises(AgentError) as e:
        server.call(ops.get("compare"), {"other": "ieee118", "patch_out": str(outside)})
    assert e.value.code == "refused"
    assert Server(io.BytesIO(), allow_writes=True).call(ops.get("edit"), {"command": cmd, "edits_file": str(outside)})
    assert main(["edit", *cmd, "--edits-file", str(outside)]) == 0  # the CLI is the user's own shell: no limit
    assert len(json.loads(outside.read_text())) == 2


def test_mcp_never_writes_into_the_data_directory(tmp_path, monkeypatch):
    """By default the agent store is the data directory itself, which holds the sealed uploads and the cases: an MCP
    tool writes only in the store's own `edits/` folder there, never beside them."""
    from chatlmp.agent import ops
    from chatlmp.agent.mcp import Server
    from chatlmp.cases.uploads import uploads_dir
    from chatlmp.config import CASES_DIR, DATA

    monkeypatch.delenv("CHATLMP_AGENT_DATA", raising=False)  # the default layout
    assert store.agent_root() == DATA
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    server = Server(io.BytesIO())
    cmd = ["add", "load", "name=x", "bus=1", "pd=5"]
    planted = [uploads_dir() / "0123456789" / "agent" / "snapshots" / "abcdefabcdef.json",
               CASES_DIR / "ieee118" / "probe-edits.json", DATA / "probe-edits.json"]
    try:
        for p in planted:
            with pytest.raises(AgentError) as e:
                server.call(ops.get("edit"), {"command": cmd, "edits_file": str(p)})
            assert e.value.code == "refused", (p, e.value.code)
            assert not p.exists()
        assert not (uploads_dir() / "0123456789").exists()
        ok = DATA / "edits" / "plan.json"
        assert server.call(ops.get("edit"), {"command": cmd, "edits_file": str(ok)}) and ok.is_file()
    finally:
        for p in (*planted, DATA / "edits" / "plan.json"):
            p.unlink(missing_ok=True)


def test_a_snapshot_that_is_not_a_document_is_a_clean_error(capsys):
    from chatlmp.agent import ops
    from chatlmp.agent.mcp import Server

    sid = os.urandom(6).hex()
    p = store.agent_root() / "snapshots" / f"{sid}.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("[1, 2]")
    try:
        assert main(["snapshot", "show", sid]) == 2
        assert json.loads(capsys.readouterr().out)["error"]["code"] == "invalid_input"
        with pytest.raises(AgentError) as e:
            Server(io.BytesIO()).call(ops.get("snapshot.show"), {"id": sid})
        assert e.value.code == "invalid_input"
        assert main(["snapshot", "list"]) == 0
        capsys.readouterr()
    finally:
        p.unlink()


@pytest.mark.parametrize("umask,mode", [(0o022, 0o644), (0o077, 0o600)])
def test_a_new_file_follows_the_umask(tmp_path, capsys, umask, mode):
    """A new edits file, patch or snapshot is created as any other file of the user's: the umask decides who may
    read it."""
    old = os.umask(umask)
    try:
        plan = str(tmp_path / "plan.json")
        assert main(["edit", "add", "load", "name=x", "bus=1", "pd=5", "--edits-file", plan]) == 0
        doc = store.save_snapshot({"id": os.urandom(6).hex(), "case": "ieee118", "case_fp": "x", "edits": [],
                                   "label": None, "created": 1.0})
    finally:
        os.umask(old)
    capsys.readouterr()
    snap = store.snapshot_path("ieee118", doc["id"])
    try:
        assert oct((tmp_path / "plan.json").stat().st_mode & 0o777) == oct(mode)
        assert oct(snap.stat().st_mode & 0o777) == oct(mode)
    finally:
        snap.unlink()


def test_without_flock_appends_still_land_and_say_so_once(tmp_path, monkeypatch, capsys):
    """Some network mounts refuse flock on a directory (ENOTSUP, ENOLCK): the lock falls back to one within this
    process, and says so once, on stderr."""
    import errno
    import fcntl
    from types import SimpleNamespace

    def refuse(fd, op):
        raise OSError(errno.ENOTSUP, "Operation not supported")

    monkeypatch.setattr(store, "fcntl", SimpleNamespace(flock=refuse, LOCK_EX=fcntl.LOCK_EX))
    monkeypatch.setattr(store, "_NO_FLOCK_SAID", False, raising=False)
    _pause(monkeypatch)
    p, n = tmp_path / "plan.json", 4
    _together(*[lambda w=w: [edit._append(str(p), _edit(i, w)) for i in range(n)] for w in "ab"])
    assert len(json.loads(p.read_text())) == 2 * n
    out, err = capsys.readouterr()
    assert out == "" and err.count("does not support flock") == 1, err


def test_a_run_id_hint_names_the_command(monkeypatch):
    from chatlmp import brand

    monkeypatch.setattr(brand, "COMMAND", "renamed")
    for rid in ("n1-000000000000", "../x"):
        with pytest.raises(AgentError) as e:
            store.find_run(rid)
        assert "`renamed jobs list`" in e.value.fix
