"""The seeded flag fuzz (the core's `test_agent_cli_fuzz.py`, imported unchanged) over this market's ops, in a process
whose registry holds them: one JSON document, a documented exit code, no traceback, nothing written outside the box.
Run through `fixtures/fuzz_driver.py` because the fuzz needs the plug-ins loaded for the whole process."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

import core_suite

pytestmark = pytest.mark.hardening
DRIVER = Path(__file__).parent / "fixtures" / "fuzz_driver.py"
SEED, IN_PROCESS, PROCESSES = 20261108, 500, 40


def test_generated_calls_keep_the_contract(tmp_path, env):
    folder = core_suite.tests_folder()
    p = subprocess.run([sys.executable, str(DRIVER), str(folder), str(tmp_path / "box"), str(IN_PROCESS), str(PROCESSES),
                        str(SEED)], capture_output=True, text=True, env=env, timeout=540, stdin=subprocess.DEVNULL)
    assert p.returncode == 0, (p.stdout[-2000:], p.stderr[-3000:])
    doc = json.loads(p.stdout.strip().splitlines()[-1])
    assert doc["n_bad"] == 0, json.dumps(doc["bad"], indent=2)
    assert not doc["leaked"], doc["leaked"][:20]
    assert set(doc["reached"]) >= {"pjm.contingency-graph", "pjm.reserves"}, doc["reached"]
    assert len(doc["ops"]) >= 12, doc["ops"]
