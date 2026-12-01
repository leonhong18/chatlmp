"""What a default run says it did not run: the real-file and recorded-day tiers skip unless their
variable names a folder, and the frontend checks skip unless `CHATLMP_SPP_UI_CHECKS=1` with this repository's frontend
installed, so the end of the run counts each kind and says how to run it, rather than leaving a green run that tested no
real file."""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

from conftest import sandbox_env

ROOT = Path(__file__).resolve().parents[1]


def test_a_default_run_counts_the_tiers_it_did_not_run(tmp_path):
    env = {k: v for k, v in sandbox_env().items() if k not in ("CHATLMP_SPP_REAL", "CHATLMP_SPP_RECORDED")}
    p = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests/test_real_files.py",
                        "tests/test_ladder.py", "-k", "real or recorded"], cwd=ROOT, env=env, capture_output=True,
                       text=True, timeout=600, stdin=subprocess.DEVNULL)
    out = p.stdout
    assert p.returncode == 0, out[-3000:]
    real = len(re.findall(r"SKIPPED \[(\d+)\] tests/test_real_files\.py", out))
    m = re.search(r"not run: (\d+) real-file tests? \(set CHATLMP_SPP_REAL to a folder of SPP's portal files: "
                  r"CHATLMP_SPP_REAL=<folder> uv run pytest tests/test_real_files\.py\)", out)
    assert m and int(m.group(1)) == sum(int(n) for n in re.findall(r"SKIPPED \[(\d+)\] tests/test_real_files\.py", out)), out[-3000:]
    assert real and re.search(r"not run: \d+ recorded-day tests? \(set CHATLMP_SPP_RECORDED", out), out[-3000:]


def test_the_frontend_skips_are_counted_and_nothing_else_is():
    """The frontend checks' own skip reasons (`tests/test_ui_spp.py`) count as frontend tests; the hardening
    suites' skip when the core's tests cannot be loaded does not."""
    import test_ui_spp as ui
    from conftest import NOT_RUN, not_run_kind

    frontend = next(i for i, (_, what, _) in enumerate(NOT_RUN) if what == "frontend")
    for mark in (ui.needs_core, ui.needs_markets):
        assert not_run_kind(mark.kwargs["reason"]) == frontend, mark.kwargs["reason"]
    assert not_run_kind("the core's tests cannot be loaded (RuntimeError: no tests/ folder beside the core)") is None
    assert not_run_kind("no node on PATH to run frontend-ext/verdict.ts") is None
