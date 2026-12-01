"""The seeded flag fuzz of the core (its `tests/test_agent_cli_fuzz.py`, its own generator) over CAISO's ops and the
generic ops on CAISO: malformed, over-long and path-like ids, unicode, huge numbers, `nan`, `inf`, unknown and repeated
flags. Every call must print exactly one JSON document, exit with a documented code (never 1), show no traceback and
write nothing outside its box. Runs in a subprocess, because `chatlmp.agent.ops` keeps one registry per process and this
session's `CHATLMP_PLUGINS` is empty."""
from __future__ import annotations

import json
import subprocess
import sys

import pytest

import caiso_world as CW
import hardening_support as H

pytestmark = pytest.mark.hardening

DRIVER = r"""
import contextlib, io, json, os, random, sys, traceback
from pathlib import Path
import hardening_support as H
H.core_tests()
import test_agent_cli_fuzz as F
from agent_procs import Box, Stamp, audit_store, check_cli
from chatlmp.agent.ops import registry
from chatlmp.agent.cli import main

SEED, IN_PROCESS, PROCESSES = 20261108, 500, 40
ops = [o for n, o in sorted(registry().items()) if n.startswith(("markets.", "caiso."))]
F.IDISH |= {"market", "baa", "location", "constraint", "prefix", "source", "kind", "variant"}
F.DATES += ["2026-10-01", "2026-10-02", "2026-11-01"]
F.CHEAP |= {o.name for o in ops}
valid = ["caiso"] * 10 + ["CISO", "PACE", "AZPS", "dam_lmp", "E0", "ir."]

root = Path(sys.argv[1])
env = json.loads(sys.argv[2])
box = Box(root / "box", env)
F._files(box.work)
os.chdir(box.work)
for k, v in (("CHATLMP_AGENT_DATA", box.store), *box.stores.items()):  # each plug-in's own stores, in the box
    os.environ[k] = str(v)
stamp = Stamp(root / "stamp")
r = random.Random(SEED)
reached, bad, ok = set(), [], {}
for _ in range(IN_PROCESS):
    argv = F._example(r, ops, valid)
    reached.add(F._op_of(argv))
    out, err = io.StringIO(), io.StringIO()
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(list(argv))
    except BaseException:
        bad.append((["chatlmp", *argv], "escaped main:\n" + traceback.format_exc()[-2000:]))
        continue
    if code == 0:
        name = F._op_of(argv)
        ok[name] = ok.get(name, 0) + 1
    why = F._check({"argv": ["chatlmp", *argv], "code": code, "stdout": out.getvalue(), "stderr": err.getvalue()})
    if why:
        bad.append((["chatlmp", *argv], why))
r2 = random.Random(SEED + 1)
from concurrent.futures import ThreadPoolExecutor
calls = [F._example(r2, ops, valid) for _ in range(PROCESSES)]
with ThreadPoolExecutor(6) as pool:
    recs = list(pool.map(lambda a: box.cli(*a, timeout=180), calls))
bad += [(rec["argv"], why) for rec in recs if (why := F._check(rec))]
audit_store(box, H.EnvShim)
print(json.dumps({"bad": F._report(bad) if bad else "", "reached": sorted(x for x in reached if x), "ok": ok, "n": IN_PROCESS + PROCESSES,
                  "leaked": stamp.written([H.SANDBOX / "pytest" / "data", *H.outside_roots()], inside=H.outside_prune(box.root))}))
"""


def test_the_seeded_flag_fuzz_keeps_the_contract():
    root = H.SANDBOX / "hardening" / "fuzz"
    import shutil
    shutil.rmtree(root, ignore_errors=True)
    root.mkdir(parents=True)
    archive = CW.build_archive(root / "archive")
    env = H.environment(archive, root / "results")
    env["PYTHONPATH"] = str(H.ROOT / "tests")
    p = subprocess.run([sys.executable, "-c", DRIVER, str(root), json.dumps(env)], capture_output=True, text=True, env=env,
                       timeout=420, stdin=subprocess.DEVNULL, cwd=H.ROOT)
    assert p.returncode == 0, p.stdout[-2000:] + p.stderr[-4000:]
    res = json.loads(p.stdout.strip().splitlines()[-1])
    assert not res["bad"], res["bad"]
    assert set(res["reached"]) >= {"caiso.footprint", "caiso.ghg", "caiso.ir", "markets.backcast", "markets.decompose"}, res["reached"]
    assert not res["leaked"], res["leaked"][:20]
    assert sum(res["ok"].values()) >= 25 and res["ok"].get("caiso.footprint", 0) > 0, res["ok"]  # real calls, not only refusals
