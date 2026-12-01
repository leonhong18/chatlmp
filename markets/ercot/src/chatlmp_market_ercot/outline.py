"""The Census Texas outline the ERCOT build reads (`extract/texas.wkb`), made from the Census Bureau's cartographic
boundary file of the states (`cb_2025_us_state_500k.zip`, public domain, a download from census.gov).

    python -m chatlmp_market_ercot outline <cb_2025_us_state_500k.zip>

The state with `STUSPS` "TX", its parts joined, projected to EPSG:3083 (NAD83 / Texas Centric Albers, metres) and
written as WKB. Read through GDAL (`pyogrio`, a core dependency), straight from the zip.
"""
from __future__ import annotations

from pathlib import Path

CRS = 3083
STATE = "TX"


def texas(states: Path):
    """The Texas outline (a shapely geometry, EPSG:3083 metres) from the Census states file (`.zip` or `.shp`)."""
    import numpy as np
    import pyogrio.raw
    import shapely
    from pyproj import CRS as _CRS
    from pyproj import Transformer

    states = Path(states)
    if not states.is_file():
        raise FileNotFoundError(f"{states.name}: no such file (download the Census cartographic boundary file of the "
                                "states, cb_2025_us_state_500k.zip, from census.gov)")
    try:
        meta, _, geom, fields = pyogrio.raw.read(states, columns=["STUSPS"])
    except Exception as e:  # GDAL's own error names the problem; say which file it was
        raise ValueError(f"{states.name}: not a Census states file GDAL can read ({e})") from e
    names = [str(n) for n in meta.get("fields", [])]  # a numpy array of the columns read
    if "STUSPS" not in names:
        raise ValueError(f"{states.name}: no STUSPS column; expected the Census states file (cb_2025_us_state_500k)")
    usps = fields[names.index("STUSPS")]
    parts = [shapely.from_wkb(g) for g, s in zip(geom, usps) if s == STATE]
    if not parts:
        raise ValueError(f"{states.name}: no state {STATE}")
    to = Transformer.from_crs(_CRS.from_user_input(meta["crs"]), CRS, always_xy=True)
    projected = [shapely.transform(g, lambda xy: np.column_stack(to.transform(xy[:, 0], xy[:, 1]))) for g in parts]
    return shapely.union_all(projected)


def write(states: Path, out: Path) -> dict:
    """Write the outline to `out` (normally `paths.EXTRACT / "texas.wkb"`); its area in km² and where it went."""
    g = texas(states)
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(g.wkb)
    return {"wrote": str(out), "area_km2": round(g.area / 1e6, 0), "source": Path(states).name}


__all__ = ["texas", "write", "CRS"]
