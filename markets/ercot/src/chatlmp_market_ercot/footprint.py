"""The ERCOT footprint, drawn here from public-domain sources: which Texas counties ERCOT serves, and how much of
ERCOT's load each carries.

- **EIA-861** (U.S. Energy Information Administration, public domain): `Sales_Ult_Cust` and `Delivery_Companies`
  (the wires companies of Texas' retail market report there) give each utility's sales (MWh) in Texas and its
  balancing authority (`BA Code`, `ERCO` for ERCOT); `Service_Territory` lists the counties each
  utility serves. EIA-861 has no county split, so a utility's sales are spread over its counties in proportion to
  their population (the Census Bureau's county estimates, `county_population`); without that file, in proportion to
  the OpenStreetMap substations in each county plus one; evenly only with neither (`build`, `spread`). A county is
  ERCOT's when at least `ERCOT_SHARE` of the sales spread onto it is ERCO's. Retail-only rows (Part B, no territory)
  are left out, so a delivery utility's sales are counted once.
- **Census county population estimates** (U.S. Census Bureau, public domain): the weights above.
- **Census Gazetteer** (U.S. Census Bureau, public domain): each county's internal point. With no county polygons in
  the sources, each county's area is its Voronoi cell among the Texas counties' points, clipped to the Texas outline
  (widened by `COAST_M` on the Gulf side only, `GULF`, so the bays and the coast stay in and Mexico stays out).

The method is this package's own approximation (no utility's real service boundary is drawn), so the footprint is
coarse along the seams; the network build cuts only untagged sub-345 kV ways with it, and `verify` measures the
result against ERCOT's published circuit-miles.
"""
from __future__ import annotations

import io
import zipfile
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd
import shapely

ERCOT_SHARE = 0.5
COAST_M = 5000.0
GULF = (-97.6, 25.95, -93.0, 30.5)  # lon/lat box where the outline is widened by COAST_M: the bays, not the Rio Grande
BA = "ERCO"


@dataclass
class Footprint:
    polygon: object  # shapely, metres (EPSG:3083)
    counties: pd.DataFrame  # GEOID, name, lon, lat, x, y, ercot_mwh, other_mwh, share, ercot (bool), cell (shapely)
    report: dict
    utilities: pd.DataFrame | None = None  # county, utility, name, ba, mwh (`county_utilities`)


def _norm(name: str) -> str:
    s = str(name).lower().replace(" county", "").replace(".", "").replace("'", "").strip()
    return " ".join(s.split())


def county_population(path: Path, state: str = "TX") -> dict[str, float]:
    """County (normalised name) → population, from the Census Bureau's county estimates file (`co-est<year>-alldata.csv`:
    county rows, SUMLEV 50; the latest POPESTIMATE column)."""
    names = {"TX": "Texas"}
    d = pd.read_csv(path, encoding="latin-1", dtype={"SUMLEV": str, "STATE": str, "COUNTY": str})
    d = d[(d["SUMLEV"].astype(str).str.zfill(3) == "050") & (d["STNAME"] == names.get(state, state))]
    col = sorted(c for c in d.columns if c.startswith("POPESTIMATE") and c[11:].isdigit())[-1]
    return {_norm(n): float(p) for n, p in zip(d["CTYNAME"], d[col])}


def spread(sales: pd.DataFrame, territories: pd.DataFrame, weight: dict | None = None,
           by_utility: bool = False) -> pd.DataFrame:
    """Each utility's sales over the counties it lists, in proportion to `weight` (county → weight: population, or any
    proxy; a county missing from it weighs 1; equal shares without one). `sales` has utility, ba, mwh; `territories`
    has utility, county. Returns county, ba, mwh (with `by_utility`, one row per county and utility, with utility).
    EIA-861 lists the counties a utility serves but not how much of each, so the weight decides it: a large utility's
    edge county gets its population's share, not an equal one."""
    j = sales.merge(territories, on="utility")
    w = j["county"].map(weight).fillna(1.0).astype(float) if weight else pd.Series(1.0, index=j.index)
    j = j.assign(w=w)
    j["mwh"] = j["mwh"] * j["w"] / j.groupby(["utility", "ba"], dropna=False)["w"].transform("sum")
    if by_utility:
        return j.drop(columns="w").reset_index(drop=True)
    return j.groupby(["county", "ba"], dropna=False)["mwh"].sum().reset_index()


def county_utilities(eia861_zip: Path, state: str = "TX", weight: dict | None = None) -> pd.DataFrame:
    """Per county of `state` and utility: the utility's sales (MWh) spread onto the county (`spread`), with its name and
    balancing authority: county, utility, name, ba, mwh."""
    z = zipfile.ZipFile(eia861_zip)
    name = lambda stem: next(n for n in z.namelist() if n.startswith(stem) and n.endswith(".xlsx"))  # noqa: E731
    sales = pd.read_excel(io.BytesIO(z.read(name("Sales_Ult_Cust_"))), engine="calamine", header=2)
    delivery = pd.read_excel(io.BytesIO(z.read(name("Delivery_Companies_"))), engine="calamine", header=2)
    terr = pd.read_excel(io.BytesIO(z.read(name("Service_Territory_"))), engine="calamine", header=0)
    sales = pd.concat([sales, delivery], ignore_index=True)
    sales = sales[(sales["State"] == state) & (sales["Part"].astype(str) != "B")]
    mwh = pd.to_numeric(sales["Megawatthours.4"], errors="coerce").fillna(0.0)
    by_util = (sales.assign(mwh=mwh).groupby(["Utility Number", "BA Code"], dropna=False).mwh.sum().reset_index()
               .rename(columns={"Utility Number": "utility", "BA Code": "ba"}))
    names = sales.drop_duplicates("Utility Number").set_index("Utility Number")["Utility Name"]
    terr = terr[terr["State"] == state][["Utility Number", "County"]].drop_duplicates()
    terr = pd.DataFrame({"utility": terr["Utility Number"], "county": terr["County"].map(_norm)})
    j = spread(by_util, terr, weight, by_utility=True)
    j["name"] = j["utility"].map(names).astype(str)
    return j[["county", "utility", "name", "ba", "mwh"]].reset_index(drop=True)


def county_sales(eia861_zip: Path, state: str = "TX", weight: dict | None = None) -> pd.DataFrame:
    """Per county of `state`: the sales (MWh) of ERCO utilities and of other balancing areas spread onto it, each
    utility's over its counties in proportion to `weight` (`spread`)."""
    j = county_utilities(eia861_zip, state, weight)
    j["ercot"] = j["ba"].astype(str).str.upper() == BA
    out = j.pivot_table(index="county", columns="ercot", values="mwh", aggfunc="sum", fill_value=0.0)
    return pd.DataFrame({"ercot_mwh": out.get(True, 0.0), "other_mwh": out.get(False, 0.0)}).reset_index()


def gazetteer_counties(gazetteer_zip: Path, state: str = "TX") -> pd.DataFrame:
    z = zipfile.ZipFile(gazetteer_zip)
    txt = next(n for n in z.namelist() if n.endswith(".txt"))
    g = pd.read_csv(io.BytesIO(z.read(txt)), sep="\t", dtype={"GEOID": str})
    g.columns = [c.strip() for c in g.columns]
    g = g[g["USPS"] == state]
    return pd.DataFrame({"GEOID": g["GEOID"], "name": g["NAME"], "county": g["NAME"].map(_norm),
                         "lon": g["INTPTLONG"].astype(float), "lat": g["INTPTLAT"].astype(float)}).reset_index(drop=True)


def substation_points(extract: Path) -> tuple[np.ndarray, np.ndarray]:
    """The OpenStreetMap substations' centroids (EPSG:3083 metres) from an extract folder."""
    s = pd.read_parquet(Path(extract) / "substations.parquet", columns=["wkb"])
    xy = shapely.get_coordinates(shapely.centroid(shapely.from_wkb(s["wkb"].map(bytes.fromhex).to_numpy())))
    return xy[:, 0], xy[:, 1]


def build(eia861_zip: Path, gazetteer_zip: Path, texas_m, state: str = "TX", points_m=None,
          population: dict | None = None) -> Footprint:
    """The footprint (metres, EPSG:3083) and the county table; `texas_m` is the state outline in metres. Each utility's
    sales are spread over its counties in proportion to their population (`population`, from `county_population`);
    without it, to the OpenStreetMap substations in each county's cell plus one (`points_m`: their x, y arrays), else
    evenly. `points_m` also fills the county table's `substations` column either way."""
    from pyproj import Transformer

    c = gazetteer_counties(gazetteer_zip, state)
    t = Transformer.from_crs(4326, 3083, always_xy=True)
    c["x"], c["y"] = t.transform(c.lon.to_numpy(), c.lat.to_numpy())
    pts = shapely.points(c.x.to_numpy(), c.y.to_numpy())
    gx, gy = t.transform(np.array([GULF[0], GULF[2], GULF[2], GULF[0]]), np.array([GULF[1], GULF[1], GULF[3], GULF[3]]))
    gulf = shapely.Polygon(np.c_[gx, gy])  # the widened strip only on the Gulf side, never into Mexico
    clip = shapely.union(texas_m, shapely.intersection(shapely.buffer(texas_m, COAST_M), gulf))
    cells = shapely.get_parts(shapely.voronoi_polygons(shapely.multipoints(pts), extend_to=clip))
    owner = shapely.STRtree(cells).query(pts, predicate="within")  # (point, cell)
    cell_of = dict(zip(owner[0], owner[1]))
    c["cell"] = [shapely.intersection(cells[cell_of[i]], clip) if i in cell_of else None for i in range(len(c))]
    weight = None
    if points_m is not None:
        sp = shapely.points(np.asarray(points_m[0], float), np.asarray(points_m[1], float))
        geoms = np.array([g if g is not None else shapely.Polygon() for g in c.cell], dtype=object)
        _, hit = shapely.STRtree(geoms).query(sp, predicate="within")
        n = np.bincount(hit, minlength=len(c))
        c["substations"] = n
        weight = dict(zip(c.county, n + 1.0))
    how = "in proportion to the OpenStreetMap substations in each county" if weight else "evenly"
    if population:
        weight, how = population, "in proportion to each county's population (Census Bureau estimates)"
        c["population"] = c.county.map(population)
    utils = county_utilities(eia861_zip, state, weight)
    j = utils.assign(ercot=utils["ba"].astype(str).str.upper() == BA)
    pv = j.pivot_table(index="county", columns="ercot", values="mwh", aggfunc="sum", fill_value=0.0)
    s = pd.DataFrame({"ercot_mwh": pv.get(True, 0.0), "other_mwh": pv.get(False, 0.0)}).reset_index()
    c = c.merge(s, on="county", how="left").fillna({"ercot_mwh": 0.0, "other_mwh": 0.0})
    tot = c.ercot_mwh + c.other_mwh
    c["share"] = np.where(tot > 0, c.ercot_mwh / tot.where(tot > 0, 1.0), np.nan)
    c["ercot"] = c.share.fillna(0.0) >= ERCOT_SHARE
    poly = shapely.union_all([g for g, e in zip(c.cell, c.ercot) if e and g is not None])
    rep = {"method": f"EIA-861 sales by balancing authority over each utility's service-territory counties, {how}"
                     "; county cells from Census Gazetteer internal points (Voronoi, clipped to the Texas outline, "
                     "widened 5 km on the Gulf side)",
           "weight": "population" if population else "substations" if points_m is not None else "even",
           "counties": int(len(c)), "ercot_counties": int(c.ercot.sum()),
           "counties_without_eia861": int(tot.eq(0).sum()), "ercot_share_threshold": ERCOT_SHARE,
           "ercot_mwh": round(float(c.ercot_mwh.sum()), 0), "other_mwh": round(float(c.other_mwh.sum()), 0)}
    return Footprint(polygon=poly, counties=c, report=rep, utilities=utils)


__all__ = ["Footprint", "build", "county_sales", "gazetteer_counties", "ERCOT_SHARE"]
