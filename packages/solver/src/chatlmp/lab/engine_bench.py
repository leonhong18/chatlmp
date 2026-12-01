"""Engine benchmark: what a solve, an edit and a map click cost on each engine, and the memory a process keeps.

    uv run python -m chatlmp.lab.engine_bench                       # texas2k, every op and engine (--case adds more)
    uv run python -m chatlmp.lab.engine_bench --case texas2k --op dc --json /tmp/bench.json

Every (case, op, engine) runs in a fresh process, so its memory numbers are its own: `rss_case_mb` once the session
holds the case, `peak_mb` (the process's high-water mark), `rss_after_mb` after the last solve and `rss_released_mb`
once the session is dropped and garbage-collected (what the process gives back). Times are wall-clock medians:
`first_ms` is the session's first solve (a PyPSA solve copy is prepared there), `cached_ms` the same solve again,
`edit_ms` a solve after an edit that keeps the topology (a dispatch or load change), `click_ms` an outage then the
re-solve (`Session.apply` + the solve; a new topology every time) and `api_click_ms` the same click through the API
(`POST /api/sessions/{sid}/edit`, payload included), which is the map's round trip less the browser. `engine` is
`kernel`, `pypsa` or `default` (the session default: the kernel unless the lab's accuracy gate failed).
docs/pypsa.md "Speed and memory" holds the tables this prints.
"""
from __future__ import annotations

import argparse
import gc
import json
import os
import resource
import subprocess
import sys
import time
from statistics import median

CASES = ("texas2k",)  # the default; any built case can be named with --case
OPS = ("dc", "ac", "opf")
ENGINES = ("kernel", "pypsa")


def _rss_mb() -> float:
    out = subprocess.run(["ps", "-o", "rss=", "-p", str(os.getpid())], capture_output=True, text=True).stdout
    return float(out.strip() or 0) / 1024.0


def _peak_mb() -> float:
    r = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return r / 2**20 if sys.platform == "darwin" else r / 1024.0  # bytes on macOS, KiB on Linux


def _ms(fn) -> float:
    t0 = time.perf_counter()
    fn()
    return (time.perf_counter() - t0) * 1e3


def run_one(case: str, op: str, engine: str, clicks: int) -> dict:
    from ..session import Session
    from .engine import _outages  # the lab's map clicks: the highest-voltage branches whose outage islands nothing

    eng = None if engine == "default" else engine
    t0 = time.perf_counter()
    s = Session(case)
    load_ms = (time.perf_counter() - t0) * 1e3
    rss_case = _rss_mb()
    if op == "opf":
        def solve():
            return s.opf(engine=eng)
    else:
        def solve():
            return s.solve(op, engine=eng)
    res = {"case": case, "op": op, "engine": engine, "engine_used": s.engine(op, eng), "load_ms": load_ms,
           "rss_case_mb": rss_case}
    res["first_ms"] = _ms(solve)
    res["cached_ms"] = median(_ms(solve) for _ in range(3))
    edits = []
    for f in (1.02, 0.98, 1.0):  # a system-wide load change: same topology, new injections
        area = int(s.case.bus[0, 6])
        edits.append(_ms(lambda: (s.apply({"op": "load_scale", "area": area, "factor": f}), solve())))
    res["edit_ms"] = median(edits)
    out = _outages(s, clicks)
    times = []
    for b in out:
        times.append(_ms(lambda: (s.apply({"op": "branch_status", "branch": b, "on": False}), solve())))
        s.undo()
    res["click_ms"] = median(times) if times else None
    res["click_max_ms"] = max(times) if times else None
    res["clicks"] = len(times)
    res["rss_after_mb"] = _rss_mb()
    res["peak_mb"] = _peak_mb()
    del s, solve
    gc.collect()
    res["rss_released_mb"] = _rss_mb()
    if op in ("dc", "ac"):  # last: the API's own imports would count in the memory above
        res["api_click_ms"] = _api_clicks(case, op, engine, out)
    return res


def _api_clicks(case: str, op: str, engine: str, branches: list[int]) -> float | None:
    """The map click through the API: open a branch with `?solve=<op>`, then undo (not timed)."""
    import logging
    import warnings

    warnings.simplefilter("ignore")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:  # the one row that measures through the API: it needs the server component (docs/architecture.md)
        from fastapi.testclient import TestClient

        from ..api.app import app  # noqa: layers (an allowed upward import: tests/test_suite_hygiene.py)
    except ImportError as e:
        raise RuntimeError(f"the map-click row times the API, which needs chatlmp-server installed ({e})") from None

    with TestClient(app, base_url="http://127.0.0.1") as cl:  # the API refuses any other host (docs/security.md)
        sid = cl.post("/api/sessions", json={"case": case, "mode": "dc"}).json()["network"]["session"]
        if engine != "default":
            cl.put(f"/api/sessions/{sid}/approximations", json={"engine": engine})
        cl.post(f"/api/sessions/{sid}/solve", json={"mode": op})
        times = []
        for b in branches:
            t0 = time.perf_counter()
            r = cl.post(f"/api/sessions/{sid}/edit?solve={op}", json={"op": "branch_status", "branch": b, "on": False})
            times.append((time.perf_counter() - t0) * 1e3)
            assert r.status_code == 200, r.text
            cl.post(f"/api/sessions/{sid}/undo?solve=none")
    return median(times) if times else None


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="python -m chatlmp.lab.engine_bench", description=__doc__.split("\n\n")[0])
    ap.add_argument("--case", action="append", help=f"case id (repeatable; default {', '.join(CASES)})")
    ap.add_argument("--op", action="append", choices=OPS, help="dc, ac or opf (repeatable; default all)")
    ap.add_argument("--engine", action="append", choices=(*ENGINES, "default"),
                    help="kernel, pypsa or default (repeatable; default kernel, pypsa and default)")
    ap.add_argument("--clicks", type=int, default=5, help="outage clicks per run (default 5)")
    ap.add_argument("--json", help="write the rows here")
    ap.add_argument("--one", help=argparse.SUPPRESS)  # case:op:engine, in a fresh process
    a = ap.parse_args(argv)
    if a.one:
        case, op, engine = a.one.split(":")
        print(json.dumps(run_one(case, op, engine, a.clicks)))
        return 0
    rows = []
    load = os.getloadavg()[0]
    for case in a.case or CASES:
        for op in a.op or OPS:
            for engine in a.engine or (*ENGINES, "default"):
                p = subprocess.run([sys.executable, "-P", "-m", "chatlmp.lab.engine_bench", "--one",
                                    f"{case}:{op}:{engine}", "--clicks", str(a.clicks)], capture_output=True, text=True)
                if p.returncode != 0:
                    row = {"case": case, "op": op, "engine": engine, "error": p.stderr.strip().splitlines()[-1:]}
                else:
                    row = json.loads(p.stdout.strip().splitlines()[-1])
                rows.append(row)
                print(_line(row), flush=True)
    out = {"generated": time.strftime("%Y-%m-%dT%H:%M:%S"), "load_avg_1m": load, "rows": rows}
    if a.json:
        with open(a.json, "w") as fh:
            json.dump(out, fh, indent=1)
    return 0


def _line(r: dict) -> str:
    if "error" in r:
        return f"{r['case']:<10} {r['op']:<4} {r['engine']:<8} ERROR {r['error']}"

    def f(k):
        v = r.get(k)
        return "—" if v is None else (f"{v:,.0f}" if v >= 100 else f"{v:.1f}")
    return (f"{r['case']:<10} {r['op']:<4} {r['engine']:<8} first {f('first_ms'):>8} ms  cached {f('cached_ms'):>7}  "
            f"edit {f('edit_ms'):>7}  click {f('click_ms'):>7} (max {f('click_max_ms')})  api {f('api_click_ms'):>7}  "
            f"rss case {f('rss_case_mb')} → peak {f('peak_mb')} → after {f('rss_after_mb')} → released "
            f"{f('rss_released_mb')} MB")


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
