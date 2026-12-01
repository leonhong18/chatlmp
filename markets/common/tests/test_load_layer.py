"""The public load layer: EIA-930 hours, EIA-861 sales and territories, the county allocation, the L1 check and the
write onto a case. Every fixture is built here, in memory or under tmp_path."""
# INVENTED: not real data. Balancing authorities, utilities, states, counties, coordinates and figures in this file
# are made up for the tests; only the file layouts follow EIA's and the Census Bureau's published formats.
from __future__ import annotations

import io
import math
import zipfile

import numpy as np
import pandas as pd
import pytest

from chatlmp.model.case import PD, QD, Case
from chatlmp_markets.load import (
    FUELS, Allocation, allocate, apply_load, area_net_export, county_centroids, county_key, default_hour, l1,
    read_hour, read_sales, read_territories,
)

# ---- EIA-930 ---------------------------------------------------------------------------------------------------
# The header keeps EIA's own quirks: a doubled space before "(Adjusted)" and "witho" for "with".
_HEADER = [
    "Balancing Authority", "Data Date", "Hour Number", "Local Time at End of Hour", "UTC Time at End of Hour",
    "Demand Forecast (MW)", "Demand (MW)", "Net Generation (MW)", "Total Interchange (MW)",
    "Demand (MW) (Imputed)", "Demand (MW) (Adjusted)", "Net Generation (MW) (Adjusted)",
    "Total Interchange (MW) (Adjusted)",
    "Net Generation (MW) from Coal", "Net Generation (MW) from Natural Gas",
    "Net Generation (MW) from Hydropower Excluding Pumped Storage", "Net Generation (MW) from Pumped Storage",
    "Net Generation (MW) from Battery Storage",
    "Net Generation (MW) from Solar without Integrated Battery Storage",
    "Net Generation (MW) from Solar with Integrated Battery Storage",
    "Net Generation (MW) from Wind without Integrated Battery Storage",
    "Net Generation (MW) from Other Fuel Sources", "Net Generation (MW) from Unknown Fuel Sources",
    "Net Generation (MW) from Coal (Imputed)",
    "Net Generation (MW) from Coal (Adjusted)", "Net Generation (MW) from Pumped Storage  (Adjusted)",
    "Net Generation (MW) from Solar witho Integrated Battery Storage (Adjusted)",
    "Region",
]


def _row(ba, utc, demand="", ng="", ti="", demand_adj="", ng_adj="", ti_adj="", coal="", gas="", hydro="",
         pumped="", battery="", solar="", solar_bat="", wind="", other="", unknown="", coal_adj="", pumped_adj="",
         solar_bat_adj="") -> str:
    when = pd.Timestamp(utc)
    cells = [ba, f"{when:%m/%d/%Y}", "1", "", f"{when:%m/%d/%Y} {when:%I}:00:00 {when:%p}".replace(" 0", " ", 1),
             "999", demand, ng, ti, "1", demand_adj, ng_adj, ti_adj, coal, gas, hydro, pumped, battery, solar,
             solar_bat, wind, other, unknown, "77777", coal_adj, pumped_adj, solar_bat_adj, "XREG"]
    return ",".join(f'"{c}"' if "," in c else c for c in cells)


def _csv(path, rows):
    path.write_text(",".join(f'"{h}"' for h in _HEADER) + "\n" + "\n".join(rows) + "\n")
    return path


@pytest.fixture
def eia930(tmp_path):
    first = _csv(tmp_path / "EIA930_BALANCE_2030_Jan_Jun.csv", [
        _row("AAA", "2030-02-28 20:00", demand="900", ti="10", ng="910"),
        _row("AAA", "2030-02-28 21:00", demand="905", ti="12"),
        _row("AAA", "2030-03-01 20:00", demand="1,000", demand_adj="1,050", ng="900", ti="-100", ti_adj="-150",
             coal="100", coal_adj="120", gas="1,200", pumped="5", pumped_adj="7", battery="3", solar="50",
             solar_bat_adj="4", other="1", unknown="2"),
        _row("AAAX", "2030-03-01 20:00", demand="5"),  # a longer code sharing the prefix
        '"BBB"' + _row("", "2030-03-01 20:00", demand="70", ti="1"),  # a quoted code
        _row("AAA", "2030-03-01 21:00", demand="1100"),
        _row("AAA", "2030-03-02 20:00", ti="5"),  # no demand at all
    ])
    second = _csv(tmp_path / "EIA930_BALANCE_2030_Jul_Dec.csv", [
        _row("AAA", "2030-07-02 20:00", demand="2000", ti="0"),
        _row("AAA", "2030-07-03 20:00", demand="2100"),  # no interchange: not a default hour
    ])
    return first, second


def test_read_hour_prefers_adjusted_and_groups_fuels(eia930):
    first, _ = eia930
    h = read_hour(eia930, "AAA", "2030-03-01 20:00")
    assert h.ba == "AAA" and h.utc == pd.Timestamp("2030-03-01 20:00", tz="UTC")
    assert h.demand_mw == 1050.0 and h.adjusted is True
    assert h.net_generation_mw == 900.0  # adjusted blank: the plain figure
    assert h.interchange_mw == -150.0
    assert h.by_fuel == {"coal": 120.0, "gas": 1200.0, "solar": 54.0, "storage": 10.0, "other": 3.0}
    assert list(h.by_fuel) == [f for f in FUELS if f in h.by_fuel]
    assert h.source == first.name


def test_read_hour_plain_columns_quoted_codes_and_errors(eia930):
    h = read_hour(eia930, "AAA", pd.Timestamp("2030-03-01 16:00", tz="America/New_York"))  # 21:00 UTC
    assert (h.demand_mw, h.adjusted, h.interchange_mw, h.net_generation_mw) == (1100.0, False, None, None)
    assert h.by_fuel == {}
    assert read_hour(eia930, "BBB", "2030-03-01 20:00").demand_mw == 70.0
    assert read_hour(eia930, "AAAX", "2030-03-01 20:00").demand_mw == 5.0
    with pytest.raises(ValueError, match=r"AAA.*2030-03-02 20:00"):
        read_hour(eia930, "AAA", "2030-03-02 20:00")  # a row, but no demand
    with pytest.raises(ValueError, match=r"CCC.*2030-03-01 20:00"):
        read_hour(eia930, "CCC", "2030-03-01 20:00")
    with pytest.raises(ValueError, match="AAA"):
        read_hour(eia930, "AAA", "2031-01-01 00:00")  # no file covers it


def test_default_hour(eia930, tmp_path):
    first, _ = eia930
    assert default_hour(eia930, "AAA") == pd.Timestamp("2030-07-02 20:00", tz="UTC")
    assert default_hour(first, "AAA") == pd.Timestamp("2030-03-01 20:00", tz="UTC")
    assert default_hour(tmp_path, "AAA", utc_hour=21) == pd.Timestamp("2030-02-28 21:00", tz="UTC")  # a folder
    with pytest.raises(ValueError, match="AAA"):
        default_hour(eia930, "AAA", utc_hour=3)


# ---- EIA-861 ---------------------------------------------------------------------------------------------------
_GROUPS = ["Utility Characteristics"] + [None] * 8 + ["RESIDENTIAL", None, None, "TOTAL", None, None]
_MEASURES = [""] + [None] * 8 + ["Revenues", "Sales", "Customers"] * 2
_FIELDS = ["Data Year", "Utility Number", "Utility Name", "Part", "Service Type",
           "Data Type\nO = Observed\nI = Imputed", "State", "Ownership", "BA Code"] + \
          ["Thousand Dollars", "Megawatthours", "Count"] * 2
_SALES = [
    [2030, 1, "Alpha Power", "A", "Bundled", "O", "ZZ", "Cooperative", "XA", 10, 400, 5, 20, 1000, 9],
    [2030, 2, "Bravo Wires", "C", "Delivery", "O", "ZZ", "Investor Owned", "XA", 5, ".", 3, 9, 300, 4],
    [2030, 3, "Charlie Energy", "B", "Energy", "O", "ZZ", "Retail Power Marketer", "XA", 1, 100, 1, 2, 300, 1],
    [2030, 99999, "Adjustment 2030", "B", "Energy", "I", "ZZ", None, "XA", 0, 0, 0, -1, -50, 0],
    [2030, 4, "Delta Muni", "D", "Bundled", "O", "YY", "Municipal", None, 1, 2, 3, 4, ".", 6],
    ["Sum Parts A, B and D for sales; the rows above are invented.", *([None] * 14)],
]
_TERRITORY = ["Data Year", "Utility Number", "Utility Name", "Short Form", "State", "County"]


def _xlsx(sheets: dict[str, list[list]]) -> bytes:
    openpyxl = pytest.importorskip("openpyxl")
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for title, rows in sheets.items():
        ws = wb.create_sheet(title)
        for r in rows:
            ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _sales_book(lead: int) -> bytes:
    title = [["Sales to Ultimate Customers (invented)"], []][:lead]
    return _xlsx({
        "States": title + [_GROUPS, _MEASURES, _FIELDS] + _SALES,
        "Territories": [_GROUPS, _MEASURES, _FIELDS,
                        [2030, 5, "Echo Isles Power", "A", "Bundled", "O", "QQ", "State", "", 1, 1, 1, 2, 80, 2]],
        "Decoupled": [["Utility Characteristics", None, None, None, None, None, "Decoupled"],
                      ["Data Year", "Utility Number", "Utility Name", "Ownership", "State", "BA-Code", "Residential"],
                      [2030, 1, "Alpha Power", "Cooperative", "ZZ", "XA", "Yes"]],
    })


def _territory_book() -> bytes:
    return _xlsx({
        "Counties_States": [_TERRITORY,
                            [2030, 1, "Alpha Power", "", "ZZ", "Alpha"],
                            [2030, 1, "Alpha Power", "", "ZZ", "Bravo"],
                            [2030, 1, "Alpha Power", "", "ZZ", "Alpha"],  # repeated
                            [2030, 2, "Bravo Wires", "Y", "zz", " Bravo "],
                            [2030, 2, "Bravo Wires", "Y", "ZZ", None]],  # no county
        "Counties_Territories": [_TERRITORY, [2030, 5, "Echo Isles Power", "", "QQ", "Isla"]],
    })


@pytest.mark.parametrize("lead", [0, 2])
def test_read_sales_and_territories_from_a_zip(tmp_path, lead):
    zpath = tmp_path / "f8612030.zip"
    with zipfile.ZipFile(zpath, "w") as z:
        z.writestr("Sales_Ult_Cust_2030.xlsx", _sales_book(lead))
        z.writestr("Sales_Ult_Cust_CS_2030.xlsx", b"not a workbook: must never be opened")
        z.writestr("Service_Territory_2030.xlsx", _territory_book())
    s = read_sales(zpath)
    assert list(s.columns) == ["utility_id", "utility_name", "state", "ba", "service_type", "sales_mwh", "year"]
    assert s["utility_id"].tolist() == [1, 2, 4, 5] and s["utility_id"].dtype.kind == "i"
    assert s["service_type"].tolist() == ["Bundled", "Delivery", "Bundled", "Bundled"]  # energy-only rows dropped
    assert s["ba"].tolist() == ["XA", "XA", "", ""]
    assert s["sales_mwh"].tolist() == [1000.0, 300.0, 0.0, 80.0]  # TOTAL Sales; "." reads as 0
    assert set(s["year"]) == {2030}
    t = read_territories(zpath)
    assert list(t.columns) == ["utility_id", "state", "county"]
    assert t.values.tolist() == [[1, "ZZ", "Alpha"], [1, "ZZ", "Bravo"], [2, "ZZ", "Bravo"], [5, "QQ", "Isla"]]


def test_read_sales_from_a_folder_takes_the_newest_year(tmp_path):
    (tmp_path / "Sales_Ult_Cust_2029.xlsx").write_bytes(b"older: must never be opened")
    (tmp_path / "Sales_Ult_Cust_2030.xlsx").write_bytes(_sales_book(0))
    assert read_sales(tmp_path)["utility_id"].tolist() == [1, 2, 4, 5]
    with pytest.raises(ValueError, match="Service_Territory"):
        read_territories(tmp_path)


# ---- the gazetteer and the allocation --------------------------------------------------------------------------
def test_county_centroids_and_keys(tmp_path):
    head = "USPS\tGEOID\tANSICODE\tNAME\tALAND\tAWATER\tALAND_SQMI\tAWATER_SQMI\tINTPTLAT\tINTPTLONG" + " " * 20
    rows = [
        ["ZZ", "01001", "1", "Alpha County", 40.0, -80.0],
        ["ZZ", "01003", "2", "Saint Bravo Parish", 40.5, -80.5],
        ["ZZ", "01510", "3", "Charlie city", 41.0, -81.0],
        ["YY", "02100", "4", "Delta City and Borough", 60.0, -150.0],
        ["YY", "02200", "5", "Echo Census Area", 61.0, -151.0],
        ["YY", "02300", "6", "Foxtrot Borough", 62.0, -152.0],
        ["XX", "03001", "7", "Doña Golf County", 33.0, -106.0],
    ]
    text = head + "\n" + "\n".join(f"{s}\t{g}\t{a}\t{n}\t1\t0\t1\t0\t{la}\t{lo}     " for s, g, a, n, la, lo in rows)
    zpath = tmp_path / "gazetteer.zip"
    with zipfile.ZipFile(zpath, "w") as z:
        z.writestr("counties.txt", text.encode("utf-8"))
    c = county_centroids(zpath)
    assert list(c.columns) == ["geoid", "state", "county", "key", "lat", "lon"]
    assert c["geoid"].tolist()[0] == "01001"
    assert c["key"].tolist() == ["alpha", "stbravo", "charliecity", "delta", "echo", "foxtrot", "donagolf"]
    assert c["lon"].tolist()[-1] == -106.0
    assert county_key("St. Bravo") == county_key("Saint Bravo") == "stbravo"
    assert county_key("Prince Golf's") == "princegolfs" and county_key("La  Hotel") == county_key("LaHotel")
    (tmp_path / "counties.txt").write_text(text)
    assert county_centroids(tmp_path / "counties.txt").equals(c)


@pytest.fixture
def market():
    """Four counties on one parallel (D far east) and nine buses: a load bus and a 345 kV bus by A, only high
    voltage by B, three load buses by C, bus 7 outside the market and bus 8 without coordinates."""
    counties = pd.DataFrame({
        "geoid": ["90001", "90002", "90003", "90004"], "state": "ZZ", "county": ["Alpha", "Bravo", "Charlie", "Delta"],
        "lat": 40.0, "lon": [-80.0, -79.0, -78.0, -76.0]})
    counties["key"] = counties["county"].map(county_key)
    sales = pd.DataFrame({
        "utility_id": [1, 2, 3, 4, 5], "utility_name": ["U1", "U2", "U3", "U4", "U5"], "state": "ZZ",
        "ba": ["XA", "XA", "XA", "XB", "XA"], "service_type": "Bundled",
        "sales_mwh": [1000.0, 300.0, 50.0, 999.0, 200.0], "year": 2030})
    territories = pd.DataFrame({
        "utility_id": [1, 1, 2, 2, 2, 4, 5],
        "state": "ZZ", "county": ["Alpha County", "Bravo", "Bravo", "Charlie", "Nowhere", "Alpha", "Delta"]})
    lat = np.array([40.0] * 8 + [np.nan])
    lon = np.array([-80.05, -79.95, -79.05, -78.95, -78.05, -77.95, -77.4, -80.0, -79.0])
    kv = np.array([138, 345, 345, 500, 69, 115, 230, 138, 138.0])
    candidates = np.array([True] * 7 + [False, True])
    return sales, territories, counties, lat, lon, kv, candidates


def test_allocate_by_county(market):
    sales, territories, counties, lat, lon, kv, candidates = market
    a = allocate(sales, territories, counties, "XA", lat, lon, kv, candidates)
    # A 500 (U1) on its 138 kV bus 0; B 500 + 100 on its lowest class above 138 kV (345 kV bus 2), having none at or
    # below; C 100 over its buses at or below 138 kV (69 kV bus 4, 115 kV bus 5; 230 kV bus 6 is above); D 200 (no
    # bus of its own) to bus 6, the candidate nearest its centroid; U2's "Nowhere" and U3 unplaced.
    mwh = np.array([500, 0, 600, 0, 50, 50, 200, 0, 0])
    np.testing.assert_allclose(a.weights, mwh / 1400)
    # the ERCOT case's variant: the county's highest class at or below 138 kV alone (C: its 115 kV bus 5)
    highest = allocate(sales, territories, counties, "XA", lat, lon, kv, candidates, prefer="highest")
    np.testing.assert_allclose(highest.weights, np.array([500, 0, 600, 0, 0, 100, 200, 0, 0]) / 1400)
    assert "highest such class first" in highest.method and "highest" not in a.method
    with pytest.raises(ValueError, match="prefer"):
        allocate(sales, territories, counties, "XA", lat, lon, kv, candidates, prefer="lowest")
    assert a.weights.sum() == pytest.approx(1.0, abs=1e-12)
    r = a.report
    assert (r["utilities"], r["counties"], r["counties_matched"]) == (4, 5, 4)
    assert (r["sales_mwh"], r["sales_mapped_mwh"]) == (pytest.approx(1550), pytest.approx(1400))
    assert r["sales_mapped_share"] == pytest.approx(1400 / 1550)
    assert r["unmapped_no_territory_mwh"] == pytest.approx(50) and r["no_territory"][0]["utility_id"] == 3
    assert r["unmapped_unmatched_county_mwh"] == pytest.approx(100) and r["unmatched_counties"] == ["ZZ:Nowhere"]
    assert (r["counties_with_buses"], r["counties_without_bus"], r["buses_with_load"]) == (3, 1, 5)
    assert "138 kV" in a.method and "EIA-861 2030" in a.method and "split evenly" in a.method
    rows = allocate(sales, territories, counties, "XA", lat, lon, kv, np.flatnonzero(candidates))
    np.testing.assert_array_equal(rows.weights, a.weights)


def test_allocate_max_load_kv_moves_load(market):
    sales, territories, counties, lat, lon, kv, candidates = market
    a = allocate(sales, territories, counties, "XA", lat, lon, kv, candidates, max_load_kv=400.0)
    # A's 345 kV bus now shares A; B's 345 kV bus is a load bus, its 500 kV one is not
    np.testing.assert_allclose(a.weights[:4] * 1400, [250, 250, 600, 0])


def test_allocate_is_great_circle():
    # At 60 N, 2 degrees of longitude are about 111 km and 1.5 of latitude about 167 km: P is nearer, though a
    # flat lat/lon distance would pick Q.
    counties = pd.DataFrame({"geoid": ["1", "2"], "state": "ZZ", "county": ["P", "Q"], "key": ["p", "q"],
                             "lat": [60.0, 61.5], "lon": [-12.0, -10.0]})
    sales = pd.DataFrame({"utility_id": [1, 2], "utility_name": "", "state": "ZZ", "ba": "XA",
                          "service_type": "Bundled", "sales_mwh": [10.0, 30.0], "year": 2030})
    territories = pd.DataFrame({"utility_id": [1, 2], "state": "ZZ", "county": ["P", "Q"]})
    a = allocate(sales, territories, counties, "XA", [60.0, 61.6], [-10.0, -10.0], [138, 138], [0, 1])
    np.testing.assert_allclose(a.weights, [0.25, 0.75])


def test_allocate_without_sales_is_equal_over_load_buses(market):
    sales, territories, counties, lat, lon, kv, candidates = market
    a = allocate(sales, territories, counties, "QQ", lat, lon, kv, candidates)
    assert a.method == "equal over buses (no EIA-861 sales for QQ)"
    np.testing.assert_allclose(a.weights, [0.25, 0, 0, 0, 0.25, 0.25, 0, 0, 0.25])  # the candidates at <= 138 kV
    assert a.report["fallback"] == a.method and a.report["sales_mapped_share"] is None


def test_sales_follow_the_substations_in_each_county(market):
    sales, territories, counties, lat, lon, kv, candidates = market
    # bus 7 (outside the market) is a second substation by A, at its own site; bus 1 shares bus 0's site
    station = np.array([True, True, True, True, True, True, False, True, True])
    sites = np.array([10, 10, 20, 21, 30, 31, 32, 11, 40])
    a = allocate(sales, territories, counties, "XA", lat, lon, kv, candidates, station=station, sites=sites)
    # substations per county: A 2 (sites 10, 11), B 2 (sites 20, 21), C 2 (30, 31; bus 6 is a junction). U1's
    # 1000 MWh over A and B by (2 + 1) : (2 + 1); U2's 300 over B, C and the unmatched "Nowhere" by 3 : 3 : 1
    assert a.report["county_weights"] == "OpenStreetMap substations per county (plus one)"
    mwh_b = 500 + 300 * 3 / 7
    mwh_c = 300 * 3 / 7
    assert a.report["unmapped_unmatched_county_mwh"] == pytest.approx(300 / 7)
    # bus 6 is not a substation: C goes to its buses 4 and 5, D (no substation of its own) to the nearest, bus 5
    np.testing.assert_allclose(a.weights[[0, 2, 4, 5]] * a.report["sales_mapped_mwh"],
                               [500, mwh_b, mwh_c / 2, mwh_c / 2 + 200])
    assert a.weights[6] == 0 and "in proportion to the OpenStreetMap substations" in a.method


def test_sales_follow_county_population_when_the_estimates_are_given(market, tmp_path):
    from chatlmp_markets.load.allocate import county_population

    sales, territories, counties, lat, lon, kv, candidates = market
    est = tmp_path / "co-est2030-alldata.csv"  # INVENTED: the Census layout, made-up people
    est.write_text("SUMLEV,REGION,DIVISION,STATE,COUNTY,STNAME,CTYNAME,POPESTIMATE2029,POPESTIMATE2030\n"
                   "040,1,1,90,000,Zed,Zed,999,999\n"
                   "050,1,1,90,001,Zed,Alpha County,10,900\n"
                   "050,1,1,90,002,Zed,Bravo County,10,100\n"
                   "050,1,1,90,003,Zed,Charlie County,10,0\n")
    pop = county_population(est)
    assert pop == {"90001": 900.0, "90002": 100.0}  # the county rows, the latest year, people > 0
    station = np.array([True] * 9)
    a = allocate(sales, territories, counties, "XA", lat, lon, kv, candidates, station=station, population=pop)
    assert a.report["county_weights"] == "Census county population estimates"
    # U1's 1000 MWh: Alpha 900, Bravo 100 by population; U2's 300 over Bravo (100 people), Charlie (no estimate: its
    # substations plus one, 2) and the unmatched "Nowhere" (1): 300 x 100/103 to Bravo
    assert a.weights[0] * a.report["sales_mapped_mwh"] == pytest.approx(900.0)
    assert "population" in a.method
    # each spread can be chosen, for the comparison tables
    kw = dict(station=station, population=pop)
    assert allocate(sales, territories, counties, "XA", lat, lon, kv, candidates, county_weights="even",
                    **kw).report["county_weights"] == "even"
    assert allocate(sales, territories, counties, "XA", lat, lon, kv, candidates, county_weights="substations",
                    **kw).report["county_weights"] == "OpenStreetMap substations per county (plus one)"
    with pytest.raises(ValueError, match="needs the Census"):
        allocate(sales, territories, counties, "XA", lat, lon, kv, candidates, county_weights="population")
    with pytest.raises(ValueError, match="county_weights"):
        allocate(sales, territories, counties, "XA", lat, lon, kv, candidates, county_weights="people")
    with pytest.raises(ValueError, match="county estimates"):
        bad = tmp_path / "bad.csv"
        bad.write_text("a,b\n1,2\n")
        county_population(bad)


def test_buses_take_load_by_branch_rating_and_at_most_40_percent_of_it():
    counties = pd.DataFrame({"geoid": ["1"], "state": "ZZ", "county": ["P"], "key": ["p"], "lat": [40.0],
                             "lon": [-80.0]})
    sales = pd.DataFrame({"utility_id": [1], "utility_name": "", "state": "ZZ", "ba": "XA",
                          "service_type": "Bundled", "sales_mwh": [100.0], "year": 2030})
    territories = pd.DataFrame({"utility_id": [1], "state": "ZZ", "county": ["P"]})
    lat, lon = np.full(3, 40.0), np.array([-80.0, -80.01, -80.5])
    kv = np.array([138.0, 138.0, 138.0])
    capacity = np.array([100.0, 300.0, 1000.0])
    by_rating = allocate(sales, territories, counties, "XA", lat, lon, kv, [0, 1, 2], capacity=capacity)
    np.testing.assert_allclose(by_rating.weights, [100 / 1400, 300 / 1400, 1000 / 1400])
    # 700 MW of demand: 50, 150 and 500 MW by rating; caps at 40% are 40, 120 and 400 MW; the 140 MW over goes to
    # the nearest bus with room, then the next, until all are full and the rest is spread by cap
    capped = allocate(sales, territories, counties, "XA", lat, lon, kv, [0, 1, 2], capacity=capacity, demand_mw=700.0)
    mw = capped.weights * 700.0
    assert capped.report["mw_spilled_to_neighbours"] == pytest.approx(140.0)
    assert mw.sum() == pytest.approx(700.0)
    np.testing.assert_allclose(mw, np.array([40.0, 120.0, 400.0]) * 700.0 / 560.0)  # all full: spread by cap
    light = allocate(sales, territories, counties, "XA", lat, lon, kv, [0, 1, 2], capacity=capacity,
                     demand_mw=140.0)  # 10, 30, 100 MW: under every cap, nothing moves
    assert light.report["mw_spilled_to_neighbours"] == 0.0
    assert "at most 40% of it" in capped.method


def test_stations_and_incident_capacity():
    from chatlmp_markets.load.allocate import incident_capacity, stations

    names = ["Alpha Substation 138", "Junction 12 138", "OSM 99 69", "Big Plant (tie) 345", "Unmapped station 3 138"]
    assert stations(names).tolist() == [True, False, True, False, True]
    np.testing.assert_allclose(incident_capacity(3, [0, 1], [1, 2], [100.0, 50.0]), [100, 150, 50])


def test_l1(market):
    a = Allocation(np.ones(1), "made up", {"sales_mapped_share": 0.9})
    ok = l1(1000.5, 1000.0, a)
    assert ok["pass"] is True and ok["ratio"] == pytest.approx(1.0005)
    assert ok["method"] == "made up" and ok["sales_mapped_share"] == 0.9 and ok["tolerance"] == 0.001
    assert l1(1010.0, 1000.0, a)["pass"] is False
    assert l1(1010.0, 1000.0, a, tolerance=0.02)["pass"] is True
    for demand in (0.0, None, float("nan")):
        none = l1(5.0, demand, a)
        assert none["ratio"] is None and none["pass"] is None


# ---- writing onto a case ---------------------------------------------------------------------------------------
@pytest.fixture
def case():
    v = [0, 0, 1, 0, 138, 1, 1.1, 0.9]
    bus = np.array([[1, 3, 10, 2, *v[:2], 1, *v[2:]], [2, 1, 20, 4, *v[:2], 1, *v[2:]],
                    [3, 1, 30, 6, *v[:2], 2, *v[2:]], [4, 1, 40, 8, *v[:2], 2, *v[2:]]], dtype=float)
    gen = np.array([[1, 50, 0, 10, -10, 1, 100, 1, 100, 0], [3, 60, 0, 10, -10, 1, 100, 1, 100, 0],
                    [4, 5, 0, 10, -10, 1, 100, 0, 100, 0]], dtype=float)
    branch = np.array([[f, t, 0.01, 0.1, 0, 100, 100, 100, 0, 0, 1, -360, 360] for f, t in ((1, 2), (2, 3), (3, 4))],
                      dtype=float)
    return Case(id="invented", name="invented", base_mva=100.0, bus=bus, gen=gen, branch=branch,
                area_names={1: "Alpha", 2: "Bravo"})


def test_apply_load(case):
    before = case.bus.copy()
    out, summary = apply_load(case, [0.25, 0.75, 0, 0], 200.0, [1])
    np.testing.assert_allclose(out.bus[:, PD], [50, 150, 30, 40])
    np.testing.assert_allclose(out.bus[:2, QD], np.array([50, 150]) * math.tan(math.acos(0.95)))
    np.testing.assert_array_equal(out.bus[2:, QD], [6, 8])
    np.testing.assert_array_equal(case.bus, before)
    assert "load" not in case.meta and out.meta["load"] == summary
    assert summary == {"areas": [1], "demand_mw": 200.0, "replaced_mw": 30.0, "power_factor": 0.95,
                       "buses_with_load": 2}
    by_label, _ = apply_load(case, [0, 0, 0.5, 0.5], 10.0, "Bravo", power_factor=1.0)
    np.testing.assert_allclose(by_label.bus[:, PD], [10, 20, 5, 5])
    np.testing.assert_allclose(by_label.bus[:, QD], [2, 4, 0, 0])


@pytest.mark.parametrize("weights", [[0.25, 0.70, 0, 0], [0.25, 0.70, 0.05, 0], [1.0, 0, 0], [1.5, -0.5, 0, 0]])
def test_apply_load_refuses_bad_weights(case, weights):
    with pytest.raises(ValueError):
        apply_load(case, weights, 100.0, [1])


def test_area_net_export(case):
    assert area_net_export(case, [50, 60, 5], [1]) == pytest.approx(50 - 30)
    assert area_net_export(case, [50, 60, 5], "Bravo") == pytest.approx(60 - 70)  # unit 3 is out of service
    assert area_net_export(case, None, [1, 2]) == pytest.approx(110 - 100)
