"""The seeded flag fuzz over this market's ops, run in its own process (`tests/test_hardening.py`).

It reuses the core's generator and contract checks (the repository root's tests/test_agent_cli_fuzz.py): a command's flags from
its own input model, malformed and over-long ids, unicode, negative and huge numbers, `nan` and `inf`, bad files, wrong
types, unknown and repeated flags. Only `markets.*` and `nyiso.*` are generated: the core's own ops are fuzzed by the
core. `markets.backcast` keeps the core's rule for a command that does real work (only inputs its model refuses).

usage: python tests/hardening_fuzz.py <box dir> <seed> <in-process calls> <process calls>; prints one JSON report.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import random
import sys
import traceback
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path


CORE_TESTS = Path(__file__).resolve().parents[3] / "tests"  # the repository root's tests/ (markets/nyiso/tests here)


def core_module(name: str):
    """A module of the core's own tests (`agent_procs`, `test_agent_cli_fuzz`), from the repository root."""
    import importlib

    if str(CORE_TESTS) not in sys.path:
        sys.path.append(str(CORE_TESTS))
    return importlib.import_module(name)


def main() -> int:
    procs = core_module("agent_procs")
    fz = core_module("test_agent_cli_fuzz")  # the core's module: its generator and checks, unchanged

    root, seed, n_in, n_proc = Path(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4])
    from chatlmp.agent.cli import main as cli_main
    from chatlmp.agent.ops import registry

    ops = sorted((o for n, o in registry().items() if n.startswith(("nyiso.", "markets."))), key=lambda o: o.name)
    fz.CHEAP = {*fz.CHEAP, *(o.name for o in ops if o.name != "markets.backcast")}
    fz.IDISH = {*fz.IDISH, "market", "proxy", "area", "location", "constraint", "source", "variant", "prefix", "kind", "q"}
    days = ["2026-07-14", "2026-07-15", "2031-01-01", "2026-11-01"]
    fz.DATES = [*fz.DATES, *days]
    valid = ["nyiso", "PJM", "ISONE", "PJM_GEN_KEYSTONE", "2026-07-14", "damlbmp_gen", "E0", "losses."]
    box = procs.Box(root, dict(os.environ))
    fz._files(box.work)
    os.chdir(box.work)
    os.environ["CHATLMP_AGENT_DATA"] = str(box.store)
    os.environ.update({k: str(v) for k, v in box.stores.items()})  # each plug-in's own stores (the curation store)
    r = random.Random(seed)
    bad: list[tuple[list[str], str]] = []
    for _ in range(n_in):
        argv = fz._example(r, ops, valid)
        out, err = io.StringIO(), io.StringIO()
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = cli_main(list(argv))
        except BaseException:  # noqa: BLE001 - anything that escapes main breaks the contract
            bad.append((["chatlmp", *argv], "escaped main:\n" + traceback.format_exc()[-2000:]))
            continue
        why = fz._check({"argv": ["chatlmp", *argv], "code": code, "stdout": out.getvalue(), "stderr": err.getvalue()})
        if why:
            bad.append((["chatlmp", *argv], why))
    r2 = random.Random(seed + 1)
    calls = [fz._example(r2, ops, valid) for _ in range(n_proc)]
    with ThreadPoolExecutor(4) as pool:
        recs = list(pool.map(lambda argv: box.cli(*argv, timeout=180), calls))
    bad += [(rec["argv"], why) for rec in recs if (why := fz._check(rec))]
    print(json.dumps({"calls": n_in + n_proc, "report": fz._report(bad) if bad else "", "ok": not bad}))
    return 0


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).parent))
    sys.exit(main())
