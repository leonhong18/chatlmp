"""The `markets` plug-in: chatlmp-markets as the core sees it (chatlmp/plugins.py; docs/interfaces.md "Plug-in and
registry").

It adds one doctor input and one per loaded market's archive (`<id>_archive`, unless the package registers its own),
the market registry's feature, the generic `markets.*` ops (`commands/markets.py`), the verifier, the release's fetch
and build, and the Markets view's one route (`api.py`); the view itself is the UI extension in `frontend-ext/`
(CHATLMP_UI_EXT). It registers no case: each market package registers its own (`release.cases.ReleaseCase`), and the
interconnection cores `east-osm` and `west-osm` are build inputs that no package opens (docs/markets/data.md). It does
not register the `market` session kind, which another plug-in may own (the core refuses two owners).

An archive here is a folder of a market's files: the ones you download yourself under the market's terms. No
downloader is part of this package.

This module stays cheap to import: everything is resolved on the registries' first use.
"""
from __future__ import annotations

import os
from pathlib import Path

from chatlmp.plugins import Plugin

GUIDE = "docs/interfaces.md"

FEATURES = {
    "markets.registry": "the market registry: the markets that installed plug-ins define (chatlmp_markets.registry)",
}

# What doctor names for these inputs (`<guide>#<doc>`): the shared guide as a path from the repository's root, and the
# headings that say how to add a market package, and where a market's own files go.
DOCS_GUIDE = "markets/common/docs/guide/markets.md"
DATA_DOC = "installing-and-pointing-at-data"
FILES_DOC = "your-own-files"
# How to add a market, as every refusal for want of one says it. ERCOT's package is a case package with no `markets`
# market of its own, so it is named, or a reader with only it installed would look for one.
INSTALL_HINT = ("from this repository, `uv sync --package chatlmp-<market>` installs a market package (one under "
                "markets/, e.g. chatlmp-pjm); each `uv sync` replaces what the one before installed, so name every "
                "package in one command (`uv sync --package chatlmp-pjm --package chatlmp-miso`, or "
                "`uv sync --all-packages`), or list an installed package's plug-in module in CHATLMP_PLUGINS; ERCOT's "
                "package (chatlmp-market-ercot) is a case package and defines no `markets` market")


def _no_markets() -> list[str]:
    from . import registry

    try:
        return [] if registry.markets() else ["a market plug-in (requires markets)"]
    except Exception as e:  # a broken market package: doctor shows it here instead of failing
        return [f"the registry failed: {e}"]


def archive_env(subject_id: str) -> str:
    """The variable a market package reads its archive from, by the packages' convention: `CHATLMP_<ID>_ARCHIVE`
    (`nyiso` -> `CHATLMP_NYISO_ARCHIVE`)."""
    return f"CHATLMP_{subject_id.upper().replace('-', '_')}_ARCHIVE"


def _claimed_elsewhere() -> set[str]:
    """The input ids the other loaded plug-ins register themselves (a package with its own archive input keeps it)."""
    from chatlmp import plugins

    out: set[str] = set()
    for p in plugins.loaded():
        if p.name == PLUGIN.name or p.needs is None:
            continue
        try:
            out.update(n.id for n in plugins.resolve(p, "needs") or ())
        except Exception:  # noqa: BLE001 - its own failure is reported where the core merges it
            pass
    return out


def _archive_needs() -> list:
    """One doctor input per loaded market whose package reads an archive (`MarketData.archive`): its variable, the
    folder it points at now, and what is missing, so a wrong path is named before any op refuses. A package that
    registers `<id>_archive` itself keeps its own."""
    from chatlmp.inputs import Need

    from . import registry
    from .commands.common import package_gives
    from .data import data_for

    try:
        ids = registry.ids()
    except Exception:  # noqa: BLE001 - a broken registry is `markets_packages`' problem, shown there
        return []
    taken = _claimed_elsewhere()
    out = []
    for mid in ids:
        nid = f"{mid}_archive"
        if nid in taken:
            continue
        try:
            if not package_gives(registry.get(mid), "archive()"):
                continue
        except Exception:  # noqa: BLE001 - see above
            continue
        var = archive_env(mid)

        def path(mid=mid, var=var) -> Path:
            try:
                found = data_for(mid).archive()
            except Exception:  # noqa: BLE001 - `missing` says why
                found = None
            return Path(found) if found is not None else Path(os.environ.get(var) or f"${var} (unset)")

        def missing(mid=mid, var=var) -> list[str]:
            try:
                found = data_for(mid).archive()
            except Exception as e:  # noqa: BLE001 - a provider that fails here is reported, not raised
                return [f"{mid}'s archive() failed: {type(e).__name__}: {e}"]
            if found is None:
                told = os.environ.get(var)
                return [f"${var} is set to {told}, which the package does not read as an archive" if told else
                        f"no archive: ${var} is unset (the package's guide names its own variable)"]
            return [] if Path(found).is_dir() else [f"{found} is not a folder"]

        out.append(Need(nid, f"{mid.upper()}'s files (the market's archive)", "local", path, missing,
                        f"download {mid}'s files yourself under its terms, then file them with the market's import "
                        f"command (`chatlmp {mid} import --files <file or folder>` for a package of this repository), "
                        f"which copies them into the folder ${var} names, else the package's default folder (its "
                        "package guide lists the files)", FILES_DOC, (), (),
                        f"every data op on {mid} refuses with the reason; its parameter ops still answer",
                        guide=DOCS_GUIDE))
    return out


def _needs():
    from chatlmp.inputs import Need

    return [*_core_needs(Need), *_archive_needs()]


def _core_needs(Need):
    return [
        Need("markets_packages", "market packages (plug-ins that require markets and define a MARKET)", "local",
             lambda: Path("chatlmp.plugins entry points"), _no_markets, INSTALL_HINT,
             DATA_DOC, ("markets.registry",), (),
             "no market is registered: the markets.* features have nothing to work on", guide=DOCS_GUIDE),
    ]


def _routers():
    from .api import router

    return [router]


PLUGIN = Plugin(
    name="markets",
    title="Markets: the shared market method (data model, parameters, timeline, price components)",
    requires=(),
    needs=_needs,
    features=FEATURES,
    commands=("chatlmp_markets.commands.markets", "chatlmp_markets.commands.mitigation", "chatlmp_markets.commands.guide",
              "chatlmp_markets.verify.command", "chatlmp_markets.release.commands"),
    routers=_routers,
)
