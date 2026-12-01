"""Where an imported case's buses go on the map, in order of preference:

1. coordinates from the model itself (AUX substation data, CGMES GL profile): `case.geo` is already set;
2. a plug-in's placement (`Plugin.placement`, in load order: e.g. a market's station positions for buses whose
   number or name it knows);
3. a schematic layout (`model/layout.py`), drawn without a basemap.

Every plug-in's placement runs on every import, after 1, so it can annotate the case even when the model placed
itself; the first that places the buses wins. In 1 and 2, buses without a position of their own sit next
to their placed neighbours.
"""
from __future__ import annotations

import numpy as np

from ..model.case import F_BUS, T_BUS, Case
from ..model.layout import schematic_layout
from .report import ImportReport

GOLDEN = np.pi * (3 - np.sqrt(5))


def place(case: Case, report: ImportReport) -> str:
    from .. import plugins

    how = "schematic"
    if case.geo and case.bus_lon is not None:
        how = case.meta.get("coordinates") or "file"
    for p, strategy in plugins.hooks("placement"):
        try:
            got = strategy(case, report, how != "schematic")
        except Exception as e:  # a plug-in's placement is optional: never fail an import on it
            report.warn(f"{p.name} placement skipped: {e}", f"{p.name}-placement-error")
            continue
        if got and how == "schematic":
            how = got
    if how == "schematic":
        lon, lat = schematic_layout(case)
        case.bus_lon, case.bus_lat, case.geo = lon, lat, False
        case.bus_sub = np.arange(case.nb)
        report.notes.append("No coordinates in the model and no plug-in placed it: schematic layout.")
    else:
        n = _fill_from_neighbours(case)
        if n:
            report.notes.append(f"{n} buses without a position of their own sit next to their neighbours.")
    if case.bus_sub is None:
        case.bus_sub = np.arange(case.nb)
    case.meta["placement"] = how
    return how


def _fill_from_neighbours(case: Case) -> int:
    """Give unplaced buses (NaN) a spot near their placed neighbours, breadth first; leftovers spiral round
    the centre. Returns how many were filled."""
    lon, lat = case.bus_lon.astype(float), case.bus_lat.astype(float)
    todo = ~np.isfinite(lon) | ~np.isfinite(lat)
    n0 = int(todo.sum())
    if not n0:
        return 0
    nbrs: list[list[int]] = [[] for _ in range(case.nb)]
    for f, t in zip(case.bus_idx_array(case.branch[:, F_BUS]), case.bus_idx_array(case.branch[:, T_BUS])):
        nbrs[f].append(t)
        nbrs[t].append(f)
    k = 0
    while todo.any():
        ready = [i for i in np.flatnonzero(todo) if any(not todo[j] for j in nbrs[i])]
        if not ready:
            break
        for i in ready:
            ps = [j for j in nbrs[i] if not todo[j]]
            r = 0.012 * (1 + (k % 3))
            lon[i] = np.mean(lon[ps]) + r * np.cos(k * GOLDEN)
            lat[i] = np.mean(lat[ps]) + r * np.sin(k * GOLDEN)
            k += 1
        todo[ready] = False
    if todo.any():
        c0, c1 = np.nanmedian(lon[~todo]) if (~todo).any() else -99.0, np.nanmedian(lat[~todo]) if (~todo).any() else 31.0
        for j, i in enumerate(np.flatnonzero(todo)):
            r = 0.05 * np.sqrt(j + 1)
            lon[i], lat[i] = c0 + r * np.cos(j * GOLDEN), c1 + r * np.sin(j * GOLDEN)
    case.bus_lon, case.bus_lat = lon, lat
    return n0
