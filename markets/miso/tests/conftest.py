"""Test sandbox: every Chat LMP path points inside the repository's `sandbox/` folder (git-ignored) and the per-user
settings file is off, before anything imports the core (chatlmp/config.py reads both at import). The core's own session
overlay and leak guard (`chatlmp.testing`, the core's docs/testing.md) sit on top: `CHATLMP_DATA` and `CHATLMP_AGENT_DATA`
name a per-run session below `sandbox/pytest/sessions`, and a run that writes the data folder beneath it fails.
Subprocesses get the same variables explicitly (`sandbox_env`). No test makes a network request or reads real market data.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures"
sys.path.insert(0, str(FIXTURES))  # the synthetic-file generators (miso_synth, biff)
SANDBOX = ROOT / "sandbox" / "pytest"
COMMITTED = FIXTURES / "synthetic"  # the committed invented files, with their SYNTHETIC marker
MARKER = "SYNTHETIC"  # the folder's note that every file in it is invented (miso_synth.MARKER)
SYNTHETIC = SANDBOX / "synthetic"  # COMMITTED plus the files built at test time (the zip): `_build_synthetic`


def fixture_files() -> list[Path]:
    """The invented files in `SYNTHETIC`, without its marker."""
    return sorted(p for p in SYNTHETIC.iterdir() if p.is_file() and p.name != MARKER)


# The invented example column mapping (its column names are made up; the invented files of the mapped products are
# written in its layout): every test and every subprocess reads the mapped products through it.
MAPPING = ROOT / "src" / "chatlmp_miso" / "data" / "mapping.example.toml"

ENV = {
    "CHATLMP_SETTINGS": "",  # empty: no settings file is read
    "CHATLMP_DATA": str(SANDBOX / "data"),
    "CHATLMP_AGENT_DATA": str(SANDBOX / "agent"),
    "CHATLMP_MISO_MAPPING": str(MAPPING),
}
os.environ.update(ENV)
os.environ.setdefault("CHATLMP_PLUGINS", "")
Path(ENV["CHATLMP_DATA"]).mkdir(parents=True, exist_ok=True)

# Before anything imports chatlmp.config. Imported by name, not `pytest_plugins` (this conftest is not the top-level one)
# and not `*` (its `env` fixture and `SANDBOX` would shadow the names here). Importing the plug-in bare starts the overlay
# on the real data folder, so it stays below the variables above.
from chatlmp.testing import sandbox as _sandbox  # noqa: E402

ENV.update(_sandbox.start(SANDBOX / "sessions").env)
from chatlmp.testing.pytest_plugin import (pytest_configure, pytest_runtest_setup,  # noqa: E402,F401
                                           pytest_sessionfinish, pytest_terminal_summary)

for k in ("CHATLMP_DATA", "CHATLMP_AGENT_DATA"):
    Path(ENV[k]).mkdir(parents=True, exist_ok=True)

PLUGINS = "chatlmp_markets.plugin,chatlmp_miso.plugin"


def _build_synthetic() -> None:
    """`SYNTHETIC`: a copy of the committed invented files, plus those built at test time and never committed (the
    five-minute zip, `miso_synth.GENERATED`), so every test reads one complete folder."""
    import shutil

    import miso_synth as S

    shutil.rmtree(SYNTHETIC, ignore_errors=True)
    shutil.copytree(COMMITTED, SYNTHETIC)
    for name, data in S.generated_files().items():
        (SYNTHETIC / name).write_bytes(data)


_build_synthetic()


def invented_archive(root: Path) -> Path:
    """`root` marked as an invented archive (a `SYNTHETIC` file at its root), as the synthetic world is: the import
    files this package's own test files only into such an archive, and every result reading it says so."""
    from chatlmp_markets.data import SYNTHETIC_FILE

    root.mkdir(parents=True, exist_ok=True)
    (root / SYNTHETIC_FILE).write_text("invented test archive: the files filed here are chatlmp-miso's test files\n")
    return root


def sandbox_env(**extra: str) -> dict[str, str]:
    """The environment for a subprocess: the sandbox variables, explicitly, plus `extra`."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("CHATLMP_")}
    env.update(ENV)
    env.update(extra)
    return env


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """No test reaches a network: any socket connection fails loudly (MISO's hosts above all)."""
    import socket

    def refuse(*a, **k):
        raise AssertionError(f"a test tried to open a network connection: {a!r}")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)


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


# ---- the synthetic world (hardening, ops) ---------------------------------------------------------------------------
WORLD = SANDBOX / "world"


def world_env(**extra: str) -> dict[str, str]:
    """A subprocess's environment with the world's archive and MISO's plug-ins loaded."""
    base = {"CHATLMP_PLUGINS": PLUGINS, "CHATLMP_MISO_ARCHIVE": str(WORLD / "archive"),
            "CHATLMP_MISO_MASKED": str(WORLD / "masked"), "CHATLMP_WORKERS": "2", "CHATLMP_PRELOAD": "0"}
    return sandbox_env(**{**base, **extra})


@pytest.fixture(scope="session")
def world():
    """The synthetic MISO, filed under the sandbox once per session, with real-time power-balance files added."""
    import datetime as dt
    import shutil

    import miso_synth as S
    import miso_world as W

    shutil.rmtree(WORLD, ignore_errors=True)
    w = W.build()
    W.write(w, WORLD / "archive", WORLD / "masked")
    published = w.dates[-1] + dt.timedelta(days=1)  # the RT reports of the last day are named by the next
    for name, data in (S.pbc("rt", published), S.irsf(published)):
        product = "rt_pbc" if "_rt_pbc" in name else "rt_irsf"
        folder = WORLD / "archive" / product / published.isoformat()
        folder.mkdir(parents=True, exist_ok=True)
        (folder / name).write_bytes(data)
    return w


@pytest.fixture(scope="session")
def env():
    """The base environment of the agent hardening suites' processes (the core's `env` fixture, with MISO loaded)."""
    return world_env()
