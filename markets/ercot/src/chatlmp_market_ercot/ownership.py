"""Who owns each ERCOT line, for its FERC Form 1 rating (`form1.rate_lines`): evidence in a stated order, this
package's own rule.

1. **OpenStreetMap's operator tag.** When every tagged way of a line names the same Form 1 owner (`OWNERS`), the line is
   that owner's. When they name an operator that files no Form 1 (LCRA, Austin Energy, CPS Energy, the cooperatives,
   the competitive transmission companies), the line takes typical values, for that reason.
2. **Otherwise the county.** The line's county is the Voronoi cell its first bus lies in (`footprint`); the county's
   owner is its largest ERCOT utility by EIA-861 sales spread by population (`footprint.county_utilities`). A Form 1
   owner gives the line its ratings; any other utility leaves it at typical values, for that reason.

The county rule is a proxy: it puts a line in the territory of the utility that sells the most there, which is often,
not always, the one that owns it (a cooperative's or a transmission company's line in an Oncor county takes Oncor's).
"""
from __future__ import annotations

import re

import numpy as np
import pandas as pd

# owner key → pattern of its names (PUDL's FERC utility names, OSM operator tags, EIA-861 utility names)
OWNERS = {"oncor": r"oncor", "centerpoint": r"centerpoint",
          "aep_texas": r"aep texas|american electric power|texas central|texas north"}
BA = "ERCO"


def owner_of(text) -> str | None:
    """The Form 1 owner a name stands for, or None."""
    if text is None or (isinstance(text, float) and np.isnan(text)):
        return None
    s = str(text)
    return next((k for k, p in OWNERS.items() if re.search(p, s, re.I)), None)


def line_owners(branches: pd.DataFrame, lines: pd.DataFrame, bus_x: np.ndarray, bus_y: np.ndarray, counties: pd.DataFrame,
                utilities: pd.DataFrame) -> tuple[np.ndarray, np.ndarray, dict]:
    """(owner key or None per branch row, the reason a line takes typical values, the report). `branches` is the
    network's branch table (kind, f, ways), `lines` the extract's ways (osm_id, operator), `counties` the footprint's
    county table (county, cell) and `utilities` its per-county utilities (county, name, ba, mwh)."""
    import shapely

    op = dict(zip(lines["osm_id"].astype(int), lines["operator"].astype(object).where(lines["operator"].notna(), None)))
    ercot = utilities[utilities["ba"].astype(str).str.upper() == BA]
    top = ercot.sort_values("mwh", ascending=False).drop_duplicates("county").set_index("county")["name"]
    cells = np.array([g if g is not None else shapely.Polygon() for g in counties["cell"]], dtype=object)
    pt, cell = shapely.STRtree(cells).query(shapely.points(bus_x, bus_y), predicate="within")
    county_of = np.full(len(bus_x), None, dtype=object)
    county_of[pt] = counties["county"].to_numpy(object)[cell]

    n = len(branches)
    owner = np.full(n, None, dtype=object)
    why = np.full(n, "", dtype=object)
    how = np.full(n, "", dtype=object)
    for i, (kind, f, ways) in enumerate(zip(branches["kind"], branches["f"], branches["ways"])):
        if kind != "line":
            continue
        ids = [int(float(w)) for w in str(ways).split(";") if w.strip() and w.strip() not in ("None", "nan")]
        tags = {op.get(w) for w in ids} - {None}
        if tags:
            keys = {owner_of(t) for t in tags}
            if len(keys) == 1:
                k = keys.pop()
                owner[i], how[i] = k, "operator"
                if k is None:
                    why[i] = "operator files no Form 1"
                continue
        c = county_of[int(f)]
        name = top.get(c) if c is not None else None
        owner[i], how[i] = owner_of(name), "county"
        if owner[i] is None:
            why[i] = "county's largest utility files no Form 1" if name else "county unknown"
    line = (branches["kind"] == "line").to_numpy()
    km = branches["km"].to_numpy(float)
    total = float(km[line].sum()) or 1.0
    rep = {"rule": "OpenStreetMap operator tag where every tagged way names the same owner, else the county's largest "
                   "ERCOT utility by population-weighted EIA-861 sales",
           "by_evidence_km_share": {h: round(float(km[line & (how == h)].sum() / total), 4) for h in ("operator", "county")},
           "by_owner_km_share": {str(k): round(float(km[line & (owner == k)].sum() / total), 4)
                                 for k in [*OWNERS, None]}}
    return owner, why, rep


__all__ = ["OWNERS", "owner_of", "line_owners"]
