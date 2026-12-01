"""Paths and runtime settings. Everything large lives outside the repository.

Each setting is read from the environment first, then from the per-user settings file (`SETTINGS_FILE`: KEY=VALUE
lines, read with python-dotenv, so every entry point sees the same values: CLI, MCP, the API and `scripts/dev`), then
falls back to the default here. The settings file never overrides a variable that is already set.
"""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import dotenv_values
from platformdirs import user_config_dir, user_data_dir

try:
    from . import brand, legacy
except ImportError:  # loaded as a lone file (tests/conftest.py reads DATA without importing the package)
    from chatlmp import brand, legacy

def checkout() -> Path | None:
    """The repository this module runs from, when it runs from one: the nearest folder above it that holds the
    workspace's `pyproject.toml` and its `packages/` (each component's folder). None in an installed package."""
    for p in Path(__file__).resolve().parents:
        if (p / "pyproject.toml").is_file() and (p / "packages").is_dir():
            return p
    return None


# The repository root in a checkout; elsewhere (an installed package) a folder that holds no checkout's files, so
# paths under it simply do not exist.
REPO = checkout() or Path(__file__).resolve().parents[2]

legacy.adopt()  # every module that reads a CHATLMP_* variable imports this module first (tests/test_legacy_names.py)


def _user_dir(kind, name: str) -> Path:
    return Path(kind(name, appauthor=False))


def settings_file() -> Path | None:
    """The per-user settings file: `$CHATLMP_SETTINGS`, else `settings.env` in the platform's user config
    directory (`~/Library/Application Support/<command>` on macOS, `~/.config/<command>` on Linux), else the one in
    the earlier name's directory when only that exists (legacy.py). An empty `CHATLMP_SETTINGS` turns it off."""
    named = os.environ.get("CHATLMP_SETTINGS")
    if named is not None:
        return Path(named).expanduser() if named else None
    new = _user_dir(user_config_dir, brand.COMMAND) / "settings.env"
    old = _user_dir(user_config_dir, legacy.LEGACY_COMMAND) / "settings.env"
    return old if not new.is_file() and old.is_file() else new


SETTINGS_FILE = settings_file()
# The earlier name's settings file when it exists but is not read, because the new default one is (doctor says so).
_OLD_SETTINGS = _user_dir(user_config_dir, legacy.LEGACY_COMMAND) / "settings.env"
UNREAD_LEGACY_SETTINGS = (_OLD_SETTINGS if "CHATLMP_SETTINGS" not in os.environ and SETTINGS_FILE != _OLD_SETTINGS
                          and _OLD_SETTINGS.is_file() else None)
# The variables the settings file supplied (doctor reports them); variables already in the environment are kept. A
# line under a variable's earlier name sets the new one, unless the file also has the new name.
FROM_SETTINGS: dict[str, str] = {}
if SETTINGS_FILE is not None and SETTINGS_FILE.is_file():
    _lines = dotenv_values(SETTINGS_FILE)
    for _k, _v in sorted(_lines.items(), key=lambda kv: kv[0].startswith(legacy.LEGACY_PREFIX)):
        _new = legacy.new_name(_k)
        if _v is not None and _new not in os.environ:
            os.environ[_new] = FROM_SETTINGS[_new] = _v
            if _new != _k:
                legacy.ADOPTED[_new] = _k


def env_path(name: str) -> Path | None:
    """A path setting that may be absent: None when the variable is unset or empty."""
    value = os.environ.get(name, "")
    return Path(value).expanduser() if value else None


def env_paths(name: str) -> list[Path]:
    """An `os.pathsep`-separated list of paths (empty when unset)."""
    return [Path(p).expanduser() for p in os.environ.get(name, "").split(os.pathsep) if p]


def default_data() -> Path:
    """The platform's user data directory (`~/Library/Application Support/<command>` on macOS,
    `~/.local/share/<command>` on Linux), or the earlier name's when only that one holds cases (legacy.py). On macOS
    and Windows the settings file lives in the same directory, so the new directory existing (a moved settings.env)
    is not enough: it must hold cases."""
    new = _user_dir(user_data_dir, brand.COMMAND)
    old = _user_dir(user_data_dir, legacy.LEGACY_COMMAND)
    return old if not (new / "cases").is_dir() and (old / "cases").is_dir() else new


DATA = env_path("CHATLMP_DATA") or default_data()
CASES_DIR = DATA / "cases"
CACHE_DIR = DATA / "cache"
# Basemap: a Texas extract of the North America Grid Protomaps basemap (scripts/extract_basemap.sh).
_BASEMAP_CANDIDATES = [
    str(env_path("CHATLMP_BASEMAP") or ""),  # `~` expanded, as in every path setting
    str(DATA / "basemap" / "texas.pmtiles"),
]


def basemap_path() -> Path | None:
    for c in _BASEMAP_CANDIDATES:
        if c and Path(c).is_file():
            return Path(c)
    return None


def approx_results() -> Path | None:
    """The approximation lab's results, which set the session defaults (`approx.default_settings`): the solver's
    packaged `chatlmp/bundled/approximations.json`, the same file in a checkout (where `python -m chatlmp.lab` writes
    it) and in an installed package, so an installed tool (`uv tool install`, `uvx`) or the solver alone runs the same
    defaults, and the same run hashes, as a checkout. None when it is missing."""
    from importlib import resources

    bundled = resources.files("chatlmp.bundled") / "approximations.json"
    return Path(str(bundled)) if bundled.is_file() else None


def ui_dist() -> Path | None:
    """The built UI the API serves at `/`: `$CHATLMP_UI_DIST`, else the checkout's `frontend/dist`, else the
    `chatlmp-ui` package's bundle (`chatlmp_ui/dist`, found without importing it), else None (the API alone)."""
    named = env_path("CHATLMP_UI_DIST")
    if named is not None:
        return named
    if (REPO / "frontend" / "dist" / "index.html").is_file():
        return REPO / "frontend" / "dist"
    import importlib.util

    try:
        spec = importlib.util.find_spec("chatlmp_ui")
    except (ImportError, ValueError):
        spec = None
    for loc in (spec.submodule_search_locations or []) if spec is not None else []:
        if (Path(loc) / "dist" / "index.html").is_file():
            return Path(loc) / "dist"
    return None


APPROX_RESULTS = approx_results()
FRONTEND_DIST = ui_dist()
