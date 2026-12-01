"""The core's agent-hardening material (the core's docs/testing.md, "The agent hardening suites"), read from the core's own
`tests/` folder at the repository root (two levels above this package), because the core's wheel does not ship them.
Reused here:
- `agent_procs.py`, the `Box`, the MCP client, the store audit, `reached` and `kill`;
- `test_agent_cli_fuzz.py` and `test_agent_mcp_load.py`, imported for their generators, call builders and burst test.

What could not be reused unchanged, and why, is in AGENTS.md ("Hardening"). When this package is not inside the
repository (an installed copy), the suites skip with that reason.
"""
from __future__ import annotations

import importlib
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parents[1]  # markets/pjm -> the repository root


def _skip(why: str):
    pytest.skip(f"the core's hardening suites are read from the repository's tests/ folder: {why}",
                allow_module_level=True)


def tests_folder() -> Path:
    """The core's `tests/` folder (the seeded CLI fuzz runs in a process of its own that puts it on its path)."""
    folder = REPO / "tests"
    if not (folder / "agent_procs.py").is_file():
        _skip(f"{folder / 'agent_procs.py'} is not there")
    return folder


def load(name: str):
    """A module of the core's `tests/` (imported once; its fixtures are not collected here)."""
    folder = tests_folder()
    if str(folder) not in sys.path:
        sys.path.append(str(folder))
    try:
        return importlib.import_module(name)
    except ImportError as e:
        _skip(f"{name} does not import: {e}")
