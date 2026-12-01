"""The dated node and aggregate registry, built through this package's adapters.

`model_files.registry_rows` reads PJM's public model files into the registry's three tables (`chatlmp_markets.nodes.registry`).
This module adds what the `Market` definition needs to find them: aggregates carry the weight set's id
(`hub.<name>`, `zone.<name>`, `interface.<name>`, matched by name and type: `locations.location_of`), so the definition's
`registry:<id>` references resolve. An aggregate with no weight set in the definition keeps its PJM pnode id.

The rows are derived from PJM's files you saved, so the folder they go to is yours, outside the repository, named by
`$CHATLMP_PJM_NODES`; keep it to yourself under PJM's terms. Coordinates stay empty: PJM treats station coordinates as CEII, and the registry is what
`markets.nodes` shows. A station's match to a public OSM site is the match table's business, not the registry's.
"""
from __future__ import annotations

import os
from pathlib import Path

from chatlmp_markets.nodes import registry as R

from ..data import model_files as mf
from ..data.common import Parsed
from ..locations import location_of

NODES_ENV = "CHATLMP_PJM_NODES"
FILES = ("nodes.csv", "aggregates.csv", "memberships.csv")


def curation_dir() -> Path:
    """Where PJM's curated node decisions live: `$CHATLMP_MARKETS_CURATION/pjm` when set, else `<CHATLMP_DATA>/pjm/curation`.
    Never the shared default `<CHATLMP_DATA>/markets/pjm/curation`: that folder is the network release's asset, which
    `chatlmp markets fetch pjm` replaces whole."""
    from chatlmp_markets.nodes.curation import CURATION_ENV

    own = os.environ.get(CURATION_ENV, "").strip()
    if own:
        return Path(own) / "pjm"
    from chatlmp import config

    return Path(config.DATA) / "pjm" / "curation"


def nodes_dir() -> Path | None:
    """The private folder `$CHATLMP_PJM_NODES` names, when it holds a registry."""
    v = os.environ.get(NODES_ENV, "").strip()
    p = Path(v) if v else None
    return p if p is not None and p.is_dir() and any((p / f).is_file() for f in FILES) else None


def build_rows(bus: Parsed, *definitions: Parsed, factors: Parsed | None = None) -> dict[str, list[dict]]:
    """The registry's rows from the parsed model files, with the hubs, zones and interface points under their weight-set
    ids (`hub.<name>`, ...), matched by the names and types the files give them (`locations.location_of`)."""
    rows = mf.registry_rows(bus, *definitions, factors=factors)
    rename: dict[str, str] = {}
    for a in rows["aggregates"]:
        new = location_of(a["title"], a["kind"])
        if new is not None:
            rename[a["id"]] = new
            a["id"] = new
    for m in rows["memberships"]:
        m["aggregate"] = rename.get(m["aggregate"], m["aggregate"])
    return rows


def write(rows: dict[str, list[dict]], directory: Path) -> R.NodeRegistry:
    """Write the rows as the registry's CSV files in a private folder and load them back (the load refuses bad rows)."""
    mf.write_registry(rows, Path(directory))
    return R.load(directory, market="pjm")


def load() -> R.NodeRegistry | None:
    """The registry in `$CHATLMP_PJM_NODES`, or None."""
    d = nodes_dir()
    return R.load(d, market="pjm") if d is not None else None


__all__ = ["FILES", "NODES_ENV", "build_rows", "curation_dir", "load", "nodes_dir", "write"]
