"""Test-only pause and delay points in the agent's write paths, for the crash and concurrency tests
(docs/testing.md, "The agent hardening suites"). Never set outside them.

Off unless `CHATLMP_TEST_HOOKS` names a JSON file:

    {"dir": <folder>, "main": <module>, "pause": {<point>: <n>}, "delay": {<point>: <seconds>},
     "owner": <pid>, "pause_s": <seconds>}

In a process started as `python -m <main>` (any process when `main` is left out; never a worker-pool process), the
n-th time it reaches a `pause` point it writes `<dir>/<point>` (its pid) and waits there until `<dir>/<point>.go`
exists, so a test can SIGKILL it at exactly that point; every time it reaches a `delay` point it sleeps that long,
which widens a read-modify-write's window. A pause never outlives the test that set it (job runners are detached, so
nothing else would end one): the process exits with status `GAVE_UP`, running nothing past the point, once `dir` is
gone, once the `owner` process (the test's, when given) is gone, or after `pause_s` (default `PAUSE_S`). With the
variable unset, `at()` returns at once and reads nothing.
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from pathlib import Path

from .. import config  # noqa: F401  (first: it adopts the settings' earlier names, legacy.py)

VAR = "CHATLMP_TEST_HOOKS"
PAUSE_S = 900.0  # a pause's default limit: above any test's own wait on one (300 s, tests/test_agent_stress.py)
GAVE_UP = 75  # the exit status of a paused process that gave up (EX_TEMPFAIL)
_SPEC: dict | None = None
_HITS: dict[str, int] = {}
_GUARD = threading.Lock()


def _spec() -> dict:
    global _SPEC
    with _GUARD:
        if _SPEC is None:
            import multiprocessing

            spec = json.loads(Path(os.environ[VAR]).read_text())
            main = getattr(getattr(sys.modules.get("__main__"), "__spec__", None), "name", None)
            if (spec.get("main") and spec["main"] != main) or multiprocessing.parent_process() is not None:
                spec = {}
            _SPEC = spec
        return _SPEC


def at(point: str) -> None:
    """A named point in a write path (test-only: see the module docstring)."""
    if VAR not in os.environ:
        return
    spec = _spec()
    if point in spec.get("delay", {}):
        time.sleep(float(spec["delay"][point]))
    if point not in spec.get("pause", {}):
        return
    with _GUARD:
        _HITS[point] = n = _HITS.get(point, 0) + 1
    if n != int(spec["pause"][point]):
        return
    d = Path(spec["dir"])
    (d / f".{point}.{os.getpid()}").write_text(str(os.getpid()))
    os.replace(d / f".{point}.{os.getpid()}", d / point)  # whole: the test reads the pid as soon as the file exists
    owner, end = spec.get("owner"), time.monotonic() + float(spec.get("pause_s") or PAUSE_S)
    while not (d / f"{point}.go").exists():
        # a detached runner outlives the test that paused it: give up once nothing can release it
        gone = ("its folder is gone" if not d.is_dir() else "the process that set it is gone" if owner and
                not _alive(int(owner)) else "nothing released it in time" if time.monotonic() > end else None)
        if gone:
            sys.stderr.write(f"{VAR}: the pause at {point} ended: {gone}\n")
            sys.stderr.flush()
            os._exit(GAVE_UP)  # as the test's kill would have: nothing past the point runs
        time.sleep(0.01)


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:  # alive, someone else's
        return True
    return True
