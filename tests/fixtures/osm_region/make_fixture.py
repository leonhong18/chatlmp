"""A small synthetic GeoPackage of OSM-shaped power layers, written with `sqlite3` alone: invented places on invented
coordinates, nothing derived from OpenStreetMap. It is generated at test time, not committed as a binary: built-data
files (`.gpkg` among them) never go in the tree.

The region (km east/north of the origin, 138 kV unless noted):

    Foxtrot (10,25)                     Hotel (20,30)
       |  (tap at 10,15)                   | (free end, 500 m short)
    Delta (0,15) ------- taps ------- Charlie (20,15) ---- dangling chain to (20,-40)
       |                                   |
    Alpha (0,0) ==345 kV double== Bravo (20,0) --- junction (30,0) --- Echo (40,0) ~~untagged~~ Golf (60,0)

plus an island (Island A--B far to the north-east), a 25 Hz way and yard, a DC way into a converter yard with a yard beside
it, a way mostly outside the polygon, one under construction, and plants at Alpha, Bravo and a stand-alone unit at Echo.
"""
from __future__ import annotations

import math
import sqlite3
import struct
from pathlib import Path

import shapely
from shapely.geometry import LineString, Point, box

LON0, LAT0 = -90.0, 40.0
POLYGON_KM = (-30.0, -60.0, 90.0, 60.0)  # west, south, east, north of the region; the island lies inside it


def ll(x_km: float, y_km: float) -> tuple[float, float]:
    return LON0 + x_km / (111.32 * math.cos(math.radians(LAT0))), LAT0 + y_km / 110.574


def polygon_bbox() -> list[float]:
    w, s = ll(POLYGON_KM[0], POLYGON_KM[1])
    e, n = ll(POLYGON_KM[2], POLYGON_KM[3])
    return [w, s, e, n]


def _blob(geom) -> bytes:
    """A GeoPackage geometry blob: little-endian header, no envelope, then WKB."""
    return b"GP" + bytes([0, 0b00000001]) + struct.pack("<i", 4326) + shapely.to_wkb(geom)


def _line(*pts: tuple[float, float]) -> bytes:
    return _blob(LineString([ll(x, y) for x, y in pts]))


def _yard(x: float, y: float, r: float = 0.05):
    return box(*ll(x - r, y - r), *ll(x + r, y + r))


LINE_COLS = ("osm_id", "power", "name", "operator", "voltage", "circuits", "cables", "frequency", "line", "location",
             "construction", "disused")
YARD_COLS = ("osm_id", "name", "operator", "ref", "substation", "voltage", "frequency", "construction", "disused")
PLANT_COLS = ("osm_id", "name", "operator", "output", "output_mw", "source", "construction", "disused")


def _way(i, pts, voltage="138000", power="line", **kw):
    return {"osm_id": i, "power": power, "voltage": voltage, "pts": pts, **kw}


WAYS = [
    _way(1, [(0, 0), (20, 0)], "345000", circuits="2", name="Alpha - Bravo"),
    _way(2, [(0, 0), (0, 15)]),
    _way(3, [(0, 15), (20, 15)], name="Delta - Charlie"),
    _way(4, [(20, 15), (20, 0)]),
    _way(5, [(10, 15), (10, 25)], name="Tap to Foxtrot"),  # taps way 3 between its ends
    _way(6, [(20, 0), (30, 0)]),  # 6 + 7 meet at a junction: one branch after collapse
    _way(7, [(30, 0), (40, 0)]),
    _way(8, [(40, 0), (50, 0)], name="Echo east"),
    _way(9, [(50, 0), (60, 0)], None),  # no voltage: continuity from way 8
    _way(10, [(20, 15), (20, 29.5)]),  # a free end 500 m short of Hotel
    _way(11, [(20, 15), (33, -40)]),  # dangling: ends nowhere near a station
    _way(12, [(80, 40), (85, 40)], name="Island A - B"),  # an island: dropped
    _way(13, [(0, 0), (-10, 0)], frequency="25", name="Railway feeder"),  # 25 Hz
    _way(14, [(0, 15), (-5, 15)], "400000", frequency="0", name="DC link"),  # DC
    _way(15, [(60, 0), (85, 300)], name="Northern seam"),  # mostly outside the polygon
    _way(16, [(0, 0), (5, 3)], construction="line"),  # not built
    _way(17, [(60, 0), (64, 0)], power="cable", location="underground", name="Golf cable"),
    _way(18, [(64, 0), (70, 0)]),  # joins the cable at a junction: differing types do not collapse
    _way(19, [(70, 0), (75, 0)], power="minor_line"),  # not a transmission line
]
YARDS = [
    {"osm_id": 100, "name": "Alpha Substation", "voltage": "345000;138000", "at": (0, 0), "operator": "Northern Utility"},
    {"osm_id": 101, "name": "Bravo Substation", "voltage": "345000;138000", "at": (20, 0), "operator": "Southern Utility"},
    {"osm_id": 102, "name": "Charlie", "voltage": "138000", "at": (20, 15)},
    {"osm_id": 103, "name": "Delta", "voltage": "138000", "at": (0, 15)},
    {"osm_id": 104, "name": "Echo", "voltage": "138000", "at": (40, 0)},
    {"osm_id": 105, "name": "Foxtrot", "voltage": "138000", "at": (10, 25)},
    {"osm_id": 106, "name": "Golf", "voltage": "138000", "at": (60, 0)},
    {"osm_id": 107, "name": "Hotel", "voltage": "138000", "at": (20, 30)},
    {"osm_id": 108, "name": "Island A", "voltage": "138000", "at": (80, 40)},
    {"osm_id": 109, "name": "Island B", "voltage": "138000", "at": (85, 40)},
    {"osm_id": 110, "name": "Traction Yard", "voltage": "138000", "at": (-10, 0), "frequency": "25"},
    {"osm_id": 111, "name": "West Converter", "voltage": "400000", "at": (-5, 15), "substation": "converter"},
    {"osm_id": 112, "name": "Neighbour Yard", "voltage": "138000", "at": (-5, 13)},
    {"osm_id": 113, "name": "Golf East", "voltage": "138000", "at": (75, 0)},
    {"osm_id": 114, "name": "Unbuilt Yard", "voltage": "138000", "at": (5, 3), "construction": "substation"},
]
POINT_YARDS = [{"osm_id": 120, "name": "Kilo Tee", "voltage": "138000", "at": (70, 0)}]
PLANTS = [
    {"osm_id": 200, "name": "Alpha Gas", "output_mw": 300.0, "source": "gas", "at": (0.2, 0.2)},
    {"osm_id": 201, "name": "Bravo Wind", "output": "150 MW", "source": "wind", "at": (20.2, 0.3)},
    {"osm_id": 202, "name": "Unstated Hydro", "source": "hydro", "at": (0.3, 15.3)},
]
UNITS = [{"osm_id": 300, "name": "Echo Solar", "output_mw": 40.0, "source": "solar", "at": (40.3, 0.3)},
         {"osm_id": 301, "name": "Small Roof", "output_mw": 0.2, "source": "solar", "at": (40.4, 0.3)},
         {"osm_id": 302, "name": "Inside Alpha", "output_mw": 5.0, "source": "gas", "at": (0.4, 0.2)}]


def write(path: Path) -> Path:
    """Write the GeoPackage at `path` and return it."""
    con = sqlite3.connect(path)
    con.executescript("""
        CREATE TABLE gpkg_spatial_ref_sys (srs_id INTEGER PRIMARY KEY, srs_name TEXT, organization TEXT);
        CREATE TABLE gpkg_contents (table_name TEXT PRIMARY KEY, data_type TEXT, srs_id INTEGER);
        CREATE TABLE gpkg_geometry_columns (table_name TEXT PRIMARY KEY, column_name TEXT, geometry_type_name TEXT, srs_id INTEGER);
        INSERT INTO gpkg_spatial_ref_sys VALUES (4326, 'WGS 84', 'EPSG');
    """)

    def layer(name: str, cols, rows, geom, kind: str) -> None:
        defs = ", ".join(f'"{c}" {"INTEGER" if c == "osm_id" else "REAL" if c == "output_mw" else "TEXT"}' for c in cols)
        con.execute(f'CREATE TABLE "{name}" (fid INTEGER PRIMARY KEY AUTOINCREMENT, geom BLOB, {defs})')
        con.execute("INSERT INTO gpkg_contents VALUES (?, 'features', 4326)", (name,))
        con.execute("INSERT INTO gpkg_geometry_columns VALUES (?, 'geom', ?, 4326)", (name, kind))
        marks = ", ".join("?" * (len(cols) + 1))
        for r in rows:
            con.execute(f'INSERT INTO "{name}" (geom, {", ".join(chr(34) + c + chr(34) for c in cols)}) VALUES ({marks})',
                        (geom(r), *(r.get(c) for c in cols)))

    layer("power_line", LINE_COLS, WAYS, lambda r: _line(*r["pts"]), "LINESTRING")
    layer("power_substation_polygon", YARD_COLS, YARDS, lambda r: _blob(_yard(*r["at"])), "POLYGON")
    layer("power_substation_point", YARD_COLS, POINT_YARDS, lambda r: _blob(Point(ll(*r["at"]))), "POINT")
    layer("power_plant", PLANT_COLS, PLANTS, lambda r: _blob(_yard(*r["at"], r=0.1)), "POLYGON")
    gen_cols = tuple(c for c in PLANT_COLS if c not in ("construction", "disused"))
    layer("power_generator_point", gen_cols, UNITS, lambda r: _blob(Point(ll(*r["at"]))), "POINT")
    layer("power_generator_polygon", gen_cols, [], lambda r: b"", "POLYGON")
    # a real GeoPackage's spatial index, on the one layer that matters for speed
    con.execute("CREATE VIRTUAL TABLE rtree_power_line_geom USING rtree(id, minx, maxx, miny, maxy)")
    for fid, blob in con.execute("SELECT fid, geom FROM power_line").fetchall():
        g = shapely.from_wkb(bytes(blob)[8:])
        xmin, ymin, xmax, ymax = g.bounds
        con.execute("INSERT INTO rtree_power_line_geom VALUES (?, ?, ?, ?, ?)", (fid, xmin, xmax, ymin, ymax))
    con.commit()
    con.close()
    return path
