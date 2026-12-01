"""The product's earlier name, read only so that a setup made under it keeps working (deprecated: removed in 0.2.0).

The project was called Grid Studio before 0.1.0 (CHANGELOG.md, "Renamed"). Everything a setup of that name relies on
still works, and only here and in the files that cannot import this module (named below):

- environment variables: each `GRID_STUDIO_<X>` is read as `CHATLMP_<X>` when that is unset (`adopt`, which the
  package runs on import), and so is a `GRID_STUDIO_<X>` line in the settings file (`config.py`);
- the per-user settings file and the default data directory: the earlier name's directory when the new one is absent
  (`config.settings_file`, `config.default_data`);
- the console script: `gridstudio` runs the same CLI with a deprecation note on stderr (declared in the repository's
  `pyproject.toml`; `agent/cli.py`'s `legacy_main`);
- data written under it: its hyphenated form (`LEGACY_SLUG`), which a plug-in's exports and labels from then carry.

`chatlmp doctor` lists every earlier name still in use. The shell entry points (`scripts/dev`,
`tests/e2e/run_sharded.sh`) and `frontend/vite.config.ts` read the variables they need under both names themselves.
docs/architecture.md "Earlier names" is the user-facing list.
"""
from __future__ import annotations

import os
from collections.abc import MutableMapping

PREFIX = "CHATLMP_"
LEGACY_PREFIX = "GRID_STUDIO_"
LEGACY_COMMAND = "gridstudio"  # the console script and the per-user directory's name
LEGACY_DISPLAY_NAME = "Grid Studio"
# The hyphenated form, in data written under the earlier name (an export's `format`, `grid-studio/<format>`, or a
# label): a plug-in that wrote such data then still reads it.
LEGACY_SLUG = "grid-studio"

# {new name: earlier name} for every variable this process took from its earlier name (the environment or the
# settings file), so `doctor` can say what to rename.
ADOPTED: dict[str, str] = {}


def new_name(name: str) -> str:
    """A variable's current name: `GRID_STUDIO_<X>` → `CHATLMP_<X>`; any other name unchanged."""
    return PREFIX + name[len(LEGACY_PREFIX):] if name.startswith(LEGACY_PREFIX) else name


def adopt(environ: MutableMapping[str, str] | None = None) -> dict[str, str]:
    """Move each `GRID_STUDIO_<X>` in the environment to `CHATLMP_<X>`. The new name wins when both are set; either
    way the earlier name is removed, so a child process (a worker, a job runner) sees one name per setting and a test
    that unsets the new name is not overridden by the earlier one. Returns {new: earlier} for the names adopted."""
    environ = os.environ if environ is None else environ
    adopted = {}
    for old in [k for k in environ if k.startswith(LEGACY_PREFIX)]:
        value = environ.pop(old)
        new = new_name(old)
        if new not in environ:
            environ[new] = value
            adopted[new] = old
    ADOPTED.update(adopted)
    return adopted
