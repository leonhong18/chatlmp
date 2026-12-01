"""The core's seeded flag fuzz (its tests/test_agent_cli_fuzz.py, loaded at the pinned revision) over this market's ops:
malformed, over-long and path-like ids, unicode, negative and huge numbers, `nan` and `inf`, missing and malformed files,
wrong types, unknown and repeated flags. Every call prints one JSON document, exits with a documented code (never 1),
shows no traceback and writes nothing outside its box."""
from __future__ import annotations

import json
import random
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from conftest import PLUGINS, SANDBOX, sandbox_env

sys.path.insert(0, str(Path(__file__).parent / "hardening"))
import core_suites  # noqa: E402
import fuzz_driver  # noqa: E402
import world  # noqa: E402

pytestmark = pytest.mark.hardening

SEED, IN_PROCESS, PROCESSES = 20261108, 500, 24


@pytest.fixture(scope="module")
def box(tmp_path_factory):
    ap = core_suites.load("agent_procs")
    root = tmp_path_factory.mktemp("fuzz")
    arch = world.build(SANDBOX / "fuzz-world")
    env = sandbox_env(CHATLMP_PLUGINS=PLUGINS, CHATLMP_SPP_FILES=str(arch), CHATLMP_DATA=str(root / "data"))
    return ap.Box(root / "box", env), arch


def _report(bad) -> str:
    return f"{len(bad)} calls broke the contract:\n" + "\n".join(f"{' '.join(a)[:300]}\n    {w[:500]}" for a, w in bad[:15])


def test_generated_calls_keep_the_contract_in_process(box):
    b, arch = box
    stamp = core_suites.load("agent_procs").Stamp(b.root / "stamp")
    p = subprocess.run([sys.executable, str(Path(fuzz_driver.__file__)), str(b.work), str(SEED), str(IN_PROCESS)],
                       capture_output=True, text=True, env=b.env, timeout=600, stdin=subprocess.DEVNULL)
    assert p.returncode == 0, p.stderr[-3000:]
    doc = json.loads(p.stdout.strip().splitlines()[-1])
    assert doc["calls"] == IN_PROCESS and not doc["bad"], _report(doc["bad"])
    assert doc["answered"] >= 100, f"only {doc['answered']} calls got past the refusals"
    # every op that can answer on this archive did, with generated flags beside the anchored market and day
    need = fuzz_driver.CHEAP - {"markets.nodes"}  # refused until the node registry is built
    assert need <= set(doc["ran"]), f"never answered: {sorted(need - set(doc['ran']))}; ran: {doc['ran']}"
    assert {"spp.areas", "spp.dc-ties", "spp.curves"} <= set(doc["reached"])
    assert not stamp.written([arch], inside=[b.root]), "the fuzz wrote into the archive"


def test_generated_calls_keep_the_contract_as_processes(box):
    b, arch = box
    code = ("import sys, json, random\n"
            f"sys.path.insert(0, {str(Path(fuzz_driver.__file__).parent)!r})\n"
            "import fuzz_driver as f\n"
            f"r = random.Random({SEED + 1})\n"
            "fz = f.generator()\n"
            f"print(json.dumps([fz._example(r, f.ops(), f.VALID) for _ in range({PROCESSES})]))\n")
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=b.env, timeout=120,
                       stdin=subprocess.DEVNULL)
    assert p.returncode == 0, p.stderr[-2000:]
    calls = json.loads(p.stdout.strip().splitlines()[-1])
    fz = core_suites.load("test_agent_cli_fuzz")
    with ThreadPoolExecutor(6) as pool:
        recs = list(pool.map(lambda argv: b.cli(*argv, timeout=180), calls))
    bad = [(rec["argv"], why) for rec in recs if (why := fz._check(rec))]
    assert not bad, _report(bad)


def test_the_generator_reaches_this_markets_ops():
    code = ("import sys, json, random\n"
            f"sys.path.insert(0, {str(Path(fuzz_driver.__file__).parent)!r})\n"
            "import fuzz_driver as f\n"
            f"r = random.Random({SEED})\n"
            "fz = f.generator()\n"
            "print(json.dumps(sorted({fz._op_of(fz._example(r, f.ops(), f.VALID)) for _ in range(1500)})))\n")
    env = sandbox_env(CHATLMP_PLUGINS=PLUGINS)
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, timeout=120,
                       stdin=subprocess.DEVNULL)
    assert p.returncode == 0, p.stderr[-2000:]
    reached = set(json.loads(p.stdout.strip().splitlines()[-1]))
    assert {"spp.areas", "spp.dc-ties", "spp.curves", "markets.backcast", "markets.decompose"} <= reached
