"""What the CAISO op and hardening tests share: the core's agent-hardening helpers, and a `Box` inside the package's
sandbox.

**Reuse, not copies.** The core's suites are in the repository's `tests/`, which its wheel does not carry. `core_tests()`
puts that folder on `sys.path` (`chatlmp_markets.testing.core_suite`), so `Box`, `Mcp`, `released`, `audit_store`, `check_cli`, `kill`, `reached` and the fuzz
generator are the core's own, at the same revision. `chatlmp.testing` does not carry them (it has the sandbox, the leak
guard and the markers, which `conftest.py` uses). No network is used."""
from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SANDBOX = ROOT / "sandbox"
PLUGINS = "chatlmp_markets.plugin,chatlmp_caiso.plugin"


def core_tests() -> None:
    """The core's test helpers, importable (`from agent_procs import ...`): the shared `core_suite`, which reads the
    core's `tests/` from the workspace checkout this package sits in (nothing is cloned)."""
    from chatlmp_markets import testing as kit

    kit.core_suite(ROOT, "agent_procs")


def environment(archive: Path, results: Path, **extra: str) -> dict[str, str]:
    from conftest import sandbox_env

    return sandbox_env(CHATLMP_PLUGINS=PLUGINS, CHATLMP_CAISO_FILES=str(archive), CHATLMP_CAISO_BACKCAST=str(results),
                       **extra)


class EnvShim:
    """`monkeypatch.setenv` for a helper used outside pytest."""

    @staticmethod
    def setenv(k: str, v: str) -> None:
        os.environ[k] = v


def fresh(name: str) -> Path:
    """An empty folder for one test inside the repository's sandbox (`sandbox/` is git-ignored; the rules forbid agent
    stores outside the worktree, so a pytest `tmp_path`, which macOS keeps under $TMPDIR, is not used for one)."""
    root = SANDBOX / "hardening" / name
    shutil.rmtree(root, ignore_errors=True)
    root.mkdir(parents=True)
    return root


def job_id(doc: dict) -> str:
    j = doc["job"]
    return j["id"] if isinstance(j, dict) else j


def stable(doc: dict) -> dict:
    """A result without what differs between two runs of it (when and whether it was cached)."""
    d = json.loads(json.dumps(doc))
    p = d.get("provenance") or {}
    for k in ("created", "cached", "pool"):
        p.pop(k, None)
    return d


def outside_roots() -> list[Path]:
    """Where a suite must write nothing (`Stamp.written`): this checkout outside its sandbox, and the per-user data folder."""
    # CHATLMP_LEAK_GUARD=0 (the core's switch) when another process on the machine writes the per-user folder during a run
    return [ROOT] if os.environ.get("CHATLMP_LEAK_GUARD") == "0" else [ROOT, Path.home() / "Library" / "Application Support" / "chatlmp"]


def outside_prune(box_root: Path) -> list[Path]:
    return [box_root, SANDBOX, ROOT / ".git", ROOT / ".venv", ROOT / ".cache", ROOT / ".pytest_cache"]
