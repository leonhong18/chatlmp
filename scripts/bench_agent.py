"""Measure sweep throughput: DC, AC, OPF and N-1 per scenario on the worker pool (README "Use it from an agent").

    uv run python scripts/bench_agent.py                  # Texas2k: DC, AC, OPF and N-1 (about 2 minutes on 10 workers)
    uv run python scripts/bench_agent.py --quick          # Texas2k DC and AC only
    uv run python scripts/bench_agent.py --case ieee300   # another case too (any grid case: an upload's id, say)

Each row is a real sweep (`sweep.run`, cache off): a grid over area load scaling, every scenario a full solve.
A case that is not available here (not fetched or built, unknown, or a market case with no network) is skipped, and
the script says so. Artefacts go to a temporary CHATLMP_AGENT_DATA, so nothing is left in the shared data directory.
"""
from __future__ import annotations

import argparse
import os
import sys
import tempfile
import time

ROWS = [  # (case, command, scenarios)
    ("texas2k", "dc", 400),
    ("texas2k", "ac", 200),
    ("texas2k", "opf", 100),
    ("texas2k", "n1", 20),
]
# the rows of each case named with --case: no N-1 (full AC N-1 per scenario on a large case takes hours)
CASE_ROWS = [("dc", 200), ("ac", 100), ("opf", 40)]
QUICK = ("dc", "ac")


def spec(case: str, command: str, n: int, area: int) -> dict:
    return {"name": f"bench-{case}-{command}", "case": case, "command": command, "inputs": {},
            "edits": [{"op": "load_scale", "area": "$area", "factor": "$f"}],
            "parameters": {"area": {"values": [area]},
                           "f": {"range": [0.95, 1.05], "steps": n}},
            "design": "grid", "metrics": METRICS.get(command, ["summary.max_loading"]), "cache": False}


METRICS = {"n1": ["with_violations", "diverged"], "opf": ["opf.lambda", "summary.binding"]}


def unavailable(case: str) -> str | None:
    """Why `case` cannot be benchmarked here (None: it can)."""
    from chatlmp.cases import get_provider

    try:
        p = get_provider(case)
    except KeyError:
        return "unknown case (`chatlmp cases list` lists them)"
    if getattr(p, "kind", None) == "market":
        return "a market case, with no network model to solve"
    ok, why = p.available()
    return None if ok else f"not available: {why}"


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--quick", action="store_true", help="DC and AC rows only")
    ap.add_argument("--case", action="append", default=[], metavar="ID",
                    help="also benchmark this case (DC, AC and OPF); repeatable")
    a = ap.parse_args(argv)
    os.environ.setdefault("CHATLMP_AGENT_DATA", tempfile.mkdtemp(prefix="gs-bench-"))
    from chatlmp.agent import jobs
    from chatlmp.cases import load_case
    from chatlmp.engine import parallel
    from chatlmp.model.case import BUS_AREA

    rows = ROWS + [(case, command, n) for case in a.case for command, n in CASE_ROWS]
    if a.quick:
        rows = [r for r in rows if r[1] in QUICK]
    why_not = {case: unavailable(case) for case in dict.fromkeys(r[0] for r in rows)}
    for case, why in why_not.items():
        if why:
            print(f"{case}: skipped, {why}", file=sys.stderr)
    cases = [case for case, why in why_not.items() if why is None]
    if not cases:
        print("no case to benchmark: fetch the sample cases (scripts/fetch_cases.py) or name one with --case",
              file=sys.stderr)
        return 1
    rows = [r for r in rows if r[0] in cases]
    areas = {}
    for case in cases:
        c = load_case(case)
        areas[case] = int(c.bus[c.bus[:, 2].argmax(), BUS_AREA])  # the area of the largest load
    for case in cases:  # start the workers and load the cases first: rows time solving, not start-up
        for f in parallel.warm(case):
            f.result()
    print(f"workers: {parallel.workers()}", file=sys.stderr)
    out = []
    for case, command, n in rows:
        t0 = time.perf_counter()
        res, done = jobs.submit("sweep.run", {"spec": spec(case, command, n, areas[case]), "no_cache": True})
        wall = time.perf_counter() - t0
        assert done, res
        ok = res["ok"] + res.get("diverged", 0)
        if res.get("failed"):
            print(f"{case} {command}: {res['failed']} scenarios failed: {res.get('preview')}", file=sys.stderr)
        out.append((case, command, n, ok, wall, wall / n * 1e3, n / wall))
        print(f"{case:10s} {command:4s} {n:4d} scenarios ({ok} solved) in {wall:6.1f} s: "
              f"{wall / n * 1e3:8.1f} ms per scenario, {n / wall:7.1f} per s", file=sys.stderr)
    parallel.shutdown()
    print("| Case | Command | Scenarios | Wall time | Per scenario | Scenarios per second |")
    print("|---|---|---|---|---|---|")
    for case, command, n, ok, wall, per, rate in out:
        print(f"| {case} | `{command}` | {n} | {wall:.1f} s | {per:,.0f} ms | {rate:,.1f} |")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
