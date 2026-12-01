"""Market footprints from public-domain inputs only: EIA-861 and the Census county gazetteer.

EIA-861 (a US government survey, public domain) lists the counties each utility serves (`Service_Territory_<year>`) and
each utility's sales by state with its balancing authority (`Sales_Ult_Cust_<year>`, `Short_Form_<year>`). The Census
county gazetteer (public domain) gives every county an interior point. `county_areas` gives each county the balancing
authority that most of its utilities' sales are in, and `build` makes an area the union of its counties' Voronoi cells.
Ontario, which EIA-861 does not cover, is an outline drawn by hand for this project (`regions/footprints.yaml`), which
also holds coarse outlines of the land beyond the US border, so that the US cells stop there.

The footprints seed only the weakest tier of the area assignment (`assign.resolve`'s polygon tier): they are as coarse
as a county, and a county split between balancing authorities (a seam county) belongs to none.
"""
from __future__ import annotations

import io
import json
import logging
import re
import unicodedata
import zipfile
from collections.abc import Iterable, Mapping
from pathlib import Path

import numpy as np
import pandas as pd
import shapely
import shapely.geometry
import shapely.wkt
import yaml
from pyproj import Transformer

from .._atomic import write_atomic
from .west.evidence import read_xlsx

log = logging.getLogger(__name__)

# area label as the builds use it → the EIA-861 balancing-authority code
EIA_CODE = {
    "PJM": "PJM", "MISO": "MISO", "SPP": "SWPP", "NYISO": "NYIS", "ISONE": "ISNE", "ERCOT": "ERCO", "AECI": "AECI", "SPA": "SPA",
    "TVA": "TVA", "SOCO": "SOCO", "DUK": "DUK", "CPLE": "CPLE", "LGEE": "LGEE", "SC": "SC", "SCEG": "SCEG", "SEPA": "SEPA",
    "FPL": "FPL", "FPC": "FPC", "TEC": "TEC", "JEA": "JEA", "SEC": "SEC", "FMPP": "FMPP", "GVL": "GVL", "TAL": "TAL", "HST": "HST",
    "CISO": "CISO", "BANC": "BANC", "LDWP": "LDWP", "IID": "IID", "TIDC": "TIDC", "BPAT": "BPAT", "PACE": "PACE", "PACW": "PACW",
    "PGE": "PGE", "PSEI": "PSEI", "SCL": "SCL", "TPWR": "TPWR", "AVA": "AVA", "CHPD": "CHPD", "DOPD": "DOPD", "GCPD": "GCPD",
    "IPCO": "IPCO", "NWMT": "NWMT", "NEVP": "NEVP", "AZPS": "AZPS", "SRP": "SRP", "TEPC": "TEPC", "WALC": "WALC", "WACM": "WACM",
    "WAUW": "WAUW", "PSCO": "PSCO", "PNM": "PNM", "EPE": "EPE",
}
SEAM_SHARE = 0.6  # below this share of its weight in one balancing authority a county is a seam county: no answer
HULL_M = 150_000.0  # how far the US cells reach beyond the convex hull of the county points: substations at the edges
#                     (San Diego County's border, northern Maine, the Florida Keys) can lie well beyond it; the drawn
#                     outlines stop the cells at the Canadian and Mexican borders
BORDER_M = 500.0  # how far the US cells reach into a drawn outline, so a US station by a hand-drawn border stays in the US
NOT_CONUS = frozenset({"AK", "HI", "PR", "GU", "VI", "AS", "MP"})
DRAWN = Path(__file__).parent / "regions" / "footprints.yaml"
CRS = "EPSG:5070"  # equal-area, for the Voronoi cells and the unions


# ---- counties -------------------------------------------------------------------------------------------------------
_SUFFIX = re.compile(r"\b(county|parish|borough|census area|city and borough|municipality|planning region)$")


def county_key(name) -> tuple[str, bool]:
    """(letters, is a city) of a county name as EIA-861 or the gazetteer writes it: "St. Mary's County" and "St Marys"
    are ("saintmarys", False); "Richmond city" and "Richmond City" are ("richmond", True)."""
    s = unicodedata.normalize("NFKD", str(name)).encode("ascii", "ignore").decode().lower().strip()
    s = re.sub(r"^ste\.?\s+", "sainte ", re.sub(r"^st\.?\s+", "saint ", s))
    s = _SUFFIX.sub("", s).strip()
    city = s.endswith(" city")
    return re.sub(r"[^a-z]", "", s[:-5] if city else s), city


def read_gazetteer(path: str | Path) -> pd.DataFrame:
    """The Census county gazetteer (zip of one tab-separated file): `geoid`, `state`, `county`, `lon`, `lat`."""
    with zipfile.ZipFile(path) as z:
        name = next(n for n in z.namelist() if n.endswith(".txt"))
        df = pd.read_csv(io.BytesIO(z.read(name)), sep="\t", dtype=str)
    df.columns = [c.strip() for c in df.columns]
    return pd.DataFrame({"geoid": df["GEOID"].str.strip(), "state": df["USPS"].str.strip(), "county": df["NAME"].str.strip(),
                         "lon": pd.to_numeric(df["INTPTLONG"]), "lat": pd.to_numeric(df["INTPTLAT"])})


def read_eia861(path: str | Path) -> tuple[pd.DataFrame, pd.DataFrame]:
    """(territory: `utility`, `state`, `county`; sales: `utility`, `state`, `ba`, `mwh`) from the EIA-861 zip. Sales are
    the wires sales: bundled and delivery-only rows of `Sales_Ult_Cust` (whose last "Megawatthours" column is the total)
    and the short-form utilities' totals; energy-only rows (retail suppliers, with no territory) are left out."""
    with zipfile.ZipFile(path) as z:
        def sheet(stem: str, header: int) -> pd.DataFrame:
            name = next(n for n in z.namelist() if re.fullmatch(rf"{stem}_\d{{4}}\.xlsx", n))
            return read_xlsx(io.BytesIO(z.read(name)), header=header)
        t, s, f = sheet("Service_Territory", 0), sheet("Sales_Ult_Cust", 2), sheet("Short_Form", 0)
    total = s.iloc[:, [i for i, c in enumerate(s.columns) if c == "Megawatthours"][-1]]
    s = pd.DataFrame({"utility": s["Utility Number"], "state": s["State"], "ba": s["BA Code"], "mwh": total})[s["Service Type"] != "Energy"]
    f = pd.DataFrame({"utility": f["Utility Number"], "state": f["State"], "ba": f["BA Code"], "mwh": f["Total Sales (MWh)"]})
    return t.rename(columns={"Utility Number": "utility", "State": "state", "County": "county"})[["utility", "state", "county"]], pd.concat([s, f])


def county_areas_from_frames(territory: pd.DataFrame, sales: pd.DataFrame, gazetteer: pd.DataFrame) -> pd.DataFrame:
    """Every gazetteer county with its balancing authority: `geoid`, `state`, `county`, `lon`, `lat`, `ba`, `share`.

    A utility's sales in a state count evenly in each county it serves there (EIA-861 gives no county sales), so a large
    utility reaching into a corner of a county does not outweigh the one that serves the rest of it. A county's `ba` is
    the balancing authority with the largest summed weight and `share` its share of the county's weight; `ba` is None
    below `SEAM_SHARE` or without any weight. A state none of whose EIA-861 counties is in the gazetteer (Connecticut,
    whose planning regions replaced its counties there) takes its whole-state answer for every county. `attrs` holds
    `match_rate` (the share of territory rows matched to a gazetteer county) and `unmatched` ("ST County")."""
    look: dict[tuple, str] = {}
    for geoid, st, name in zip(gazetteer["geoid"], gazetteer["state"], gazetteer["county"]):
        look.setdefault((st, *county_key(name)), geoid)

    def find(st: str, name) -> str | None:
        base, city = county_key(name)
        return look.get((st, base, city)) or look.get((st, base, not city))

    t = pd.DataFrame({"utility": pd.to_numeric(territory["utility"], errors="coerce"), "state": territory["state"].astype(str).str.strip(),
                      "county": territory["county"]}).dropna(subset=["utility", "county"]).drop_duplicates()
    t["geoid"] = [find(st, c) for st, c in zip(t["state"], t["county"])]
    s = pd.DataFrame({"utility": pd.to_numeric(sales["utility"], errors="coerce"), "state": sales["state"].astype(str).str.strip(),
                      "ba": sales["ba"].fillna("").astype(str).str.strip(), "mwh": pd.to_numeric(sales["mwh"], errors="coerce").fillna(0.0)})
    s = s[s["utility"].notna() & ~s["ba"].isin(["", "NA"])].groupby(["utility", "state", "ba"], as_index=False)["mwh"].sum()
    hit = t[t["geoid"].notna()]
    n = hit.groupby(["utility", "state"]).size().rename("n")
    w = hit.merge(s, on=["utility", "state"]).join(n, on=["utility", "state"])
    w["weight"] = w["mwh"] / w["n"]
    gone = sorted(set(t["state"][t["geoid"].isna()]) - set(hit["state"]))
    if gone:  # whole-state answer, every county weighted alike
        whole = t[t["state"].isin(gone)].drop_duplicates(["utility", "state"]).merge(s, on=["utility", "state"])
        whole = whole.groupby(["state", "ba"], as_index=False)["mwh"].sum().rename(columns={"mwh": "weight"})
        w = pd.concat([w, gazetteer[gazetteer["state"].isin(gone)][["geoid", "state"]].merge(whole, on="state")])
    by = w.groupby(["geoid", "ba"], as_index=False)["weight"].sum()
    by["share"] = by["weight"] / by.groupby("geoid")["weight"].transform("sum")
    best = by[by["weight"] > 0].sort_values(["geoid", "share", "ba"], ascending=[True, False, True]).drop_duplicates("geoid")
    out = gazetteer[["geoid", "state", "county", "lon", "lat"]].merge(best[["geoid", "ba", "share"]], on="geoid", how="left")
    out["ba"] = [b if isinstance(b, str) and sh >= SEAM_SHARE else None for b, sh in zip(out["ba"], out["share"])]
    out.attrs["match_rate"] = float(t["geoid"].notna().mean()) if len(t) else 0.0
    out.attrs["unmatched"] = sorted({f"{st} {c}" for st, c, g in zip(t["state"], t["county"], t["geoid"]) if g is None})
    return out


def county_areas(eia861_zip: str | Path, gazetteer_zip: str | Path) -> pd.DataFrame:
    """`county_areas_from_frames` on the real files (`read_eia861`, `read_gazetteer`)."""
    territory, sales = read_eia861(eia861_zip)
    out = county_areas_from_frames(territory, sales, read_gazetteer(gazetteer_zip))
    log.info("EIA-861 territory rows matched to a gazetteer county: %.2f%% (%d names unmatched)",
             100 * out.attrs["match_rate"], len(out.attrs["unmatched"]))
    return out


# ---- polygons -------------------------------------------------------------------------------------------------------
def load_drawn(path: str | Path = DRAWN) -> dict[str, dict[str, object]]:
    """The hand-drawn outlines in lon/lat: {"areas": {area: geometry}, "outside": {name: geometry}}."""
    doc = yaml.safe_load(Path(path).read_text()) or {}
    return {k: {n: shapely.make_valid(shapely.wkt.loads(v["wkt"])) for n, v in (doc.get(k) or {}).items()} for k in ("areas", "outside")}


def _project(g, src, dst, step: float):
    t = Transformer.from_crs(src, dst, always_xy=True)
    return shapely.transform(shapely.segmentize(g, step), lambda c: np.column_stack(t.transform(c[:, 0], c[:, 1])))


def build_from_counties(counties: pd.DataFrame, areas: Iterable[str], *, drawn: str | Path | Mapping | None = None) -> dict[str, object]:
    """Area → geometry (lon/lat) from `county_areas`' frame. The Voronoi cells of every county point in the contiguous
    states are cut to the convex hull of the points widened by `HULL_M`, less the drawn outlines (`drawn`: a footprints
    YAML, `load_drawn`'s mapping, or None for `DRAWN`) beyond `BORDER_M` inside them. An EIA area is the union of its
    counties' cells; a drawn area is its outline less every US cell, so a US station is never inside it."""
    drawn = load_drawn(drawn if drawn is not None else DRAWN) if not isinstance(drawn, Mapping) else drawn
    areas = list(areas)
    unknown = [a for a in areas if a not in drawn["areas"] and a not in EIA_CODE]
    if unknown:
        raise ValueError(f"no EIA-861 code (EIA_CODE) or drawn outline for {unknown}")
    us = counties[~counties["state"].isin(NOT_CONUS)].reset_index(drop=True)
    x, y = Transformer.from_crs(4326, CRS, always_xy=True).transform(us["lon"].to_numpy(float), us["lat"].to_numpy(float))
    points = shapely.multipoints(np.column_stack([x, y]))
    shapes = {k: _project(g, 4326, CRS, 0.1) for group in drawn.values() for k, g in group.items()}
    domain = shapely.convex_hull(points).buffer(HULL_M)
    if shapes:  # shrink the union, not each outline: where two outlines overlap, their shared edges are not a border
        domain = domain.difference(shapely.union_all(list(shapes.values())).buffer(-BORDER_M))
    cells = shapely.get_parts(shapely.voronoi_polygons(points, extend_to=domain, ordered=True))
    if len(cells) != len(us):
        raise ValueError("two counties share a point: the Voronoi cells no longer follow the counties")
    cells = shapely.intersection(cells, domain)
    union = shapely.union_all(cells)
    out = {}
    for a in areas:
        g = shapes[a].difference(union) if a in drawn["areas"] else shapely.union_all(cells[(us["ba"] == EIA_CODE[a]).to_numpy()])
        out[a] = shapely.make_valid(_project(g, CRS, 4326, 10_000.0)) if not g.is_empty else shapely.Polygon()
    return out


def build(eia861_zip: str | Path, gazetteer_zip: str | Path, areas: Iterable[str], *, drawn: str | Path | Mapping | None = None) -> dict[str, object]:
    """Area → shapely geometry in lon/lat (EPSG:4326), from EIA-861 and the county gazetteer (`build_from_counties`)."""
    return build_from_counties(county_areas(eia861_zip, gazetteer_zip), areas, drawn=drawn)


def write_geojson(polys: Mapping[str, object], path: str | Path) -> None:
    """One Feature per area, with property `area`."""
    fc = {"type": "FeatureCollection", "features": [{"type": "Feature", "properties": {"area": a}, "geometry": shapely.geometry.mapping(g)}
                                                    for a, g in polys.items()]}
    write_atomic(Path(path), lambda t: Path(t).write_text(json.dumps(fc)))


def read_geojson(path: str | Path) -> dict[str, object]:
    return {f["properties"]["area"]: shapely.geometry.shape(f["geometry"]) for f in json.loads(Path(path).read_text())["features"]}


__all__ = ["BORDER_M", "CRS", "DRAWN", "EIA_CODE", "HULL_M", "SEAM_SHARE", "build", "build_from_counties", "county_areas",
           "county_areas_from_frames", "county_key", "load_drawn", "read_eia861", "read_gazetteer", "read_geojson", "write_geojson"]
