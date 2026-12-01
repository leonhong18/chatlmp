"""The fleet layer: EIA-860 units read, placed on buses and put into a case. Every fixture here is invented."""
from __future__ import annotations

import math
import zipfile

import numpy as np
import pandas as pd
import pytest

from chatlmp.model.case import (BR_STATUS, BUS_TYPE, GEN_BUS, GEN_STATUS, MBASE, PG, PMAX, PQ, PV, QMAX, QMIN, REF,
                                VG, Case)
from chatlmp.model.costs import studio_gencost
from chatlmp_markets.fleet import (FUELS, OPERABLE, Placement, apply_fleet, footprint, fuel_class, g1, place_units,
                                   read_units)
from chatlmp_markets.fleet.eia860 import COLUMNS


# ---- fuel_class ------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("code, tech, fuel", [
    ("NG", "Natural Gas Fired Combined Cycle", "gas"),
    ("BIT", "", "coal"), ("SUB", "", "coal"), ("LIG", "", "coal"), ("RC", "", "coal"), ("WC", "", "coal"),
    ("SC", "", "coal"), ("ANT", "", "coal"),
    ("NUC", "Nuclear", "nuclear"),
    ("WAT", "Conventional Hydroelectric", "hydro"),
    ("WAT", "Hydroelectric Pumped Storage", "storage"),
    ("wat", "hydroelectric pumped storage", "storage"),
    ("WND", "Onshore Wind Turbine", "wind"), ("SUN", "Solar Photovoltaic", "solar"), ("MWH", "Batteries", "storage"),
    ("DFO", "", "oil"), ("RFO", "", "oil"), ("JF", "", "oil"), ("KER", "", "oil"), ("PC", "", "oil"), ("WO", "", "oil"),
    ("WDS", "", "biomass"), ("WDL", "", "biomass"), ("BLQ", "", "biomass"), ("AB", "", "biomass"),
    ("MSW", "", "biomass"), ("LFG", "", "biomass"), ("OBG", "", "biomass"), ("OBS", "", "biomass"),
    ("OBL", "", "biomass"), ("SLW", "", "biomass"),
    ("GEO", "Geothermal", "geothermal"),
    ("OG", "", "other"), ("BFG", "", "other"), ("PUR", "", "other"), ("WH", "", "other"), ("TDF", "", "other"),
    ("OTH", "", "other"), ("H2", "", "other"), ("", "", "other"), (" ng ", "", "gas"),
    ("NG", "Pumped Storage", "gas"),  # only a water plant can be pumped storage
])
def test_fuel_class(code, tech, fuel):
    assert fuel_class(code, tech) == fuel
    assert fuel in FUELS


# ---- read_units on invented workbooks --------------------------------------------------------------------------
# INVENTED: not real data. Plant and generator rows below are made up; layout mirrors the EIA-860 workbooks (a title
# row above the header, blank cells as "" or " ", a footnote row under the generator table).
PLANT_HEAD = ["Utility ID", "Plant Code", "Plant Name", "State", "Latitude", "Longitude", "Balancing Authority Code",
              "Grid Voltage (kV)", "Grid Voltage 2 (kV)", "Grid Voltage 3 (kV)", "Energy Storage"]
PLANT_ROWS = [  # INVENTED: not real data
    [1, 10, "Alpha Ridge", "ZZ", 40.0, -80.0, "TSTA", 345, " ", 138, "N"],
    [1, 11, "Beta Flats", "ZZ", 40.5, -80.5, " ", " ", " ", " ", "N"],
    [2, 12, "Gamma Hollow", "ZY", " ", " ", "TSTB", 69, 230, "", "Y"],
]
GEN_HEAD = ["Utility ID", "Plant Code", "Plant Name", "State", "Generator ID", "Technology", "Prime Mover",
            "Nameplate Capacity (MW)", "Summer Capacity (MW)", "Status", "Energy Source 1"]
GEN_ROWS = [  # INVENTED: not real data
    [1, 10, "Alpha Ridge", "ZZ", "1", "Natural Gas Fired Combined Cycle", "CT", 500, 480, "OP", "NG"],
    [1, 10, "Alpha Ridge", "ZZ", "ST2", "Hydroelectric Pumped Storage", "PS", 300, " ", "SB", "WAT"],
    [1, 11, "Beta Flats", "ZZ", 3, "Onshore Wind Turbine", "WT", 150.5, 150, "OS", "WND"],
    [2, 12, "Gamma Hollow", "ZY", "B1", "Batteries", "BA", 50, 50, "OA", "MWH"],
    [2, 12, "Gamma Hollow", "ZY", "X9", "Conventional Steam Coal", "ST", 90, 85, "RE", "BIT"],
]
PROPOSED_ROWS = [[1, 10, "Alpha Ridge", "ZZ", "P1", "Solar Photovoltaic", "PV", 70, 70, "P", "SUN"]]  # INVENTED


def _sheet(title, head, rows, footnote=None):
    out = [[title] + [None] * (len(head) - 1), head, *rows]
    if footnote:
        out.append([footnote] + [None] * (len(head) - 1))
    return pd.DataFrame(out)


@pytest.fixture
def eia_folder(tmp_path):
    pytest.importorskip("openpyxl")
    folder = tmp_path / "eia"
    folder.mkdir()
    _sheet("Invented Schedule 2 title", PLANT_HEAD, PLANT_ROWS).to_excel(
        folder / "2___Plant_Y2031.xlsx", sheet_name="Plant", header=False, index=False)
    with pd.ExcelWriter(folder / "3_1_Generator_Y2031.xlsx") as w:
        _sheet("Invented Schedule 3 title", GEN_HEAD, GEN_ROWS, "NOTE: an invented footnote").to_excel(
            w, sheet_name="Operable", header=False, index=False)
        _sheet("Invented proposed", GEN_HEAD, PROPOSED_ROWS).to_excel(
            w, sheet_name="Proposed", header=False, index=False)
    return folder


def test_read_units_folder(eia_folder):
    u = read_units(eia_folder)
    assert tuple(u.columns) == COLUMNS
    assert len(u) == 4  # RE (not operable), the proposed sheet and the footnote are left out
    assert set(u["status"]) <= set(OPERABLE)
    assert list(zip(u["plant_id"], u["generator_id"])) == [(10, "1"), (10, "ST2"), (11, "3"), (12, "B1")]
    assert u["plant_id"].dtype == np.int64 and (u["year"] == 2031).all()
    by = u.set_index("generator_id")
    assert by.loc["1", "grid_kv"] == 345.0 and by.loc["1", "ba"] == "TSTA"
    assert by.loc["1", "fuel"] == "gas" and by.loc["1", "summer_mw"] == 480.0
    assert by.loc["ST2", "fuel"] == "storage" and math.isnan(by.loc["ST2", "summer_mw"])
    assert by.loc["3", "ba"] == "" and math.isnan(by.loc["3", "grid_kv"]) and by.loc["3", "nameplate_mw"] == 150.5
    assert by.loc["B1", "grid_kv"] == 230.0  # the largest of the plant's grid voltages
    assert math.isnan(by.loc["B1", "lat"]) and math.isnan(by.loc["B1", "lon"])
    assert by.loc["1", "lat"] == 40.0 and by.loc["1", "lon"] == -80.0
    assert by.loc["B1", "plant_name"] == "Gamma Hollow" and by.loc["B1", "state"] == "ZY"


def test_read_units_zip_and_cache(eia_folder, tmp_path):
    zpath = tmp_path / "eia8602031.zip"
    with zipfile.ZipFile(zpath, "w") as z:
        for f in eia_folder.iterdir():
            z.write(f, f"nested/{f.name}")
        z.writestr("LayoutY2031.xlsx", b"not a workbook")  # other members are ignored
    cache = tmp_path / "cache"
    first = read_units(zpath, cache_dir=cache)
    pd.testing.assert_frame_equal(first, read_units(eia_folder))
    files = list(cache.glob("*.parquet"))
    assert len(files) == 1 and not list(cache.glob("*.tmp"))
    pd.testing.assert_frame_equal(read_units(zpath, cache_dir=cache), first)  # a hit
    files[0].write_bytes(b"not parquet")
    pd.testing.assert_frame_equal(read_units(zpath, cache_dir=cache), first)  # a broken cache is a miss
    pd.testing.assert_frame_equal(read_units(zpath, cache_dir=cache), first)


def test_read_units_refuses_a_folder_without_workbooks(tmp_path):
    with pytest.raises(ValueError, match="no 2___Plant"):
        read_units(tmp_path)


def test_footprint():
    u = pd.DataFrame({"ba": ["TSTA", "", "TSTB", "tsta "], "nameplate_mw": [1.0, 2.0, 3.0, 4.0]})  # INVENTED
    assert footprint(u, "TSTA")["nameplate_mw"].tolist() == [1.0, 4.0]
    assert footprint(u, ["TSTB", "TSTA"])["nameplate_mw"].tolist() == [1.0, 3.0, 4.0]
    assert footprint(u, []).empty


# ---- place_units -----------------------------------------------------------------------------------------------
# INVENTED: not real data. Buses: rows 0 and 1 share a site (345 and 138 kV), row 2 a 138 kV bus ~5.6 km north,
# row 3 a 345 kV bus ~111 km north, row 4 a 230 kV bus outside the candidates.
LAT = np.array([40.0, 40.0, 40.05, 41.0, 40.0])
LON = np.array([-80.0, -80.0, -80.0, -80.0, -79.9])
KV = np.array([345.0, 138.0, 138.0, 345.0, 230.0])
CAND = np.array([True, True, True, True, False])
KM_PER_DEG = math.pi * 6371.0088 / 180


def _units():
    return pd.DataFrame({  # INVENTED: not real data
        "name": ["A", "B", "C", "D", "E", "F", "G", "H"],
        "lat": [40.01, 40.04, 40.04, 40.0, 40.6, np.nan, 40.0, 40.04],
        "lon": [-80.0, -80.0, -80.0, -80.0, -80.0, -80.0, -79.9, -80.0],
        "grid_kv": [345, 138, 500, np.nan, 345, 345, 230, 310],
        "nameplate_mw": [100.0] * 8,
        "fuel": ["gas"] * 8,
    })


def test_place_units_tiers():
    units = _units()
    before = units.copy()
    p = place_units(units, LAT, LON, KV, CAND).set_index("name")
    pd.testing.assert_frame_equal(units, before)  # the input is not changed
    exp = {"A": (0, "kv"), "B": (2, "kv"), "C": (2, "nearest"), "D": (0, "nearest"), "E": (-1, "unplaced"),
           "F": (-1, "unplaced"), "G": (0, "nearest"), "H": (0, "kv")}
    for name, (bus, tier) in exp.items():
        assert (p.loc[name, "bus"], p.loc[name, "tier"]) == (bus, tier), name
    assert p["bus"].dtype == np.int64
    assert p.loc["A", "distance_km"] == pytest.approx(0.01 * KM_PER_DEG, rel=1e-6)
    assert p.loc["B", "distance_km"] == pytest.approx(0.01 * KM_PER_DEG, rel=1e-6)
    assert p.loc["H", "distance_km"] == pytest.approx(0.04 * KM_PER_DEG, rel=1e-6)  # its own kV beats a nearer bus
    assert p.loc["D", "distance_km"] == 0.0  # co-located rows 0 and 1: the lower row
    assert p.loc["E", "distance_km"] == pytest.approx(0.4 * KM_PER_DEG, rel=1e-6)  # how far the nearest bus is
    assert math.isnan(p.loc["F", "distance_km"])
    # a wider reach places E on its own voltage, the nearer of rows 0 (66.7 km) and 3 (44.5 km)
    wide = place_units(units, LAT, LON, KV, CAND, Placement(max_km=50.0)).set_index("name")
    assert (wide.loc["E", "bus"], wide.loc["E", "tier"]) == (3, "kv")
    # a tighter kV band drops H to the nearest bus of any voltage
    tight = place_units(units, LAT, LON, KV, CAND, Placement(kv_tolerance=0.05)).set_index("name")
    assert (tight.loc["H", "bus"], tight.loc["H", "tier"]) == (2, "nearest")


def test_place_units_deterministic():
    units = _units()
    a = place_units(units, LAT, LON, KV, CAND)
    pd.testing.assert_frame_equal(a, place_units(units, LAT, LON, KV, CAND))
    pd.testing.assert_frame_equal(a, place_units(units, LAT, LON, KV, np.array([3, 1, 0, 2])))
    # two distinct sites at the same distance: the lower row wins whichever order they come in
    lat, lon, kv = np.array([40.0, 40.0, 40.0]), np.array([-80.0, -79.9, -80.1]), np.array([138.0, 138.0, 138.0])
    u = pd.DataFrame({"lat": [40.0], "lon": [-80.0], "grid_kv": [138.0]})  # INVENTED
    for cand in ([1, 2], [2, 1]):
        assert place_units(u, lat, lon, kv, cand)["bus"].tolist() == [1]


def test_place_units_without_candidates():
    p = place_units(_units(), LAT, LON, KV, np.zeros(5, dtype=bool))
    assert (p["bus"] == -1).all() and (p["tier"] == "unplaced").all() and p["distance_km"].isna().all()


# ---- g1 --------------------------------------------------------------------------------------------------------
def _placed(rows):
    return pd.DataFrame(rows, columns=["fuel", "nameplate_mw", "bus", "tier", "distance_km"])  # INVENTED


def test_g1_figures():
    r = g1(_placed([  # INVENTED: not real data
        ("gas", 1000.0, 3, "kv", 1.0), ("gas", 30.0, 4, "kv", 2.0), ("wind", 100.0, 5, "nearest", 10.0),
        ("wind", 5.0, -1, "unplaced", 40.0), ("coal", np.nan, -1, "unplaced", np.nan)]))
    assert r["footprint_mw"] == 1135.0 and r["placed_mw"] == 1130.0
    assert r["share"] == pytest.approx(1130 / 1135) and r["pass"] is True
    assert (r["units"], r["placed_units"]) == (5, 3)
    assert r["by_tier_mw"] == {"kv": 1030.0, "nearest": 100.0, "unplaced": 5.0}
    assert r["by_fuel"]["wind"] == {"footprint_mw": 105.0, "placed_mw": 100.0, "share": pytest.approx(100 / 105),
                                    "pass": True}
    assert r["by_fuel"]["coal"]["share"] is None and r["by_fuel"]["coal"]["pass"] is None  # no MW: not measured
    assert list(r["by_fuel"]) == ["coal", "gas", "wind"]  # FUELS order
    assert r["median_km"] == 2.0 and r["p95_km"] == pytest.approx(np.percentile([1.0, 2.0, 10.0], 95))
    assert (r["bar"], r["fuel_bar"]) == (0.95, 0.90)


def test_g1_one_fuel_fails():
    r = g1(_placed([("gas", 1000.0, 0, "kv", 1.0), ("solar", 20.0, 1, "kv", 1.0),  # INVENTED
                    ("solar", 10.0, -1, "unplaced", 30.0)]))
    assert r["share"] == pytest.approx(1020 / 1030) and r["share"] >= r["bar"]
    assert r["by_fuel"]["solar"]["pass"] is False and r["by_fuel"]["gas"]["pass"] is True
    assert r["pass"] is False
    low = g1(_placed([("gas", 50.0, 0, "kv", 1.0), ("gas", 50.0, -1, "unplaced", 99.0)]))  # INVENTED
    assert low["share"] == 0.5 and low["pass"] is False


def test_g1_empty_footprint():
    r = g1(_placed([]))
    assert r["footprint_mw"] == 0.0 and r["share"] is None and r["pass"] is None
    assert r["by_fuel"] == {} and r["median_km"] is None and r["p95_km"] is None
    assert r["units"] == 0 and r["placed_units"] == 0


# ---- apply_fleet -----------------------------------------------------------------------------------------------
def _case():
    """INVENTED: not real data. Five buses in a chain 101-102-103-104-105; area 1 holds 101-103 (the reference at 101),
    area 2 holds 104-105."""
    bus = np.zeros((5, 13))
    bus[:, 0] = [101, 102, 103, 104, 105]
    bus[:, 1] = [REF, PQ, PV, PQ, PV]
    bus[:, 2] = [0, 50, 40, 30, 20]
    bus[:, 6] = [1, 1, 1, 2, 2]
    bus[:, 7] = 1.0
    bus[:, 9] = 230.0
    bus[:, 11], bus[:, 12] = 1.1, 0.9
    gen = np.zeros((3, 21))
    gen[:, GEN_BUS] = [101, 103, 105]
    gen[:, PG] = [150, 40, 250]
    gen[:, PMAX] = [200, 50, 300]
    gen[:, GEN_STATUS] = 1
    gen[:, VG] = 1.0
    branch = np.zeros((4, 13))
    branch[:, 0], branch[:, 1] = [101, 102, 103, 104], [102, 103, 104, 105]
    branch[:, 3] = 0.05
    branch[:, 5] = 500
    branch[:, BR_STATUS] = 1
    branch[:, 11], branch[:, 12] = -360, 360
    return Case(id="invented-5", name="Invented five-bus chain", base_mva=100.0, bus=bus, gen=gen, branch=branch,
                gencost=np.tile([2, 0, 0, 3, 0.0, 10.0, 0.0], (3, 1)), gen_fuel=["gas", "coal", "nuclear"],
                area_names={1: "TSTA", 2: "TSTB"}, meta={"note": "invented"})


def _fleet():
    return pd.DataFrame({  # INVENTED: not real data
        "generator_id": ["G1", "W1", "S1", "W2", "C1"],
        "fuel": ["gas", "wind", "solar", "wind", "coal"],
        "nameplate_mw": [120.0, 80.0, 50.0, 20.0, 60.0],
        "summer_mw": [100.0, 78.0, np.nan, 20.0, np.nan],
        "bus": [1, 2, 2, -1, 1],
    })


def test_apply_fleet():
    case = _case()
    snap = {k: getattr(case, k).copy() for k in ("bus", "gen", "branch", "gencost")}
    fuels, meta = list(case.gen_fuel), dict(case.meta)
    new, s = apply_fleet(case, _fleet(), [1], output_mw={"wind": 30.0, "solar": 1000.0, "gas": 5.0})
    for k, v in snap.items():  # the input is not changed
        np.testing.assert_array_equal(getattr(case, k), v)
    assert case.gen_fuel == fuels and case.meta == meta and "fleet" not in case.meta

    # area 1's two units go, area 2's nuclear stays, the four placed units come in
    assert new.gen[:, GEN_BUS].tolist() == [105, 102, 103, 103, 102]  # external numbers, not rows
    assert new.gen_fuel == ["nuclear", "gas", "wind", "solar", "coal"]
    # gas: summer; wind: 80 × 30 / (80 + 20), the unplaced unit counting in the footprint; solar: clipped at nameplate;
    # coal: nameplate without a summer figure
    assert new.gen[:, PMAX].tolist() == pytest.approx([300, 100, 24, 50, 60])
    added = new.gen[1:]
    assert (added[:, PG] == 0).all() and (added[:, GEN_STATUS] == 1).all() and (added[:, VG] == 1).all()
    # the reactive range follows the rating (summer, else nameplate; a variable unit's nameplate), not the hour's
    # output: the wind unit scaled to 24 MW keeps its 80 MW machine's range
    rating = np.array([100, 80, 50, 60])
    np.testing.assert_allclose(added[:, QMAX], 0.5 * rating)
    np.testing.assert_allclose(added[:, QMIN], -0.3 * rating)
    np.testing.assert_allclose(added[:, MBASE], np.maximum(rating, 1))
    assert new.gen[0].tolist() == case.gen[2].tolist()  # a kept unit keeps its row values
    assert new.gen.shape[1] == 21

    # costs: rebuilt, fuel-based, one row per generator
    assert new.gencost.shape == (5, 7)
    np.testing.assert_array_equal(new.gencost, studio_gencost(new))

    # the reference lost its unit: it moves to the bus with the most PMAX in its island (105, 300 MW)
    assert new.bus[:, BUS_TYPE].tolist() == [PQ, PV, PV, PQ, REF]

    assert s == {"removed_gens": 2, "removed_pmax_mw": 250.0, "added_gens": 4, "added_pmax_mw": pytest.approx(234.0),
                 "added_out_of_service": 0, "added_out_of_service_mw": 0.0,
                 "variable_scaling": {"wind": pytest.approx(0.3), "solar": 1.0}, "q_ratio": [0.5, -0.3],
                 "costs": "fuel-based (chatlmp.model.costs.studio_gencost)"}
    assert new.meta["fleet"] == s and new.meta["note"] == "invented"


def test_out_of_service_units_are_placed_but_never_dispatched():
    fleet = _fleet().assign(status=["OP", "SB", "OS", "OP", "OA"])  # INVENTED
    new, s = apply_fleet(_case(), fleet, [1])
    added = new.gen[1:]
    # the gas (OP) and wind (SB) units run; the solar (OS) and coal (OA) units are added out of service
    assert added[:, GEN_STATUS].tolist() == [1.0, 1.0, 0.0, 0.0]
    assert s["added_out_of_service"] == 2 and s["added_out_of_service_mw"] == pytest.approx(50.0 + 60.0)


def test_apply_fleet_reference_rules():
    # the reference keeps its place while its bus has a generator
    fleet = _fleet()
    fleet.loc[0, "bus"] = 0
    new, _ = apply_fleet(_case(), fleet, 1)
    assert new.bus[0, BUS_TYPE] == REF and (new.bus[:, BUS_TYPE] == REF).sum() == 1
    # with 103-104 open, the reference's island is 101-103: 102 (gas 100 + coal 60) beats 103 (wind 80 + solar 50)
    case = _case()
    case.branch[2, BR_STATUS] = 0
    new, s = apply_fleet(case, _fleet(), [1])
    assert new.bus[:, BUS_TYPE].tolist() == [PQ, REF, PV, PQ, PV]
    assert s["variable_scaling"] == {}  # no output figures: variable units at nameplate
    assert new.gen[2, PMAX] == 80.0
    # negative output (a battery charging) scales to zero, never below
    stor = pd.DataFrame({"generator_id": ["B1"], "fuel": ["storage"], "nameplate_mw": [40.0], "summer_mw": [40.0],
                         "bus": [2]})  # INVENTED
    new, s = apply_fleet(_case(), stor, [1], output_mw={"storage": -15.0})
    assert s["variable_scaling"] == {"storage": 0.0} and new.gen[-1, PMAX] == 0.0


def test_apply_fleet_empty_area():
    new, s = apply_fleet(_case(), _fleet().iloc[0:0], [1, 2])
    assert new.ng == 0 and new.gencost.shape == (0, 7) and new.gen_fuel == []
    assert s["removed_gens"] == 3 and s["added_gens"] == 0
    assert (new.bus[:, BUS_TYPE] == REF).sum() == 1  # no generator anywhere: the reference stays put
