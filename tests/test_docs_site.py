"""`mkdocs.yml` builds docs/ into a static site (docs/docs-site.md); the strict build is fast enough (~2 s) to
pin into the suite so a broken internal link or a stale nav entry fails here, not only on a manual check.
"""
import subprocess
import sys
import time
from pathlib import Path

import pytest

COMPONENT = "docs"  # tests/components.py
ROOT = Path(__file__).resolve().parents[1]

pytest.importorskip("mkdocs", reason="docs site tooling is the `docs` dependency group: `uv sync --group docs`")


def test_strict_build_has_no_warnings(tmp_path):
    start = time.monotonic()
    run = subprocess.run(
        [sys.executable, "-m", "mkdocs", "build", "--strict", "--site-dir", str(tmp_path / "site")],
        cwd=ROOT, capture_output=True, text=True, timeout=60,
    )
    elapsed = time.monotonic() - start
    assert run.returncode == 0, run.stdout + run.stderr
    assert elapsed < 60, f"the strict build took {elapsed:.1f}s; docs/docs-site.md says it should stay under a minute"
