"""The suite's data sandbox (docs/testing.md), the case fixtures and the subprocess environment: all of it is
`chatlmp.testing` (the sandbox and leak guard in `sandbox.py`, the markers and fixtures in `pytest_plugin.py`), so a
plug-in package's suite gets the same by loading `chatlmp.testing.pytest_plugin`.

`config.DATA` and every path derived from it are bound when their module is imported, so the sandbox starts here,
before anything imports `chatlmp`, with its sessions in this checkout's git-ignored `.test-sandbox/`
(`CHATLMP_TEST_ROOT` moves them).

Each test module belongs to one component (`components.py`): `--component <name>` (repeatable) runs those alone, and
the modules of a component this environment does not hold (an install of the solver alone, say) are left out and
counted in the summary, so `pytest tests` in any environment runs exactly the tests it can.
"""
from pathlib import Path

from chatlmp.testing import sandbox as _sandbox

REPO = Path(__file__).resolve().parents[1]
_sandbox.start(REPO / ".test-sandbox")

import components  # noqa: E402  (after the sandbox: it imports no chatlmp module, but keep the rule simple)

# The suite runs on the default engines, the kernels (`approx.engine_<op>`; docs/pypsa.md "The end state"): its
# numbers, iteration counts and timings are the kernels'. The PyPSA engine is held to them by
# tests/test_pypsa_exact.py, which asks for each engine explicitly; CHATLMP_ENGINE=pypsa runs the suite on PyPSA.
pytest_plugins = ("chatlmp.testing.pytest_plugin",)  # the hooks, markers and fixtures

_LEFT_OUT: dict[str, list[str]] = {}  # component -> test modules left out because it is not installed


def pytest_addoption(parser):
    parser.addoption("--component", action="append", choices=components.TEST_COMPONENTS, default=None,
                     help="run only this component's tests (repeatable): " + ", ".join(components.TEST_COMPONENTS))


def pytest_ignore_collect(collection_path, config):
    p = Path(collection_path)
    if p.suffix != ".py" or not p.name.startswith("test_") or REPO / "tests" not in p.parents:
        return None
    comp = components.component_of_test(p)
    wanted = config.getoption("component")
    if wanted and comp not in wanted:
        return True
    if not components.installed(comp):
        _LEFT_OUT.setdefault(comp, []).append(p.name)
        return True
    return None


def pytest_terminal_summary(terminalreporter, exitstatus, config):
    for comp, names in sorted(_LEFT_OUT.items()):
        terminalreporter.write_line(f"left out {len(names)} test module(s) of the {comp} component, which this "
                                    f"environment does not hold: {', '.join(sorted(names)[:6])}"
                                    f"{', …' if len(names) > 6 else ''}")
