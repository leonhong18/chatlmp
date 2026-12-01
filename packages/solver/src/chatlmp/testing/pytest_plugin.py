"""The suite's pytest plug-in: the data sandbox, the leak guard, the `cases` and `plugins` markers, and the fixtures
every package's tests share (`env`, `texas`, `ieee118`, `ieee300`). docs/testing.md has the whole story.

Importing it starts the sandbox, so load it before anything imports the app: from the top-level `conftest.py` of a
test suite, either as a plug-in (`pytest_plugins = ("chatlmp.testing.pytest_plugin",)`) or with a star import after
`chatlmp.testing.sandbox.start(<root>)` has chosen where the sessions live.
"""
from __future__ import annotations

import os

import pytest

# A developer's server settings (scripts/dev's ports, the API guard's extra origins) are not the suite's: the guard and
# the agent's UI links read them, and the tests pin the defaults. Set, not removed, so the settings file cannot supply
# them either. CHATLMP_UI_URL stays: the e2e smoke finds its servers by it.
os.environ.setdefault("CHATLMP_PRELOAD", "0")
os.environ.update(CHATLMP_API_PORT="8770", CHATLMP_UI_PORT="5180", CHATLMP_ALLOWED_ORIGINS="")

from chatlmp.testing import sandbox as _sandbox  # noqa: E402

SANDBOX = _sandbox.start()

from chatlmp.testing.cases import available, have, need  # noqa: E402,F401
LEAKED = pytest.StashKey[list]()


def pytest_sessionfinish(session, exitstatus):
    SANDBOX.remove()
    # a run of only e2e tests drives dev servers that own their data directory, so their writes are not the suite's
    if session.items and all(i.get_closest_marker("e2e") for i in session.items):
        return
    leaked = SANDBOX.leaks()
    if leaked:
        session.config.stash[LEAKED] = leaked
        session.exitstatus = pytest.ExitCode.TESTS_FAILED


def pytest_terminal_summary(terminalreporter, exitstatus, config):
    leaked = config.stash.get(LEAKED, [])
    if leaked:
        tr = terminalreporter
        tr.section("shared data written", red=True)
        where = " or ".join(str(p) for p in SANDBOX.watched)
        tr.line(f"{len(leaked)} paths under {where} changed while the suite ran (a directory listed changed its "
                "entries). Find what bypassed the sandbox (docs/testing.md); if another process wrote them, re-run, "
                "or start the run with CHATLMP_LEAK_GUARD=0.", red=True)
        for p in leaked[:50]:
            tr.line(f"  {p}")
        if len(leaked) > 50:
            tr.line(f"  ... and {len(leaked) - 50} more")


# ---- markers and fixtures --------------------------------------------------------------------------------------------
def pytest_configure(config):
    config.addinivalue_line("markers", "cases(*ids): skip unless these cases are built (a run without data skips them)")
    config.addinivalue_line("markers", "plugins(*names): skip unless these plug-ins are loaded (`CHATLMP_PLUGINS=` "
                                       "runs the public core alone)")


@pytest.hookimpl(tryfirst=True)  # before the test's fixtures open a session
def pytest_runtest_setup(item):
    for m in item.iter_markers("plugins"):
        from chatlmp import plugins

        missing = [n for n in m.args if n not in plugins.names()]
        if missing:
            pytest.skip(f"needs the {', '.join(missing)} plug-in (not loaded: CHATLMP_PLUGINS)")
    for m in item.iter_markers("cases"):
        for case_id in m.args:
            ok, why = available(case_id)
            if not ok:
                pytest.skip(f"{case_id} not available: {why}")


@pytest.fixture(scope="session")
def env():
    """The environment of a subprocess the way an agent runs one: the session sandbox, two workers, no preload."""
    return dict(os.environ, CHATLMP_WORKERS="2", CHATLMP_PRELOAD="0")


@pytest.fixture(scope="session")
def texas():
    return need("texas2k")


@pytest.fixture(scope="session")
def ieee118():
    return need("ieee118")


@pytest.fixture(scope="session")
def ieee300():
    return need("ieee300")
