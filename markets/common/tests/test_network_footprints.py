"""Footprints from EIA-861 and the county gazetteer (`network/footprints.py`), on synthetic frames and a synthetic grid of
county points; the shipped hand-drawn outlines are checked against a few well-known places."""
from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest
import shapely
from shapely.geometry import MultiPolygon, Polygon, box

from chatlmp_markets.network import footprints as F


def _in(geom, lon, lat) -> bool:
    return bool(shapely.contains_xy(geom, lon, lat))


# ---- county names and the county table ------------------------------------------------------------------------------
@pytest.mark.parametrize("a, b", [("St. Mary's County", "St Marys"), ("Ste. Genevieve County", "Ste Genevieve"),
                                  ("Richmond city", "Richmond City"), ("Charles City County", "Charles City"),
                                  ("Doña Ana County", "Dona Ana"), ("DeKalb County", "De Kalb"), ("Acadia Parish", "Acadia"),
                                  ("Juneau City and Borough", "Juneau"), ("Matanuska-Susitna Borough", "Matanuska Susitna")])
def test_county_names_match_across_the_gazetteer_and_eia(a, b):
    assert F.county_key(a) == F.county_key(b)


def test_a_city_and_the_county_of_the_same_name_stay_apart():
    assert F.county_key("Richmond city") == ("richmond", True)
    assert F.county_key("Richmond County") == ("richmond", False)


GAZ = pd.DataFrame({
    "geoid": ["01001", "01002", "01003", "01004", "01005", "01006", "02010", "02020"],
    "state": ["AA"] * 6 + ["BB"] * 2,
    "county": ["Alpha County", "Beta County", "Gamma Parish", "Richmond County", "Richmond city", "St. Mary's County",
               "North Planning Region", "South Planning Region"],
    "lon": [-90.0, -89.5, -89.0, -88.5, -88.4, -88.0, -72.5, -72.5],
    "lat": [35.0, 35.0, 35.0, 35.0, 35.1, 35.0, 41.8, 41.4],
})
TERRITORY = pd.DataFrame([  # utility numbers as strings, as the spreadsheet reader gives them
    ("1", "AA", c) for c in ("Alpha", "Beta", "Gamma", "Richmond", "St Marys")] + [
    ("2", "AA", "Alpha"), ("3", "AA", "Beta"), ("4", "AA", "Richmond City"), ("5", "AA", "Nowhere"), ("6", "AA", "Gamma"),
    ("7", "BB", "Oldtown"), ("7", "BB", "Newtown"), ("8", "BB", "Oldtown")], columns=["utility", "state", "county"])
SALES = pd.DataFrame([
    (1, "AA", "PJM", 600.0), (1, "AA", "PJM", 400.0),  # bundled and delivery rows add up
    (2, "AA", "MISO", 400.0), (3, "AA", "SWPP", 250.0), (4, "AA", "MISO", 100.0), (5, "AA", "PJM", 50.0),
    (6, "AA", "NA", 9999.0),  # no balancing authority: no weight
    (7, "BB", "ISNE", 300.0), (8, "BB", "NYIS", 50.0)], columns=["utility", "state", "ba", "mwh"])


@pytest.fixture(scope="module")
def table():
    return F.county_areas_from_frames(TERRITORY, SALES, GAZ).set_index("geoid")


def test_a_utility_s_sales_are_spread_over_the_counties_it_serves(table):
    # utility 1 sells 1000 MWh over five counties (200 each); the municipal utility's 400 MWh are all in Alpha
    assert table.at["01001", "ba"] == "MISO"
    assert table.at["01001", "share"] == pytest.approx(400 / 600)


def test_a_county_below_the_seam_share_has_no_answer(table):
    assert table.at["01002", "ba"] is None
    assert table.at["01002", "share"] == pytest.approx(250 / 450)
    assert 250 / 450 < F.SEAM_SHARE


def test_names_resolve_to_the_right_county(table):
    assert (table.at["01003", "ba"], table.at["01003", "share"]) == ("PJM", 1.0)  # "Gamma" → Gamma Parish; BA "NA" ignored
    assert table.at["01004", "ba"] == "PJM"  # "Richmond" → the county
    assert table.at["01005", "ba"] == "MISO"  # "Richmond City" → the city
    assert table.at["01006", "ba"] == "PJM"  # "St Marys" → St. Mary's County


def test_a_state_with_no_matching_county_takes_its_whole_state_answer(table):
    for g in ("02010", "02020"):
        assert table.at[g, "ba"] == "ISNE"
        assert table.at[g, "share"] == pytest.approx(300 / 350)


def test_the_match_rate_is_reported(table):
    assert table.attrs["match_rate"] == pytest.approx(9 / 13)
    assert table.attrs["unmatched"] == ["AA Nowhere", "BB Newtown", "BB Oldtown"]
    assert list(F.county_areas_from_frames(TERRITORY, SALES, GAZ).columns) == ["geoid", "state", "county", "lon", "lat", "ba", "share"]


# ---- polygons on a synthetic grid -----------------------------------------------------------------------------------
DRAWN_YAML = """
areas:
  IESO: {wkt: "POLYGON((-101 40.25, -95 40.25, -95 43, -101 43, -101 40.25))"}
outside:
  SOUTH: {wkt: "POLYGON((-101 30, -95 30, -95 37.6, -101 37.6, -101 30))"}
"""


@pytest.fixture(scope="module")
def grid(tmp_path_factory):
    """County points every 0.5 deg over lon -100..-96, lat 38..41: PJM west of -98, MISO east of it, a seam column on it."""
    lon, lat = np.meshgrid(np.arange(-100.0, -95.99, 0.5), np.arange(38.0, 41.01, 0.5))
    lon, lat = lon.ravel(), lat.ravel()
    ba = np.where(lon < -98.0, "PJM", np.where(lon > -98.0, "MISO", None)).astype(object)
    counties = pd.DataFrame({"geoid": [f"{i:05d}" for i in range(len(lon))], "state": "KS", "county": "x", "lon": lon, "lat": lat,
                             "ba": ba, "share": 1.0})
    path = tmp_path_factory.mktemp("drawn") / "footprints.yaml"
    path.write_text(DRAWN_YAML)
    return F.build_from_counties(counties, ["PJM", "MISO", "IESO", "SPP"], drawn=path)


def test_an_area_is_the_union_of_its_counties_cells(grid):
    assert _in(grid["PJM"], -99.0, 39.0) and not _in(grid["MISO"], -99.0, 39.0)
    assert _in(grid["MISO"], -97.0, 39.0) and not _in(grid["PJM"], -97.0, 39.0)
    assert not _in(grid["PJM"], -98.0, 39.0) and not _in(grid["MISO"], -98.0, 39.0)  # the seam column's cells are nobody's
    assert grid["PJM"].intersection(grid["MISO"]).area < 1e-9
    assert grid["SPP"].is_empty  # an area with no county


def test_us_cells_stop_at_a_drawn_outline_and_win_right_at_its_edge(grid):
    edge = 40.25
    near = edge + 300 / 111_000  # inside the drawn outline, within BORDER_M of its edge: still the US county's
    assert F.BORDER_M > 300
    assert _in(grid["PJM"], -99.0, near) and not _in(grid["IESO"], -99.0, near)
    for lat in (edge + 0.1, 40.5, 42.5):  # inside the outline: the drawn area's, a county point there included
        assert _in(grid["IESO"], -99.0, lat) and not _in(grid["PJM"], -99.0, lat)
    assert grid["IESO"].intersection(grid["PJM"]).area < 1e-9


def test_an_outside_outline_is_no_area_and_stops_the_cells(grid):
    assert _in(grid["PJM"], -99.0, 37.8)  # beyond the last row, short of the outline
    assert not any(_in(g, -99.0, 37.0) for g in grid.values())
    assert "SOUTH" not in grid


def test_an_unknown_area_is_refused(tmp_path):
    counties = pd.DataFrame({"geoid": ["1", "2", "3"], "state": "KS", "county": "x", "lon": [-99.0, -98.0, -98.5],
                             "lat": [39.0, 39.0, 40.0], "ba": ["PJM", "PJM", "PJM"], "share": 1.0})
    with pytest.raises(ValueError, match="NOPE"):
        F.build_from_counties(counties, ["PJM", "NOPE"], drawn={"areas": {}, "outside": {}})


def test_footprints_round_trip_through_geojson(tmp_path):
    polys = {"A": box(-100, 30, -99, 31), "B": MultiPolygon([box(0, 0, 1, 1), box(2, 2, 3, 3)]), "C": Polygon()}
    path = tmp_path / "cache" / "footprints.geojson"
    F.write_geojson(polys, path)
    back = F.read_geojson(path)
    assert list(back) == ["A", "B", "C"]
    assert back["A"].equals(polys["A"]) and back["B"].equals(polys["B"]) and back["C"].is_empty


# ---- the shipped outlines -------------------------------------------------------------------------------------------
PLACES = {"Toronto": (-79.38, 43.65), "Ottawa": (-75.70, 45.42), "Thunder Bay": (-89.25, 48.38), "Kenora": (-94.49, 49.77),
          "Moosonee": (-80.64, 51.27), "Detroit": (-83.05, 42.33), "Buffalo": (-78.88, 42.89), "Massena NY": (-74.89, 44.93),
          "International Falls": (-93.41, 48.60), "Montreal": (-73.57, 45.50), "Winnipeg": (-97.14, 49.90),
          "Tijuana": (-117.04, 32.51), "San Diego": (-117.16, 32.72), "El Paso": (-106.44, 31.77), "Seattle": (-122.33, 47.61),
          "Plattsburgh": (-73.45, 44.70), "Houlton ME": (-67.84, 46.13), "Brownsville": (-97.50, 25.93)}


def test_the_shipped_outlines_are_valid_and_put_well_known_places_on_the_right_side():
    drawn = F.load_drawn()
    assert set(drawn["areas"]) == {"IESO"}
    assert all(g.is_valid and g.geom_type == "Polygon" for grp in drawn.values() for g in grp.values())
    ieso, masks = drawn["areas"]["IESO"], drawn["outside"].values()
    for name in ("Toronto", "Ottawa", "Thunder Bay", "Kenora", "Moosonee"):
        assert _in(ieso, *PLACES[name]), name
    for name in ("Montreal", "Winnipeg", "Tijuana"):
        assert any(_in(m, *PLACES[name]) for m in masks), name
    for name in ("Detroit", "Buffalo", "Massena NY", "International Falls", "San Diego", "El Paso", "Seattle", "Plattsburgh",
                 "Houlton ME", "Brownsville"):
        assert not _in(ieso, *PLACES[name]) and not any(_in(m, *PLACES[name]) for m in masks), name
    assert math.isclose(F.load_drawn(F.DRAWN)["areas"]["IESO"].area, ieso.area)
