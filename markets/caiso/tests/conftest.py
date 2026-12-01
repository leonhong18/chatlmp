"""Test sandbox: every Chat LMP path points inside the repository's `sandbox/` folder and the per-user settings file is
off, before anything imports the core (chatlmp/config.py reads both at import). The core's session overlay and leak guard
(`chatlmp.testing`) sit on top: `CHATLMP_DATA` and `CHATLMP_AGENT_DATA` name a per-run session below `sandbox/pytest/sessions`,
and a run that writes the data folder beneath it fails. Subprocesses get the same variables explicitly (`sandbox_env`). No
test opens a network connection or reads market data.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from chatlmp.legacy import LEGACY_PREFIX  # the earlier name's variable prefix (standard library only: config untouched)

ROOT = Path(__file__).resolve().parents[1]
SANDBOX = ROOT / "sandbox" / "pytest"

ENV = {
    "CHATLMP_SETTINGS": "",  # empty: no settings file is read
    "CHATLMP_DATA": str(SANDBOX / "data"),
    "CHATLMP_AGENT_DATA": str(SANDBOX / "agent"),
}
for k in list(os.environ):
    if k.startswith(LEGACY_PREFIX):
        del os.environ[k]  # the core adopts these under their new names
os.environ.update(ENV)
os.environ.setdefault("CHATLMP_PLUGINS", "")
Path(ENV["CHATLMP_DATA"]).mkdir(parents=True, exist_ok=True)

# Before anything imports chatlmp.config. Imported by name, not `pytest_plugins` (this conftest is not the top-level one)
# and not `*` (its `env` and `ieee118` fixtures and `SANDBOX` would shadow names the tests here use).
from chatlmp.testing import sandbox as _sandbox  # noqa: E402

ENV.update(_sandbox.start(SANDBOX / "sessions").env)
from chatlmp.testing.pytest_plugin import (pytest_configure, pytest_runtest_setup,  # noqa: E402,F401
                                           pytest_sessionfinish)
from chatlmp.testing.pytest_plugin import pytest_terminal_summary as _core_summary  # noqa: E402

REAL_FILES = "CHATLMP_CAISO_REAL_FILES"


def pytest_terminal_summary(terminalreporter, exitstatus, config):
    """The core's summary (the leak guard's), then how many real-file tests this run did not run and the command that
    runs them (they skip unless the variable is set, which the per-test skip reasons alone would not sum up)."""
    _core_summary(terminalreporter, exitstatus, config)
    skipped = [r for r in terminalreporter.stats.get("skipped", []) if "real_files" in getattr(r, "keywords", {})]
    if skipped and not os.environ.get(REAL_FILES, "").strip():
        terminalreporter.line(f"real-file tier: {len(skipped)} tests not run (${REAL_FILES} is unset); run them with "
                              f"`{REAL_FILES}=<folder of your OASIS downloads> uv run --package chatlmp-caiso pytest "
                              "markets/caiso/tests -m real_files`")

for k in ("CHATLMP_DATA", "CHATLMP_AGENT_DATA"):
    Path(ENV[k]).mkdir(parents=True, exist_ok=True)

PLUGINS = "chatlmp_markets.plugin,chatlmp_caiso.plugin"


def sandbox_env(**extra: str) -> dict[str, str]:
    """The environment for a subprocess: the sandbox variables, explicitly, plus `extra`."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("CHATLMP_", LEGACY_PREFIX))}
    env.update(ENV)
    env.update(extra)
    return env


@pytest.fixture
def plugin_set(monkeypatch):
    """Load exactly the given plug-in modules in this process (core discovery and the market registry reset)."""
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
    inputs._MERGED = None
