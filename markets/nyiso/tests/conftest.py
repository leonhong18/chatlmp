"""Test sandbox: every Chat LMP path points inside the package's `sandbox/` folder (git-ignored) and the per-user
settings file is off, before anything imports the core (chatlmp/config.py reads both at import). The core's session
overlay and leak guard (`chatlmp.testing`, its docs/testing.md) sit on top: `CHATLMP_DATA` and `CHATLMP_AGENT_DATA` name a
per-run session below `sandbox/pytest/sessions`, and a run that writes the data folder beneath it fails. Subprocesses get
the same variables explicitly (`sandbox_env`). No test reads live market data or opens a network connection.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SANDBOX = ROOT / "sandbox" / "pytest"

ENV = {
    "CHATLMP_SETTINGS": "",  # empty: no settings file is read
    "CHATLMP_DATA": str(SANDBOX / "data"),
    "CHATLMP_AGENT_DATA": str(SANDBOX / "agent"),
}
os.environ.update(ENV)
os.environ.setdefault("CHATLMP_PLUGINS", "")
Path(ENV["CHATLMP_DATA"]).mkdir(parents=True, exist_ok=True)

# Before anything imports chatlmp.config. Imported by name, not `pytest_plugins` (this conftest is not the top-level one)
# and not `*` (its `env` fixture and `SANDBOX` would shadow names the tests here use).
from chatlmp.testing import sandbox as _sandbox  # noqa: E402

ENV.update(_sandbox.start(SANDBOX / "sessions").env)
from chatlmp.testing.pytest_plugin import (pytest_configure, pytest_runtest_setup,  # noqa: E402,F401
                                           pytest_sessionfinish, pytest_terminal_summary)

for k in ("CHATLMP_DATA", "CHATLMP_AGENT_DATA"):
    Path(ENV[k]).mkdir(parents=True, exist_ok=True)

# The zipped fixtures (masked bid months, a monthly price zip) are built from invented text at test time and never
# committed: the repository ignores *.zip (tests/fixtures/make_fixtures.py, `write_zips`).
from fixtures import make_fixtures as _fixtures  # noqa: E402

_fixtures.write_zips()

PLUGINS = "chatlmp_markets.plugin,chatlmp_nyiso.plugin"


def sandbox_env(**extra: str) -> dict[str, str]:
    """The environment for a subprocess: the sandbox variables, explicitly, plus `extra`."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("CHATLMP_")}
    env.update(ENV)
    env.update(extra)
    return env


@pytest.fixture
def plugin_set(monkeypatch):
    """Load exactly the given plug-in modules in this process (core discovery, the inputs report and the market
    registry reset)."""
    from chatlmp import inputs, plugins

    from chatlmp_markets import registry

    def use(*modules: str):
        monkeypatch.setenv("CHATLMP_PLUGINS", ",".join(modules))
        plugins.reset()
        registry.reset()
        monkeypatch.setattr(inputs, "_MERGED", None)
        return plugins.loaded()

    yield use
    monkeypatch.setenv("CHATLMP_PLUGINS", "")
    plugins.reset()
    registry.reset()
    monkeypatch.setattr(inputs, "_MERGED", None)
