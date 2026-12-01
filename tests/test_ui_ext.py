"""The UI extension mechanism (docs/extending.md, "UI extensions"): CHATLMP_UI_EXT names directories whose modules
register views, tools and providers with the shell's registries through `virtual:chatlmp-ext`. Several load at once,
in the order listed; two registering one id stop start-up with both named. `frontend/scripts/ext-selftest.mjs` checks
that with the test extensions in `frontend/test-ext/` (Vite's module runner, no browser); the typecheck holds the core
alone (it may not name an extension's types), and the core with extensions.

Needs the frontend's packages (`npm --prefix frontend install`): CI's Python jobs have none and skip; its frontend job
runs the same commands."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

COMPONENT = "ui"  # tests/components.py
FRONTEND = Path(__file__).resolve().parents[1] / "frontend"
TEST_EXT = [FRONTEND / "test-ext" / "alpha", FRONTEND / "test-ext" / "beta"]  # two that load together (test-ext/README.md)

pytestmark = pytest.mark.skipif(not (FRONTEND / "node_modules" / ".bin" / "vite").exists() or not shutil.which("node"),
                                reason="frontend packages not installed (npm --prefix frontend install)")


def _run(env: dict, script: str, ext: list[Path] | None) -> subprocess.CompletedProcess:
    e = {k: v for k, v in env.items() if k != "CHATLMP_UI_EXT"}
    if ext is not None:
        e["CHATLMP_UI_EXT"] = os.pathsep.join(str(p) for p in ext)
    return subprocess.run(["node", f"scripts/{script}"], cwd=FRONTEND, env=e, capture_output=True, text=True, timeout=300)


def test_two_extensions_load_in_order_and_a_shared_id_is_refused_naming_both(env):
    r = _run(env, "ext-selftest.mjs", None)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "ext-selftest: all passed" in r.stdout
    assert 'registered by both extension \\"alpha\\"' in r.stdout and 'extension \\"clash\\"' in r.stdout


@pytest.mark.parametrize("ext", ["none", "two test extensions"])
def test_typecheck(env, ext):
    r = _run(env, "typecheck.mjs", None if ext == "none" else TEST_EXT)
    assert r.returncode == 0, r.stdout + r.stderr


def test_the_extensions_named_load_after_the_core_without_a_conflict(env):
    """With CHATLMP_UI_EXT set, the self-test also loads the extensions it names after the core's registries: the way a
    plug-in package checks its own extension (`CHATLMP_UI_EXT=<its dir> npm --prefix frontend run test:ext`)."""
    r = _run(env, "ext-selftest.mjs", TEST_EXT)
    assert r.returncode == 0, r.stdout + r.stderr
    assert '"case":"CHATLMP_UI_EXT loads with no conflict","pass":true' in r.stdout
