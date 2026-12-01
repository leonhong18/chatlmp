"""The core's agent-hardening test modules (`agent_procs`, `test_agent_cli_fuzz`, `test_agent_mcp_load`), through the
shared test kit (`chatlmp_markets.testing.core_suite`), which reads them from the workspace's own checkout of the core.
It stays while the core ships these helpers only in its `tests/` (`chatlmp.testing` has the sandbox, the leak guard and
the markers, not `agent_procs` or the fuzz generator). `docs/hardening.md` says which parts are reused and why the rest
cannot be.
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import pytest
from chatlmp_markets import testing as kit

ROOT = Path(__file__).resolve().parents[2]


@lru_cache(maxsize=None)
def load(name: str):
    """Import one of the core's test modules; skips with the reason when the kit cannot reach the core's checkout (an
    installed copy has no `tests/` beside it)."""
    try:
        return kit.core_suite(ROOT, name)
    except (RuntimeError, OSError, ImportError) as e:
        pytest.skip(f"the core's tests cannot be loaded ({type(e).__name__}: {e})")
