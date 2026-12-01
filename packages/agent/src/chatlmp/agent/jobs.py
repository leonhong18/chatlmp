"""Jobs: long commands (N-1, SCOPF, a time series, sweeps, tunes) with ids, progress, cancel and resume.

A job's id is its run hash with a prefix, so asking for the same work twice finds the same job. A job lives in
`<runs>/<id>/` (docs/agents.md, "Jobs"):

    job.json      id, command, inputs, state, progress, pid, error, run hash   (rewritten atomically)
    .run.lock     held (flock) by whoever runs the job for as long as it runs: free = no runner (`lost`)
    frame.npz     the result frame (when the command returns one)
    result.json   the presented result
    cancel        present = cancel requested (the runner checks it between chunks)
    log           a detached runner's stdout and stderr

It runs in the caller's process (CLI foreground) or in a detached process (`--detach`, MCP), which is
`python -m chatlmp.agent.jobs run <dir>`.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import numpy as np

from .. import brand
from . import store, testhooks
from .errors import AgentError, default_fix, from_exception
from .frame import Frame
from .hashing import SCHEMA_VERSION
from .ops import Ctx, Op, attach_notice, evaluate, get, present, provenance, run_hash, validate

STATES = ("queued", "running", "done", "failed", "cancelled", "lost")
ACTIVE = ("queued", "running")
CALLER_ERRORS = ("invalid_input", "not_found")  # a job that failed on its inputs fails the same way when run again


def case_of(op: Op, inp) -> str | None:
    if op.case_of is not None:
        return op.case_of(inp)
    if op.targeted:
        from .target import resolve

        return resolve(inp).case_id
    return None


def doc_case(doc: dict) -> str | None:
    """The case a job's work is on, from its job.json: its target's, else (a sweep, a tune) its command's `case_of` of
    its inputs; None for a command that takes no case, or one this version cannot read."""
    t = doc.get("target") or {}
    if t.get("case_id"):
        return t["case_id"]
    try:
        op = get(doc["command"])
        return op.case_of(validate(op, doc.get("inputs") or {})) if op.case_of is not None else None
    except Exception:  # noqa: BLE001 - a command or snapshot gone since: no case to name
        return None


def job_id(op: Op, inp) -> str:
    target = None
    if op.targeted:
        from .target import resolve

        target = resolve(inp)
    return f"{op.job_prefix}-{run_hash(op, inp, target)[:12]}"


def read(d: Path) -> dict:
    return json.loads((d / "job.json").read_text())


class _locked:
    """job.json's own lock: the submitter's one update after starting the runner never lands on what the runner
    wrote (a fast runner can finish first)."""

    def __init__(self, d: Path):
        self.path = d / ".job.lock"

    def __enter__(self):
        import fcntl

        self.fh = open(self.path, "w")
        fcntl.flock(self.fh, fcntl.LOCK_EX)

    def __exit__(self, *exc):
        import fcntl

        fcntl.flock(self.fh, fcntl.LOCK_UN)
        self.fh.close()


def write(d: Path, doc: dict) -> None:
    doc["updated"] = time.time()
    with _locked(d):
        store.atomic_write(d / "job.json", json.dumps(doc, indent=1, default=str))


def _hold(d: Path) -> int:
    """Take the job's run lock and return its descriptor. Whoever runs the job holds it for the whole run (a detached
    runner inherits the submitter's), and the kernel drops it when that process dies however it dies, so a free lock
    means no runner: a pid can be reused, a lock cannot. Closing the descriptor releases it; never `LOCK_UN`, which
    would release it for a runner that shares it too."""
    import fcntl

    fd = os.open(d / ".run.lock", os.O_RDWR | os.O_CREAT, 0o644)
    try:  # blocks only while an earlier runner is still exiting, or for a checker's instant
        fcntl.flock(fd, fcntl.LOCK_EX)
    except BaseException:
        os.close(fd)
        raise
    return fd


def _alive(d: Path, pid: int | None = None) -> bool:
    """Whether a runner holds the job's run lock. A checker asks for a shared lock, which only the runner's exclusive
    one refuses, so two checkers never take each other for the runner. The job's pid is only shown, never trusted: a
    dead runner's pid can belong to another process by now. Only a job directory from before the run lock existed
    (no `.run.lock`) falls back to its `pid`."""
    import fcntl

    try:
        fd = os.open(d / ".run.lock", os.O_RDWR)
    except FileNotFoundError:
        return _pid_alive(pid)
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    finally:
        os.close(fd)  # releases it at once if we took it
    return False


def _pid_alive(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def status(d: Path) -> dict:
    """job.json, with a dead runner reported as `lost`. A runner writes its final state before it lets go of the run
    lock (`execute`), so a free lock after an active read means it died or finished in between: job.json read again
    tells which."""
    doc = read(d)
    if doc["state"] in ACTIVE and not _alive(d, doc.get("pid")):
        doc = read(d)
        if doc["state"] in ACTIVE:
            doc["state"] = "lost"
    return doc


def handle(doc: dict, d: Path, brief: bool = False) -> dict:
    """What a caller gets for a job that is not finished, or to describe one (`ops.JobHandle`); `brief` (a listing)
    leaves out the envelope and provenance."""
    jid = doc["id"]
    out = {"job": jid, "command": doc["command"], "state": doc["state"],
           "progress": _final_progress(doc["state"], doc.get("progress")), "created": doc.get("created"),
           "updated": doc.get("updated"), "dir": str(d)}
    if doc.get("error"):
        out["error"] = doc["error"]
    nxt = {"queued": ["status", "wait", "cancel"], "running": ["status", "wait", "cancel"], "done": ["results"],
           "failed": ["resume"], "cancelled": ["results", "resume"] if _has_result(d) else ["resume"],
           "lost": ["resume"]}[doc["state"]]
    out["next"] = [f"{brand.COMMAND} jobs {v} {jid}" for v in nxt]
    e = _caller_error(doc)
    if e is not None:  # a resume would fail the same way: what to change instead
        out["next"] = [e.get("fix") or default_fix(e["code"], doc["command"])]
    if brief:
        return out
    full = {"command": doc["command"], "schema_version": SCHEMA_VERSION, **out}
    attach_notice(full, [doc_case(doc)])  # a job on a case with a notice says so from its first handle
    return {**full, "provenance": _provenance(doc)}


def _caller_error(doc: dict) -> dict | None:
    """A failed job's error when the job failed on its inputs (`CALLER_ERRORS`), else None."""
    e = doc.get("error")
    return e if doc["state"] == "failed" and isinstance(e, dict) and e.get("code") in CALLER_ERRORS else None


def _final_progress(state: str, p: dict | None) -> dict | None:
    """Progress as a job in `state` shows it: one that stopped has no ETA, and one that is done did all its work (a
    SCOPF that converges early stops short of its iteration cap)."""
    if state in ACTIVE or not isinstance(p, dict):
        return p
    p = {k: v for k, v in p.items() if k != "eta_s"}
    if state == "done" and p.get("total") is not None:
        p["done"] = p["total"]
    return p


def _provenance(doc: dict) -> dict | None:
    """The job's provenance as its result will carry it: tool, engine, run hash, case, snapshot and edits."""
    from types import SimpleNamespace

    from .target import Resolved

    try:
        op = get(doc["command"])
    except AgentError:  # a job of a command this version no longer has
        return None
    t = doc.get("target")
    meta = {"target": Resolved(**t) if t else None, "run": doc.get("run"), "cached": bool(doc.get("cached"))}
    return provenance(op, SimpleNamespace(seed=(doc.get("inputs") or {}).get("seed")), None, meta)


def submit(name: str | Op, inputs: dict, *, detach: bool = False, wait_s: float | None = None,
           echo=None, restart: bool = False, job: str | None = None) -> tuple[dict, bool]:
    """Start (or find) the job for a long command. Returns (payload, finished): the presented result when it finished
    within the wait, otherwise the job handle. `job` keeps a resumed job's id (its inputs may differ in no_cache)."""
    op = name if isinstance(name, Op) else get(name)
    inp = validate(op, inputs)
    jid = job or job_id(op, inp)
    d = store.runs_dir(case_of(op, inp)) / jid
    d.mkdir(parents=True, exist_ok=True)
    seen: dict = {}
    with _claim(d):  # one submitter at a time decides whether to start a runner (never held while it runs)
        step, payload = _submit(op, inp, jid, d, detach, wait_s, restart, seen)
    if step == "answer":
        return payload
    note = _rerun_note(seen.get("prior"), inp, jid)
    if step == "await":
        return _noted(*_await(d, inp, detach, wait_s, echo), note)
    execute(d, echo=echo, lock=payload)
    doc = read(d)
    if doc["state"] == "failed":
        raise job_error(doc)
    return _noted(results(d, inp), True, note)


def _rerun_note(prior: str | None, inp, jid: str) -> str | None:
    """What a submit that ran a stopped job again says: its id is its run hash, so the same call is the same job."""
    if prior not in ("cancelled", "lost", "failed"):
        return None
    was = "lost (its process died)" if prior == "lost" else prior
    if getattr(inp, "no_cache", False):
        return f"job {jid} was {was}: no_cache started it fresh, under the same id (a job's id is its run hash)"
    return (f"job {jid} was {was}: this call resumed it, under the same id (a job's id is its run hash); no_cache "
            "starts it fresh")


def _noted(out: dict, finished: bool, note: str | None) -> tuple[dict, bool]:
    """`note` on a handle, or on a finished result's `job` block."""
    if note:
        where = out["job"] if finished and isinstance(out.get("job"), dict) else out
        where["note"] = f"{where['note']}; {note}" if where.get("note") else note
    return out, finished


class _claim:
    def __init__(self, d: Path):
        self.path = d / ".submit.lock"

    def __enter__(self):
        import fcntl

        self.fh = open(self.path, "w")
        fcntl.flock(self.fh, fcntl.LOCK_EX)

    def __exit__(self, *exc):
        import fcntl

        fcntl.flock(self.fh, fcntl.LOCK_UN)
        self.fh.close()


def _submit(op, inp, jid, d, detach, wait_s, restart, seen: dict | None = None) -> tuple[str, tuple | int | None]:
    """With the claim held: answer from the job as it is, or record a new run and say how to follow it (to
    "execute" it here, with the run lock's descriptor, which `execute` must be given and closes). A stopped job
    (cancelled, lost, failed) runs again whoever asks, `--detach` included (a sweep resumes, skipping what it
    finished; no_cache starts over); unless this is an explicit resume (`restart`), `seen["prior"]` gets the state
    it ran over, for the reply's note."""
    if (d / "job.json").is_file():
        doc = status(d)
        if doc["state"] == "done" and not getattr(inp, "no_cache", False):
            return "answer", (results(d, inp, reused=True), True)
        if doc["state"] in ACTIVE:
            return "await", None
        if seen is not None and not restart:
            seen["prior"] = doc["state"]
    d.mkdir(parents=True, exist_ok=True)
    (d / "cancel").unlink(missing_ok=True)
    lock = _hold(d)  # held from before the job reads queued until its runner ends: it is never seen without one
    return _record(op, inp, jid, d, detach, wait_s, lock)  # which owns the descriptor from here


def _record(op, inp, jid, d, detach, wait_s, lock: int) -> tuple[str, int | None]:
    """Record the new run, and hand the run lock (`lock`) on exactly once: to the detached runner, which inherits it
    (this process's copy is closed whatever happens next), or back to the caller to "execute". On an error before
    either, the descriptor is closed here: a second close of the same number would close whatever file another thread
    opened since, another job's run lock included."""
    try:
        _write_queued(op, inp, jid, d)
    except BaseException:
        os.close(lock)
        raise
    if not (detach or wait_s is not None):
        return "execute", lock
    try:
        with open(d / "log", "ab") as log:  # the runner inherits the run lock: it is held across the hand-over
            p = subprocess.Popen([sys.executable, "-P", "-m", "chatlmp.agent.jobs", "run", str(d), str(lock)], stdout=log,
                                 stderr=log, stdin=subprocess.DEVNULL, start_new_session=True, cwd=str(d),
                                 pass_fds=(lock,))
    finally:
        os.close(lock)  # the runner's copy keeps it held
    _reap(p)
    with _locked(d):  # name the runner, unless it already wrote job.json itself (its own pid and state)
        cur = read(d)
        if cur["state"] == "queued" and cur.get("pid") == os.getpid():
            cur["pid"] = p.pid
            store.atomic_write(d / "job.json", json.dumps(cur, indent=1, default=str))
    return "await", None


def _reap(p) -> None:
    """Wait for a detached runner this process started, in a daemon thread of its own, so that one that ends (done,
    cancelled, killed) is not left a zombie of a long-lived process (the MCP server); it is not stopped, since jobs
    outlive their submitter. A thread per runner rather than SIGCHLD: Python runs signal handlers only on the main
    thread, and a `waitpid(-1)` there would also reap children other threads wait for themselves; `Popen.wait`
    reaps exactly this one pid, at once, and the Popen object it holds is never left to subprocess's lazy cleanup."""
    def wait():
        try:
            p.wait()
        except Exception:  # nothing to reap (a stand-in without a process): never an error in this thread
            pass

    threading.Thread(target=wait, name=f"reap-{getattr(p, 'pid', '?')}", daemon=True).start()


def _write_queued(op, inp, jid, d) -> None:
    doc = {"id": jid, "command": op.name, "inputs": inp.model_dump(mode="json"), "state": "queued",
           "created": time.time(), "progress": None, "pid": os.getpid(), "error": None}
    r = None
    if op.targeted:  # the target as resolved now: results stay presentable after the case is rebuilt
        from .target import resolve

        r = resolve(inp)
        doc["target"] = {"case_id": r.case_id, "edits": r.edits, "snapshot": r.snapshot, "case_fp": r.case_fp}
    elif op.hash_extra is not None:  # a sweep or tune: the case its id was made for
        doc["case_fp"] = _case_fp(op, inp)
    doc["run"] = run_hash(op, inp, r)  # the handle's provenance names it before the result does
    write(d, doc)
    for f in ("result.json", "frame.npz"):  # a previous run's: never this run's "results so far"
        (d / f).unlink(missing_ok=True)


def job_error(doc: dict) -> AgentError:
    e = doc.get("error") or {}
    return AgentError(e.get("code", "internal"), e.get("message", "the job failed"), e.get("fix"),
                      {"job": doc["id"]})


def _await(d: Path, inp, detach: bool, wait_s: float | None, echo) -> tuple[dict, bool]:
    if detach:
        return handle(status(d), d), False
    deadline = None if wait_s is None else time.time() + wait_s
    last = 0.0
    while True:
        doc = status(d)
        if doc["state"] not in ACTIVE:
            break
        if echo and time.time() - last > 1.0:
            echo(doc)
            last = time.time()
        if deadline is not None and time.time() >= deadline:
            return handle(doc, d), False
        time.sleep(0.2)
    if doc["state"] == "failed":
        raise job_error(doc)
    if doc["state"] == "lost":
        return handle(doc, d), False
    return results(d, inp), True


def _has_result(d: Path) -> bool:
    return (d / "frame.npz").is_file() or (d / "result.json").is_file()


def results(d: Path, inp=None, reused: bool = False) -> dict:
    """The presented result of a finished (or cancelled) job; `inp` may change only presentation (limit, full)."""
    doc = status(d)
    if doc["state"] in ACTIVE:
        raise AgentError("pending", f"job {doc['id']} is {doc['state']}", f"poll `{brand.COMMAND} jobs status {doc['id']}`",
                         {"progress": doc.get("progress")})
    if doc["state"] == "cancelled" and not _has_result(d):  # interrupted (Ctrl-C) before it wrote anything
        raise AgentError("not_found", f"job {doc['id']} was interrupted before any result was written",
                         f"`{brand.COMMAND} jobs resume {doc['id']}` runs it again")
    if doc["state"] == "failed":  # as `jobs wait` answers: the job's own error
        raise job_error(doc)
    if doc["state"] == "lost":  # exit 7, "the job was cancelled or its process died", as `jobs wait` says
        raise AgentError("cancelled", f"job {doc['id']} has no results: its process died",
                         f"`{brand.COMMAND} jobs resume {doc['id']}` runs it again", {"job": doc["id"]})
    op = get(doc["command"])
    base = validate(op, doc["inputs"])
    if inp is not None:
        pres = {k: getattr(inp, k) for k in ("limit", "full") if hasattr(inp, k)}
        base = base.model_copy(update=pres)
    meta = {"run": doc.get("run"), "cached": reused or doc.get("cached", False), "target": None,
            "pool": None if reused else doc.get("pool")}
    if op.targeted:
        from .target import Resolved, resolve

        meta["target"] = Resolved(**doc["target"]) if doc.get("target") else resolve(base)
    if (d / "frame.npz").is_file():
        with np.load(d / "frame.npz", allow_pickle=False) as z:
            frame = Frame.from_npz(z)
        out = present(op, frame, base, meta)
    else:
        out = json.loads((d / "result.json").read_text())
        if op.reshow is not None:  # presentation follows this call (limit, full), else the stored inputs'
            out = op.reshow(out, base, d)
        if reused and isinstance(out.get("provenance"), dict):
            out["provenance"]["cached"] = True
        attach_notice(out, [doc_case(doc)])  # the case's notice as it is now, as `present` reads it
    out["job"] = {"id": doc["id"], "state": doc["state"], "dir": str(d),
                  "elapsed_s": round(doc.get("finished", doc["updated"]) - doc.get("started", doc["created"]), 2)}
    if doc["state"] == "cancelled":
        out["job"]["note"] = "cancelled: these are the results so far"
    return out


def execute(d: Path, echo=None, lock: int | None = None) -> None:
    """Run a job to the end in this process, keeping job.json current, holding its run lock throughout (`lock`, the
    descriptor its submitter took, or taken here) and releasing it once the final state is written."""
    if lock is None:
        lock = _hold(d)
    try:
        _execute(d, echo)
    finally:
        os.close(lock)


def _execute(d: Path, echo) -> None:
    doc = read(d)
    op = get(doc["command"])
    doc.update(state="running", pid=os.getpid(), started=time.time(), error=None)
    write(d, doc)
    last = [0.0]

    def progress(done, total, **extra):
        doc["progress"] = {"done": int(done), "total": int(total), **extra,
                           "elapsed_s": round(time.time() - doc["started"], 2)}
        if done and total:
            rate = (time.time() - doc["started"]) / done
            doc["progress"]["eta_s"] = round(rate * (total - done), 1)
        if time.time() - last[0] > 0.25 or done == total:
            last[0] = time.time()
            write(d, doc)
            if echo:
                echo(doc)

    def cancelled() -> bool:
        return (d / "cancel").exists()

    try:
        inp = validate(op, doc["inputs"])
        _same_case(doc, inp, "was submitted")
        ctx = Ctx(progress=progress, cancelled=cancelled, run_dir=d)
        frame, meta = evaluate(op, inp, ctx)
        if isinstance(frame, Frame):
            with open(d / ".frame.npz", "wb") as fh:
                np.savez(fh, **frame.to_npz())
            os.replace(d / ".frame.npz", d / "frame.npz")
        out = present(op, frame, inp, meta)
        store.atomic_write(d / "result.json", json.dumps(out, default=str))
        testhooks.at("jobs.result-written")
        partial = isinstance(frame, Frame) and frame.scalars.get("partial") or (isinstance(frame, dict) and frame.get("partial"))
        doc.update(state="cancelled" if (cancelled() and partial) else "done", run=meta.get("run"),
                   cached=meta.get("cached"), pool=meta.get("pool"), finished=time.time())
    except KeyboardInterrupt:
        doc.update(state="cancelled", finished=time.time())
        doc["progress"] = _final_progress(doc["state"], doc.get("progress"))
        write(d, doc)
        raise
    except Exception as e:  # recorded for the caller; the runner itself never dies silently
        err = from_exception(e)
        doc.update(state="failed", error=err.payload(doc["command"])["error"], finished=time.time())
    doc["progress"] = _final_progress(doc["state"], doc.get("progress"))
    write(d, doc)


def cancel(d: Path) -> dict:
    """Ask a job's runner to stop (it checks between chunks): the handle says the cancel was requested and points at
    `jobs wait`, which reports how it ended; a job that already ended says so, and nothing is asked of it."""
    doc = status(d)
    out = handle(doc, d)
    out["cancel_requested"] = doc["state"] in ACTIVE
    if out["cancel_requested"]:
        (d / "cancel").touch()
        out["next"] = [f"{brand.COMMAND} jobs wait {doc['id']}"]
    else:
        out["note"] = f"already {doc['state']}: nothing to cancel"
    return out


def _same_case(doc: dict, inp, since: str) -> None:
    """The job's id and its provenance name the case as it was when the job was submitted: a runner (or a resume)
    that finds the case rebuilt since then refuses, rather than solve a different network under that id."""
    t = doc.get("target") or {}
    then = t.get("case_fp") or doc.get("case_fp")
    if not then:
        return
    now = _case_fp(get(doc["command"]), inp)
    if now != then:
        what = f"case {t['case_id']!r}" if t.get("case_id") else "the case"
        raise AgentError("invalid_input", f"{what} changed since this job {since} (fingerprint {then}, now {now})",
                         "submit the same command again: it makes a new job on the current case", {"job": doc.get("id")})


def _case_fp(op: Op, inp) -> str | None:
    """The fingerprint of the case a job solves: its target's, or for a sweep or tune (not targeted themselves) the
    one their run hash includes (`hash_extra`)."""
    if op.targeted:
        from .target import resolve

        return resolve(inp).case_fp
    return (op.hash_extra(inp) or {}).get("case_fp") if op.hash_extra else None


def _same_command(doc: dict) -> None:
    """A job's id names its command (`sw-` is `sweep.run`, `n1-` is `n1`): a `job.json` whose command does not match
    is refused rather than run, since resume runs whatever command the file records."""
    from .ops import registry

    prefix = str(doc.get("id", "")).rpartition("-")[0]
    want = sorted(o.name for o in registry().values() if o.long and o.job_prefix == prefix)
    if doc.get("command") not in want:
        raise AgentError("invalid_input", f"job {doc.get('id')}: its id is a {' or '.join(want) or 'unknown'} job, but "
                         f"job.json records command {doc.get('command')!r}",
                         "start the work again with its own command; this job directory cannot be resumed")


def resume(d: Path, detach: bool = True, wait_s: float | None = None, echo=None) -> tuple[dict, bool]:
    doc = status(d)
    if doc["state"] in ACTIVE:
        return handle(doc, d), False
    if doc["state"] == "done":
        return results(d), True
    e = _caller_error(doc)
    if e is not None:  # a new runner would fail the same way
        raise AgentError(e["code"], f"job {doc['id']} failed on its inputs ({e.get('message')}): resuming it would "
                         "fail the same way", e.get("fix") or default_fix(e["code"], doc["command"]), {"job": doc["id"]})
    _same_command(doc)
    op = get(doc["command"])
    inp = validate(op, doc["inputs"])
    _same_case(doc, inp, "started")
    _same_run(doc, op, inp)
    inputs = dict(doc["inputs"])
    inputs.pop("no_cache", None)  # a resume continues: a forced re-run's "start over" applied to its first start only
    return submit(doc["command"], inputs, detach=detach, wait_s=wait_s, echo=echo, restart=True, job=doc["id"])


def _same_run(doc: dict, op: Op, inp) -> None:
    """A resume keeps what the job already finished (a sweep's scenarios), so it continues only the same run: after an
    engine edit or new data (a time series' inputs, any data beyond the case) the same inputs are another run, with
    another id.
    A command whose every request is its own run (`per_request`: its id never comes out the same twice) restarts
    under its own id."""
    if op.per_request:
        return
    now = job_id(op, inp)
    if now != doc["id"]:
        raise AgentError("invalid_input", f"job {doc['id']} was another run of these inputs: the engine or the data it "
                         f"reads changed since it started (they are now run {now})",
                         "submit the same command again: it makes the new job, on the current engine and data",
                         {"job": doc["id"], "now": now})


def list_jobs(limit: int = 50) -> list[dict]:
    out = []
    for root in store.all_run_dirs():
        if not root.is_dir():
            continue
        for d in root.iterdir():
            if (d / "job.json").is_file():
                try:
                    out.append(handle(status(d), d, brief=True))
                except (OSError, json.JSONDecodeError):
                    continue
    out.sort(key=lambda j: -(j.get("updated") or 0))
    return out[:limit]


def main(argv: list[str]) -> int:
    if len(argv) in (2, 3) and argv[0] == "run":  # the third: the run lock's descriptor, inherited from the submitter
        lock = int(argv[2]) if len(argv) == 3 else None
        if lock is not None:  # no child of this runner may pin it (a pool worker started with close_fds=False)
            os.set_inheritable(lock, False)
        execute(Path(argv[1]), lock=lock)
        return 0
    print("usage: python -m chatlmp.agent.jobs run <job dir> [<run lock fd>]", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
