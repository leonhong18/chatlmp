"""The inputs features read, whether each is on this machine, and the docs section that says how to get it.

`chatlmp doctor` reports them (`inputs` and `features`). The core has one, the map's basemap; plug-ins add theirs
(`Plugin.needs`, `Plugin.features`, `Plugin.built`: plugins.py), listed first, in load order, each with the plug-in
that added it. Nothing here downloads, builds or opens a network connection: each check looks for a file or a
folder. `NEEDS`, `FEATURES` and `BUILT` are the merged views (plug-ins applied).
"""
from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from . import config, plugins

# The core's own inputs page. A plug-in's inputs name their own guide (`Need.guide`): the core has no page for them.
GUIDE = "docs/data.md"


def _any(folder: Path, pattern: str) -> bool:
    """Whether `folder` holds at least one file matching `pattern` (stops at the first)."""
    try:
        return next(folder.glob(pattern), None) is not None
    except OSError:
        return False


@dataclass(frozen=True)
class Need:
    id: str
    name: str
    kind: str  # "public" (a public download), "build" (a build step), "local", or a plug-in's own (a market's product)
    path: Callable[[], Path]  # what the report shows
    missing: Callable[[], list[str]]  # what is absent (empty when present)
    get: str  # one line: how to get it
    doc: str  # the section of `guide` that explains it (its heading's anchor)
    needed_for: tuple[str, ...]  # features that cannot run without it
    improves: tuple[str, ...] = ()  # features that run without it, with less
    without: str = ""
    # the docs page whose section `doc` is, in the source repository of the package that added the input (keyword
    # only, and required: no default page could be right for another package's input)
    guide: str = field(kw_only=True)


def D() -> Path:
    return config.DATA  # read at call time, as tests move it

CORE_FEATURES = {"basemap": "the map's basemap"}
CORE_NEEDS: list[Need] = [
    Need("basemap", "Texas basemap (Protomaps .pmtiles)", "public",
         lambda: config.basemap_path() or D() / "basemap" / "texas.pmtiles",
         lambda: [] if config.basemap_path() else ["basemap/texas.pmtiles"],
         "scripts/extract_basemap.sh <north-america.pmtiles>", "basemap", ("basemap",), (),
         "the map draws lines and stations without a basemap", guide=GUIDE),
]

_LOCK = threading.Lock()
_MERGED: tuple | None = None


def _merged() -> tuple[list[Need], dict, dict, dict, dict]:
    """(needs, features, built, input owner, feature owner): the plug-ins' (in load order), then the core's; two
    owners of one input or feature id refuse."""
    global _MERGED
    if _MERGED is not None:
        return _MERGED
    with _LOCK:
        if _MERGED is None:
            ids, fids = plugins.Claims("input"), plugins.Claims("feature")
            ours: list[Need] = []
            features: dict = {}
            built: dict = {}
            for p, items in plugins.contributions("needs"):
                for n in items:
                    ids.claim(n.id, p.name)
                    ours.append(n)
            for p, fs in plugins.contributions("features"):
                for k, title in dict(fs).items():
                    fids.claim(k, p.name)
                    features[k] = title
            for p, bs in plugins.contributions("built"):
                built.update(dict(bs))
            for n in CORE_NEEDS:
                ids.claim(n.id, plugins.CORE)
            for k, title in CORE_FEATURES.items():
                fids.claim(k, plugins.CORE)
                features[k] = title
            _MERGED = (ours + CORE_NEEDS, features, built, ids.owners, fids.owners)
    return _MERGED


def needs() -> list[Need]:
    return _merged()[0]


def features() -> dict[str, str]:
    return _merged()[1]


def __getattr__(name: str):
    if name == "NEEDS":
        return needs()
    if name == "FEATURES":
        return features()
    if name == "BUILT":
        return _merged()[2]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def absent(*ids: str) -> list[str]:
    """One line for each input among `ids` that is not here: what is missing, how to get it, the guide's section.
    A plug-in's builds call it before any work, so an empty machine gets these lines instead of a traceback or an
    empty success."""
    return [f"{n.name}: missing {', '.join(missing)}; {n.get} ({n.guide}#{n.doc})"
            for n in needs() if n.id in ids and (missing := n.missing())]


def report() -> tuple[list[dict], dict]:
    """Every input with whether it is here, and every feature with the inputs it still lacks; each names the
    plug-in that added it (`plugins.CORE` for the core's)."""
    NEEDS, FEATURES, BUILT, owner, fowner = _merged()
    rows = []
    for n in NEEDS:
        missing = n.missing()
        # what to do comes first, so `--format table` in a narrow terminal still shows it
        rows.append({"id": n.id, "present": not missing, "doc": f"{n.guide}#{n.doc}", "missing": missing,
                     "get": n.get, "name": n.name, "kind": n.kind, "path": str(n.path()),
                     "needed_for": list(n.needed_for), "improves": list(n.improves), "without": n.without,
                     "plugin": owner[n.id]})
    absent = {r["id"] for r in rows if not r["present"]}
    features = {}
    for f, title in FEATURES.items():
        lacks = [n.id for n in NEEDS if f in n.needed_for and n.id in absent]
        degraded = [n.id for n in NEEDS if f in n.improves and n.id in absent]
        built = BUILT.get(f)
        features[f] = {"title": title, "ready": built() if built else not lacks, "missing": lacks,
                       "degraded_without": degraded, "plugin": fowner[f]}
    return rows, features
