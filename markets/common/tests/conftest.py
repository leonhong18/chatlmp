"""Test sandbox: every Chat LMP path points inside this package's git-ignored `sandbox/` folder, and the per-user
settings file is off, before anything imports the core (chatlmp/config.py reads both at import). The core's own
session overlay and leak guard (`chatlmp.testing`, the core's docs/testing.md) sit on top: `CHATLMP_DATA` and
`CHATLMP_AGENT_DATA` name a per-run session below `sandbox/pytest/sessions`, and a run that writes the data folder
beneath it fails. Subprocesses get the same variables explicitly (`sandbox_env`).
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SANDBOX = ROOT / "sandbox" / "pytest"
FIXTURES = Path(__file__).resolve().parent / "fixtures"

ENV = {
    "CHATLMP_SETTINGS": "",  # empty: no settings file is read
    "CHATLMP_DATA": str(SANDBOX / "data"),
    "CHATLMP_AGENT_DATA": str(SANDBOX / "agent"),
}
from chatlmp.legacy import LEGACY_PREFIX, PREFIX  # noqa: E402 - a constants module: it reads no path

for k in list(os.environ):
    if k.startswith(LEGACY_PREFIX):
        del os.environ[k]  # the core adopts these under their new names
os.environ.update(ENV)
os.environ.setdefault("CHATLMP_PLUGINS", "")
Path(ENV["CHATLMP_DATA"]).mkdir(parents=True, exist_ok=True)

# Before anything imports chatlmp.config. Imported by name, not `pytest_plugins` (this conftest is not the top-level one)
# and not `*` (its `env`, `ieee118` fixtures and `SANDBOX` would shadow names the tests here use).
from chatlmp.testing import sandbox as _sandbox  # noqa: E402

ENV.update(_sandbox.start(SANDBOX / "sessions").env)
from chatlmp.testing.pytest_plugin import (pytest_configure, pytest_runtest_setup,  # noqa: E402,F401
                                           pytest_sessionfinish, pytest_terminal_summary)

for k in ("CHATLMP_DATA", "CHATLMP_AGENT_DATA"):
    Path(ENV[k]).mkdir(parents=True, exist_ok=True)
if str(FIXTURES) not in sys.path:
    sys.path.insert(0, str(FIXTURES))


def sandbox_env(**extra: str) -> dict[str, str]:
    """The environment for a subprocess: the sandbox variables, explicitly, plus `extra`."""
    env = {k: v for k, v in os.environ.items() if not k.startswith((PREFIX, LEGACY_PREFIX))}
    env.update(ENV)
    env["PYTHONPATH"] = str(FIXTURES)
    env.update(extra)
    return env


@pytest.fixture
def plugin_set(monkeypatch):
    """Load exactly the given plug-in modules in this process (core discovery and the market registry reset)."""
    from chatlmp import plugins

    from chatlmp_markets import registry

    def use(*modules: str):
        monkeypatch.setenv("CHATLMP_PLUGINS", ",".join(modules))
        plugins.reset()
        registry.reset()
        return plugins.loaded()

    yield use
    monkeypatch.setenv("CHATLMP_PLUGINS", "")
    plugins.reset()
    registry.reset()
