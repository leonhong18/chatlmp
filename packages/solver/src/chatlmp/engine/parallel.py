"""Process pool for embarrassingly parallel AC work (contingency sweeps).

Workers are spawned once and kept: each loads the case through the registry the first time it sees
it, then solves chunks of outages for whatever working state the task carries. Exactness is
unchanged; only wall time drops (roughly by the worker count).

Where no process pool can start (an agent's sandbox: macOS Seatbelt denies the semaphore-limit sysctl that
ProcessPoolExecutor reads first), the same tasks run one at a time on a thread of this process, with a note on
stderr and `provenance.pool` on the results (`serial_tasks`, agent/ops.py).
"""
from __future__ import annotations

import multiprocessing as mp
import os
import sys
import threading
from concurrent.futures import Executor, Future, ProcessPoolExecutor, ThreadPoolExecutor

import numpy as np

from .. import config  # noqa: F401  (first: it adopts the settings' earlier names, legacy.py)

_POOL: Executor | None = None
FALLBACK: str | None = None  # why the pool runs in this process, when it does


class _Serial(ThreadPoolExecutor):
    """The pool's tasks one at a time on one thread of this process; counts them, so results can say so."""

    def __init__(self):
        super().__init__(max_workers=1, thread_name_prefix="chatlmp-serial")
        self.tasks = 0
        self._count = threading.Lock()
        self._mine = threading.local()  # per submitting thread: an MCP server runs a thread per call

    def submit(self, fn, /, *args, **kwargs):
        with self._count:
            self.tasks += 1
        self._mine.n = getattr(self._mine, "n", 0) + 1
        return super().submit(fn, *args, **kwargs)


def workers() -> int:
    n = int(os.environ.get("CHATLMP_WORKERS", "0") or 0)
    return n if n > 0 else max(1, min(10, (os.cpu_count() or 2) - 2))


_LOCK = threading.Lock()


def pool() -> Executor:
    """The shared pool. A worker that died (killed, out of memory) breaks a `ProcessPoolExecutor` for good: the job it
    was running fails with `BrokenProcessPool`, and the next caller gets a fresh pool instead of the broken one, which a
    long-lived server would otherwise keep until it restarts (`pypsa_model/isolate.py` does the same for its own)."""
    global _POOL, FALLBACK
    with _LOCK:
        if _POOL is not None and getattr(_POOL, "_broken", False):
            _POOL.shutdown(wait=False, cancel_futures=True)
            _POOL = None
        return _pool()


def _pool() -> Executor:
    global _POOL, FALLBACK
    if _POOL is None:
        try:
            _POOL = ProcessPoolExecutor(max_workers=workers(), mp_context=mp.get_context("spawn"),
                                        initializer=_watch_owner, initargs=(os.getpid(),))
        except (OSError, NotImplementedError) as e:  # PermissionError in a sandbox; NotImplementedError: no semaphores
            FALLBACK = f"{type(e).__name__}: {e}"
            sys.stderr.write(f"note: no process pool here ({FALLBACK}), so the work runs serially in this process; "
                             "the results are exact, only slower\n")
            sys.stderr.flush()
            _POOL = _Serial()
    return _POOL


def _watch_owner(owner: int) -> None:
    """In each worker: exit when the process that owns the pool is gone. A worker holds both ends of its call-queue
    pipe, so it never sees EOF when its owner dies without shutting the pool down (SIGKILL, the OOM killer), and it
    would otherwise live on under PID 1 indefinitely, holding its case in memory."""
    import time

    def watch():
        while os.getppid() == owner:
            time.sleep(1.0)
        os._exit(0)

    threading.Thread(target=watch, name="chatlmp-owner-watch", daemon=True).start()


def serial_tasks(mine: bool = False) -> int:
    """How many pool tasks have run in this process because no process pool could start (0 when one did); `mine`:
    only those this thread submitted."""
    if not isinstance(_POOL, _Serial):
        return 0
    return getattr(_POOL._mine, "n", 0) if mine else _POOL.tasks


def warm(case_id: str) -> list[Future]:
    """Load a case in every worker (call early; returns futures)."""
    p = pool()
    return [p.submit(_load, case_id) for _ in range(workers())]


def _load(case_id: str) -> int:
    from ..cases import load_case

    return load_case(case_id).nb


def ac_chunk(task: dict) -> list[dict]:
    """Solve a chunk of outages: `items` = [(key, branches, generators)]. Runs in a worker process."""
    from ..cases import load_case
    from .acpf import ACOptions, ACResult
    from .contingency import ContingencyOptions, Monitor, Outage, ac_confirm
    from .network import topology

    case = _patched(load_case(task["case_id"]), task.get("patch"))
    topo = topology(case, task["branch_on"], task["gen_on"])
    V = task["V"]
    sf = task.get("base_sf", np.zeros(0))
    base = ACResult(True, np.abs(V), np.angle(V, deg=True), task["pg"], task["qg"], sf, np.zeros(0),
                    task.get("base_loading", np.zeros(0)), 0, q_limited=list(task["q_limited"]), V=V)
    mon = task.get("monitor")
    opts = ContingencyOptions(overload_pct=task.get("overload_pct", 100.0),
                              monitor=None if mon is None else Monitor(**mon))
    out = []
    for key, branches, gens in task["items"]:
        o = Outage(branches[0] if branches else -1, False, branches=tuple(branches), gens=tuple(gens))
        out.append({"key": key, **ac_confirm(case, topo, base, o, task["pg"], task["vg"], task["pd"], task["qd"],
                                             opts, ACOptions())})
    return out


def transfer_ac(task: dict) -> dict:
    """One AC transfer-limit confirmation (`transfer.ac_transfer_limit`). Runs in a worker process."""
    from ..cases import load_case
    from .network import topology
    from .transfer import ac_transfer_limit

    case = _patched(load_case(task["case_id"]), task.get("patch"))
    topo = topology(case, task["branch_on"], task["gen_on"])
    keys = ("pg", "vg", "pd", "qd", "x", "branches", "weights", "ctg_branches", "ctg_gens", "limit", "t_dc", "slope",
            "interface")
    return ac_transfer_limit(case, topo, **{k: task[k] for k in keys})


_PATCHED: dict = {}


def _patched(case, patch: dict | None):
    """The case as a session edited it: `patch` is the session case's `meta["patch"]`, `{"edits": [...]}`, the network
    ops of its edit log (docs/flexibility.md), replayed here on the worker's own copy of the case's Network; with
    `"controls"`, the voltage controls' positions N-1 holds (`Session.held_case`) set on top. The last few are kept
    per worker, by the case's import stamp (an upload re-imported since is another case) and the hash of the ops and
    positions."""
    if not patch or not (patch.get("edits") or patch.get("controls")):
        return case
    from ..base.hashing import digest

    stamp = case.meta.get("upload", {}).get("stamp")
    key = (case.id, stamp, digest([patch.get("edits") or [], patch.get("controls")], 24))
    if key not in _PATCHED:
        if len(_PATCHED) > 4:
            _PATCHED.pop(next(iter(_PATCHED)))
        work = replay(case.id, patch["edits"]) if patch.get("edits") else case
        if patch.get("controls"):
            from ..controls import apply_positions

            work = apply_positions(work, patch["controls"])
        work.meta["patch"] = patch
        _PATCHED[key] = work
    return _PATCHED[key]


def replay(case_id: str, ops: list[dict]):
    """The case's Network with `ops` (network ops) applied, as the arrays every kernel takes: the session's case
    exactly (`edits.edited_view`, the same view and metadata)."""
    from ..cases import load_view
    from ..pypsa_model import edits

    base = load_view(case_id)
    n = base.n.copy()
    for op in ops:
        edits.apply(n, op, base.n)
    return edits.edited_view(n, base).case


def shutdown() -> None:
    global _POOL, FALLBACK
    if _POOL is not None:
        _POOL.shutdown(cancel_futures=True)
        _POOL = None
    FALLBACK = None
