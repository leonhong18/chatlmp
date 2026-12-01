"""Deterministic schematic layout for cases without coordinates (IEEE test systems).

A force-directed (Kamada-Kawai) layout of the bus graph, placed in a lon/lat box so the same map
renderer draws it; the frontend hides the basemap for non-geographic cases. Kamada-Kawai needs every pair's
distance, so graphs above `KK_MAX` buses (large uploads) use Fruchterman-Reingold instead. Cached on disk: in
`CACHE_DIR`, except an upload's, which stays with the upload (`work/`) and goes when it is deleted or re-imported.
"""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

import networkx as nx
import numpy as np

from ..config import CACHE_DIR
from .case import F_BUS, T_BUS

CENTER = (-98.6, 31.2)
SPAN = (9.0, 6.6)  # degrees lon, lat
KK_MAX = 800


def cache_path(case) -> Path | None:
    """Where `case`'s layout is cached. An upload's derived files stay under the upload (docs/import.md); one whose
    folder is gone (or never existed) is not cached at all, so nothing is left behind for an upload that is not there."""
    from ..cases.uploads import PREFIX, upload_path

    if not case.id.startswith(PREFIX):
        return CACHE_DIR / f"layout-{case.id}-{case.nb}-{case.nl}.json"
    try:
        d = upload_path(case.id[len(PREFIX):])
    except KeyError:
        return None
    return d / "work" / f"layout-{case.nb}-{case.nl}.json" if d.is_dir() else None


def schematic_layout(case) -> tuple[np.ndarray, np.ndarray]:
    cache = cache_path(case)
    if cache is not None and cache.is_file():
        try:
            d = json.loads(cache.read_text())
            return np.array(d["lon"]), np.array(d["lat"])
        except (json.JSONDecodeError, OSError, KeyError):
            pass  # a concurrent writer or a partial file: recompute below
    g = nx.Graph()
    ids = case.bus_ids
    g.add_nodes_from(ids.tolist())
    for row in case.branch:
        g.add_edge(int(row[F_BUS]), int(row[T_BUS]))
    init = nx.spectral_layout(g)
    if len(ids) <= KK_MAX:
        pos = nx.kamada_kawai_layout(g, pos=init)
    else:
        pos = nx.spring_layout(g, pos=init, iterations=80, seed=1)
    xy = np.array([pos[int(b)] for b in ids])
    xy -= xy.min(axis=0)
    xy /= np.maximum(xy.max(axis=0), 1e-9)
    lon = CENTER[0] + (xy[:, 0] - 0.5) * SPAN[0]
    lat = CENTER[1] + (xy[:, 1] - 0.5) * SPAN[1]
    if cache is None:
        return lon, lat
    tmp = None
    try:
        # an upload's `work/` only inside a folder that still exists: an upload deleted while its layout computed is not
        # brought back (FileNotFoundError, an OSError: nothing is cached)
        cache.parent.mkdir(parents=cache.parent == CACHE_DIR, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(dir=cache.parent, prefix=f".{cache.name}.", suffix=".tmp")
        tmp = Path(tmp_name)
        with os.fdopen(fd, "w") as fh:
            fh.write(json.dumps({"lon": lon.round(6).tolist(), "lat": lat.round(6).tolist()}))
        os.replace(tmp, cache)  # same directory, unique per call: a reader sees the old file or the new one,
        tmp = None              # never a torn one, and no two callers can collide on the same temp name
    except OSError:
        pass
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)
    return lon, lat
