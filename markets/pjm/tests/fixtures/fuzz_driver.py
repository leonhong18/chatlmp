"""Runs the core's seeded CLI fuzz (`test_agent_cli_fuzz.py` at the pinned core, imported unchanged) over this market's
ops, in a process of its own so its registry holds them. `tests/test_hardening_fuzz.py` starts it.

    python fuzz_driver.py <the core's tests folder> <box root> <calls in process> <calls as processes> <seed>
"""
import contextlib
import io
import json
import os
import random
import sys
import traceback
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

folder, root, n_in, n_proc, seed = sys.argv[1], Path(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4]), int(sys.argv[5])
sys.path.insert(0, folder)

import pytest  # noqa: E402

import test_agent_cli_fuzz as F  # noqa: E402
from agent_procs import Box, Stamp, audit_store  # noqa: E402
from chatlmp.agent import cli as agent_cli  # noqa: E402
from chatlmp.agent.ops import registry  # noqa: E402

ours = sorted((o for o in registry().values() if o.name.startswith(("markets.", "pjm."))), key=lambda o: o.name)
F.CHEAP = F.CHEAP | {o.name for o in ours if o.name != "markets.backcast"}  # a backcast's E2 re-clear is the crash suite's

box = Box(root, dict(os.environ))
F._files(box.work)
os.environ["CHATLMP_AGENT_DATA"] = str(box.store)
os.chdir(box.work)
stamp = Stamp(root / "stamp")

r, valid = random.Random(seed), ["2026-08-04", "PJM_RTO", "ALDERTON"]
bad, reached = [], set()
for _ in range(n_in):
    argv = F._example(r, ours, valid)
    reached.add(F._op_of(argv))
    out, err = io.StringIO(), io.StringIO()
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = agent_cli.main(list(argv))
    except BaseException:  # noqa: BLE001 - anything that escapes main breaks the contract
        bad.append((argv, "escaped main:\n" + traceback.format_exc()[-1500:]))
        continue
    why = F._check({"argv": ["chatlmp", *argv], "code": code, "stdout": out.getvalue(), "stderr": err.getvalue()})
    if why:
        bad.append((argv, why))

r2 = random.Random(seed + 1)
calls = [F._example(r2, ours, valid) for _ in range(n_proc)]
with ThreadPoolExecutor(6) as pool:
    recs = list(pool.map(lambda argv: box.cli(*argv, timeout=180), calls))
bad += [(rec["argv"], why) for rec in recs if (why := F._check(rec))]

audit_store(box, pytest.MonkeyPatch())
leaked = stamp.written([Path(os.environ["CHATLMP_PJM_ARCHIVE"])], inside=[box.root])
(box.work / "unreadable.json").chmod(0o600)
print(json.dumps({"bad": [[" ".join(a)[:300], w[:600]] for a, w in bad[:25]], "n_bad": len(bad), "leaked": leaked,
                  "reached": sorted(x for x in reached if x), "ops": [o.name for o in ours]}))
