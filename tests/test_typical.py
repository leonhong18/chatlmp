"""The typical parameters the Build tool proposes for an added line, transformer or unit (model/typical.py): computed
from conductor geometry, close to a public case's own lines, replaced class by class by a case's own table, and carried
by the network payload."""
import numpy as np
import pytest
from fastapi.testclient import TestClient

from chatlmp.api.app import app
from chatlmp.model import costs, typical
from chatlmp.model.case import BR_B, BR_X, RATE_A


def test_every_class_has_a_line_and_the_values_rise_and_fall_as_physics_says():
    rows = typical.public_table()["lines"]
    kv = [r["kv"] for r in rows]
    assert kv == sorted(kv) and {69.0, 115.0, 138.0, 230.0, 345.0, 500.0, 765.0} <= set(kv)
    for r in rows:
        assert 0 < r["r"] < 0.2 and 0.3 < r["x"] < 0.5 and 3 < r["b"] < 5.5 and r["rate"] > 0 and r["label"] and r["source"]
    # bundles lower the reactance, raise the charging and the rating
    by = {r["kv"]: r for r in rows}
    assert by[345.0]["x"] < by[230.0]["x"] and by[345.0]["b"] > by[230.0]["b"] and by[765.0]["rate"] > by[500.0]["rate"] > by[345.0]["rate"]


def test_a_bundle_of_one_is_the_conductor_and_two_is_the_root_of_radius_times_spacing():
    assert typical._bundle(0.012, 1, 0.457) == 0.012
    assert typical._bundle(0.012, 2, 0.457) == pytest.approx((0.012 * 0.457) ** 0.5)
    assert typical._bundle(0.012, 4, 0.457) == pytest.approx(1.0905 * (0.012 * 0.457 ** 3) ** 0.25, rel=1e-4)


@pytest.mark.cases("texas2k")
def test_the_345_and_115_kv_lines_match_texas2k_own():
    """ACTIVSg2000 (the public Texas2k case) gives its lines typical per-length values: the table's x and b are within
    10% of its medians per km of straight-line distance, and its 345 kV rating within 15% (Texas2k rates its 345 kV
    lines 1,207 or 1,327 MVA)."""
    from chatlmp.session import Session

    c = Session("texas2k").case
    kv, f, t = c.branch_kv(), c.f, c.t
    lat, lon = np.radians(c.bus_lat), np.radians(c.bus_lon)
    a = np.sin((lat[t] - lat[f]) / 2) ** 2 + np.cos(lat[f]) * np.cos(lat[t]) * np.sin((lon[t] - lon[f]) / 2) ** 2
    km = 2 * 6371.0 * np.arcsin(np.sqrt(a))
    line = np.array([k == "line" for k in c.branch_kind])
    by = {r["kv"]: r for r in typical.public_table()["lines"]}
    for v in (345.0, 115.0):
        m = line & (kv == v) & (km > 5)
        zb = v * v / 100.0
        x = np.median(c.branch[m, BR_X] * zb / km[m])
        b = np.median(c.branch[m, BR_B] / zb / km[m] * 1e6)
        assert by[v]["x"] == pytest.approx(x, rel=0.1) and by[v]["b"] == pytest.approx(b, rel=0.1), (v, x, b)
    rate = np.median(c.branch[line & (kv == 345.0), RATE_A])
    assert by[345.0]["rate"] == pytest.approx(rate, rel=0.15)


def test_a_case_table_replaces_the_public_rows_it_covers_and_names_its_source():
    own = {"source": "the case's own conductors",
           "lines": [{"kv": 138.0, "r": 0.07, "x": 0.46, "b": 3.6, "rate": 350.0, "label": "795-1590 ACSR"}],
           "transformers": [{"hv": 345.0, "lv": 138.0, "mva": 600.0, "x": 0.12, "xr": 30.0, "label": "600 MVA"}]}
    t = typical.table({"line_params": own})
    by = {r["kv"]: r for r in t["lines"]}
    assert t["source"] == own["source"] and by[138.0]["rate"] == 350.0 and by[138.0]["source"] == own["source"]
    assert by[345.0]["source"] == typical.SOURCE and len(t["lines"]) == len(typical.LINES)
    banks = [r for r in t["transformers"] if (r["hv"], r["lv"]) == (345.0, 138.0)]
    assert len(banks) == 1 and banks[0]["source"] == own["source"]


def test_the_fuel_table_is_the_one_the_costs_use():
    f = typical.fuel_costs()
    assert f["cost"]["nuclear"] == costs.studio_base_cost("nuclear", 1000)
    g = f["gas"]
    for mw in (50.0, 500.0):
        assert g["floor"] + g["premium"] * np.exp(-mw / g["scale_mw"]) == pytest.approx(costs.studio_base_cost("gas", mw), abs=1e-12)
    assert abs(costs.studio_marginal_cost("gas", 500, "1:2") - costs.studio_base_cost("gas", 500)) <= f["jitter"]


@pytest.mark.cases("ieee118")
def test_the_network_payload_carries_the_table():
    client = TestClient(app, base_url="http://127.0.0.1")
    net = client.post("/api/sessions", json={"case": "ieee118", "mode": "dc"}).json()["network"]
    assert net["typical"]["lines"] == typical.public_table()["lines"] and net["typical"]["fuel"]["source"]
