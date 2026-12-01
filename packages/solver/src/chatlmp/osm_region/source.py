"""Read OpenStreetMap's power layers from a user-supplied file, read-only.

Two kinds of source, the same tables out:

* `GeoPackageSource`: a GeoPackage whose layers are named as `LAYERS` lists, opened read-only (SQLite `immutable` and
  `query_only`, so no journal or lock file appears beside it). Reads go through one function that refuses anything but a
  SELECT.
* `OsmFileSource`: an OSM extract as Geofabrik distributes it (`.osm.pbf`) or OSM XML, read through GDAL's OSM driver.

`extract()` turns a source into the frames the builder reads (`region.Extract`), with geometry as WKB hex in the config's
metric CRS, and can keep them as parquet so a build re-reads the snapshot rather than the source. Nothing derived from
OpenStreetMap belongs in git: © OpenStreetMap contributors, ODbL 1.0.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import struct
import tempfile
from pathlib import Path
from typing import Protocol

import numpy as np
import pandas as pd
import shapely
from pyproj import Transformer

from .region import Extract, RegionConfig

EXCLUDED_LINE_KINDS = ("busbar", "bay", "bus", "internal", "substation")  # `line=` values inside a yard
LAYERS = {"lines": ("power_line",), "substations": ("power_substation_polygon", "power_substation_point"),
          "plants": ("power_plant",), "generators": ("power_generator_polygon", "power_generator_point")}
COLUMNS = {"lines": ("osm_id", "type", "line", "voltage", "frequency", "circuits", "cables", "wires", "operator", "name",
                     "ref", "location"),
           "substations": ("osm_id", "name", "voltage", "substation", "operator", "ref", "frequency"),
           "plants": ("osm_id", "name", "source", "output", "output_mw", "operator"),
           "generators": ("osm_id", "name", "source", "output", "output_mw", "operator")}
MARGIN_DEG = 0.25  # stations just outside the polygon must exist for ways that end there to snap to them
MIN_GENERATOR_MW = 1.0
GPKG_ENVELOPE = (0, 32, 48, 48, 64)  # bytes of envelope by the header's indicator
SELECT_ONLY = re.compile(r"\s*select\b", re.I)


class OsmSource(Protocol):
    def read(self, table: str, bbox: tuple[float, float, float, float]) -> pd.DataFrame:
        """The table's rows meeting `bbox` (lon/lat): its `COLUMNS` (None where absent) and `geometry`, shapely, lon/lat."""


def _select(con: sqlite3.Connection, sql: str, params: tuple = ()) -> sqlite3.Cursor:
    """The one way this module runs SQL."""
    if not SELECT_ONLY.match(sql):
        raise ValueError(f"only SELECT statements may run against a source: {sql[:60]}")
    return con.execute(sql, params)


def _wkb(blob: bytes) -> bytes:
    """The WKB inside a GeoPackage geometry blob (header: 'GP', version, flags, srs id, then an optional envelope)."""
    if blob[:2] != b"GP":
        raise ValueError("not a GeoPackage geometry blob")
    return blob[8 + GPKG_ENVELOPE[(blob[3] >> 1) & 0b111]:]


class GeoPackageSource:
    """A GeoPackage of OSM power layers (`LAYERS`), used read-only. Missing layers and columns read as empty."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        if not self.path.is_file():
            raise FileNotFoundError(self.path)
        self.con = sqlite3.connect(f"file:{self.path}?mode=ro&immutable=1", uri=True)
        self.con.execute("PRAGMA query_only=ON")

    def describe(self) -> str:
        return f"GeoPackage {self.path.name}"

    def _layer(self, layer: str) -> tuple[str, int, list[str]] | None:
        got = _select(self.con, "SELECT g.column_name, g.srs_id FROM gpkg_geometry_columns g WHERE g.table_name = ?", (layer,)).fetchone()
        if got is None:
            return None
        cols = [r[0] for r in _select(self.con, f'SELECT name FROM pragma_table_info("{layer}")')]
        return got[0], int(got[1]), cols

    def read(self, table: str, bbox: tuple[float, float, float, float]) -> pd.DataFrame:
        frames = [self._read_layer(layer, table, bbox) for layer in LAYERS[table]]
        frames = [f for f in frames if len(f)]
        return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=[*COLUMNS[table], "geometry"])

    def _read_layer(self, layer: str, table: str, bbox) -> pd.DataFrame:
        info = self._layer(layer)
        if info is None:
            return pd.DataFrame()
        geom, srid, cols = info
        if not re.fullmatch(r"\w+", geom):  # the name comes from the file and goes into the statement
            raise ValueError(f"{layer}: unusable geometry column name {geom!r}")
        wanted = [c for c in COLUMNS[table] if c != "type"]
        sel = [f'"{c}"' if c in cols else f'NULL AS "{c}"' for c in wanted]
        if table == "lines":
            sel.append('"power" AS "type"' if "power" in cols else "'line' AS \"type\"")
        where, params = _where(table, cols)
        rtree = f"rtree_{layer}_{geom}"
        has_tree = _select(self.con, "SELECT 1 FROM sqlite_master WHERE name = ?", (rtree,)).fetchone() is not None
        if has_tree:
            src = (f'"{layer}" t JOIN "{rtree}" r ON t.rowid = r.id')
            where += " AND r.minx <= ? AND r.maxx >= ? AND r.miny <= ? AND r.maxy >= ?"
            params += (bbox[2], bbox[0], bbox[3], bbox[1])
        else:
            src = f'"{layer}" t'
        sql = f'SELECT {", ".join(sel)}, t."{geom}" AS "_g" FROM {src} WHERE {where}'
        rows = _select(self.con, sql, params).fetchall()
        names = [*wanted, *(["type"] if table == "lines" else []), "_g"]
        df = pd.DataFrame(rows, columns=names)
        df = df[df["_g"].notna()].reset_index(drop=True)
        df["geometry"] = shapely.from_wkb([_wkb(b) for b in df["_g"]]) if len(df) else []
        df = df.drop(columns="_g")
        if len(df) and srid != 4326:
            t = Transformer.from_crs(srid, 4326, always_xy=True)
            df["geometry"] = shapely.transform(df["geometry"].to_numpy(),
                                               lambda c: np.column_stack(t.transform(c[:, 0], c[:, 1])))
        if len(df):
            df = df[shapely.intersects(df["geometry"].to_numpy(), shapely.box(*bbox))].reset_index(drop=True)
        return df


def _where(table: str, cols: list[str]) -> tuple[str, tuple]:
    """The row filter: built and not abandoned; power lines and cables, not a yard's busbars; generators of some size."""
    terms, params = ["1 = 1"], ()
    for c in ("construction", "disused"):
        if c in cols:
            terms.append(f't."{c}" IS NULL')
    if table == "lines":
        if "power" in cols:
            terms.append("t.\"power\" IN ('line', 'cable')")
        if "line" in cols:
            kinds = ", ".join(f"'{k}'" for k in EXCLUDED_LINE_KINDS)
            terms.append(f"coalesce(t.\"line\", '') NOT IN ({kinds})")
    if table == "generators" and "output_mw" in cols:
        terms.append('t."output_mw" >= ?')
        params = (MIN_GENERATOR_MW,)
    return " AND ".join(terms), params


TAG = re.compile(r'"([^"]+)"=>"((?:[^"\\]|\\.)*)"')


def _tags(other) -> dict:
    return dict(TAG.findall(other)) if isinstance(other, str) else {}


class OsmFileSource:
    """An `.osm.pbf` (a Geofabrik extract, say) or OSM XML file, read through GDAL's OSM driver. GDAL's driver keeps
    its own temporary database, so a large continent is slow: use the state or region extract."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        if not self.path.is_file():
            raise FileNotFoundError(self.path)
        self._cache: dict[str, pd.DataFrame] = {}

    def describe(self) -> str:
        return f"OSM extract {self.path.name}"

    def _layer(self, layer: str) -> pd.DataFrame:
        if layer not in self._cache:
            import pyogrio

            df = pyogrio.read_dataframe(self.path, layer=layer, where="other_tags LIKE '%\"power\"=>%'", use_arrow=False)
            self._cache[layer] = df
        return self._cache[layer]

    def read(self, table: str, bbox: tuple[float, float, float, float]) -> pd.DataFrame:
        rows: list[dict] = []
        box = shapely.box(*bbox)
        if table == "lines":
            for r in self._layer("lines").itertuples():
                t = _tags(r.other_tags)
                if t.get("power") not in ("line", "cable") or t.get("line", "") in EXCLUDED_LINE_KINDS:
                    continue
                if "construction" in t or "disused" in t or not r.geometry.intersects(box):
                    continue
                rows.append({"osm_id": _osm_id(r), "type": t["power"], "line": t.get("line"), "voltage": t.get("voltage"),
                             "frequency": t.get("frequency"), "circuits": t.get("circuits"), "cables": t.get("cables"),
                             "wires": t.get("wires"), "operator": t.get("operator"), "name": _name(r, t), "ref": t.get("ref"),
                             "location": t.get("location"), "geometry": r.geometry})
        else:
            power = {"substations": "substation", "plants": "plant", "generators": "generator"}[table]
            layers = ("points", "lines", "multipolygons")
            for layer in layers:
                for r in self._layer(layer).itertuples():
                    t = _tags(r.other_tags)
                    if t.get("power") != power or "construction" in t or "disused" in t:
                        continue
                    g = r.geometry
                    if layer == "lines":  # GDAL gives a closed way without an area tag as a line
                        if not g.is_ring:
                            continue
                        g = shapely.Polygon(g)
                    if not g.intersects(box):
                        continue
                    rows.append(self._row(table, r, t, g))
        cols = [*COLUMNS[table], "geometry"]
        df = pd.DataFrame(rows, columns=cols)
        if table == "generators":
            df = df[pd.to_numeric(df["output_mw"], errors="coerce").fillna(0.0) >= MIN_GENERATOR_MW].reset_index(drop=True)
        return df

    @staticmethod
    def _row(table: str, r, t: dict, g) -> dict:
        out = {"osm_id": _osm_id(r), "name": _name(r, t), "operator": t.get("operator"), "geometry": g}
        if table == "substations":
            out.update(voltage=t.get("voltage"), substation=t.get("substation"), ref=t.get("ref"), frequency=t.get("frequency"))
        else:
            output = t.get("plant:output:electricity") if table == "plants" else t.get("generator:output:electricity")
            out.update(source=t.get("plant:source" if table == "plants" else "generator:source"), output=output,
                       output_mw=output_mw(output))
        return out


def _name(r, t: dict):
    n = getattr(r, "name", None)
    return n if isinstance(n, str) and n else t.get("name")


def _osm_id(r) -> int:
    for f in ("osm_id", "osm_way_id"):
        v = getattr(r, f, None)
        if v is not None and not (isinstance(v, float) and np.isnan(v)) and str(v) != "":
            return int(v)
    raise ValueError("an OSM feature with no id")


UNITS = {"w": 1e-6, "kw": 1e-3, "mw": 1.0, "gw": 1e3}


GROUPED = r"[1-9][0-9]{0,2}(?:,[0-9]{3})+(?:\.[0-9]+)?"  # 1,200 or 1,250,000.5 (not 0,500): commas group thousands


def output_mw(tag) -> float | None:
    """Megawatts from an OSM output tag ("1.5 MW", "800 kW", "yes" → None; a bare number is MW). A comma before exactly
    three digits groups thousands ("1,200 MW" is 1200 MW); any other comma is a decimal comma ("1,5 MW")."""
    m = (re.fullmatch(rf"\s*({GROUPED}|[0-9]+(?:[.,][0-9]+)?)\s*([kKmMgG]?[wW])?\s*", str(tag))
         if tag is not None else None)
    if m is None:
        return None
    num = m.group(1)
    num = num.replace(",", "") if re.fullmatch(GROUPED, num) else num.replace(",", ".")
    return float(num) * UNITS.get((m.group(2) or "mw").lower(), 1.0)


def _project(g: np.ndarray, cfg: RegionConfig) -> np.ndarray:
    t = Transformer.from_crs(4326, cfg.crs, always_xy=True)
    return shapely.transform(g, lambda c: np.column_stack(t.transform(c[:, 0], c[:, 1])))


def _frame(df: pd.DataFrame, table: str, cfg: RegionConfig, counts: dict) -> pd.DataFrame:
    """Keep the geometry kinds the builder understands, project, and store as `wkb` hex; tags are strings or None."""
    g = df["geometry"].to_numpy() if len(df) else np.array([], dtype=object)
    kinds = shapely.get_type_id(g) if len(g) else np.array([], dtype=int)
    keep = kinds == 1 if table == "lines" else np.isin(kinds, (0, 3, 6))  # LineString; Point, Polygon, MultiPolygon
    counts[f"{table}_wrong_geometry"] = int((~keep).sum())
    df = df[keep].reset_index(drop=True)
    g = _project(df["geometry"].to_numpy(), cfg) if len(df) else np.array([], dtype=object)
    if table in ("plants", "generators") and len(g):
        g = shapely.point_on_surface(g)
    out = df.drop(columns="geometry").copy()
    for c in out.columns:
        if c == "osm_id":
            out[c] = out[c].astype("int64")
        else:
            out[c] = out[c].astype(object).where(out[c].notna(), None).map(lambda v: None if v is None else str(v))
    out["wkb"] = [shapely.to_wkb(x).hex() for x in g]
    return out


TABLES = ("lines", "substations", "plants", "generators")
COMPLETE = "SOURCE.txt"  # written last: an extract without it is incomplete


def extract(source: OsmSource, cfg: RegionConfig, out: Path | None = None, refresh: bool = False, log=print) -> Extract:
    """The region's tables, from a snapshot in `out/extract/` when one is complete (unless `refresh`), else from the
    source (and, with `out`, stored there)."""
    d = Path(out) / "extract" if out is not None else None
    if d is not None and not refresh and (d / COMPLETE).is_file():
        return Extract(*(pd.read_parquet(d / f"{t}.parquet") for t in TABLES))
    if cfg.polygon is None:
        raise ValueError("extracting needs the config's polygon")
    w, s, e, n = cfg.polygon.bounds
    bbox = (w - MARGIN_DEG, s - MARGIN_DEG, e + MARGIN_DEG, n + MARGIN_DEG)
    counts: dict = {}
    frames = {}
    for t in TABLES:
        log(f"  OSM {t} …")
        frames[t] = _frame(source.read(t, bbox), t, cfg, counts)
        counts[t] = len(frames[t])
    if d is not None:
        d.mkdir(parents=True, exist_ok=True)
        (d / COMPLETE).unlink(missing_ok=True)
        for t in TABLES:
            _atomic(d / f"{t}.parquet", lambda p, df=frames[t]: df.to_parquet(p, index=False))
        _atomic(d / COMPLETE, lambda p: p.write_text(f"OpenStreetMap power layers from {source.describe()}, read-only.\n"
                                                     f"© OpenStreetMap contributors, ODbL 1.0.\n{json.dumps(counts)}\n"))
    log(f"  extract: {counts}")
    return Extract(*(frames[t] for t in TABLES))


def _atomic(path: Path, write) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=path.suffix)
    os.close(fd)
    try:
        write(Path(tmp))
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def open_source(path: str | Path) -> OsmSource:
    """A source from its file name: `.gpkg`, or `.osm.pbf` / `.pbf` / `.osm`."""
    p = Path(path)
    if p.suffix.lower() == ".gpkg":
        return GeoPackageSource(p)
    if p.suffix.lower() in (".pbf", ".osm"):
        return OsmFileSource(p)
    raise ValueError(f"{p.name}: expected a .gpkg, .osm.pbf or .osm file")


__all__ = ["GeoPackageSource", "OsmFileSource", "OsmSource", "extract", "open_source", "output_mw", "LAYERS", "COLUMNS"]
