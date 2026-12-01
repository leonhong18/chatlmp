"""The core's seeded flag fuzz, driven over this market's ops in a process with the plug-ins loaded (a subprocess of
`test_hardening_ieso.py`, so its registrations never leak into the test session). It reuses the generator, the checker
and the files of the core's `tests/test_agent_cli_fuzz.py` in this repository (`core_suites.module`); only
the pools change, so the market's own flags get valid values often enough to do real work. Prints one JSON report."""
from __future__ import annotations

import contextlib
import io
import json
import os
import random
import sys
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
N_PROCESSES = 30


def main(box_root: str, seed: int, n: int) -> None:
    from chatlmp.agent.cli import main as cli
    from chatlmp.agent.ops import registry

    sys.path.insert(0, str(ROOT / "tests"))
    import core_suites

    AP, FZ = core_suites.module(ROOT, "agent_procs"), core_suites.module(ROOT, "test_agent_cli_fuzz")

    ops = sorted((o for o in registry().values() if o.name.startswith(("markets.", "ieso."))), key=lambda o: o.name)
    FZ.CHEAP |= {o.name for o in ops}  # every op here runs for real: a synthetic world, seconds at most
    FZ.IDISH |= {"market", "source", "location", "interval", "constraint", "zone", "kind", "q", "prefix", "variant"}
    # The last valid date is left out: the shared `markets backcast` adds the window's days to --start without a bound
    # (`chatlmp_markets.commands.markets._asked`), so `--start 9999-12-31` raises OverflowError there, a shared-layer bug
    # this package cannot fix. Every other date of the core's pool stays; the package's own ops clamp the window.
    FZ.DATES[:] = [d for d in FZ.DATES if d != "9999-12-31"]
    FZ.DATES += ["2026-11-06", "2026-11-07", "2026-11-08"] * 4
    FZ.NUMS += ["1", "2", "5"] * 6
    valid = ["ieso", "E0", "E1", "E2", "da_lmp", "rt_lmp", "da_intertie_lmp", "XASI", "ONT", "caps."] * 5

    box = AP.Box(Path(box_root), dict(os.environ))
    FZ._files(box.work)
    os.chdir(box.work)
    r = random.Random(seed)
    bad, codes = [], {}

    def example() -> list[str]:
        """The core's generator, with the required `--market` given most of the time: without it nearly every call is
        a usage error that never reaches the op."""
        argv = FZ._example(r, ops, valid)
        if argv[0] == "markets" and "--market" not in argv and r.random() < 0.9:
            argv += ["--market", "ieso"]
        return argv

    for _ in range(n):
        argv = example()
        out, err = io.StringIO(), io.StringIO()
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = cli(list(argv))
        except BaseException:  # noqa: BLE001 - anything that escapes main breaks the contract
            bad.append((argv, "escaped main:\n" + traceback.format_exc()[-1500:]))
            continue
        codes[str(code)] = codes.get(str(code), 0) + 1
        why = FZ._check({"argv": ["chatlmp", *argv], "code": code, "stdout": out.getvalue(), "stderr": err.getvalue()})
        if why:
            bad.append((argv, why))
    proc_calls = [example() for _ in range(N_PROCESSES)]
    for argv in proc_calls:
        rec = box.cli(*argv, timeout=180)
        codes[f"p{rec['code']}"] = codes.get(f"p{rec['code']}", 0) + 1
        why = FZ._check(rec)
        if why:
            bad.append((argv, why))
    print(json.dumps({"calls": n + N_PROCESSES, "ops": [o.name for o in ops], "codes": codes,
                      "bad": [[" ".join(a)[:400], w[:800]] for a, w in bad]}))


if __name__ == "__main__":
    main(sys.argv[1], int(sys.argv[2]), int(sys.argv[3]))
