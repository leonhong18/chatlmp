"""The frontend's unit tests (`npm --prefix frontend run test:unit`, `frontend/scripts/unit.mjs`): each `test*` export
of `frontend/unit/*.test.ts(x)` runs through Vite's module runner over a minimal DOM (`frontend/unit/dom.ts`), with no
browser and no server (every request is answered by the test's own mock).

Needs the frontend's packages (`npm --prefix frontend install`): CI's Python jobs have none and skip; its frontend job
runs the same command (`.github/workflows/ci.yml`, "Unit tests")."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

COMPONENT = "ui"  # tests/components.py
FRONTEND = Path(__file__).resolve().parents[1] / "frontend"

pytestmark = pytest.mark.skipif(not (FRONTEND / "node_modules" / ".bin" / "vite").exists() or not shutil.which("node"),
                                reason="frontend packages not installed (npm --prefix frontend install)")


def test_frontend_unit_tests_pass(env):
    e = {k: v for k, v in env.items() if k != "CHATLMP_UI_EXT"}
    r = subprocess.run(["node", "scripts/unit.mjs"], cwd=FRONTEND, env=e, capture_output=True, text=True, timeout=600)
    rows = [json.loads(line) for line in r.stdout.splitlines() if line.startswith("{")]
    failed = [f"{x['file']}::{x['test']}\n{x.get('error', '')}" for x in rows if not x["pass"]]
    assert r.returncode == 0 and not failed, "\n\n".join(failed) or (r.stdout + r.stderr)
    assert rows, r.stdout + r.stderr
    assert f"unit: all {len(rows)} passed" in r.stdout
