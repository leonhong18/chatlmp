"""Line ratings by FERC Form 1 owner, shared by every market: name matching between EIA-861 and Form 1, the county
owner rule, and rating a case.

# INVENTED: every utility, county, conductor and line in this file is made up; none is real data.
"""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest
from chatlmp.model.case import RATE_A, Case

from chatlmp_markets import form1 as F


def test_names_match_across_eia861_and_form1():
    assert F.name_key("Quillmoor Elec & Gas Co") == F.name_key("Quillmoor Electric and Gas Company")
    assert F.name_key("Vantry Power Company, d/b/a Vantry Energy") == F.name_key("Vantry Power Co")
    assert F.name_key("zellbrook north (pudl determined)") == "zellbrook north"
    owners = F.ferc_owners({1: "Alpha Elec & Pwr Co", 2: "Beta Cooperative", 3: "Gamma Light Co"},
                           ["ALPHA ELECTRIC AND POWER COMPANY", "Gamma Light Company, The", "Delta Transco LLC"])
    assert set(owners) == {1, 3}
    assert pd.Series(["ALPHA ELECTRIC AND POWER COMPANY"]).str.contains(owners[1], case=False, regex=True).all()


def test_the_county_owner_is_the_largest_seller_there_by_population():
    counties = pd.DataFrame({"geoid": ["1", "2"], "state": "ZZ", "county": ["P", "Q"], "key": ["p", "q"],
                             "lat": [40.0, 41.0], "lon": [-80.0, -80.0]})
    sales = pd.DataFrame({"utility_id": [1, 2], "utility_name": ["Alpha", "Beta"], "state": "ZZ", "ba": "XA",
                          "service_type": "Bundled", "sales_mwh": [1000.0, 300.0], "year": 2030})
    terr = pd.DataFrame({"utility_id": [1, 1, 2], "state": "ZZ", "county": ["P", "Q", "Q"]})
    top = F.county_owners(sales, terr, counties, population={"1": 900.0, "2": 100.0})
    # Alpha sells 900 in P and 100 in Q by population; Beta's 300 all in Q: Beta owns Q
    assert dict(zip(top["geoid"], top["utility_id"])) == {"1": 1, "2": 2}


def _table(path):
    rows = [  # INVENTED Form 1 rows: Alpha's 138 kV lines of twin 795 kcmil, and one 345 kV line with no bundle written
        dict(report_year=2024, utility_name_ferc1="ALPHA ELECTRIC AND POWER COMPANY", operating_voltage_kv=138.0,
             transmission_line_length_miles=40.0, num_transmission_circuits=1, conductor_size_and_material="2-795 ACSR"),
        dict(report_year=2024, utility_name_ferc1="ALPHA ELECTRIC AND POWER COMPANY", operating_voltage_kv=345.0,
             transmission_line_length_miles=10.0, num_transmission_circuits=1, conductor_size_and_material="795 ACSR"),
        dict(report_year=2012, utility_name_ferc1="Old Filer Co", operating_voltage_kv=138.0,
             transmission_line_length_miles=10.0, num_transmission_circuits=1, conductor_size_and_material="477 ACSR"),
    ]
    pd.DataFrame(rows).to_parquet(path)
    return path


def test_a_case_takes_its_county_owners_form1_ratings(tmp_path):
    pytest.importorskip("pyarrow")
    table = _table(tmp_path / F.TABLE)
    bus = np.array([[1, 3, 0, 0, 0, 0, 1, 1, 0, 138, 1, 1.1, 0.9], [2, 1, 50, 0, 0, 0, 1, 1, 0, 138, 1, 1.1, 0.9],
                    [3, 1, 50, 0, 0, 0, 2, 1, 0, 138, 1, 1.1, 0.9]], dtype=float)
    br = np.zeros((2, 13))
    br[0] = [1, 2, 0.01, 0.05, 0, 217, 217, 217, 0, 0, 1, -360, 360]  # in Alpha's county P
    br[1] = [2, 3, 0.01, 0.05, 0, 217, 217, 217, 0, 0, 1, -360, 360]  # its midpoint in Q: Beta files no Form 1
    gen = np.zeros((1, 21))
    gen[0, [0, 7, 8]] = [1, 1, 200]
    case = Case(id="invented", name="invented", base_mva=100.0, bus=bus, gen=gen, branch=br,
                bus_names=["A 138", "B 138", "C 138"], bus_lat=np.array([40.0, 40.1, 41.0]),
                bus_lon=np.array([-80.0, -80.0, -80.0]), geo=True, area_names={1: "PJM", 2: "MISO"},
                branch_kind=np.array(["line", "line"], dtype=object))
    counties = pd.DataFrame({"geoid": ["1", "2"], "state": "ZZ", "county": ["P", "Q"], "key": ["p", "q"],
                             "lat": [40.0, 41.0], "lon": [-80.0, -80.0]})
    sales = pd.DataFrame({"utility_id": [1, 2], "utility_name": ["Alpha Elec & Pwr Co", "Beta Cooperative"],
                          "state": "ZZ", "ba": "XA", "service_type": "Bundled", "sales_mwh": [1000.0, 3000.0],
                          "year": 2030})
    terr = pd.DataFrame({"utility_id": [1, 2], "state": "ZZ", "county": ["P", "Q"]})
    rated, rep = F.rate_case(case, table, sales, terr, counties)
    twin_795 = round(2 * F.ampacity(795.0) * np.sqrt(3) * 138.0 / 1000.0, 0)
    assert rated.branch[0, RATE_A] == pytest.approx(twin_795)  # Alpha's own 138 kV median
    assert rated.branch[1, RATE_A] == 217.0  # Beta files no Form 1: the line keeps its typical rating
    assert case.branch[0, RATE_A] == 217.0  # the input is not changed
    # a line's area is its from-bus's: both lines are PJM's, and only the 11 km one (of 111 km) is rated from Form 1
    assert rep["owners_with_ratings"] == 1 and rep["by_area"]["PJM"] == pytest.approx(rep["form1_km_share"])
    assert rep["form1_km_share"] == pytest.approx(11.1 / 111.2, abs=0.01) and "CC-BY-4.0" in rep["source"]


def _border_case() -> Case:
    """INVENTED: three buses near Alpha's county P: bus 1 in a US area ("PJM"), buses 2 and 3 across a border in an
    area EIA-930 does not report ("XCAN"). The nearest county centroid to every line is P's, a US county."""
    bus = np.array([[1, 3, 0, 0, 0, 0, 1, 1, 0, 138, 1, 1.1, 0.9], [2, 1, 50, 0, 0, 0, 2, 1, 0, 138, 1, 1.1, 0.9],
                    [3, 1, 50, 0, 0, 0, 2, 1, 0, 138, 1, 1.1, 0.9], [4, 1, 50, 0, 0, 0, 1, 1, 0, 138, 1, 1.1, 0.9]],
                   dtype=float)
    br = np.zeros((3, 13))
    br[0] = [1, 4, 0.01, 0.05, 0, 217, 217, 217, 0, 0, 1, -360, 360]  # inside PJM
    br[1] = [1, 2, 0.01, 0.05, 0, 217, 217, 217, 0, 0, 1, -360, 360]  # the tie across the border
    br[2] = [2, 3, 0.01, 0.05, 0, 217, 217, 217, 0, 0, 1, -360, 360]  # inside XCAN
    gen = np.zeros((1, 21))
    gen[0, [0, 7, 8]] = [1, 1, 200]
    return Case(id="invented-border", name="invented", base_mva=100.0, bus=bus, gen=gen, branch=br,
                bus_names=["A 138", "B 138", "C 138", "D 138"], bus_lat=np.array([40.0, 40.05, 40.1, 40.02]),
                bus_lon=np.array([-80.0, -80.0, -80.0, -80.02]), geo=True, area_names={1: "PJM", 2: "XCAN"},
                branch_kind=np.array(["line", "line", "line"], dtype=object))


def test_lines_outside_the_us_areas_never_take_a_form1_rating(tmp_path):
    """The nearest US county is found however far a line is from it, so a line across the border would take a US
    utility's rating: only lines with both ends in the areas given (EIA-930's, which are US ones) are rated, every
    other one keeps the case's own rating, and the method says exactly that."""
    pytest.importorskip("pyarrow")
    table = _table(tmp_path / F.TABLE)
    counties = pd.DataFrame({"geoid": ["1"], "state": "ZZ", "county": ["P"], "key": ["p"], "lat": [40.0],
                             "lon": [-80.0]})
    sales = pd.DataFrame({"utility_id": [1], "utility_name": ["Alpha Elec & Pwr Co"], "state": "ZZ", "ba": "XA",
                          "service_type": "Bundled", "sales_mwh": [1000.0], "year": 2030})
    terr = pd.DataFrame({"utility_id": [1], "state": "ZZ", "county": ["P"]})
    case = _border_case()
    twin_795 = round(2 * F.ampacity(795.0) * np.sqrt(3) * 138.0 / 1000.0, 0)
    everywhere, _ = F.rate_case(case, table, sales, terr, counties)  # no areas given: every line, as before
    assert list(everywhere.branch[:, RATE_A]) == [twin_795] * 3
    rated, rep = F.rate_case(case, table, sales, terr, counties, us_areas={"PJM"})
    assert rated.branch[0, RATE_A] == pytest.approx(twin_795)  # inside PJM: its county owner's Form 1 rating
    assert list(rated.branch[1:, RATE_A]) == [217.0, 217.0]  # the tie and the line across the border keep theirs
    assert rep["by_area"]["XCAN"] == 0.0 and rep["outside_us_areas"] == ["XCAN"]
    assert rep["outside_us_areas_km_share"] == pytest.approx(1 - rep["form1_km_share"], abs=1e-3)
    assert "both ends in an area EIA-930 reports as a balancing authority" in rep["method"]
    assert "keeps the case's own rating" in rep["method"] and "nearest the line's midpoint" in rep["method"]
    assert "since 2020" in rep["method"] and "evenly over its counties" in rep["method"]
