"""Test sandbox: every Chat LMP path points inside the repository's `sandbox/` folder (git-ignored), and the per-user
settings file is off, before anything imports the core (chatlmp/config.py reads both at import). The core's session
overlay and leak guard (`chatlmp.testing`, the core's docs/testing.md) sit on top: `CHATLMP_DATA` and `CHATLMP_AGENT_DATA`
name a per-run session below `sandbox/pytest/sessions`, and a run that writes the data folder beneath it fails.
Subprocesses get the same variables explicitly (`sandbox_env`). No test reads market data or the network.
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
# and not `*` (its `env` fixture and `SANDBOX` would shadow the names here).
from chatlmp.testing import sandbox as _sandbox  # noqa: E402

ENV.update(_sandbox.start(SANDBOX / "sessions").env)
from chatlmp.testing.pytest_plugin import (pytest_configure, pytest_runtest_setup,  # noqa: E402,F401
                                           pytest_sessionfinish)
from chatlmp.testing.pytest_plugin import pytest_terminal_summary as _core_summary  # noqa: E402

# The tiers a default run skips, by the variable or folder named in their skip reason, and how to run each (a parser that
# broke on a real file would otherwise stay green with no word of why).
NOT_RUN = (("$CHATLMP_PJM_REAL_SAMPLES", "real-file",
            "CHATLMP_PJM_REAL_SAMPLES=<a folder of PJM's public model files you saved> uv run pytest -q tests/test_real_files.py"),
           ("$CHATLMP_PJM_ARCHIVE", "saved-day",
            "CHATLMP_PJM_ARCHIVE=<a folder of PJM files you saved> uv run pytest -q tests/test_backcast.py"),
           ("Checking it", "frontend", "install the core's and chatlmp-markets' frontend as frontend-ext/README.md, "
                                       "'Checking it', says"))
# (the frontend tests' skip reasons point at that README section)


def pytest_terminal_summary(terminalreporter, exitstatus, config):
    """The core's leak report, then how many tests of each tier this run did not run, and the command that runs them."""
    _core_summary(terminalreporter, exitstatus, config)
    counts = {tier: 0 for _, tier, _ in NOT_RUN}
    for rep in terminalreporter.stats.get("skipped", []):
        reason = rep.longrepr[2] if isinstance(rep.longrepr, tuple) else str(rep.longrepr)
        tier = next((t for key, t, _ in NOT_RUN if key in reason), None)
        if tier is not None:
            counts[tier] += 1
    for _, tier, how in NOT_RUN:
        if counts[tier]:
            terminalreporter.write_line(f"not run here: {counts[tier]} {tier} test(s); to run them: {how}")

for k in ("CHATLMP_DATA", "CHATLMP_AGENT_DATA"):
    Path(ENV[k]).mkdir(parents=True, exist_ok=True)

PLUGINS = "chatlmp_markets.plugin,chatlmp_pjm.plugin"
FIXTURES = Path(__file__).resolve().parent / "fixtures"


def sandbox_env(**extra: str) -> dict[str, str]:
    """The environment for a subprocess: no inherited `CHATLMP_*` variable, the sandbox variables (this run's session)
    explicitly, the plug-ins `extra` names (none by default), plus the rest of `extra`."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("CHATLMP_")}
    env.update(ENV, CHATLMP_PLUGINS="")
    env.update(extra)
    for k in ("CHATLMP_DATA", "CHATLMP_AGENT_DATA"):
        Path(env[k]).mkdir(parents=True, exist_ok=True)
    env.pop("PYTHONHASHSEED", None)  # a fixed seed hides what differs between an agent's fresh processes
    return env


@pytest.fixture(scope="session")
def world_root():
    """The synthetic PJM world (`fixtures/backcast_world.py`), with the synthetic contingency list, once per session."""
    import shutil
    import sys

    sys.path.insert(0, str(FIXTURES))
    import backcast_world

    root = SANDBOX / "world"
    if root.exists():
        shutil.rmtree(root)
    backcast_world.write(root)
    shutil.copy(FIXTURES / "pjm" / "pjm-contingency-list.xml", root)
    return root


@pytest.fixture(scope="session")
def env(world_root):
    """A plug-ins-on subprocess environment over the world (the hardening suites' `Box` adds its own agent store)."""
    return sandbox_env(CHATLMP_PLUGINS=PLUGINS, CHATLMP_PJM_ARCHIVE=str(world_root),
                       CHATLMP_PJM_RESULTS=str(SANDBOX / "world-results"))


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
