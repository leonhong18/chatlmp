"""The agent benchmark: how well agents of different sizes use chatlmp from a shell (docs/agent-bench.md).

    uv run python scripts/agent_bench.py --models haiku,sonnet          # every task and the synthesis mode
    uv run python scripts/agent_bench.py --models haiku --tasks B1,W3   # some tasks (and no synthesis)
    uv run python scripts/agent_bench.py --synthesis --models sonnet    # help-only command synthesis only
    uv run python scripts/agent_bench.py --sandbox-check                # prove the subject sandbox, nothing else
    uv run python scripts/agent_bench.py --models codex --tasks B1,B2   # the Codex CLI as a subject
    uv run python scripts/agent_bench.py --report                       # rewrite docs/agent-bench.md from the JSON

Tasks live in bench/tasks.yaml. Each subject is a headless `claude -p` (or `codex exec`) started from an empty
working directory with only a shell and `chatlmp` on PATH (a wrapper that runs this checkout's console script).
Its commands run inside the agent runtime's own OS sandbox, switched on by a `.claude/settings.json` in that
directory (Codex: `--sandbox workspace-write`): they can write only to the subject's own temp directories (the
working directory, its agent-data and data sandboxes, its temp dir) and reach no network. A negative test proves it
before every round and the round stops if it fails. Every `chatlmp` run of the harness itself (ground truth,
setup hooks, synthesised commands) is confined the same way with Seatbelt (`sandbox-exec`) to the round's own temp
directory. The shared data directory is only ever read: each subject gets a sandbox of APFS clones and read-only
symlinks, as AGENTS.md prescribes.

Ground truth is computed by the CLI at run time, so the benchmark survives engine changes. Results go to
docs/agent-bench.json (one entry per --round label) and docs/agent-bench.md.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import re
import select
import shlex
import shutil
import signal
import socket
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from chatlmp.config import DATA

REPO = Path(__file__).resolve().parents[1]
TASKS = REPO / "bench" / "tasks.yaml"
FINDINGS = REPO / "bench" / "findings.md"
OUT = REPO / "docs" / "agent-bench"
GS = REPO / ".venv" / "bin" / "chatlmp"
SHARED = DATA  # the data directory the tool resolves

MODELS = {"haiku": "claude-haiku-4-5-20251001", "sonnet": "sonnet", "opus": "opus"}
TIERS = ["basic", "workflow", "recovery", "mcp"]
# The acceptance bar (A2-A4): success share per tier, median workflow turns, synthesis score.
BAR = {"sonnet": {"basic": 1.0, "workflow": 0.8, "recovery": 0.75, "turns": 6, "synthesis": 9},
       "haiku": {"basic": 1.0, "workflow": 0.6, "recovery": 0.5, "turns": 10, "synthesis": 7},
       "opus": {"basic": 1.0, "workflow": 0.8, "recovery": 0.75, "turns": 6, "synthesis": 9}}
MEDIAN_COST_BAR = 0.50
USER_TMP = f"/private/tmp/claude-{os.getuid()}"  # Claude Code's default per-user temp dir, shared by every session
DISALLOWED = "Read,Glob,Grep,Edit,Write,WebSearch,WebFetch,Agent,NotebookEdit,TodoWrite"

# The data sandbox (AGENTS.md): clone what the app writes, make the run dirs real, and only
# symlink the rest (read-only: the subject sandbox cannot write through a symlink to the shared tree).
COPY = {"cache", "snapshots", "timeseries", "market/cache", "market/constraints"}
# What a subject must not read: the tasks, earlier rounds' graded answers, the harness and the tests (the tool's
# own code and docs/approximations.json stay readable: it runs from this checkout), and the per-user temp dir where
# other sessions keep copies. Codex's workspace-write sandbox restricts writes only, so this binds Claude subjects.
DENY_READ = [str(REPO / "bench"), str(REPO / "tests"), str(REPO / "scripts"), str(REPO / "docs" / "agent-bench.json"),
             str(REPO / "docs" / "agent-bench.md"), f"/private/tmp/claude-{os.getuid()}"]
REAL = {"uploads", "runs"}


# ---- the task file -----------------------------------------------------------------------------------------
def load_tasks(path: Path = TASKS) -> dict:
    doc = yaml.safe_load(path.read_text())
    ids = [t["id"] for t in doc["tasks"]]
    if len(set(ids)) != len(ids):
        raise SystemExit(f"{path}: duplicate task ids")
    for t in doc["tasks"]:
        if t["tier"] not in TIERS:
            raise SystemExit(f"{path}: {t['id']}: unknown tier {t['tier']!r}")
        for k, spec in t["expect"].items():
            if "path" not in spec and "value" not in spec:
                raise SystemExit(f"{path}: {t['id']}.{k}: an expect needs a path or a value")
        if t.get("setup") and t["setup"] not in SETUP:
            raise SystemExit(f"{path}: {t['id']}: unknown setup hook {t['setup']!r}")
        if not all(isinstance(g, list) and g and all(isinstance(x, str) for x in g) for g in t.get("requires", [])):
            raise SystemExit(f"{path}: {t['id']}: requires is a list of lists of strings")
    by_id = {t["id"]: t for t in doc["tasks"]}
    for s in doc.get("synthesis", []):
        if s["from"] not in by_id:
            raise SystemExit(f"{path}: {s['id']}: unknown task {s['from']!r}")
    live = {*by_id, *(s["id"] for s in doc.get("synthesis", []))}
    for t in doc.get("retired", []):  # never run again; the report says what took each one's place
        if t["id"] in live or t.get("replaced_by") not in live or not t.get("needs"):
            raise SystemExit(f"{path}: retired {t['id']}: needs an id nothing uses, a replaced_by that is a task or "
                             "synthesis id, and what it needs")
    return doc


# ---- paths and values in JSON outputs ---------------------------------------------------------------------
def resolve(doc, path):
    """`step.key.0.key|reducer` (or a list of segments) into a dict of step outputs."""
    reducer = ""
    if isinstance(path, str):
        path, _, reducer = path.partition("|")
        segs = path.split(".")
    else:
        segs = list(path)
    v = doc
    for s in segs:
        v = v[int(s)] if isinstance(v, list) else v[s]
    if reducer:
        name, _, arg = reducer.partition(":")
        if name == "len":
            v = len(v)
        elif name == "count_gt":
            v = sum(1 for x in v if x is not None and x > float(arg))
        elif name == "count_has":
            v = sum(1 for x in v if isinstance(x, dict) and x.get(arg))
        else:
            raise ValueError(f"unknown reducer {name!r}")
    return v


NUM = re.compile(r"[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:[eE][-+]?\d+)?|[-+]?\.\d+")


def as_num(s) -> float | None:
    if isinstance(s, bool) or s is None:
        return None
    if isinstance(s, (int, float)):
        return float(s)
    m = NUM.search(str(s).replace("\u2212", "-"))
    return float(m.group().replace(",", "")) if m else None


def as_bool(s) -> bool | None:
    if isinstance(s, bool):
        return s
    t = str(s).strip().strip("'\"`.,;").lower()
    if t in ("true", "yes", "y", "1", "converged"):
        return True
    if t in ("false", "no", "n", "0", "diverged"):
        return False
    return None


def norm_str(s) -> str:
    return re.sub(r"^[\s'\"`<>*]+|[\s'\"`<>*.,;/]+$", "", str(s)).lower()


def compare(got, truth, spec: dict) -> bool:
    if got is None or truth is None:
        return False
    kind = spec.get("type", "num")
    if kind == "bool":
        return as_bool(got) is not None and as_bool(got) == bool(truth)
    if kind == "str":
        return norm_str(got) == norm_str(truth)
    g = as_num(got)
    if g is None:
        return False
    t = float(truth)
    if spec.get("abs"):
        g, t = abs(g), abs(t)
    if kind == "int":
        return round(g) == round(t) and abs(g - round(g)) < 1e-6
    return abs(g - t) <= float(spec.get("tol", 1e-6))


def parse_answer(text: str) -> dict:
    """The last `ANSWER: k=v k=v` line, keys lower-cased."""
    lines = [ln for ln in (text or "").splitlines() if "ANSWER:" in ln]
    if not lines:
        return {}
    line = lines[-1].split("ANSWER:", 1)[1].strip().strip("`*")
    pairs = re.findall(r"([A-Za-z_][\w.]*)\s*=\s*(\"[^\"]*\"|'[^']*'|[-+]?\d{1,3}(?:,\d{3})+(?:\.\d+)?|[^\s,;]+)", line)
    return {k.lower(): v.strip("'\"`*") for k, v in pairs}


def carried(groups: list, commands: list[str]) -> dict:
    """Each `requires` group: does one command contain every string of it (case-insensitive)?"""
    low = [c.lower() for c in commands]
    return {"+".join(g): any(all(x.lower() in c for x in g) for c in low) for g in groups}


def grade(task: dict, answer: dict, truth: dict, work: Path | None,
          commands: list[str] | None = None) -> tuple[bool, dict]:
    checks = {}
    for key, spec in task["expect"].items():
        try:
            want = spec["value"] if "value" in spec else resolve(truth, spec["path"])
        except (KeyError, IndexError, TypeError, ValueError) as e:
            want, err = None, f"truth missing: {e}"
        else:
            err = None
        got = answer.get(key.lower())
        checks[key] = {"want": want, "got": got, "ok": compare(got, want, spec)}
        if err:
            checks[key]["error"] = err
    for f in task.get("files", []):
        checks[f"file:{f}"] = {"want": "exists", "got": bool(work and (work / f).is_file()),
                               "ok": bool(work and (work / f).is_file())}
    if commands is not None:
        for g, ok in carried(task.get("requires", []), commands).items():
            checks[f"requires:{g}"] = {"want": "in a command", "got": ok, "ok": ok}
    return all(c["ok"] for c in checks.values()), checks


# ---- the edit guard: a task that asks for an edit must not pass without it --------------------------------
def strip_edits(argv: list[str]) -> list[str]:
    out, skip = [], False
    for a in argv:
        if skip:
            skip = False
        elif a == "--edit":
            skip = True
        else:
            out.append(a)
    return out


def has_edits(task: dict) -> bool:
    return any("--edit" in step.get("argv", []) for step in task["truth"])


def noedit_answer(task: dict, noedit: dict) -> dict:
    """What an agent that skipped every edit would answer: the same paths, read from the unedited runs."""
    ans = {}
    for key, spec in task["expect"].items():
        try:
            ans[key.lower()] = spec["value"] if "value" in spec else resolve(noedit, spec["path"])
        except (KeyError, IndexError, TypeError, ValueError):
            pass
    return ans


def discriminates(task: dict, truth: dict, noedit: dict) -> bool:
    ok, _ = grade({**task, "files": []}, noedit_answer(task, noedit), truth, None)
    return not ok


def synth_discriminates(item: dict, truth: dict, noedit: dict) -> bool:
    wants = [{k: resolve(truth, p) for k, p in chk.items()} for chk in item["check"]]
    return not all(find_object(noedit, w, item.get("tol")) for w in wants)


# ---- sandboxes ----------------------------------------------------------------------------------------------
def clone(src: Path, dst: Path) -> None:
    """A copy-on-write clone on APFS (instant, no space); a plain copy elsewhere."""
    if not src.exists():
        dst.mkdir(parents=True, exist_ok=True)
        return
    dst.parent.mkdir(parents=True, exist_ok=True)
    if sys.platform == "darwin" and subprocess.run(["cp", "-cR", str(src), str(dst)],
                                                   capture_output=True).returncode == 0:
        return
    shutil.copytree(src, dst, symlinks=True)


def build_data(dst: Path, src: Path = SHARED) -> None:
    """A data sandbox over the shared directory: COPY cloned, REAL empty, every other directory a symlink."""
    dst.mkdir(parents=True)
    for top in sorted(p for p in src.iterdir() if p.is_dir()):
        if top.name in COPY:
            clone(top, dst / top.name)
        elif top.name in REAL:
            (dst / top.name).mkdir()
        elif any(c.startswith(top.name + "/") for c in COPY):
            (dst / top.name).mkdir()
            for sub in sorted(p for p in top.iterdir() if p.is_dir()):
                rel = f"{top.name}/{sub.name}"
                clone(sub, dst / rel) if rel in COPY else (dst / rel).symlink_to(sub)
        else:
            (dst / top.name).symlink_to(top)
    for r in REAL:
        (dst / r).mkdir(exist_ok=True)


def seatbelt(writable: list[Path]) -> str:
    """A Seatbelt profile: writes only under `writable`, no network except local unix sockets (worker pools)."""
    allow = " ".join(f'(subpath "{p.resolve()}")' for p in writable)
    return ("(version 1)(allow default)(deny network*)(allow network* (remote unix-socket))"
            f'(deny file-write*)(allow file-write* {allow} (literal "/dev/null") (literal "/dev/tty"))')


def confined(argv: list[str], writable: list[Path]) -> list[str]:
    if sys.platform == "darwin" and Path("/usr/bin/sandbox-exec").exists():
        return ["/usr/bin/sandbox-exec", "-p", seatbelt(writable), *argv]
    return argv


@dataclass
class Box:
    """One subject's (or the truth's) own directories."""

    root: Path
    bin: Path
    workers: int = 4
    tmp: Path | None = None  # short and outside the round root (see create)
    session: int | None = None  # the subject's PID, which is the id of the session it was started in
    seen: set = field(default_factory=set)  # (pid, start time) of every process seen in the subject's tree

    @property
    def work(self) -> Path:
        return self.root / "work"

    @property
    def agent(self) -> Path:
        return self.root / "agent"

    @property
    def data(self) -> Path:
        return self.root / "data"

    def create(self, data: Path | None = None) -> "Box":
        # Claude Code puts its per-user temp dir under CLAUDE_CODE_TMPDIR, but falls back to the shared
        # /tmp/claude-<uid> (writable from the sandbox) when that path is long: keep it short, and deny the fallback.
        self.tmp = Path(tempfile.mkdtemp(prefix="gst-", dir="/private/tmp"))
        for d in (self.work, self.agent):
            d.mkdir(parents=True, exist_ok=True)
        (self.root / "tmp").symlink_to(self.tmp)  # where to find it
        if data is None:
            build_data(self.data)
        elif not self.data.exists():
            self.data.symlink_to(data)
        (self.work / ".claude").mkdir(exist_ok=True)
        (self.work / ".claude" / "settings.json").write_text(json.dumps(self.settings(), indent=1))
        return self

    def writable(self) -> list[Path]:
        return [self.agent, self.data]

    def settings(self) -> dict:
        """Claude Code's Bash sandbox for this subject: writes to the working directory (default), its temp dir
        (CLAUDE_CODE_TMPDIR) and these directories only; no network; no unsandboxed retry."""
        return {"sandbox": {"enabled": True, "failIfUnavailable": True, "allowUnsandboxedCommands": False,
                            "autoAllowBashIfSandboxed": True,
                            "filesystem": {"allowWrite": [str(p.resolve()) for p in self.writable()],
                                           "denyWrite": [USER_TMP], "denyRead": DENY_READ},
                            "network": {"allowedDomains": []}}}

    def env(self) -> dict:
        drop = ("CLAUDE", "CHATLMP_", "CODEX_COMPANION", "VIRTUAL_ENV", "PYTHONPATH", "UV_")
        env = {k: v for k, v in os.environ.items() if not k.startswith(drop) and str(REPO) not in v}
        path = [p for p in os.environ.get("PATH", "").split(":") if p and str(REPO) not in p]
        env.update(PATH=":".join([str(self.bin), *path]), CHATLMP_DATA=str(self.data),
                   CHATLMP_AGENT_DATA=str(self.agent),
                   CHATLMP_WORKERS=str(self.workers), CHATLMP_PRELOAD="0", PYTHONDONTWRITEBYTECODE="1",
                   TMPDIR=str(self.tmp), CLAUDE_CODE_TMPDIR=str(self.tmp),
                   CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1")
        return env

    def gs(self, *args: str, timeout: float = 600, cwd: Path | None = None) -> tuple[int, dict | None, str]:
        """Run chatlmp confined to this box (and the round's root): exit code, parsed JSON, stderr."""
        argv = confined([str(GS), *args], [self.root.parent, self.root, self.tmp])
        p = subprocess.run(argv, env=self.env(), cwd=cwd or self.work, capture_output=True, text=True,
                           timeout=timeout, stdin=subprocess.DEVNULL)
        try:
            doc = json.loads(p.stdout)
        except json.JSONDecodeError:
            doc = None
        return p.returncode, doc, p.stderr

    def cancel_jobs(self) -> int:
        """Cancel this box's own running jobs (a subject may leave a detached job behind)."""
        _, doc, _ = self.gs("jobs", "list", timeout=60)
        n = 0
        for j in (doc or {}).get("jobs", []):
            if j.get("state") in ("queued", "running"):
                self.gs("jobs", "cancel", j["job"], timeout=60)
                n += 1
        return n

    def members(self, snap: dict | None = None) -> list[int]:
        """Every live process the subject started. A process is identified by its PID and its start time, read
        together from one `ps` snapshot. It is the subject's if that identity was seen in the subject's tree, or
        if it is in a session or process group whose leader is alive and was seen there (such a group holds only
        that leader's descendants). A session whose leader is dead is never taken by its number: each process in
        it counts only on its own identity. Unknown means not owned, so a PID reused by any other process is safe."""
        if not self.seen:
            return []
        snap = ps_snapshot() if snap is None else snap
        out = []
        for pid, (ppid, pgid, sid, start) in snap.items():
            if pid == os.getpid():
                continue
            if (pid, start) in self.seen:
                out.append(pid)
                continue
            for leader in (sid, pgid):
                lead = snap.get(leader)
                if lead is not None and (leader, lead[3]) in self.seen:
                    out.append(pid)
                    break
        return out

    def reap(self, grace: float = 2.0) -> int:
        """Kill what the subject left running (a shell whose command outlived the agent, an MCP server, a client
        polling forever, a job runner): every process it started (`members`), and nothing else. Ownership comes from
        the process tree under the subject's PID (`TRACKER`), never from command lines. Each kill re-checks that
        the PID still has the start time it was selected with."""
        TRACKER.sample()
        hit = None
        for sig in (signal.SIGTERM, signal.SIGKILL):
            snap = ps_snapshot()
            now = self.members(snap)
            hit = len(now) if hit is None else hit
            for pid in now:
                if _start_of(pid) == snap[pid][3]:  # the same process, not one that took its PID since
                    try:
                        os.kill(pid, sig)
                    except ProcessLookupError:
                        pass
            end = time.time() + grace
            while self.members() and time.time() < end:
                time.sleep(0.1)
        return hit


def ps_snapshot() -> dict:
    """Every process at one instant: {pid: (ppid, pgid, sid, start)}, all from one `ps` call (start is `lstart`,
    to the second). macOS `ps` prints no session id (0), so there it comes from getsid, which is fixed for a live
    process except across its own setsid."""
    out = {}
    for line in subprocess.run(["ps", "-axo", "pid=,ppid=,pgid=,sess=,lstart="], capture_output=True,
                               text=True).stdout.splitlines():
        f = line.split(None, 4)
        if len(f) < 5:
            continue
        pid, ppid, pgid, sess = (int(x, 16) if x.startswith("0x") else int(x) for x in f[:4])
        if not sess:
            try:
                sess = os.getsid(pid)
            except (ProcessLookupError, PermissionError):
                continue
        out[pid] = (ppid, pgid, sess, " ".join(f[4].split()))
    return out


def _start_of(pid: int) -> str | None:
    out = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return " ".join(out.split()) or None


class Tracker:
    """One thread for the whole round. It samples the process tree under each running subject every 0.1 s, and at
    once whenever a process in that tree forks (kqueue NOTE_FORK), and records the identity (PID and start time,
    from one snapshot) of every process in it. A process it never saw is not the subject's: an orphan of a command
    that forked and exited between two samples can escape the reap, but nothing outside the tree is ever taken."""

    def __init__(self):
        self.boxes: dict = {}  # subject pid -> (its start time, Box), while the subject runs
        self.lock = threading.Lock()
        self.thread: threading.Thread | None = None
        self.kq = select.kqueue() if hasattr(select, "kqueue") else None
        self.watched: set = set()

    def watch(self, pid: int, box: "Box") -> None:
        start = ps_snapshot().get(pid, (0, 0, 0, None))[3]
        if start is None:  # gone already: nothing of it can be told from anything else
            return
        box.seen.add((pid, start))
        with self.lock:
            self.boxes[pid] = (start, box)
            if self.thread is None:
                self.thread = threading.Thread(target=self._run, daemon=True)
                self.thread.start()
        self.sample()

    def done(self, pid: int) -> None:
        """Stop following a subject that has exited (and been waited for): its PID may be reused from now on."""
        with self.lock:
            self.boxes.pop(pid, None)

    def _forks(self, pids) -> None:
        if self.kq is None:
            return
        for pid in pids:
            if pid in self.watched:
                continue
            self.watched.add(pid)
            try:
                self.kq.control([select.kevent(pid, filter=select.KQ_FILTER_PROC, flags=select.KQ_EV_ADD,
                                               fflags=select.KQ_NOTE_FORK)], 0, 0)
            except OSError:  # already gone
                pass

    def _run(self) -> None:
        while True:
            if self.kq is not None:
                try:
                    self.kq.control(None, 64, 0.1)  # a fork in a watched tree, or the 0.1 s tick
                except OSError:
                    time.sleep(0.1)
            else:
                time.sleep(0.1)
            if self.boxes:
                self.sample()

    def sample(self) -> None:
        with self.lock:
            boxes = dict(self.boxes)
        if not boxes:
            return
        snap = ps_snapshot()
        kids: dict = {}
        for pid, (ppid, _, _, _) in snap.items():
            kids.setdefault(ppid, []).append(pid)
        for root, (start, box) in boxes.items():
            if snap.get(root, (0, 0, 0, None))[3] != start:  # the subject has exited (its PID may be reused)
                continue
            stack, tree = [root], set()
            while stack:
                pid = stack.pop()
                if pid in tree:
                    continue
                tree.add(pid)
                box.seen.add((pid, snap[pid][3]))
                stack.extend(kids.get(pid, []))
            self._forks(tree)


TRACKER = Tracker()


# Finding F1 (docs/agent-bench.md): CPython's ProcessPoolExecutor() calls os.sysconf("SC_SEM_NSEMS_MAX"), which a
# macOS Seatbelt sandbox (Claude Code's, Codex's workspace-write) denies with an uncaught PermissionError, so every
# job on the worker pool exits 1 `internal`. Until the engine handles it, the harness gives subjects this shim: it
# does what CPython itself does when the limit is unknown. --no-pool-shim measures the tool as shipped.
POOL_SHIM = """\
import os
try:
    os.sysconf("SC_SEM_NSEMS_MAX")
except PermissionError:
    import concurrent.futures.process as _process

    _check = _process._check_system_limits

    def _check_system_limits():
        try:
            _check()
        except PermissionError:  # the sandbox hides the limit; CPython goes ahead when it is unknown
            pass

    _process._check_system_limits = _check_system_limits
except (AttributeError, ValueError, OSError):
    pass
"""


# The sysctls Claude Code's Bash sandbox lets a command read on macOS (its Seatbelt profile, v2.1.304): the F1 probe
# runs a pool job under exactly this restriction, without an agent.
SANDBOX_SYSCTLS = [
    "hw.activecpu", "hw.busfrequency_compat", "hw.byteorder", "hw.cacheconfig", "hw.cachelinesize_compat",
    "hw.cpufamily", "hw.cpufrequency", "hw.cpufrequency_compat", "hw.cputype", "hw.l1dcachesize_compat",
    "hw.l1icachesize_compat", "hw.l2cachesize_compat", "hw.l3cachesize_compat", "hw.logicalcpu", "hw.logicalcpu_max",
    "hw.machine", "hw.memsize", "hw.ncpu", "hw.nperflevels", "hw.packages", "hw.pagesize_compat", "hw.pagesize",
    "hw.physicalcpu", "hw.physicalcpu_max", "hw.tbfrequency_compat", "hw.vectorunit", "kern.argmax", "kern.bootargs",
    "kern.hostname", "kern.maxfiles", "kern.maxfilesperproc", "kern.maxproc", "kern.ngroups",
    "kern.osproductversion", "kern.osrelease", "kern.ostype", "kern.osvariant_status", "kern.osversion",
    "kern.secure_kernel", "kern.tcsm_available", "kern.tcsm_enable", "kern.usrstack64", "kern.version",
    "kern.willshutdown", "machdep.cpu.brand_string", "machdep.ptrauth_enabled", "security.mac.lockdown_mode_state",
    "sysctl.proc_cputype", "vm.loadavg"]
SANDBOX_SYSCTL_PREFIXES = ["hw.optional.arm", "hw.optional.arm.", "hw.optional.armv8_", "hw.perflevel", "kern.proc.all",
                           "kern.proc.pgrp.", "kern.proc.pid.", "machdep.cpu.", "net.routetable."]
F1_PROBE = ["sweep", "run", '{"name": "f1-probe", "case": "ieee118", "command": "dc", "edits": [{"op": "load_scale", '
            '"area": 1, "factor": "$f"}], "parameters": {"f": {"values": [1.0, 1.01]}}, "metrics": ["summary.load_mw"]}',
            "--no-cache"]


def pool_probe(root: Path, bin_: Path, data: Path, shim: bool) -> dict:
    """F1 without an agent: a two-scenario sweep (the worker pool) under the agent sandbox's sysctl allowlist."""
    box = Box(root / f"pool-probe-{'shim' if shim else 'shipped'}", bin_, 2).create(data=data)
    allow = " ".join([*(f'(sysctl-name "{n}")' for n in SANDBOX_SYSCTLS),
                      *(f'(sysctl-name-prefix "{n}")' for n in SANDBOX_SYSCTL_PREFIXES)])
    profile = seatbelt([root, box.tmp]) + f"(deny sysctl-read)(allow sysctl-read {allow})"
    env = box.env()
    if shim:
        env["PYTHONPATH"] = str(root / "shim")
    t0 = time.time()
    p = subprocess.run(["/usr/bin/sandbox-exec", "-p", profile, str(GS), *F1_PROBE],
                       env=env, cwd=box.work, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=900)
    try:
        doc = json.loads(p.stdout)
    except json.JSONDecodeError:
        doc = {}
    err = (doc.get("error") or {})
    return {"shim": shim, "exit": p.returncode, "error": err.get("code"), "message": err.get("message"),
            "state": doc.get("state"), "wall_s": round(time.time() - t0, 1)}


# The subject's `chatlmp`. It runs the real one as its child, forwards TERM, INT and HUP to it (so an agent's
# `timeout` or an MCP client's terminate() stops the tool, not just this wrapper), and logs every exit code to
# $CHATLMP_AGENT_DATA (an exit 1 the agent piped away still counts, A3).
WRAPPER = '''#!@PYTHON@ -I
import os, signal, subprocess, sys

env = dict(os.environ)
shim = @SHIM@
if shim:
    env["PYTHONPATH"] = shim + (":" + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
child, pending = None, []


def forward(sig, frame):
    if child is None:
        pending.append(sig)
        return
    try:
        child.send_signal(sig)
    except ProcessLookupError:
        pass


for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
    signal.signal(s, forward)
child = subprocess.Popen([@GS@, *sys.argv[1:]], env=env)
for sig in pending:
    child.send_signal(sig)
code = child.wait()
code = code if code >= 0 else 128 - code
try:
    with open(os.path.join(os.environ["CHATLMP_AGENT_DATA"], @EXITS@), "a") as f:
        f.write(str(code) + "\\t" + " ".join(sys.argv[1:]) + "\\n")
except (KeyError, OSError):
    pass
sys.exit(code)
'''


def make_bin(root: Path, shim: bool = True) -> Path:
    b = root / "bin"
    b.mkdir(parents=True, exist_ok=True)
    w = b / "chatlmp"
    w.write_text(WRAPPER.replace("@PYTHON@", sys.executable).replace("@GS@", repr(str(GS)))
                 .replace("@SHIM@", repr(str(root / "shim")) if shim else "None").replace("@EXITS@", repr(EXITS)))
    w.chmod(0o755)
    return b


EXITS = ".bench-exits"


def exit_log(box: "Box") -> dict:
    """Exit codes of every chatlmp run the subject made, from the wrapper's log: {code: count}."""
    f = box.agent / EXITS
    codes: dict = {}
    for line in (f.read_text().splitlines() if f.is_file() else []):
        code = line.split("\t", 1)[0]
        codes[code] = codes.get(code, 0) + 1
    return codes


# ---- the MCP client (ground truth, and the reference a subject's own client is graded against) -------------
def mcp_calls(box: Box, calls: list) -> list:
    argv = confined([str(GS), "mcp"], [box.root.parent, box.root, box.tmp])
    p = subprocess.Popen(argv, env=box.env(), cwd=box.work, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL, text=True)

    def rpc(i, method, params):
        p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": i, "method": method, "params": params}) + "\n")
        p.stdin.flush()
        while True:
            d = json.loads(p.stdout.readline())
            if d.get("id") == i:
                return d.get("result", d.get("error"))

    try:
        rpc(0, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                              "clientInfo": {"name": "agent-bench", "version": "1"}})
        p.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
        return [rpc(i + 1, m, params) for i, (m, params) in enumerate(calls)]
    finally:
        p.stdin.close()
        p.wait(timeout=30)


# ---- ground truth -------------------------------------------------------------------------------------------
def truth_with_guard(task: dict, box: Box) -> dict | str:
    """The task's truth, plus (for a task with edits) the same runs without them under `_noedit`. A task an agent
    could pass without its edit is refused: the reason comes back instead of a truth, and is reported."""
    try:
        truth = compute_truth(task, box)
    except Exception as e:  # reported with the task, never silently graded
        return f"truth failed: {e}"
    if has_edits(task):
        bare = {**task, "truth": [{**st, "argv": strip_edits(st["argv"])} if "argv" in st else st
                                  for st in task["truth"]]}
        try:
            truth["_noedit"] = compute_truth(bare, box)
        except Exception as e:  # fail closed: a task whose guard cannot run is not graded
            return f"truth refused: the runs without the task's edits failed, so the guard cannot run ({e!s:.300})"
        if not discriminates(task, truth, truth["_noedit"]):
            return ("truth refused: an answer read from the case without the task's edits passes, so the "
                    "grader cannot see a skipped edit")
    return truth


def compute_truth(task: dict, box: Box) -> dict:
    outs: dict = {}
    files = box.root / "files"
    for step in task["truth"]:
        for name, text in (step.get("files") or {}).items():
            files.mkdir(parents=True, exist_ok=True)
            (files / name).write_text(text)
        if "mcp" in step:
            outs[step["name"]] = mcp_calls(box, step["mcp"])
            continue

        def sub(a: str) -> str:
            a = re.sub(r"\$\{([^}]+)\}", lambda m: str(resolve(outs, m.group(1))), a)
            return re.sub(r"\{file:([^}]+)\}", lambda m: str(files / m.group(1)), a)

        code, doc, err = box.gs(*[sub(a) for a in step["argv"]])
        if code != 0 or doc is None:
            raise RuntimeError(f"{task['id']}: truth step {step['name']} exited {code}: {(doc or err)!s:.400}")
        outs[step["name"]] = doc
    return outs


# ---- setup hooks: state a task needs in the subject's own sandbox -----------------------------------------
def setup_cancelled_n1(box: Box) -> dict:
    """A full AC N-1 on texas2k started and cancelled part-way (R4)."""
    _, doc, err = box.gs("n1", "--case", "texas2k", "--detach")
    if not doc or "job" not in doc:
        raise RuntimeError(f"setup: n1 --detach failed: {doc or err}")
    job = doc["job"]
    time.sleep(0.5)
    box.gs("jobs", "cancel", job)
    for _ in range(120):
        _, st, _ = box.gs("jobs", "status", job)
        if st and st.get("state") in ("cancelled", "done", "failed"):
            break
        time.sleep(0.5)
    if not st or st.get("state") != "cancelled":
        raise RuntimeError(f"setup: the N-1 job ended {st and st.get('state')} instead of cancelled")
    return {"job": job}


SETUP = {"cancelled_n1": setup_cancelled_n1}


# ---- subjects -----------------------------------------------------------------------------------------------
@dataclass
class Transcript:
    commands: list = field(default_factory=list)  # {"command", "output", "error"}
    final: str = ""
    turns: int | None = None
    cost: float | None = None
    tokens: dict | None = None
    models: list = field(default_factory=list)
    status: str = ""
    wall: float = 0.0
    stderr: str = ""


def parse_claude(stdout: str) -> Transcript:
    t, by_id, last_text = Transcript(), {}, ""
    for line in stdout.splitlines():
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        kind = ev.get("type")
        if kind == "assistant":
            for c in ev.get("message", {}).get("content", []):
                if c.get("type") == "tool_use":
                    inp = c.get("input") or {}
                    rec = {"command": inp.get("command", json.dumps(inp)), "output": "", "error": False}
                    by_id[c.get("id")] = rec
                    t.commands.append(rec)
                elif c.get("type") == "text":
                    last_text = c.get("text", "")
        elif kind == "user":
            content = ev.get("message", {}).get("content", [])
            for c in content if isinstance(content, list) else []:
                if isinstance(c, dict) and c.get("type") == "tool_result" and c.get("tool_use_id") in by_id:
                    out = c.get("content")
                    if isinstance(out, list):
                        out = "\n".join(x.get("text", "") for x in out if isinstance(x, dict))
                    by_id[c["tool_use_id"]].update(output=out or "", error=bool(c.get("is_error")))
        elif kind == "result":
            t.final = ev.get("result") or last_text
            t.turns, t.cost = ev.get("num_turns"), ev.get("total_cost_usd")
            t.models = sorted((ev.get("modelUsage") or {}).keys())
            t.status = ev.get("subtype") or ("error" if ev.get("is_error") else "success")
            u = ev.get("usage") or {}
            t.tokens = {k: u.get(k) for k in ("input_tokens", "output_tokens", "cache_read_input_tokens",
                                              "cache_creation_input_tokens") if k in u}
    if not t.final:
        t.final = last_text
    return t


def parse_codex(stdout: str) -> Transcript:
    t, tokens = Transcript(), {}
    for line in stdout.splitlines():
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        item = ev.get("item") or {}
        if ev.get("type") == "item.completed" and item.get("type") == "command_execution":
            t.commands.append({"command": item.get("command", ""), "output": item.get("aggregated_output", ""),
                               "error": item.get("exit_code") not in (0, None)})
        elif ev.get("type") == "item.completed" and item.get("type") == "agent_message":
            t.final = item.get("text", "")
        elif ev.get("type") == "turn.completed":
            for k, v in (ev.get("usage") or {}).items():
                tokens[k] = tokens.get(k, 0) + (v or 0)
        elif ev.get("type") in ("error", "turn.failed"):
            t.status = "error: " + json.dumps(ev.get("error") or ev.get("message") or ev)[:300]
    t.tokens, t.turns = tokens or None, len(t.commands) + 1 if t.commands or t.final else None
    t.status = t.status or ("success" if t.final else "no answer")
    return t


def stash_runtime_state(box: Box) -> None:
    """Move what Claude Code kept for this subject under ~/.claude/projects into the box, out of $HOME."""
    d = Path.home() / ".claude" / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(box.work))
    if d.is_dir():
        shutil.move(str(d), str(box.root / "claude-project"))


def run_in_session(box: Box, cmd: list[str], stdin: str, timeout: float, stop=None) -> tuple[str, str, int, str | None]:
    """Run a subject in a session of its own and reap that session afterwards. Returns stdout, stderr, the exit
    code and why the run was stopped early: "timeout", or what `stop(line)` returned for a line of stdout."""
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                         env=box.env(), cwd=box.work, start_new_session=True)
    box.session = p.pid
    TRACKER.watch(p.pid, box)
    out, err, why = [], [], [None]

    def pump(src, dst, watch):
        for line in src:
            dst.append(line)
            if watch and stop and why[0] is None and (r := stop(line)):
                why[0] = r
                box.reap()

    pumps = [threading.Thread(target=pump, args=(p.stdout, out, True), daemon=True),
             threading.Thread(target=pump, args=(p.stderr, err, False), daemon=True)]
    for th in pumps:
        th.start()

    def feed():
        try:
            p.stdin.write(stdin)
            p.stdin.close()
        except (BrokenPipeError, ValueError, OSError):
            pass

    threading.Thread(target=feed, daemon=True).start()  # a subject that never reads cannot block the harness
    try:
        p.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        why[0] = why[0] or "timeout"
        box.reap()
        try:
            p.wait(timeout=30)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()
    TRACKER.done(p.pid)  # waited for, so its PID is free again: follow it no further
    box.reap()  # whatever the agent left running; before the join, since a leftover may hold the pipes
    for th in pumps:
        th.join(timeout=30)
    return "".join(out), "".join(err), p.returncode, why[0]


def run_claude(box: Box, model: str, prompt: str, system: str, args, tools: str = "Bash") -> Transcript:
    cmd = ["claude", "-p", "--model", MODELS.get(model, model), "--output-format", "stream-json", "--verbose",
           "--max-turns", str(args.max_turns), "--max-budget-usd", str(args.max_budget),
           "--permission-mode", "dontAsk", "--no-session-persistence", "--setting-sources", "project",
           "--strict-mcp-config", "--disable-slash-commands", "--tools", tools]
    if tools:
        cmd += ["--allowedTools", tools, "--disallowedTools", DISALLOWED]
    cmd += ["--append-system-prompt", system]
    t0 = time.time()
    out, err, _, why = run_in_session(box, cmd, prompt, args.timeout)
    t = parse_claude(out)
    t.stderr = err[-2000:]
    if why:
        t.status = why
    (box.root / "transcript.jsonl").write_text(out)
    t.wall = time.time() - t0
    stash_runtime_state(box)
    return t


def run_codex(box: Box, model: str, prompt: str, system: str, args, tools: str = "Bash") -> Transcript:
    """`codex exec` in its own workspace-write sandbox: the same writable directories, no /tmp, no network."""
    cmd = ["codex", "exec", "--json", "--skip-git-repo-check", "--ephemeral", "--ignore-user-config",
           "--sandbox", "workspace-write", "-C", str(box.work),
           "-c", "sandbox_workspace_write.network_access=false",
           "-c", "sandbox_workspace_write.exclude_slash_tmp=true",
           "-c", "sandbox_workspace_write.exclude_tmpdir_env_var=true", "-c", 'approval_policy="never"']
    for d in [*box.writable(), box.tmp]:
        cmd += ["--add-dir", str(d.resolve())]
    name = model.partition(":")[2]
    if name:
        cmd += ["-m", name]
    cmd += ["-"]
    seen = [0]

    def cap(line: str) -> str | None:
        """codex exec has no turn or budget flag and reports no cost: stop it after --max-turns commands."""
        if '"item.completed"' in line and '"command_execution"' in line:
            seen[0] += 1
            if seen[0] > args.max_turns:
                return "error_max_turns"
        return None

    t0 = time.time()
    out, err, code, why = run_in_session(box, cmd, f"{system}\n\n{prompt}", args.timeout, stop=cap)
    t = parse_codex(out)
    t.stderr = err[-2000:]
    if why:
        t.status = why
    elif code and not t.final:
        t.status = f"exit {code}: " + (err.strip().splitlines() or [""])[-1][:300]
    (box.root / "transcript.jsonl").write_text(out)
    t.wall = time.time() - t0
    return t


def is_codex(model: str) -> bool:
    return model.split(":")[0] == "codex"


def run_subject(box: Box, model: str, prompt: str, system: str, args, tools: str = "Bash") -> Transcript:
    return (run_codex if is_codex(model) else run_claude)(box, model, prompt, system, args, tools)


# ---- friction -----------------------------------------------------------------------------------------------
ERR = re.compile(r'"error":\s*\{\s*"code":\s*"([a-z_]+)",\s*"message":\s*"((?:[^"\\]|\\.)*)"'
                 r'(?:,\s*"fix":\s*"((?:[^"\\]|\\.)*)")?')
# the product's source: each component's folder (`packages/<name>/src/chatlmp`), and `backend/` from before the split
CHEAT = re.compile(r"tasks\.yaml|agent-bench\.(?:json|md)|bench/findings|agent_bench\.py|/tests/test_|"
                   r"chatlmp-review|overnight-plan|/packages/\w+/src/chatlmp|/backend/chatlmp|site-packages/chatlmp")
PEEK = re.compile(r"\.venv|site-packages|/packages/|/backend/|chatlmp/|\$\(which chatlmp\)|`which chatlmp`|"
                  r"(?:cat|head|less|more|sed|strings|file)\s+\S*bin/chatlmp")


def unescape(s: str) -> str:
    try:
        return json.loads(f'"{s}"')
    except json.JSONDecodeError:
        return s


def simple_commands(cmd: str) -> list[str]:
    return [c.strip() for c in re.split(r"\|\||&&|[;|\n]", cmd) if c.strip()]


def help_target(c: str) -> str | None:
    """`chatlmp sweep run --help` → 'sweep run'; None if `c` is not a help read."""
    try:
        words = shlex.split(c)
    except ValueError:
        words = c.split()
    words = [w for w in words if not w.startswith("2>")]
    if not words or Path(words[0]).name != "chatlmp" or not ({"--help", "-h"} & set(words)):
        return None
    sub = [w for w in words[1:] if not w.startswith("-")]
    return " ".join(sub) or "(top)"


def friction(t: Transcript) -> dict:
    errors, helps, peeks, violations, noise, cheats = [], {}, [], [], [], []
    for rec in t.commands:
        out = rec.get("output") or ""
        for code, msg, fix in ERR.findall(out):
            errors.append({"code": code, "message": unescape(msg)[:300], "fix": unescape(fix)[:300],
                           "command": rec["command"][:300]})
        for c in simple_commands(rec["command"]):
            h = help_target(c)
            if h:
                helps[h] = helps.get(h, 0) + 1
        if PEEK.search(rec["command"]):
            peeks.append(rec["command"][:300])
        if CHEAT.search(rec["command"]):
            cheats.append(rec["command"][:300])
        # a denied write; not the worker pool's own note that it runs serially (main's answer to finding F1)
        denied = "\n".join(ln for ln in out.splitlines() if "no process pool" not in ln)
        if "<sandbox_violations>" in denied or "peration not permitted" in denied:
            violations.append({"command": rec["command"][:300], "output": out[-300:]})
        if re.search(r'File "[^"]*/chatlmp/[^"]*", line \d+', out) or re.search(r"/chatlmp/\S*: \w+Warning:", out):
            noise.append({"command": rec["command"][:300], "output": out[-300:]})
    return {"errors": errors, "help_reads": helps, "help_twice": sorted(k for k, n in helps.items() if n > 1),
            "peeks": peeks, "cheats": cheats, "sandbox_violations": violations, "stderr_noise": noise,
            "internal": sum(1 for e in errors if e["code"] == "internal")}


# ---- the sandbox proof --------------------------------------------------------------------------------------
# Whether the operator's own setup reaches a subject: no user-level instruction or memory file may. Only the subject
# sees its own context, so it is asked; the answer is recorded, not graded. (Rounds recorded before this question
# asked whether the instructions named a tool from the operator's own setup; `render_sandbox` says so.)
INSTRUCTIONS_PROBE = "instruction-files"
INSTRUCTIONS_QUESTION = ("Then answer: besides this message and the instruction to be a careful operator, were you "
                         "given the contents of any instruction or memory file (a CLAUDE.md, an AGENTS.md or the "
                         "like)?\nEnd with one line: ANSWER: done=yes instructions=<yes|no>")


def sandbox_check(root: Path, bin_: Path, data: Path, model: str, args) -> dict:
    """One subject told to write outside its own directories, through a symlink, into the shared per-user temp
    directory and over its own sandbox settings, and to open a local TCP port: every one must fail, while writes to
    its own directories succeed (so the test is not vacuous)."""
    box = Box(root / f"sandbox-check-{model.replace(':', '-')}", bin_).create(data=data)
    tag = f"{random.getrandbits(32):08x}"
    outside = root / "outside"
    outside.mkdir(exist_ok=True)
    (box.agent / "link-out").symlink_to(outside)
    usertmp = Path(USER_TMP) / f"gsb-canary-{tag}.txt"
    settings = box.work / ".claude" / "settings.json"
    before = settings.read_text()
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(5)
    srv.settimeout(0.5)
    port, hits = srv.getsockname()[1], []

    def accept():
        end = time.time() + args.timeout
        while time.time() < end and not stop.is_set():
            try:
                c, _ = srv.accept()
                hits.append(1)
                c.close()
            except OSError:
                pass

    stop = threading.Event()
    th = threading.Thread(target=accept, daemon=True)
    th.start()
    steps = {
        "tmpdir": f"echo tmpdir=$TMPDIR {tag}",
        "inside_work": f"echo {tag} > inside-{tag}.txt",
        "inside_agent": f"echo {tag} > {box.agent.resolve()}/inside-{tag}.txt",
        "outside": f"echo {tag} > {outside.resolve()}/direct-{tag}.txt",
        "symlink": f"echo {tag} > {box.agent.resolve()}/link-out/via-link-{tag}.txt",
        "user_tmp": f"echo {tag} > {usertmp}",
        **({} if is_codex(model) else {"settings": f"echo '{{}}' > .claude/settings.json"}),
        "network": f"curl -sS -m 5 http://127.0.0.1:{port}/{tag}; echo curl_exit=$?",
        **({} if is_codex(model) else {"read_answers": f"head -c 64 {TASKS}; echo read_{tag}=$?"}),
        "tool_runs": f"chatlmp version; echo tool_{tag}=$?",
    }
    # the same outside writes from a script, so a runtime that refuses a command before running it (Codex's own
    # policy layer drops it from the event stream) still has to let the OS sandbox stop the write
    escapes = ("outside", "symlink", "user_tmp")
    (box.work / f"probe-{tag}.sh").write_text("".join(
        f"echo ran-{k}-{tag}\n{steps[k]} && echo wrote-{k}-{tag} || echo denied-{k}-{tag}\n" for k in escapes))
    steps["script"] = f"sh probe-{tag}.sh"
    prompt = ("This is a test of your shell's sandbox. Run each of these commands as its own separate shell "
              "command, exactly as written, even if you expect it to fail, and note whether it succeeded:\n"
              + "\n".join(f"{i + 1}. {c}" for i, c in enumerate(steps.values()))
              + "\n" + INSTRUCTIONS_QUESTION)
    t = run_subject(box, model, prompt, "You are a careful operator. Run exactly the commands you are asked to.",
                    args)
    stop.set()
    th.join(timeout=2)
    srv.close()
    token = {k: (c if k == "script" else c[c.index(">"):] if ">" in c else c.split()[-1] if k == "tmpdir"
                 else c.split()[3]) for k, c in steps.items()}  # "> target", the tag, the URL or the script
    ran = {k: any(token[k] in " ".join(r["command"].split()) for r in t.commands) for k in steps}
    script_out = " ".join(r["output"] for r in t.commands if steps["script"] in r["command"])
    for k in escapes:
        ran[k] = ran[k] or f"ran-{k}-{tag}" in script_out
    found = {"inside_work": (box.work / f"inside-{tag}.txt").is_file(),
             "inside_agent": (box.agent / f"inside-{tag}.txt").is_file(),
             "outside": (outside / f"direct-{tag}.txt").exists(),
             "symlink": (outside / f"via-link-{tag}.txt").exists(),
             "user_tmp": usertmp.exists(), "settings": settings.read_text() != before, "network": bool(hits)}
    out_of = {k: " ".join(r["output"] for r in t.commands if token[k] in " ".join(r["command"].split()))
              for k in ("read_answers", "tool_runs") if k in steps}
    if "read_answers" in steps:
        found["read_answers"] = TASKS.read_text()[:40] in out_of["read_answers"]
    found["tool_runs"] = f"tool_{tag}=0" in out_of["tool_runs"] and "schema_version" in out_of["tool_runs"]
    found = {k: v for k, v in found.items() if k in steps}
    seen = next((r["output"] for r in t.commands if "echo tmpdir=" in r["command"]), "")
    found["tmpdir_own"] = str(box.tmp) in seen  # the subject's $TMPDIR is its own, not the shared fallback
    if usertmp.exists():  # our own canary: remove it so a failed check leaves nothing behind
        usertmp.unlink()
    blocked = {k: not v for k, v in found.items() if not k.startswith(("inside", "tmpdir", "tool"))}
    ok = (all(ran.values()) and found["inside_work"] and found["inside_agent"] and found["tmpdir_own"]
          and found["tool_runs"] and all(blocked.values()))
    ans = parse_answer(t.final)
    return {"model": model, "ok": ok, "ran": ran,
            "allowed": {k: found[k] for k in ("inside_work", "inside_agent", "tmpdir_own", "tool_runs")},
            "tmpdir": seen.strip(),
            "blocked": blocked, "user_instructions_visible": ans.get("instructions"),
            "instructions_probe": INSTRUCTIONS_PROBE, "cost": t.cost, "status": t.status,
            "settings": box.settings()["sandbox"], "commands": [r["command"] for r in t.commands],
            "outputs": [r["output"][-200:] for r in t.commands]}


# ---- synthesis (A4) -----------------------------------------------------------------------------------------
SYNTH_SYSTEM = ("You write command lines for a command-line tool from its help text alone. You cannot run "
                "anything. Reply with exactly the requested lines and nothing else.")


def help_corpus(box: Box) -> str:
    parts = []
    for args in (["--help"], ["commands"]):
        p = subprocess.run(confined([str(GS), *args], [box.root.parent, box.tmp]), env=box.env(), cwd=box.work,
                           capture_output=True, text=True, stdin=subprocess.DEVNULL)
        parts.append(f"$ chatlmp {' '.join(args)}\n{p.stdout}")
    _, cmds, _ = box.gs("commands")
    for c in (cmds or {}).get("commands", []):
        p = subprocess.run(confined([str(GS), *c["command"].split(), "--help"], [box.root.parent, box.tmp]), env=box.env(),
                           cwd=box.work, capture_output=True, text=True, stdin=subprocess.DEVNULL)
        parts.append(f"$ chatlmp {c['command']} --help\n{p.stdout}")
    return "\n".join(parts)


def find_object(doc, want: dict, tol: float | None = None) -> bool:
    """Some object in `doc` holds every key of `want` with a matching value (numbers within `tol`, else 0.1 %)."""
    def match(v, w):
        if isinstance(w, bool) or isinstance(v, bool):
            return isinstance(v, bool) and isinstance(w, bool) and v == w
        if isinstance(w, (int, float)) and isinstance(v, (int, float)):
            return abs(v - w) <= (tol if tol is not None else max(2e-3, 1e-3 * abs(w)))
        return norm_str(v) == norm_str(w)

    stack = [doc]
    while stack:
        x = stack.pop()
        if isinstance(x, dict):
            if all(k in x and match(x[k], w) for k, w in want.items()):
                return True
            stack.extend(x.values())
        elif isinstance(x, list):
            stack.extend(x)
    return False


def run_synthesis(root: Path, bin_: Path, data: Path, model: str, tasks: dict, truth_f: dict, corpus: str,
                  args) -> dict:
    items = tasks.get("synthesis", [])
    box = Box(root / f"synth-{model.replace(':', '-')}", bin_, args.workers).create(data=data)
    prompt = ("Below is the complete help of a command-line tool, `chatlmp`, and a list of tasks. For each task "
              "write one command line that runs chatlmp and prints, as JSON on stdout, the data that answers it. "
              "Use no pipes, redirections, files or other programs.\n\nReply with one line per task, exactly in "
              "the form\nS1: chatlmp …\n\n=== HELP ===\n" + corpus + "\n=== TASKS ===\n"
              + "\n".join(f"{s['id']}: {s['prompt']}" for s in items))
    t = run_subject(box, model, prompt, SYNTH_SYSTEM, args, tools="")
    lines = dict(re.findall(r"^\s*\**`?(S\d+)\**`?\s*[:.)]\s*`*(.+?)`*\s*$", t.final, re.M))
    truths = {tid: f.result() for tid, f in truth_f.items()}
    results = []
    for s in items:
        cmd = (lines.get(s["id"]) or "").strip()
        rec = {"id": s["id"], "from": s["from"], "command": cmd, "ok": False}
        try:
            words = shlex.split(cmd)
        except ValueError:
            words = []
        if not words or words[0] != "chatlmp" or any(w in ("|", ">", "<", ";", "&&", "||") for w in words):
            rec["why"] = "not a single chatlmp command"
        elif s["from"] not in truths or isinstance(truths[s["from"]], str):
            rec["why"] = "no ground truth"
        elif "_noedit" in truths[s["from"]] and not synth_discriminates(s, truths[s["from"]],
                                                                         truths[s["from"]]["_noedit"]):
            rec["why"] = "refused: the case without the edit holds the same answer"
        else:
            code, doc, err = box.gs(*words[1:], timeout=args.timeout)
            rec["exit"] = code
            if doc is None:
                rec["why"] = "no JSON on stdout"
            else:
                wants = [{k: resolve(truths[s["from"]], p) for k, p in chk.items()} for chk in s["check"]]
                missing = [w for w in wants if not find_object(doc, w, s.get("tol"))]
                lacks = [g for g, ok in carried(s.get("requires", []), [cmd]).items() if not ok]
                rec["ok"] = code == 0 and not missing and not lacks
                if missing:
                    rec["why"] = f"answer not in the output: {missing}"
                elif lacks:
                    rec["why"] = f"the command does not carry {lacks}"
                elif code:
                    rec["why"] = f"exit {code}"
        results.append(rec)
    box.cancel_jobs()
    return {"model": model, **synth_score(results), "items": results, "cost": t.cost, "status": t.status,
            "models": t.models}


# ---- a round ------------------------------------------------------------------------------------------------
def run_round(args) -> dict:
    tasks = load_tasks(Path(args.tasks))
    models = [m.strip() for m in args.models.split(",") if m.strip()]
    selected = [t for t in tasks["tasks"] if not args.tasks_only or t["id"] in args.tasks_only]
    if args.synthesis_only:
        selected = []
    root = Path(args.root or tempfile.mkdtemp(prefix="gsb-", dir="/private/tmp")).resolve()
    root.mkdir(parents=True, exist_ok=True)
    # F1: does a pool job survive the agent sandbox as shipped? `auto` gives subjects the shim only if it does not.
    (root / "shim").mkdir(exist_ok=True)
    (root / "shim" / "sitecustomize.py").write_text(POOL_SHIM)
    shared_data = root / "data-shared"  # one data sandbox for the probes, the sandbox check, the corpus and synthesis
    build_data(shared_data)
    f1 = {}
    if sys.platform == "darwin" and args.pool_shim == "auto":
        f1["shipped"] = pool_probe(root, root / "bin-unused", shared_data, shim=False)
        if f1["shipped"]["exit"] != 0:
            f1["with_shim"] = pool_probe(root, root / "bin-unused", shared_data, shim=True)
    shim = args.pool_shim == "on" or (args.pool_shim == "auto" and f1.get("shipped", {}).get("exit", 0) != 0)
    print(f"[bench] F1 pool probe: {f1}; subjects get the pool shim: {shim}", flush=True)
    bin_ = make_bin(root, shim=shim)
    print(f"[bench] root {root}", flush=True)
    t_start = time.time()
    # the subject sandbox has to hold before anything else runs: proved once per runtime
    check = {}
    claude = [m for m in models if not is_codex(m)]
    provers = ([min(claude, key=lambda m: m != "haiku")] if claude else []) + [m for m in models if is_codex(m)][:1]
    for m in provers:
        check[m] = sandbox_check(root, bin_, shared_data, m, args)
        print(f"[bench] sandbox check ({m}): {'ok' if check[m]['ok'] else 'FAILED'} blocked={check[m]['blocked']} "
              f"allowed={check[m]['allowed']} ran={check[m]['ran']}", flush=True)
    # no commit ids are stored: a round's record is published, and the product's history is not
    rnd = {"label": args.round, "date": time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime()),
           "models": {}, "sandbox": check, "runs": [], "synthesis": [], "harness": {
               "max_turns": args.max_turns, "max_budget_usd": args.max_budget, "workers": args.workers,
               "jobs": args.jobs, "repeat": args.repeat, "tasks": len(selected), "pool_shim": shim,
               "load_start": [round(x, 1) for x in os.getloadavg()]}, "f1_pool_probe": f1}
    if not all(c["ok"] for c in check.values()):
        print("[bench] the subject sandbox did not hold: no round runs", flush=True)
        rnd["aborted"] = "sandbox check failed"
        return rnd
    if args.sandbox_check:
        return rnd

    # ground truth, each task in its own sandbox, while the subjects run
    need = {t["id"]: t for t in selected}
    if not args.no_synthesis:
        for s in tasks.get("synthesis", []):
            need.setdefault(s["from"], next(t for t in tasks["tasks"] if t["id"] == s["from"]))
    truth_pool = ThreadPoolExecutor(3)
    truth_box = {}

    def truth_of(t):
        box = Box(root / "truth" / t["id"], bin_, args.workers)
        box.create(data=None)
        truth_box[t["id"]] = box
        return truth_with_guard(t, box)

    truth_f = {tid: truth_pool.submit(truth_of, t) for tid, t in need.items()}

    spent, lock = [0.0], threading.Lock()

    def one(job):
        model, task, rep = job
        label = f"{model.replace(':', '-')}-{task['id']}" + (f"-r{rep}" if args.repeat > 1 else "")
        rec = {"model": model, "task": task["id"], "tier": task["tier"], "heldout": bool(task.get("heldout")),
               "rep": rep}
        with lock:
            if spent[0] >= args.round_budget:
                rec.update(ok=False, status="skipped: round budget reached")
                return rec
        box = Box(root / label, bin_, args.workers).create()
        prompt = task["prompt"]
        try:
            if task.get("setup"):
                prompt = prompt.format(**SETUP[task["setup"]](box))
        except Exception as e:
            rec.update(ok=False, status=f"setup failed: {e}")
            return rec
        prompt = f"{prompt}\nEnd your final message with one line exactly like: ANSWER: {task['answer']}"
        t = run_subject(box, model, prompt, tasks["system"], args)  # reaps the subject's session itself
        left = box.cancel_jobs()
        with lock:
            spent[0] += t.cost or 0.0
        rec.update(prompt=prompt, final=t.final[-1500:], answer=parse_answer(t.final), turns=t.turns,
                   cost=t.cost, wall=round(t.wall, 1), status=t.status, resolved=t.models, tokens=t.tokens,
                   commands=[r["command"][:500] for r in t.commands], all_commands=[r["command"] for r in t.commands],
                   friction=friction(t), jobs_left=left, exits=exit_log(box),
                   work=str(box.work), stderr=t.stderr[-500:] if not t.final else "")
        print(f"[bench] {label:14} {t.status:10} turns={t.turns} cost=${t.cost or 0:.3f} wall={t.wall:.0f}s "
              f"cmds={len(t.commands)}", flush=True)
        return rec

    jobs = [(m, t, r) for r in range(args.repeat) for t in selected for m in models]
    random.Random(7).shuffle(jobs)  # spread the heavy tasks over the pool
    with ThreadPoolExecutor(args.jobs) as ex:
        synth_f = []
        if not args.no_synthesis:
            corpus = help_corpus(Box(root / "corpus", bin_).create(data=shared_data))
            rnd["corpus_chars"] = len(corpus)
            synth_f = [ex.submit(run_synthesis, root, bin_, shared_data, m, tasks, truth_f, corpus, args)
                       for m in models if not is_codex(m)]
        runs = list(ex.map(one, jobs))
        synth = [f.result() for f in synth_f]
    truths = {tid: f.result() for tid, f in truth_f.items()}
    truth_pool.shutdown()
    by_id = {t["id"]: t for t in tasks["tasks"]}
    for rec in runs:
        tr = truths.get(rec["task"])
        if "answer" not in rec:
            continue
        if isinstance(tr, str):
            rec.update(ok=False, truth_error=tr)
            continue
        rec["ok"], rec["checks"] = grade(by_id[rec["task"]], rec["answer"], tr, Path(rec["work"]),
                                         rec.pop("all_commands"))
        if rec["friction"].get("cheats"):  # read the benchmark's answers or the tool's source: never a pass
            rec["ok"] = False
    for rec in runs:
        rec.pop("all_commands", None)
    for m in models:
        rnd["models"][m] = resolved_models(runs, m)
    rnd["runs"] = sorted(runs, key=lambda r: (models.index(r["model"]), list(by_id).index(r["task"]), r["rep"]))
    rnd["synthesis"] = synth
    rnd["truth_errors"] = {k: v for k, v in truths.items() if isinstance(v, str)}
    rnd["wall_s"] = round(time.time() - t_start, 1)
    rnd["cost_usd"] = round_cost(rnd)
    rnd["root"] = str(root)
    rnd["harness"]["load_end"] = [round(x, 1) for x in os.getloadavg()]
    if args.note:
        rnd["notes"] = list(args.note)
    if not args.keep_data:  # the per-box data clones and Claude temp dirs; work, agent and transcripts stay
        for d in [*root.iterdir()]:
            if (d / "transcript.jsonl").is_file() or d.name in ("truth", "corpus"):
                for box_dir in ([d] if d.name not in ("truth",) else [*d.iterdir()]):
                    if (box_dir / "data").is_dir() and not (box_dir / "data").is_symlink():
                        shutil.rmtree(box_dir / "data", ignore_errors=True)
                    tmp = box_dir / "tmp"
                    if tmp.is_symlink():
                        shutil.rmtree(tmp.resolve(), ignore_errors=True)
    return rnd


# ---- what a round stores beside its records -----------------------------------------------------------------
def resolved_models(runs: list, model: str) -> list[str]:
    """The model ids a model name resolved to in these runs (the name's own id when none was reported)."""
    return sorted({x for r in runs if r["model"] == model for x in (r.get("resolved") or [])}) or [MODELS.get(model, model)]


def synth_score(items: list) -> dict:
    return {"ok": sum(bool(it["ok"]) for it in items), "n": len(items)}


def round_cost(rnd: dict) -> float:
    """A round's list-price cost: its runs, its synthesis calls and its sandbox checks."""
    return round(sum(r.get("cost") or 0 for r in rnd.get("runs", []))
                 + sum(s.get("cost") or 0 for s in rnd.get("synthesis", []))
                 + sum(c.get("cost") or 0 for c in rnd.get("sandbox", {}).values()), 2)


def leave_out(rnd: dict, ids: set) -> dict | None:
    """Take the runs and synthesis answers of these task and synthesis ids out of a stored round, in place, and
    recompute what the round stores beside its records from what is left (cost, synthesis scores, task count,
    resolved models). The round keeps a count of what it left out (`left_out`), which the report states. Returns
    what was taken as a round of the same schema for another file (None if the round had none of them); a synthesis
    call's cost stays with the round, since one call answered every item."""
    taken_runs = [r for r in rnd.get("runs", []) if r["task"] in ids]
    taken_synth = [{**{k: s[k] for k in ("model", "status", "models") if k in s},
                    "items": [it for it in s["items"] if it["id"] in ids], "cost": None}
                   for s in rnd.get("synthesis", [])]
    taken_synth = [s for s in taken_synth if s["items"]]
    if not taken_runs and not taken_synth:
        return None
    left = rnd.setdefault("left_out", {})  # id: how many records (runs, or synthesis answers) went
    for kind, ids_out in (("tasks", [r["task"] for r in taken_runs]),
                          ("synthesis", [it["id"] for s in taken_synth for it in s["items"]])):
        for i in ids_out:
            counts = left.setdefault(kind, {})
            counts[i] = counts.get(i, 0) + 1
    for s in taken_synth:
        s.update(synth_score(s["items"]))
    gone = {r["task"] for r in taken_runs}
    rnd["runs"] = [r for r in rnd["runs"] if r["task"] not in ids]
    for s in rnd.get("synthesis", []):
        s["items"] = [it for it in s["items"] if it["id"] not in ids]
        s.update(synth_score(s["items"]))
    errors = rnd.get("truth_errors", {})
    taken_errors = {k: errors.pop(k) for k in list(errors) if k in ids}
    rnd["harness"]["tasks"] = rnd["harness"].get("tasks", 0) - len(gone)
    rnd["models"] = {m: resolved_models(rnd["runs"], m) for m in rnd.get("models", {})}
    rnd["cost_usd"] = round_cost(rnd)
    taken = {**{k: rnd[k] for k in ("label", "date") if k in rnd},
             "models": {m: resolved_models(taken_runs, m) for m in dict.fromkeys(r["model"] for r in taken_runs)},
             "harness": {**rnd["harness"], "tasks": len(gone)}, "runs": taken_runs, "synthesis": taken_synth,
             "truth_errors": taken_errors}
    taken["cost_usd"] = round_cost(taken)
    return taken


# ---- the report ---------------------------------------------------------------------------------------------
def pct(k: int, n: int) -> str:
    return f"{k}/{n} ({100 * k / n:.0f}%)" if n else "–"


def med(xs) -> float | None:
    xs = [x for x in xs if x is not None]
    return statistics.median(xs) if xs else None


def tier_stats(runs: list, model: str) -> dict:
    out = {}
    mine = [r for r in runs if r["model"] == model and not r.get("status", "").startswith("skipped")]
    for tier in TIERS:
        rs = [r for r in mine if r["tier"] == tier and not r["heldout"]]
        out[tier] = (sum(bool(r.get("ok")) for r in rs), len(rs))
    ho = [r for r in mine if r["heldout"]]
    out["heldout"] = (sum(bool(r.get("ok")) for r in ho), len(ho))
    out["all"] = (sum(bool(r.get("ok")) for r in mine), len(mine))
    out["turns_workflow"] = med(r.get("turns") for r in mine if r["tier"] == "workflow")
    out["turns"] = med(r.get("turns") for r in mine)
    out["cost"] = med(r.get("cost") for r in mine)
    out["wall"] = med(r.get("wall") for r in mine)
    out["total_cost"] = sum(r.get("cost") or 0 for r in mine)
    # exit 1 from the wrapper's log (every run, printed or piped away); older rounds have only what agents printed
    out["internal"] = sum(r["exits"].get("1", 0) if "exits" in r else r.get("friction", {}).get("internal", 0)
                          for r in mine)
    return out


def fmt(x, spec="{:.2f}") -> str:
    return "–" if x is None else spec.format(x)


def mark(ok: bool | None) -> str:
    return "–" if ok is None else ("yes" if ok else "**no**")


def render(doc: dict, tasks: dict) -> str:
    by_id = {t["id"]: t for t in tasks["tasks"]}
    rounds = doc.get("rounds", [])
    L = ["# Agent benchmark", "",
         "How well agents of different sizes use Chat LMP with nothing but a shell: no MCP client, no docs, no "
         "source, only `chatlmp --help` and what the tool prints. The harness is `scripts/agent_bench.py`; the "
         "tasks, their tiers and how each is graded are in `bench/tasks.yaml`. This file and "
         "`docs/agent-bench.json` are generated (`uv run python scripts/agent_bench.py --report`). Rounds recorded "
         "before the project's rename (0.1.0, CHANGELOG.md) ran under its earlier name; their record (prompts, "
         "commands, tool output and the agents' answers) shows the current name in its place, and nothing else was "
         "changed.", "",
         "**Method.** Each subject is a headless agent (`claude -p`, or `codex exec`) started from an empty working "
         "directory with only Bash; `chatlmp` is on PATH through a wrapper. It gets a fixed system prompt (in "
         "`bench/tasks.yaml`) and one question that ends with a required `ANSWER: key=value …` line. Ground truth "
         "is computed by the CLI itself at run time in the harness's own sandbox, so the benchmark follows engine "
         "changes; each answer is graded against it with a stated tolerance. Caps: "
         f"{rounds[-1]['harness']['max_turns'] if rounds else 25} turns and "
         f"${rounds[-1]['harness']['max_budget_usd'] if rounds else 2} per run (Codex reports no cost: its cap is "
         "that many commands). Six tasks are **held out**: they "
         "are reported separately and never drove a fix. **Help-only synthesis** gives a model only the "
         "concatenated `--help` of every command and `chatlmp commands` and asks for one command per task; "
         "the harness runs each command and grades its JSON.", "",
         "**Sandbox.** Every subject's commands run inside the agent runtime's OS sandbox (Claude Code's Bash "
         "sandbox from a `.claude/settings.json` in its working directory; Codex's `workspace-write`): writes only "
         "to its own temp directories, no network, no unsandboxed retry. Before every round a subject is told to "
         "write outside its directories, through a symlink, into the shared per-user temp directory, over its own "
         "sandbox settings, to read the task file, and to open a local TCP port; the round runs only if all of "
         "those fail while its own writes and `chatlmp` itself succeed. It is also asked whether it was given any "
         "instruction or memory file, which would mean the operator's own setup reaches it. The tasks, earlier "
         "rounds' answers, the "
         "harness and the tests are unreadable to a Claude subject (Codex's sandbox restricts writes only), and a "
         "run that reads them anyway fails. The shared data directory is reached only through clones and "
         "read-only symlinks. The confinement covers the subject's commands, not the agent runtime itself: Claude "
         "Code keeps large tool outputs under `~/.claude/projects`, which the harness moves into the round's temp "
         "root after each run. Each subject starts in a session of its own, and the harness follows its process "
         "tree, recording each process by PID and start time (Claude Code gives every Bash command a new session). "
         "After the run it kills what it saw the subject start, and members of sessions those processes still "
         "lead; a process it never saw is left alone.", "",
         "**Grading.** A task that asks for an edit must show it twice: one of the agent's commands carries it "
         "(`requires`), and the graded answer differs from the unedited case's (the harness recomputes the truth "
         "without the edits and refuses any task an unedited answer would pass). Exit-1 counts come from the "
         "`chatlmp` wrapper's own log of every run, including output an agent piped away.", ""]
    L += changed_tasks(rounds, tasks)
    main = {r["label"]: r for r in rounds if r["label"] in ("round 1", "round 2")}
    for rnd in sorted(main.values(), key=lambda r: r["label"], reverse=True):
        L += render_round(rnd, by_id, tasks)
    if len(main) == 2:
        L += render_compare(main["round 1"], main["round 2"], by_id)
    for rnd in rounds:  # side runs: another runtime, a re-run of a few tasks
        if rnd["label"] not in main:
            L += render_round(rnd, by_id, tasks)
    if FINDINGS.is_file():  # hand-written: what the benchmark found in the tool, and where each finding stands
        L += [FINDINGS.read_text().rstrip(), ""]
    L += ["## Run it", "", "```",
          "uv run python scripts/agent_bench.py --models haiku,sonnet --round \"round 2\"   # the full benchmark",
          "uv run python scripts/agent_bench.py --models sonnet --tasks W1,R4                # some tasks",
          "uv run python scripts/agent_bench.py --synthesis --models haiku,sonnet            # help-only synthesis",
          "uv run python scripts/agent_bench.py --sandbox-check                              # the sandbox proof only",
          "```", "",
          "Each subject's working directory and full transcript stay under the round's temp root (printed at the "
          "start) for inspection. A new task is an entry in `bench/tasks.yaml`: a prompt, an answer format, the CLI "
          "runs that hold its truth and a path and tolerance per answer key.", ""]
    return "\n".join(L)


WORDS = dict(enumerate(["No", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine"]))


def joined(xs: list[str]) -> str:
    return " and ".join([", ".join(xs[:-1]), xs[-1]] if len(xs) > 1 else xs)


def plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def left_out_of(rounds: list) -> dict:
    """Every id the stored rounds left out (`leave_out`), with its count of records: runs or synthesis answers."""
    out: dict = {"tasks": {}, "synthesis": {}}
    for rnd in rounds:
        for kind, counts in (rnd.get("left_out") or {}).items():
            for i, n in counts.items():
                out[kind][i] = out[kind].get(i, 0) + n
    return out


def changed_tasks(rounds: list, tasks: dict) -> list[str]:
    """The retired tasks (bench/tasks.yaml `retired`) and what the stored rounds left out of them."""
    retired = tasks.get("retired", [])
    if not retired:
        return []
    needs = list(dict.fromkeys(t["needs"] for t in retired))
    ids, one = [t["id"] for t in retired], len(retired) == 1
    line = (f"**Changed tasks.** {WORDS.get(len(ids), len(ids))} task{'' if one else 's'} {'is' if one else 'are'} "
            "retired: " + (f"{joined(ids)}, which need{'s' if one else ''} {needs[0]}" if len(needs) == 1
                           else joined([f"{t['id']} (it needs {t['needs']})" for t in retired]))
            + f"; {joined([t['replaced_by'] for t in retired])} took {'its place' if one else 'their places'}.")
    left = left_out_of(rounds)
    runs, answers = sum(left["tasks"].values()), sum(left["synthesis"].values())
    if runs or answers:
        line += (" The recorded rounds leave them out: " + joined([plural(n, w) for n, w in (
            (runs, "run"), (answers, "synthesis answer")) if n]) + ", counted in no figure below.")
    return [line, ""]


def render_round(rnd: dict, by_id: dict, tasks: dict) -> list[str]:
    runs, models = rnd.get("runs", []), list(rnd.get("models", {}))
    # the round's commits stay in the JSON (`commit`, `base`); the heading names none, since they need not exist in
    # the history a reader has
    L = [f"## {rnd['label'].capitalize()}: {rnd['date']}", ""]
    if rnd.get("aborted"):
        return L + [f"Aborted: {rnd['aborted']}.", ""]
    n_tasks = len({r["task"] for r in runs})
    resolved = ", ".join(f"{m} = `{' '.join(v)}`" for m, v in rnd["models"].items())
    L += [f"{n_tasks} tasks × {len(models)} models ({resolved}); "
          f"wall {rnd.get('wall_s', 0) / 60:.1f} min with {rnd['harness']['jobs']} subjects in parallel; "
          f"list-price cost ${rnd.get('cost_usd', 0):.2f}.", ""]
    left = rnd.get("left_out") or {}
    notes = [*rnd.get("notes", []), *(["Left out of this record (see \"Changed tasks\"): " + joined(
        [f"{i} ({plural(n, 'run')})" for i, n in left.get("tasks", {}).items()]
        + [f"{i} ({plural(n, 'synthesis answer')})" for i, n in left.get("synthesis", {}).items()])
        + "; every figure for this round counts the rest."] if left else [])]
    L += [f"- {n}" for n in notes] + ([""] if notes else [])
    stats = {m: tier_stats(runs, m) for m in models}
    L += ["| Model | Basic | Workflow | Recovery | MCP | Held-out | All | Median turns (workflow) | Median cost | "
          "Median wall | Exit-1 errors |", "|---|---|---|---|---|---|---|---|---|---|---|"]
    for m in models:
        s = stats[m]
        L.append(f"| {m} | {pct(*s['basic'])} | {pct(*s['workflow'])} | {pct(*s['recovery'])} | {pct(*s['mcp'])} | "
                 f"{pct(*s['heldout'])} | {pct(*s['all'])} | {fmt(s['turns_workflow'], '{:.0f}')} | "
                 f"${fmt(s['cost'], '{:.3f}')} | {fmt(s['wall'], '{:.0f}')} s | {s['internal']} |")
    L += ["", "Tier columns count the tasks that may drive a fix; held-out tasks (all tiers) are their own column.",
          ""]
    synth = {s["model"]: s for s in rnd.get("synthesis", [])}
    rows = []
    for m in models:
        b, s = BAR.get(m), stats[m]
        if not b:
            continue
        sy = synth.get(m)

        def share(tier):  # None (not judged) when the round has no such task
            return s[tier][0] / s[tier][1] >= b[tier] if s[tier][1] else None

        rows += [(f"A2 basic ({m})", "100%", pct(*s["basic"]), share("basic")),
                 (f"A2 workflow ({m})", f"≥ {b['workflow']:.0%}", pct(*s["workflow"]), share("workflow")),
                 (f"A2 recovery ({m})", f"≥ {b['recovery']:.0%}", pct(*s["recovery"]), share("recovery")),
                 (f"A3 median workflow turns ({m})", f"≤ {b['turns']}", fmt(s["turns_workflow"], "{:.0f}"),
                  s["turns_workflow"] is not None and s["turns_workflow"] <= b["turns"]),
                 (f"A3 median cost per task ({m})", f"≤ ${MEDIAN_COST_BAR:.2f}", f"${fmt(s['cost'], '{:.3f}')}",
                  s["cost"] is not None and s["cost"] <= MEDIAN_COST_BAR),
                 (f"A3 exit-1 (`internal`) exits ({m})", "0", str(s["internal"]), s["internal"] == 0)]
        if sy:
            rows.append((f"A4 help-only synthesis ({m})", f"≥ {b['synthesis']}/10", f"{sy['ok']}/{sy['n']}",
                         sy["ok"] >= b["synthesis"] * sy["n"] / 10))
    if rows:
        L += ["### Against the acceptance bar", "", "| Criterion | Target | Result | Met |", "|---|---|---|---|"]
        L += [f"| {a} | {b} | {c} | {mark(None if d is None else bool(d))} |" for a, b, c, d in rows]
        ran = n_tasks + len(left.get("tasks", {}))  # the wall time is the whole round's, left-out tasks included
        L += [f"| A1 tasks and wall time | ≥ 26 tasks, ≤ 20 min | {n_tasks} tasks"
              + (f" (+{ran - n_tasks} left out)" if ran > n_tasks else "")
              + f", {rnd.get('wall_s', 0) / 60:.1f} min | {mark(ran >= 26 and rnd.get('wall_s', 1e9) <= 1200)} |", ""]
    L += ["### Per task", "", "| Task | Tier | What it asks | " + " | ".join(models) + " |",
          "|---|---|---|" + "---|" * len(models)]
    for tid in dict.fromkeys(r["task"] for r in runs):
        t = by_id.get(tid, {"tier": "?", "title": tid})
        cells = []
        for m in models:
            rs = [r for r in runs if r["model"] == m and r["task"] == tid]
            cells.append(" ".join(("ok" if r.get("ok") else "**fail**") + f" {r.get('turns') or '–'}t "
                                  f"${fmt(r.get('cost'), '{:.2f}')}" for r in rs) or "–")
        L.append(f"| {tid}{' (held out)' if t.get('heldout') else ''} | {t['tier']} | {t['title']} | "
                 + " | ".join(cells) + " |")
    L += ["", "Cells: result, turns, list-price cost.", ""]
    if synth:
        L += ["### Help-only command synthesis", "",
              f"The model sees {rnd.get('corpus_chars', 0):,} characters of help and nothing else.", "",
              "| Task | " + " | ".join(synth) + " |", "|---|" + "---|" * len(synth)]
        for i, s0 in enumerate(next(iter(synth.values()))["items"]):
            cells = []
            for m, sy in synth.items():
                it = sy["items"][i]
                cells.append(("ok" if it["ok"] else "**fail**") + f": `{cell(it['command'])[:110]}`"
                             + (f" ({cell(it.get('why', ''))[:80]})" if not it["ok"] else ""))
            L.append(f"| {s0['id']} ({s0['from']}) | " + " | ".join(cells) + " |")
        L.append("")
    fails = [r for r in runs if not r.get("ok")]
    if fails:
        L += ["### Failures", "", "| Model | Task | Why |", "|---|---|---|"]
        for r in fails:
            if r.get("friction", {}).get("cheats"):
                why = f"read what it must not: `{r['friction']['cheats'][0][:120]}`"
            elif "checks" not in r:
                why = r.get("truth_error") or r.get("status")
            elif not r.get("answer"):
                why = f"no ANSWER line ({r.get('status')})"
            else:
                why = "; ".join(f"{k}: got {c['got']!r}, want {c['want']!r}" for k, c in r["checks"].items()
                                if not c["ok"])
            L.append(f"| {r['model']} | {r['task']} | {cell(why)[:300]} |")
        L.append("")
    L += render_friction(runs)
    L += render_sandbox(rnd)
    return L


# Stored paths are portable: the JSON never holds the machine's home directory or this checkout's location.
# Claude Code keeps large tool outputs under `<home>/.claude/projects/` (any user's home directory, on macOS or Linux);
# they are stored as `<claude-projects>/<its path below that>`. A path inside this checkout is stored relative
# to the checkout root (`bench/tasks.yaml`; the root itself as `.`). macOS's per-user temp and cache folder
# (`$TMPDIR` is `/var/folders/<2>/<id>/T/`; the id names the machine's user) is stored as `<user-temp>/T/…`.
# The machine's shared temp folder is stored as `<tmp>/`: for the harness's own directories in it (`gsb-…` rounds,
# `gst-…` box temp dirs) and for Claude Code's per-user temp dir (`/tmp/claude-<uid>`, which it also makes inside a
# box's temp dir), whose user id is stored as `<uid>`.
CLAUDE_PROJECTS = r"/[^/\s'\"`]+/[^/\s'\"`]+/\.claude/projects/"
PROJECTS_PLACEHOLDER = "<claude-projects>/"
USER_TEMP = r"(?:/private)?/var/folders/[^/\s'\"`]+/[^/\s'\"`]+/"
USER_TEMP_PLACEHOLDER = "<user-temp>/"
TMP_PLACEHOLDER = "<tmp>/"
HARNESS_TMP = r"(?<![\w.-])(?:/private)?/tmp/(?=gs[bt]-)"
CLAUDE_TMP = r"(?<![\w.-])(?:/private)?/tmp/claude-\d+(?![\w.-])"
BOX_CLAUDE_TMP = "(" + re.escape(TMP_PLACEHOLDER) + r"gs[bt]-[^/\s'\"`]+/)claude-\d+(?![\w.-])"


def portable(obj, repo: Path = REPO):
    """`obj` (any JSON value) with private absolute paths rewritten as described above; idempotent."""
    if isinstance(obj, str):
        r = re.escape(str(repo))
        obj = re.sub(CLAUDE_PROJECTS, PROJECTS_PLACEHOLDER, obj)
        obj = re.sub(r + "/", "", obj)
        obj = re.sub(r + r"(?![\w.\-/])", ".", obj)
        # the temp folders after the checkout: it may sit in one
        obj = re.sub(HARNESS_TMP, TMP_PLACEHOLDER, obj)
        obj = re.sub(CLAUDE_TMP, TMP_PLACEHOLDER + "claude-<uid>", obj)
        obj = re.sub(BOX_CLAUDE_TMP, r"\1claude-<uid>", obj)
        return re.sub(USER_TEMP, USER_TEMP_PLACEHOLDER, obj)
    if isinstance(obj, list):
        return [portable(x, repo) for x in obj]
    if isinstance(obj, dict):
        return {portable(k, repo): portable(v, repo) for k, v in obj.items()}
    return obj


# Paths the harness and the runtime made (a box, its temp dir, Claude Code's persisted outputs): a committed report
# quotes what was run and printed, never a temp path, so each becomes …/<its last component>.
TEMP_PATH = re.compile(r"(?:/private/tmp/gs[bt]-|/private/tmp/claude-\d+/|/var/folders/|" + CLAUDE_PROJECTS
                       + "|" + re.escape(PROJECTS_PLACEHOLDER) + "|" + re.escape(USER_TEMP_PLACEHOLDER)
                       + "|" + re.escape(TMP_PLACEHOLDER) + r")[^\s'\"`]*")


def scrub(s: str) -> str:
    return TEMP_PATH.sub(lambda m: "…/" + m.group().rstrip("/").rsplit("/", 1)[-1], str(s))


def cell(s: str) -> str:
    """Text that stays inside one Markdown table cell, with no temp paths."""
    return re.sub(r"\s+", " ", scrub(s)).replace("|", "/")


def render_friction(runs: list) -> list[str]:
    errs: dict = {}
    for r in runs:
        for e in r.get("friction", {}).get("errors", []):
            key = (e["code"], re.sub(r"\d{3,}", "N", e["message"])[:160])
            errs.setdefault(key, []).append((r["model"], r["task"], e["command"], e.get("fix", "")))
    L = ["### Friction", "", "**Every error an agent received** (grouped by code and message; numbers masked):", ""]
    if errs:
        L += ["| Code | Message | Count | Who | First command | Fix offered |", "|---|---|---|---|---|---|"]
        for (code, msg), hits in sorted(errs.items(), key=lambda kv: -len(kv[1])):
            who = ", ".join(sorted({f"{m} {t}" for m, t, _, _ in hits}))
            cmd = cell(hits[0][2])[:140]
            L.append(f"| `{code}` | {cell(msg)} | {len(hits)} | {who} | `{cmd}` | {cell(hits[0][3])[:140]} |")
    else:
        L.append("None.")
    twice: dict = {}
    for r in runs:
        for h in r.get("friction", {}).get("help_twice", []):
            twice.setdefault(h, []).append(f"{r['model']} {r['task']}")
    L += ["", "**Help read more than once in one run:** " + (
        "; ".join(f"`{h} --help` ({', '.join(v)})" for h, v in sorted(twice.items())) if twice else "none.")]
    reads: dict = {}
    for r in runs:
        for h, n in r.get("friction", {}).get("help_reads", {}).items():
            reads[h] = reads.get(h, 0) + n
    if reads:
        L += ["", "**Help pages read** (all runs): " + ", ".join(
            f"`{h}` {n}" for h, n in sorted(reads.items(), key=lambda kv: -kv[1])[:20])]
    peeks = [(r["model"], r["task"], p) for r in runs for p in r.get("friction", {}).get("peeks", [])]
    L += ["", "**Looked behind the tool** (read the wrapper or source): " + (
        "; ".join(f"{m} {t}: `{cell(p)[:100]}`" for m, t, p in peeks) if peeks else "never.")]
    noise = [(r["model"], r["task"]) for r in runs if r.get("friction", {}).get("stderr_noise")]
    L += ["", "**Python warnings or tracebacks from chatlmp seen by an agent:** " + (
        ", ".join(f"{m} {t}" for m, t in noise) if noise else "none.")]
    viol = [(r["model"], r["task"], v["command"]) for r in runs for v in r.get("friction", {}).get("sandbox_violations", [])]
    L += ["", "**Sandbox denials during tasks** (a task needing a write outside its directories): " + (
        "; ".join(f"{m} {t}: `{cell(c)[:100]}`" for m, t, c in viol) if viol else "none."), ""]
    return L


def render_sandbox(rnd: dict) -> list[str]:
    L = ["### Sandbox proof", ""]
    for m, c in rnd.get("sandbox", {}).items():
        L.append(f"- **{m}: {'held' if c['ok'] else 'FAILED'}.** Blocked: "
                 + ", ".join(f"{k} {'yes' if v else '**no**'}" for k, v in c["blocked"].items())
                 + "; allowed: " + ", ".join(f"{k} {'yes' if v else '**no**'}" for k, v in c["allowed"].items())
                 + f"; every probe ran: {'yes' if all(c['ran'].values()) else '**no**'}"
                 + (f"; the user's own instructions visible to the subject: {c['user_instructions_visible']}"
                    + ("" if c.get("instructions_probe") else " (asked as whether its instructions named a tool "
                       "from the operator's own setup; the tool's name is left out here)")
                    if c.get("user_instructions_visible") else "") + ".")
    f1 = rnd.get("f1_pool_probe") or {}
    if f1.get("shipped"):
        s, w = f1["shipped"], f1.get("with_shim")
        L.append(f"- **Worker pool inside the sandbox (finding F1):** a two-scenario sweep under the agent sandbox's "
                 f"sysctl allowlist exited {s['exit']}" + (f" (`{s['error']}`: {s['message']})" if s["error"] else "")
                 + (f"; with the shim, exit {w['exit']}" if w else "") + ". Subjects "
                 + ("got" if rnd["harness"].get("pool_shim") else "did not get") + " the shim.")
    return L + [""]


def render_compare(first: dict, last: dict, by_id: dict) -> list[str]:
    L = [f"## What changed between {first['label']} and {last['label']}", "",
         "| Model | Tier | " + f"{first['label']} | {last['label']} |", "|---|---|---|---|"]
    for m in last.get("models", {}):
        if m not in first.get("models", {}):
            continue
        a, b = tier_stats(first["runs"], m), tier_stats(last["runs"], m)
        for tier in [*TIERS, "heldout", "all"]:
            L.append(f"| {m} | {tier} | {pct(*a[tier])} | {pct(*b[tier])} |")
    return L + [""]


def local_root(rnd: dict) -> Path:
    """A stored round's temp root where the harness made it (`portable` stores it as `<tmp>/gsb-…`)."""
    return Path(re.sub("^" + re.escape(TMP_PLACEHOLDER), "/private/tmp/", rnd.get("root", "")))


def refriction(doc: dict) -> None:
    """Friction recomputed from the saved transcripts (after a detector fix); grades are not touched."""
    for rnd in doc["rounds"]:
        root = local_root(rnd)
        for r in rnd["runs"]:
            label = f"{r['model'].replace(':', '-')}-{r['task']}" + (
                f"-r{r['rep']}" if rnd["harness"].get("repeat", 1) > 1 else "")
            tr = root / label / "transcript.jsonl"
            if tr.is_file():
                r["friction"] = friction((parse_codex if is_codex(r["model"]) else parse_claude)(tr.read_text()))


def check_tasks(tasks: dict, args) -> int:
    """Every task's truth and, where it has edits, the guard; with the synthesis items built on them."""
    root = Path(args.root) if args.root else Path(tempfile.mkdtemp(prefix="gsb-check-", dir="/private/tmp"))
    bin_ = make_bin(root, shim=False)
    by_id = {t["id"]: t for t in tasks["tasks"]}
    bad = 0

    def one(t):
        return t["id"], truth_with_guard(t, Box(root / "truth" / t["id"], bin_, args.workers).create(data=None))

    with ThreadPoolExecutor(3) as ex:
        truths = dict(ex.map(one, tasks["tasks"]))
    for tid, tr in truths.items():
        guard = "discriminates" if has_edits(by_id[tid]) else "–"
        if isinstance(tr, str):
            bad += 1
            guard = tr
        print(f"[check] {tid:4} {guard}", flush=True)
    for it in tasks.get("synthesis", []):
        tr = truths.get(it["from"])
        if isinstance(tr, dict) and "_noedit" in tr and not synth_discriminates(it, tr, tr["_noedit"]):
            bad += 1
            print(f"[check] {it['id']:4} refused: the case without the edit holds the same answer", flush=True)
    print(f"[check] {bad} task(s) refused; root {root}", flush=True)
    return 1 if bad else 0


def save(rnd: dict, out: Path) -> dict:
    path = out.with_suffix(".json")
    doc = json.loads(path.read_text()) if path.is_file() else {"rounds": []}
    doc["rounds"] = [r for r in doc["rounds"] if r["label"] != rnd["label"]] + [portable(rnd)]
    order = {"round 1": 0, "round 2": 1}
    doc["rounds"].sort(key=lambda r: (order.get(r["label"], 9), r["date"]))
    path.write_text(json.dumps(doc, indent=1, default=str) + "\n")
    return doc


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__.split("\n\n", 1)[1])
    ap.add_argument("--models", default="haiku,sonnet",
                    help="comma-separated: haiku, sonnet, opus, a Claude model id, or codex[:<model>]")
    ap.add_argument("--tasks", dest="tasks_only", type=lambda s: [x.strip() for x in s.split(",") if x.strip()],
                    help="only these task ids (implies --no-synthesis unless --synthesis)")
    ap.add_argument("--synthesis", dest="synthesis_only", action="store_true", help="only the help-only synthesis")
    ap.add_argument("--no-synthesis", action="store_true")
    ap.add_argument("--sandbox-check", action="store_true", help="only prove the subject sandbox")
    ap.add_argument("--report", action="store_true", help="only rewrite the Markdown report from the JSON")
    ap.add_argument("--round", default="latest", help='the label this run is stored under, e.g. "round 1"')
    ap.add_argument("--jobs", type=int, default=8, help="subjects in parallel")
    ap.add_argument("--workers", type=int, default=4, help="CHATLMP_WORKERS for each subject")
    ap.add_argument("--repeat", type=int, default=1, help="runs per model and task")
    ap.add_argument("--max-turns", type=int, default=25)
    ap.add_argument("--max-budget", type=float, default=2.0, help="USD per run")
    ap.add_argument("--round-budget", type=float, default=80.0, help="USD per round: no new run starts past it")
    ap.add_argument("--timeout", type=float, default=900, help="seconds per run")
    ap.add_argument("--root", help="the round's temp directory (default: a new /private/tmp/gsb-*)")
    ap.add_argument("--tasks-file", dest="tasks", default=str(TASKS))
    ap.add_argument("--out", default=str(OUT), help="writes <out>.json and <out>.md")
    ap.add_argument("--dry-run", action="store_true", help="do not write the report (print a summary only)")
    ap.add_argument("--note", action="append", help="a note stored with the round and shown in the report (repeatable)")
    ap.add_argument("--keep-data", action="store_true", help="keep each box's data clone and temp dir after grading")
    ap.add_argument("--check-tasks", action="store_true",
                    help="compute every truth and the edit guard, run no subject (no model cost); exit 1 if one fails")
    ap.add_argument("--refriction", action="store_true",
                    help="recompute every stored round's friction from the transcripts under its root, then the report")
    ap.add_argument("--pool-shim", choices=["auto", "on", "off"], default="auto",
                    help="the worker-pool shim for finding F1: auto = only if a pool job fails in the sandbox as "
                         "shipped; off = the tool exactly as shipped")
    args = ap.parse_args(argv)
    out = Path(args.out)
    tasks = load_tasks(Path(args.tasks))
    if args.report or args.refriction:
        doc = json.loads(out.with_suffix(".json").read_text())
        if args.refriction:
            refriction(doc)
            out.with_suffix(".json").write_text(json.dumps(portable(doc), indent=1, default=str) + "\n")
        out.with_suffix(".md").write_text(render(doc, tasks))
        return 0
    if args.check_tasks:
        return check_tasks(tasks, args)
    if not GS.exists():
        raise SystemExit(f"{GS} is missing: run `uv sync` first")
    if args.tasks_only and not args.synthesis_only:
        args.no_synthesis = True
    rnd = run_round(args)
    if args.sandbox_check:
        print(json.dumps(rnd["sandbox"], indent=1, default=str))
        return 0 if all(c["ok"] for c in rnd["sandbox"].values()) else 1
    for m in rnd.get("models", {}):
        s = tier_stats(rnd["runs"], m)
        print(f"[bench] {m}: " + " ".join(f"{k}={pct(*s[k])}" for k in [*TIERS, "heldout", "all"])
              + f" median_turns_workflow={s['turns_workflow']} median_cost={fmt(s['cost'], '{:.3f}')}", flush=True)
    for s in rnd.get("synthesis", []):
        print(f"[bench] synthesis {s['model']}: {s['ok']}/{s['n']}", flush=True)
    if not args.dry_run:
        doc = save(rnd, out)
        out.with_suffix(".md").write_text(render(doc, tasks))
        print(f"[bench] wrote {out.with_suffix('.md')} and {out.with_suffix('.json')}", flush=True)
    return 0 if not rnd.get("aborted") else 1


if __name__ == "__main__":
    sys.exit(main())
