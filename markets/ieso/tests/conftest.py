"""Test sandbox: every Chat LMP path points inside the repository's `sandbox/` folder and the per-user settings file
is off, before anything imports the core (chatlmp/config.py reads both at import). The core's session overlay and leak
guard (`chatlmp.testing`) sit on top: `CHATLMP_DATA` and `CHATLMP_AGENT_DATA` name a per-run session below
`sandbox/pytest/sessions`, and a run that writes the data folder beneath it fails. Subprocesses get the same variables
explicitly (`sandbox_env`). No test touches the network or live market data."""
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
# The core's earlier-name prefix (chatlmp.legacy: standard library only, so importing it binds no path).
from chatlmp.legacy import LEGACY_PREFIX  # noqa: E402

for k in list(os.environ):
    if k.startswith(LEGACY_PREFIX):
        del os.environ[k]  # the core adopts these under their new names
os.environ.update(ENV)
os.environ.pop("CHATLMP_TEST_HOOKS", None)
os.environ.pop("CHATLMP_IESO_FUNDAMENTAL", None)  # a test that wants inputs names its own folder
os.environ.pop("CHATLMP_IESO_NODES", None)  # likewise for the node registry
os.environ.pop("CHATLMP_IESO_FILES", None)  # the default files folder sits under the sandboxed CHATLMP_DATA
os.environ.setdefault("CHATLMP_PLUGINS", "")
for k in ("CHATLMP_DATA", "CHATLMP_AGENT_DATA"):
    Path(ENV[k]).mkdir(parents=True, exist_ok=True)

# Before anything imports chatlmp.config. Imported by name, not `pytest_plugins` (this conftest is not the top-level one)
# and not `*` (its `env` fixture and `SANDBOX` would shadow names the tests here use).
from chatlmp.testing import sandbox as _sandbox  # noqa: E402

ENV.update(_sandbox.start(SANDBOX / "sessions").env)
from chatlmp.testing.pytest_plugin import (pytest_configure, pytest_runtest_setup,  # noqa: E402,F401
                                           pytest_sessionfinish)
from chatlmp.testing.pytest_plugin import pytest_terminal_summary as _core_summary  # noqa: E402

# The tiers a default run skips (no real IESO file is in git), with the variable that runs each
# (AGENTS.md, "Running the tests").
REAL_TIERS = {"tests/test_backcast_recorded.py": "CHATLMP_IESO_FILES"}


def pytest_terminal_summary(terminalreporter, exitstatus, config):
    """The core's summary (the leak guard), then one line per real-file tier that did not run, so a green default run
    never reads as the parsers having met a real file."""
    _core_summary(terminalreporter, exitstatus, config)
    counts: dict[str, int] = {}
    for rep in terminalreporter.stats.get("skipped", []):
        path = rep.nodeid.split("::")[0]
        if path in REAL_TIERS and not os.environ.get(REAL_TIERS[path]):
            counts[path] = counts.get(path, 0) + 1
    for path, n in counts.items():
        terminalreporter.write_line(f"{n} test{'s' if n != 1 else ''} in {path} did not run: ${REAL_TIERS[path]} is "
                                    "unset (AGENTS.md, Running the tests: the real-file tier)")


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """No test reaches the network: any outbound socket connection fails (local Unix sockets still work)."""
    import socket

    real = socket.socket.connect

    def refuse(self, address, *a, **k):
        if self.family == getattr(socket, "AF_UNIX", None):
            return real(self, address, *a, **k)
        raise RuntimeError(f"a test tried to connect to {address!r}; tests are offline")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", lambda *a, **k: refuse(socket.socket(), a[0] if a else None))


def sandbox_env(**extra: str) -> dict[str, str]:
    """The environment for a subprocess: the sandbox variables, explicitly, plus `extra`."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("CHATLMP_", LEGACY_PREFIX))}
    env.update(ENV)
    env.update(extra)
    return env


@pytest.fixture(scope="session")
def table():
    from chatlmp_ieso.market import table as load

    return load()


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
    monkeypatch.setattr(inputs, "_MERGED", None)
