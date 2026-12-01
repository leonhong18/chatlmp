"""The tests on your own files skip in a default run (no IESO file is in git), and the run says so in one line: how
many did not run and the variable that runs them (AGENTS.md, "Running the tests")."""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

from conftest import sandbox_env

ROOT = Path(__file__).resolve().parents[1]


def test_a_default_run_says_how_many_tests_on_your_files_it_did_not_run():
    env = sandbox_env()
    env.pop("CHATLMP_IESO_FILES", None)
    p = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests/test_backcast_recorded.py"],
                       cwd=ROOT, env=env, capture_output=True, text=True, timeout=600, stdin=subprocess.DEVNULL)
    out = p.stdout
    assert p.returncode == 0, out[-3000:] + p.stderr[-2000:]
    skipped = int(re.search(r"(\d+) skipped", out).group(1))
    lines = re.findall(r"^(\d+) tests? in (\S+) did not run: \$(\w+) is unset", out, re.M)
    assert {(f, v) for _n, f, v in lines} == {("tests/test_backcast_recorded.py", "CHATLMP_IESO_FILES")}, out[-3000:]
    assert sum(int(n) for n, _f, _v in lines) == skipped
