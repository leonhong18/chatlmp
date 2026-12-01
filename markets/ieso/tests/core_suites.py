"""The core's own agent-hardening modules (docs/testing.md in the core, "The agent hardening suites"), reused rather
than restated through `chatlmp_markets.testing`: `core_root` finds the core's checkout this package's workspace sits in
(nothing is cloned or fetched), and `core_suite` imports a module of its `tests/`.

`PLUGIN` is the core's own pytest plug-in, for the nested `pytest` that runs them unchanged with this market's plug-ins
loaded: the `env` fixture, the `cases` and `plugins` skip markers, and a session overlay of that run's data folder. The
core's conftest has other work to do for the core's whole test folder, which this run does not want.

Raises `Unavailable` (the callers skip, with the reason) when the package does not sit inside the core's checkout.
"""
from __future__ import annotations

from pathlib import Path

from chatlmp_markets import testing as shared

SUITES = ("test_agent_stress.py", "test_agent_crash.py", "test_agent_cli_fuzz.py", "test_agent_mcp_load.py",
          "test_agent_identity.py")
PLUGIN = "chatlmp.testing.pytest_plugin"


class Unavailable(RuntimeError):
    """Why the core's test modules cannot be read here."""


def tests_folder(root: Path) -> Path:
    """The core's `tests/` folder, in the checkout this package's workspace sits in."""
    try:
        return shared.core_root(root) / "tests"
    except (RuntimeError, OSError) as e:
        raise Unavailable(str(e)) from None


def module(root: Path, name: str):
    """A module of the core's `tests/` (`agent_procs`, `test_agent_cli_fuzz`, ...): `chatlmp_markets.testing.core_suite`."""
    tests_folder(root)  # the reason, when there is no checkout
    return shared.core_suite(root, name)
