"""The core's own agent-hardening suites, run unchanged with MISO loaded, so a plug-in's registrations cannot break them
(docs/testing.md in the core). They need the public IEEE 118 case: `CHATLMP_TEST_CASES` names a folder holding
`ieee118/case118.m`, which is cloned into this suite's sandbox and never written. Without it they skip, with the reason.

The core's own conftest runs them on a session overlay of that sandbox, in the repository root's `.test-sandbox/`
(`CHATLMP_TEST_ROOT`); nothing is written outside the repository. The fuzz reaches MISO's ops because it fuzzes the registry; the MCP tool-list check skips itself with
plug-ins loaded (`tests/test_hardening.py` runs the burst against the live list).
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import core_suites
from conftest import PLUGINS, SANDBOX, sandbox_env

SUITES = ["test_agent_stress.py", "test_agent_crash.py", "test_agent_identity.py", "test_agent_mcp_load.py",
          "test_agent_cli_fuzz.py"]


def test_the_cores_suites_pass_with_miso_loaded():
    src = os.environ.get("CHATLMP_TEST_CASES", "")
    if not src or not (Path(src) / "ieee118" / "case118.m").is_file():
        pytest.skip("set CHATLMP_TEST_CASES to a folder holding ieee118/case118.m (a public IEEE test case) to run the "
                    "core's suites unchanged with MISO loaded")
    core = core_suites.core_root()
    data = SANDBOX / "core-suites-data"
    shutil.rmtree(data, ignore_errors=True)
    (data / "cases").mkdir(parents=True)
    subprocess.run(["cp", "-cRp", str(Path(src) / "ieee118"), str(data / "cases" / "ieee118")], check=True)
    env = sandbox_env(CHATLMP_PLUGINS=PLUGINS, CHATLMP_DATA=str(data), CHATLMP_TEST_ROOT=str(core / ".test-sandbox"),
                      PYTHONDONTWRITEBYTECODE="1")
    p = subprocess.run([sys.executable, "-m", "pytest", *[str(core / "tests" / s) for s in SUITES], "-m", "hardening",
                        "-o", "addopts=", "-q", "-x", "-p", "no:cacheprovider", "--rootdir", str(core)],
                       env=env, cwd=str(core), capture_output=True, text=True, timeout=1500, stdin=subprocess.DEVNULL)
    tail = p.stdout[-6000:] + p.stderr[-2000:]
    assert p.returncode == 0, tail
    assert re.search(r"\d+ passed", p.stdout), tail
    print(p.stdout.strip().splitlines()[-1])  # the counts, for the run's log
