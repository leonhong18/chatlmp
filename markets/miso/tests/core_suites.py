"""The core's agent test helpers: `agent_procs` (real CLI and MCP processes, the output contract, the store audit),
`test_agent_cli_fuzz`, `test_agent_mcp_load`, and its benchmark loader (docs/testing.md and docs/agent-bench.md in the
core).

The core's `chatlmp.testing` has the sandbox, the leak guard and the markers (`tests/conftest.py` uses them) but not these
helpers: they are in the core's own `tests/` and `scripts/`, which its wheel does not ship. This package lives in the
same repository (`markets/miso`), so they are read from the repository root, two levels up. Nothing here edits them.
"""
from __future__ import annotations

import importlib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parents[1]  # markets/miso -> the repository root


def core_root() -> Path:
    """The repository root, which holds the core's `tests/` and `scripts/`. Raises `RuntimeError` when they are not
    there (the package outside its repository)."""
    if not (REPO / "tests" / "agent_procs.py").is_file():
        raise RuntimeError(f"the core's tests/ are not at {REPO / 'tests'}: run this package's tests inside the "
                           "repository it ships in")
    return REPO


def load(name: str):
    """Import a module of the core's `tests/` (or `scripts/` for the benchmark)."""
    root = core_root()
    for sub in ("tests", "scripts"):
        p = str(root / sub)
        if p not in sys.path:
            sys.path.append(p)
    return importlib.import_module(name)
