"""Large PyPSA OPFs in a short-lived process, so the memory they take comes back.

An allocator keeps what a process once held: after one PyPSA OPF on an 8,800-bus case a process stayed at about
6 GB resident even once the session was gone (docs/pypsa.md "Speed and memory"). The sparse topology and KVL steps
(`topology.py`) cut that peak to about 0.8 GB; this module returns what the solve itself takes. `opf(net, branch_on,
gen_on, ...)` runs `PypsaEngine(...).opf(...)` in a child process that exits after the one solve, and hands back the
result and the optimisation copy with its results in the frames (the session's `last_network`), both pickled (about
12 MB out and 14 MB back at that scale). The child starts from a fork server that has imported PyPSA once
(`multiprocessing`'s "forkserver" context, preloading `pypsa_model._preload`), so a solve pays no import; the fork
server itself never builds a Network, so its children need no PROJ fork guard, and it stays for the process's life
(about 270 MB resident, plus a small resource tracker), which is most of what isolation saves on that case.

Since the sparse steps, isolation costs more than it saves on that case (about 90 MB returned against 2.3 s
more on a first solve and about 10 s on every re-solve, docs/pypsa.md), so it is opt-in (decided 2026-10-20,
`isolate-default`): `isolate(nb)` says when, from `CHATLMP_PYPSA_ISOLATE`: `never` (the default) none, `always`
every PyPSA OPF, `auto` cases of `ISOLATE_BUSES` buses or more, for memory-tight long-lived processes. Where no
process can start (an agent's sandbox), the solve runs in this process and says so (`timings["isolated"] = False`,
`timings["isolate_fallback"]`), as the worker pool does (`engine/parallel.py`). An isolated OPF cannot re-solve a kept
model (`Lopf`): each one builds PyPSA's LOPF afresh (13 s against 3.7 s for an in-process re-solve on that
case), which is the price of the memory coming back.
"""
from __future__ import annotations

import os
import sys
import threading
import time

from .. import config  # noqa: F401  (first: it adopts the settings' earlier names, legacy.py)

ISOLATE_BUSES = 5000  # under `auto`: Texas2k (2,000 buses) in-process, an 8,800-bus case in a child
MODES = ("auto", "always", "never")

_POOL = None
_LOCK = threading.Lock()
FALLBACK: str | None = None  # why isolated solves run in this process, when they do


def mode() -> str:
    m = os.environ.get("CHATLMP_PYPSA_ISOLATE", "never").strip().lower() or "never"
    if m not in MODES:
        raise ValueError(f"CHATLMP_PYPSA_ISOLATE={m!r}: use one of {', '.join(MODES)}")
    return m


def isolate(nb: int) -> bool:
    """Whether a PyPSA OPF on a case of `nb` buses runs in a short-lived process."""
    m = mode()
    return m == "always" or (m == "auto" and nb >= ISOLATE_BUSES)


def _new_pool():
    """A one-worker pool whose worker exits after each task, forked from a server that preloads PyPSA."""
    import multiprocessing as mp
    from concurrent.futures import ProcessPoolExecutor

    ctx = mp.get_context("forkserver")
    ctx.set_forkserver_preload(["chatlmp.pypsa_model._preload"])
    return ProcessPoolExecutor(max_workers=1, mp_context=ctx, max_tasks_per_child=1)


def _pool():
    global _POOL, FALLBACK
    with _LOCK:
        if _POOL is None and FALLBACK is None:
            try:
                _POOL = _new_pool()
            except (OSError, NotImplementedError, ValueError) as e:  # a sandbox without semaphores or sockets
                FALLBACK = f"{type(e).__name__}: {e}"
                sys.stderr.write(f"note: no process for isolated PyPSA solves here ({FALLBACK}), so they run in this "
                                 "process; the results are the same, the memory stays\n")
                sys.stderr.flush()
        return _POOL


def _discard(pool) -> None:
    """Drop a pool whose worker died (`BrokenProcessPool`): it can never run another task, so the next solve starts
    a fresh one."""
    global _POOL
    with _LOCK:
        if _POOL is pool:
            _POOL = None
    pool.shutdown(wait=False, cancel_futures=True)


class IsolatedSolveError(RuntimeError):
    """The child of an isolated PyPSA OPF died twice, on two fresh pools: the solve itself kills its process (out of
    memory, a crash), so it is not retried here, where it would take the server with it."""


def opf(net, branch_on, gen_on, pd_, gencost, pmax, pmin, segments: int):
    """`PypsaEngine(net, View(net), topology).opf(...)` in a short-lived process: (OPFResult, the optimisation copy
    with the results in its frames). Raises what the solve raises (an infeasible OPF is `OPFError`).

    A child that dies (killed, out of memory) breaks its pool for good (`BrokenProcessPool`): the pool is dropped and
    the solve retried once on a fresh one (`timings["isolate_retry"]` says why); if that child dies too, the pool is
    dropped again and `IsolatedSolveError` raised, and the next solve starts afresh."""
    from concurrent.futures import BrokenExecutor

    global FALLBACK
    task = {"net": net, "branch_on": branch_on, "gen_on": gen_on, "pd": pd_, "gencost": gencost, "pmax": pmax,
            "pmin": pmin, "segments": segments}
    t0 = time.perf_counter()
    retry = None
    for _attempt in range(2):
        pool = _pool()
        if pool is None:
            break
        try:
            r, n = pool.submit(_child, task).result()
        except BrokenExecutor as e:  # the worker died: this pool cannot run another task
            _discard(pool)
            if retry is not None:
                raise IsolatedSolveError(
                    f"the isolated PyPSA OPF's process died twice ({retry}; then {type(e).__name__}: {e}); solve on "
                    "the kernel (--engine kernel) or in this process (CHATLMP_PYPSA_ISOLATE=never) to see why"
                ) from e
            retry = f"{type(e).__name__}: {e}"
            continue
        except OSError as e:  # the child could not start after all: same answer, in this process
            FALLBACK = f"{type(e).__name__}: {e}"
            break
        r.timings.update({"isolated": True, "process_ms": (time.perf_counter() - t0) * 1e3, "isolate_retry": retry})
        return r, n
    r, n = _solve(task)
    r.timings.update({"isolated": False, "isolate_fallback": FALLBACK})
    return r, n


def _child(task: dict):
    """The child's work, made picklable: PyPSA's `SubNetwork` objects hold weak references, so the optimisation copy
    goes back without them (its buses and branches keep their `sub_network` labels)."""
    r, n = _solve(task)
    n.c.sub_networks.static.drop(n.c.sub_networks.static.index, inplace=True)
    return r, n


def _solve(task: dict):
    """An isolated solve's work (in the child, or in this process where no child can start)."""
    from ..engine.network import topology
    from .solve import PypsaEngine
    from .view import View

    net = task["net"]
    view = View(net)
    topo = topology(view.case, task["branch_on"], task["gen_on"])
    eng = PypsaEngine(net, view, topo)
    r = eng.opf(task["pd"], task["gencost"], task["pmax"], task["pmin"], segments=task["segments"], reuse=False,
                warm=False)
    n = eng.n_opf
    return r, n


def warm() -> bool:
    """Start the fork server (it imports PyPSA once) and one child, so the next isolated solve pays neither; whether a
    process could start."""
    from concurrent.futures import BrokenExecutor

    pool = _pool()
    if pool is None:
        return False
    try:
        pool.submit(_noop).result()
    except BrokenExecutor:
        _discard(pool)
        return False
    except OSError:
        return False
    return True


def _noop() -> None:
    return None


def shutdown() -> None:
    """Stop the pool (the API's shutdown calls this; a solve in flight is cancelled, not awaited)."""
    global _POOL
    with _LOCK:
        if _POOL is not None:
            _POOL.shutdown(wait=False, cancel_futures=True)
            _POOL = None


__all__ = ["ISOLATE_BUSES", "IsolatedSolveError", "isolate", "mode", "opf", "shutdown", "warm"]
