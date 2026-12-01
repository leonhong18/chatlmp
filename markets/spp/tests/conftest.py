"""Test sandbox: every Chat LMP path points inside the repository's `sandbox/` folder, and the per-user settings file
is off, before anything imports the core (chatlmp/config.py reads both at import). The core's own session overlay and
leak guard (`chatlmp.testing`, the core's docs/testing.md) sit on top: `CHATLMP_DATA` and `CHATLMP_AGENT_DATA` name a
per-run session below `sandbox/pytest/sessions`, and a run that writes the data folder beneath it fails. Subprocesses
get the same variables explicitly (`sandbox_env`). No test touches the network.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from chatlmp.legacy import LEGACY_PREFIX  # standard library only: it binds no path, so it may come first

ROOT = Path(__file__).resolve().parents[1]
SANDBOX = ROOT / "sandbox" / "pytest"
PLUGINS = "chatlmp_markets.plugin,chatlmp_spp.plugin"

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
# and not `*` (its `env` fixture and `SANDBOX` would shadow names the tests here use). Importing that module with the
# variables above unset would clone the real data folder.
from chatlmp.testing import sandbox as _sandbox  # noqa: E402

ENV.update(_sandbox.start(SANDBOX / "sessions").env)
from chatlmp.testing.pytest_plugin import (pytest_configure, pytest_runtest_setup,  # noqa: E402,F401
                                           pytest_sessionfinish)
from chatlmp.testing.pytest_plugin import pytest_terminal_summary as _core_summary  # noqa: E402

# What a default run does not run, by the word its skip reason carries: each kind is counted at the end with how to run
# it, so a green run is never taken for one that read real files or rendered the view.
NOT_RUN = ((("CHATLMP_SPP_REAL",), "real-file", "set CHATLMP_SPP_REAL to a folder of SPP's portal files: "
            "CHATLMP_SPP_REAL=<folder> uv run pytest tests/test_real_files.py"),
           (("CHATLMP_SPP_RECORDED",), "recorded-day", "set CHATLMP_SPP_RECORDED to a folder of recorded SPP files"),
           (("CHATLMP_SPP_UI_CHECKS", "no markets/common/frontend-ext"), "frontend",
            "install the repository's frontend and set CHATLMP_SPP_UI_CHECKS=1: frontend-ext/README.md, 'Checking it'"))


def not_run_kind(reason: str) -> int | None:
    """Which `NOT_RUN` kind a skip reason is (its index), or None for any other skip."""
    return next((i for i, (words, _, _) in enumerate(NOT_RUN) if any(w in reason for w in words)), None)


def pytest_terminal_summary(terminalreporter, exitstatus, config):
    _core_summary(terminalreporter, exitstatus, config)
    counts = dict.fromkeys(range(len(NOT_RUN)), 0)
    for rep in terminalreporter.stats.get("skipped", []):
        kind = not_run_kind(str(rep.longrepr[-1]) if isinstance(rep.longrepr, tuple) else str(rep.longrepr))
        if kind is not None:
            counts[kind] += 1
    for i, n in counts.items():
        if n:
            _, what, how = NOT_RUN[i]
            terminalreporter.write_line(f"not run: {n} {what} test{'s' if n != 1 else ''} ({how})", yellow=True)

for k in ("CHATLMP_DATA", "CHATLMP_AGENT_DATA"):
    Path(ENV[k]).mkdir(parents=True, exist_ok=True)


def sandbox_env(**extra: str) -> dict[str, str]:
    """The environment for a subprocess: the sandbox variables, explicitly, plus `extra`."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("CHATLMP_", LEGACY_PREFIX))}
    env.update(ENV)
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


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """No test reaches the network: an internet socket connect in this process fails the test."""
    import socket

    real = socket.socket.connect

    def guarded(self, address):
        if self.family in (socket.AF_INET, socket.AF_INET6):
            raise AssertionError(f"a test tried to connect to {address}: tests never use the network")
        return real(self, address)

    monkeypatch.setattr(socket.socket, "connect", guarded)
    monkeypatch.setattr(socket, "create_connection",
                        lambda address, *a, **k: (_ for _ in ()).throw(
                            AssertionError(f"a test tried to connect to {address}: tests never use the network")))
