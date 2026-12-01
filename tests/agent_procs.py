"""Shared by the agent hardening suites (docs/testing.md, "The agent hardening suites"): real CLI and MCP server
processes on a store of their own, the output contract each must keep, an audit of the store they leave, and a check
that nothing was written outside it.

Every process gets an explicit environment (`Box.env`): the session's sandboxed data directory, and this box's own
agent store, each installed plug-in's stores and working directory. Nothing here relies on timing: processes that must overlap are
released together (`Box.gated` waits on a go file; an MCP server's calls are sent in one write), and a runner is
killed at a named point by the test-only hooks (`chatlmp.agent.testhooks`)."""
from __future__ import annotations

import json
import os
import queue
import re
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

from chatlmp import brand
from chatlmp.agent.errors import EXIT

CODES = {0, *EXIT.values()} - {EXIT["internal"]}  # every documented exit but 1, which is a bug by definition
TRACEBACK = re.compile(r"Traceback \(most recent call last\)")
REPO = Path(__file__).resolve().parents[1]
CLOSED_PORT = "9"  # the discard port: nothing listens on loopback, so a probe is refused at once


def _reject(token):
    raise ValueError(f"{token} is not JSON")


def one_document(stdout: str, where: str) -> dict:
    """The one JSON document a CLI call printed: exactly one non-empty line, strict JSON (no NaN or Infinity)."""
    lines = [x for x in stdout.splitlines() if x.strip()]
    assert len(lines) == 1, f"{where}: {len(lines)} lines on stdout:\n{stdout[:2000]}"
    doc = json.loads(lines[0], parse_constant=_reject)
    assert isinstance(doc, dict), f"{where}: not a JSON object"
    return doc


def check_cli(rec: dict, codes=CODES) -> dict:
    """The CLI contract (docs/agents.md, "Output conventions"): one JSON document on stdout, an exit code from the
    table, an `error` block (code, message, fix) that matches a non-zero exit, and no traceback anywhere."""
    where = " ".join(rec["argv"])[:300]
    assert rec["code"] in codes, f"{where}: exit {rec['code']}\n{rec['stdout'][:2000]}\n{rec['stderr'][-2000:]}"
    for stream in ("stdout", "stderr"):
        assert not TRACEBACK.search(rec[stream]), f"{where}: a traceback on {stream}:\n{rec[stream][-3000:]}"
    doc = one_document(rec["stdout"], where)
    if rec["code"] != 0:
        err = doc.get("error")
        assert isinstance(err, dict), f"{where}: exit {rec['code']} without an error block: {rec['stdout'][:1000]}"
        assert EXIT[err["code"]] == rec["code"], f"{where}: exit {rec['code']} but error code {err['code']}"
        assert isinstance(err.get("message"), str) and err["message"] and isinstance(err.get("fix"), str) and err["fix"]
    return doc


class Box:
    """One agent store and working directory, inside `root`, with the session's sandboxed data directory."""

    def __init__(self, root: Path, base_env: dict, hooks: dict | None = None):
        self.root = root
        from chatlmp import plugins

        self.store, self.work = root / "agent", root / "work"
        # each installed plug-in's own stores (`Plugin.state`), in this box too
        self.stores = {var: root / "stores" / var.lower() for var in plugins.layout()["env"]}
        for d in (self.store, self.work, *self.stores.values()):
            d.mkdir(parents=True, exist_ok=True)
        # the API and UI ports point at a closed port: `ui`, `doctor` and `snapshot pull` never reach a live server
        self.env = dict(base_env, CHATLMP_AGENT_DATA=str(self.store), **{k: str(v) for k, v in self.stores.items()},
                        CHATLMP_SETTINGS="", CHATLMP_WORKERS="2", CHATLMP_PRELOAD="0", OPENBLAS_NUM_THREADS="1",
                        PYTHONDONTWRITEBYTECODE="1", CHATLMP_API_PORT=CLOSED_PORT, CHATLMP_UI_PORT=CLOSED_PORT)
        self.env.pop("CHATLMP_TEST_HOOKS", None)
        if hooks is not None:
            self.hook(hooks)

    def hook(self, spec: dict) -> Path:
        """Turn on the test-only hooks (`chatlmp.agent.testhooks`) for every process started from now on; their pause
        files land in `<root>/hooks`, and a pause ends by itself once this test process is gone (`owner`)."""
        d = self.root / "hooks"
        d.mkdir(exist_ok=True)
        p = self.root / "hooks.json"
        p.write_text(json.dumps({"dir": str(d), "owner": os.getpid(), **spec}))
        self.env["CHATLMP_TEST_HOOKS"] = str(p)
        return d

    def unhook(self) -> None:
        self.env.pop("CHATLMP_TEST_HOOKS", None)

    # ---- processes ---------------------------------------------------------------------------------------------
    def cli(self, *args: str, timeout: float = 300, stdin: str | None = None) -> dict:
        """One CLI process, as an agent runs it."""
        p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", *args], capture_output=True, text=True,
                           env=self.env, cwd=self.work, timeout=timeout,
                           **({"input": stdin} if stdin is not None else {"stdin": subprocess.DEVNULL}))
        return {"argv": [brand.COMMAND, *args], "code": p.returncode, "stdout": p.stdout, "stderr": p.stderr}

    def start(self, *args: str) -> subprocess.Popen:
        """A CLI process left running (`python -m chatlmp.agent.cli …`, as `cli`)."""
        return subprocess.Popen([sys.executable, "-m", "chatlmp.agent.cli", *args], stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, text=True, env=self.env,
                                cwd=self.work)

    def gated(self, go: Path, *args: str) -> subprocess.Popen:
        """A CLI process that imports the CLI, says it is ready (`<go>.<pid>`), then waits for `go` before running
        `args`: several of them run their commands together."""
        code = ("import os, sys, time\nfrom pathlib import Path\nfrom chatlmp.agent.cli import main, build_parser\n"
                "build_parser()\ngo = Path(sys.argv[1])\nPath(f'{go}.{os.getpid()}').touch()\n"
                "while not go.exists():\n    time.sleep(0.002)\nsys.exit(main(sys.argv[2:]))\n")
        return subprocess.Popen([sys.executable, "-c", code, str(go), *args], stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, text=True, env=self.env, cwd=self.work)

    def mcp(self, *args: str, argv: list[str] | None = None) -> "Mcp":
        return Mcp(self, args, argv)

    # ---- after ---------------------------------------------------------------------------------------------------
    def run_dirs(self) -> list[Path]:
        runs = self.store / "runs"
        return sorted(d for d in runs.iterdir() if d.is_dir() and d.name != "cache") if runs.is_dir() else []

    def snapshot_files(self) -> list[Path]:
        d = self.store / "snapshots"
        return sorted(d.glob("*.json")) if d.is_dir() else []


def in_process(capsys, *args: str) -> dict:
    """One CLI call in this process (cheap), as the record `Box.cli` gives: the caller has pointed the agent store
    (`CHATLMP_AGENT_DATA`) and the working directory at its box."""
    from chatlmp.agent.cli import main

    capsys.readouterr()
    code = main(list(args))
    out = capsys.readouterr()
    return {"argv": [brand.COMMAND, *args], "code": code, "stdout": out.out, "stderr": out.err}


def released(box: Box, calls: list[tuple[str, ...]], then=None, timeout: float = 300) -> list[dict]:
    """Run CLI calls as separate processes released together at one barrier (`then()` runs the moment they are let
    go: an MCP server's calls, sent then, land among them); their records, in order."""
    go = box.root / f"go-{time.monotonic_ns()}"
    procs = [box.gated(go, *args) for args in calls]
    try:
        end = time.time() + 120
        while sum(1 for _ in box.root.glob(f"{go.name}.*")) < len(procs):  # every one has imported the CLI
            dead = [p for p in procs if p.poll() is not None]
            assert not dead, f"a gated CLI process exited before the barrier: {dead[0].communicate()}"
            assert time.time() < end, "the gated CLI processes did not start"
            time.sleep(0.01)
        go.touch()
        if then is not None:
            then()
        out = []
        for args, p in zip(calls, procs):
            so, se = p.communicate(timeout=timeout)
            out.append({"argv": [brand.COMMAND, *args], "code": p.returncode, "stdout": so, "stderr": se})
        return out
    finally:
        for p in procs:
            if p.poll() is None:
                p.kill()
                p.wait()


class Mcp:
    """A line-delimited JSON-RPC client on a server subprocess that keeps every stdout line it got, to check that
    nothing but replies to its requests ever arrives there, and the server's stderr, in a file."""

    _n = 0

    def __init__(self, box: Box, args=(), argv: list[str] | None = None):
        Mcp._n += 1
        self.stderr_path = box.root / f"mcp-{Mcp._n}.stderr"
        self._err = open(self.stderr_path, "wb")
        self.p = subprocess.Popen(argv or [sys.executable, "-m", "chatlmp.agent.mcp", *args], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=self._err, env=box.env, cwd=box.work)
        self.raw: list[bytes] = []
        self.sent: list = []
        self._q: queue.Queue = queue.Queue()
        self._next = 0
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for line in self.p.stdout:
            self.raw.append(line)
            self._q.put(line)

    def rid(self) -> int:
        self._next += 1
        return self._next

    def message(self, method: str, params: dict | None = None, rid=None) -> dict:
        rid = self.rid() if rid is None else rid
        return {"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}}

    def call_msg(self, name: str, arguments, rid=None) -> dict:
        return self.message("tools/call", {"name": name, "arguments": arguments}, rid)

    def send(self, *msgs: dict) -> list:
        """Every message in one write: the server reads them back to back, and runs each tools/call on a thread."""
        self.sent += [m["id"] for m in msgs if "id" in m]
        self.p.stdin.write("".join(json.dumps(m) + "\n" for m in msgs).encode())
        self.p.stdin.flush()
        return [m.get("id") for m in msgs]

    def collect(self, ids, timeout: float = 300) -> dict:
        """The reply to each id (they come in any order)."""
        want, got, end = set(ids), {}, time.time() + timeout
        while want - set(got):
            try:
                line = self._q.get(timeout=max(0.01, end - time.time()))
            except queue.Empty:
                raise TimeoutError(f"no reply to {sorted(want - set(got), key=str)[:5]} within {timeout} s; "
                                   f"stderr: {self.stderr()[-2000:]}") from None
            msg = json.loads(line)
            if msg.get("id") in want:
                assert msg["id"] not in got, f"two replies to request {msg['id']}"
                got[msg["id"]] = msg
        return got

    def request(self, method: str, params: dict | None = None, timeout: float = 120) -> dict:
        (rid,) = self.send(self.message(method, params))
        return self.collect([rid], timeout)[rid]

    def init(self) -> dict:
        return self.request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                           "clientInfo": {"name": "pytest", "version": "0"}})["result"]

    def stderr(self) -> str:
        if not self._err.closed:
            self._err.flush()
        return self.stderr_path.read_text(errors="replace")

    def close(self, timeout: float = 60) -> None:
        try:
            self.p.stdin.close()
        except BrokenPipeError:
            pass
        try:
            self.p.wait(timeout)
        except subprocess.TimeoutExpired:
            self.p.kill()
            self.p.wait()
        self._err.close()

    def check_stream(self) -> None:
        """After `close`: every stdout line was one JSON-RPC 2.0 reply to a request this client sent, one reply per
        request, so nothing else (a print, a warning, a worker's output) ever reached the protocol stream."""
        ids = []
        for line in self.raw:
            msg = json.loads(line, parse_constant=_reject)
            assert msg.get("jsonrpc") == "2.0" and ("result" in msg) != ("error" in msg), line[:500]
            ids.append(msg.get("id"))
        assert sorted(map(str, ids)) == sorted(map(str, self.sent)), (
            f"replies {len(ids)} for {len(self.sent)} requests; extra or missing: "
            f"{sorted(set(map(str, ids)) ^ set(map(str, self.sent)))[:10]}")


def tool_error(reply: dict) -> dict | None:
    """A tools/call reply's agent error ({code, message, fix}), None for a result; a JSON-RPC error fails."""
    assert "result" in reply, reply
    r = reply["result"]
    if not r["isError"]:
        assert isinstance(r.get("structuredContent"), dict) and "command" in r["structuredContent"], r
        return None
    err = json.loads(r["content"][0]["text"], parse_constant=_reject)["error"]
    assert err["code"] in EXIT and err["message"] and err["fix"], err
    return err


# ---- the store afterwards -------------------------------------------------------------------------------------
def audit_store(box: Box, monkeypatch, temp_ok: bool = False) -> dict:
    """Every JSON file in the store parses, no run directory lacks its job.json, no temp file is left (unless
    `temp_ok`: a process killed mid-write leaves its own, which nothing reads), and the runs index (`runs list`, as
    every surface reads it) lists exactly the store's run directories and snapshots, each in the state its job.json
    gives it. Returns the index."""
    from chatlmp.agent import jobs
    from chatlmp.agent.runs import list_runs

    for p in box.store.rglob("*.json"):
        json.loads(p.read_text())  # raises on a torn or empty file
    temps = [p for p in box.store.rglob("*") if p.name.endswith(".tmp")]
    assert temp_ok or not temps, f"temp files left in the store: {temps[:5]}"
    dirs = box.run_dirs()
    assert all((d / "job.json").is_file() for d in dirs), [d.name for d in dirs if not (d / "job.json").is_file()]
    monkeypatch.setenv("CHATLMP_AGENT_DATA", str(box.store))
    index = list_runs(limit=100000)
    rows = {r["id"]: r for r in index["runs"]}
    assert index["total"] == len(rows) == len(dirs) + len(box.snapshot_files())
    assert {d.name for d in dirs} == {i for i, r in rows.items() if r["kind"] != "snapshot"}
    assert {p.stem for p in box.snapshot_files()} == {i for i, r in rows.items() if r["kind"] == "snapshot"}
    for d in dirs:
        assert rows[d.name]["state"] == jobs.status(d)["state"], d.name
    return index


class Stamp:
    """`find -newer`: what was written under `roots` since the stamp, leaving out `inside` (the box itself)."""

    def __init__(self, path: Path):
        self.path = path
        path.write_text("")
        os.utime(path)  # after its own entry changed the folder's mtime
        time.sleep(1.1)  # find -newer compares whole seconds on some filesystems: nothing written in this second

    def written(self, roots: list[Path], inside: list[Path]) -> list[str]:
        out = []
        for root in roots:
            if not root.exists():
                continue
            prune = []
            # the workspace members' own git-ignored test sandboxes (`<member>/sandbox`), which their suites write while
            # this one runs beside them
            members = sorted(REPO.glob("markets/*/sandbox"))
            for p in inside + [REPO / ".git", REPO / ".test-sandbox", REPO / ".venv", REPO / "frontend" / "node_modules",
                               *members]:
                prune += ["-path", str(p), "-prune", "-o"]
            r = subprocess.run(["find", str(root), *prune, "-newer", str(self.path), "-print"], capture_output=True,
                               text=True)
            out += [x for x in r.stdout.splitlines() if x and "__pycache__" not in x and x != str(self.path)]
        return sorted(set(out))


# ---- killing a runner at a named point -------------------------------------------------------------------------
def reached(hooks: Path, point: str, timeout: float = 120, proc: subprocess.Popen | None = None) -> int:
    """The pid of the process paused at `point` (`testhooks`), once it is there."""
    f, end = hooks / point, time.time() + timeout
    while not f.exists():
        assert proc is None or proc.poll() is None or f.exists(), f"exited before {point}: {proc.communicate()}"
        assert time.time() < end, f"nothing reached {point} within {timeout} s"
        time.sleep(0.02)
    return int(f.read_text())


def kill(pid: int) -> None:
    """SIGKILL a process this test started (a runner) and wait until it is gone."""
    try:
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        return
    end = time.time() + 30
    while time.time() < end:
        try:
            if os.waitpid(pid, os.WNOHANG)[0] == pid:  # our child: reaped
                return
        except ChildProcessError:  # not our child: gone once kill(0) fails
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return
        time.sleep(0.02)
    raise AssertionError(f"process {pid} survived SIGKILL")
