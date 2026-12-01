"""The region builder's network and keys follow the OpenStreetMap ids, never the order a source returned its rows in.

A merged yard was keyed on the osm_id of its first row, and junction and tap nodes on row positions, and neither
extract path orders its rows (a GeoPackage's R-tree join returns them in its own order, unrelated to osm_id), so a
re-extract of the same data could relabel stations and junctions and move branches. Every table is now taken in
osm_id order, a yard is keyed on its smallest osm_id, and a junction on its way's osm_id and end.
"""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest
import shapely
from pyproj import Transformer
from shapely.geometry import LineString, box

from chatlmp.osm_region import Extract, RegionConfig, TypicalParameters, build_network, extract
from chatlmp.osm_region import source as SRC

from fixtures.osm_region import make_fixture as FX  # noqa: E402

CRS = 5070
TO_M = Transformer.from_crs(4326, CRS, always_xy=True)
TO_LL = Transformer.from_crs(CRS, 4326, always_xy=True)
OX, OY = TO_M.transform(-90.0, 40.0)


def xy(x_km, y_km):
    return OX + x_km * 1000.0, OY + y_km * 1000.0


def way(i, pts, v="138000") -> dict:
    return dict(osm_id=i, type="line", line=None, voltage=v, frequency=None, circuits=None, cables=None, wires=None,
                operator=None, name=None, ref=None, location=None,
                wkb=shapely.to_wkb(LineString([xy(*p) for p in pts])).hex())


def yard(i, x, y, v="138000", name=None, r=0.05) -> dict:
    a, b = xy(x, y)
    return dict(osm_id=i, name=name, voltage=v, substation=None, operator=None, ref=None,
                wkb=shapely.to_wkb(box(a - r * 1000, b - r * 1000, a + r * 1000, b + r * 1000)).hex())


def cfg() -> RegionConfig:
    west, south = TO_LL.transform(*xy(-500, -500))
    east, north = TO_LL.transform(*xy(500, 500))
    return RegionConfig(name="t", polygon=box(west, south, east, north), crs=CRS,
                        params=TypicalParameters((345.0, 138.0, 69.0)))


def build(lines, subs, region=None):
    L = pd.DataFrame(lines, columns=[*way(0, [(0, 0), (1, 0)]).keys()])
    S = pd.DataFrame(subs, columns=[*yard(0, 0, 0).keys()])
    P = pd.DataFrame([], columns=["osm_id", "name", "source", "output", "operator", "wkb"])
    return build_network(Extract(lines=L, substations=S, plants=P), region or cfg(), log=lambda *a, **k: None)


def shape(net) -> tuple:
    """The network as keys and numbers: buses, branches (by their end keys) and stations."""
    B, R = net.buses, net.branches
    nodes = B.node.tolist()
    buses = sorted((n, round(float(kv), 3), round(float(x), 1), round(float(y), 1))
                   for n, kv, x, y in zip(B.node, B.kv, B.x, B.y))
    branches = sorted((tuple(sorted((nodes[f], nodes[t]))), round(float(kv), 3), round(float(km), 3), str(k))
                      for f, t, kv, km, k in zip(R.f, R.t, R.kv, R.km, R.kind))
    stations = sorted((k, tuple(sorted(ids))) for k, ids in zip(net.stations.key, net.stations.osm_ids))
    return buses, branches, stations


@pytest.fixture(scope="module")
def synthetic(tmp_path_factory):
    gpkg = FX.write(tmp_path_factory.mktemp("osm") / "synthetic.gpkg")
    region = RegionConfig(name="synthetic", polygon=box(*FX.polygon_bbox()))
    return extract(SRC.GeoPackageSource(gpkg), region, log=lambda *a, **k: None), region


@pytest.mark.parametrize("order", ["reversed", "shuffled"])
def test_the_synthetic_region_does_not_depend_on_row_order(synthetic, order):
    ext, region = synthetic
    rng = np.random.default_rng(7)

    def reorder(df):
        if df is None or not len(df):
            return df
        idx = np.arange(len(df))[::-1] if order == "reversed" else rng.permutation(len(df))
        return df.iloc[idx].reset_index(drop=True)

    again = Extract(*(reorder(getattr(ext, t)) for t in ("lines", "substations", "plants", "generators")))
    log = lambda *a, **k: None  # noqa: E731
    assert shape(build_network(again, region, log=log)) == shape(build_network(ext, region, log=log))


def test_a_merged_yard_is_keyed_on_its_smallest_osm_id():
    lines = [way(1, [(0, 0), (20, 0)]), way(2, [(20, 0.08), (40, 0)])]
    subs = [yard(10, 0, 0), yard(12, 20, 0.08), yard(11, 20, 0), yard(13, 40, 0)]  # 11 and 12 touch: one yard
    for rows in (subs, subs[::-1]):
        net = build(lines, rows)
        merged = net.stations[[len(ids) > 1 for ids in net.stations.osm_ids]]
        assert merged.key.tolist() == ["S11"], net.stations[["key", "osm_ids"]]
        assert "S11" in set(net.buses.node) and "S12" not in set(net.buses.node)


def test_a_thousands_comma_in_an_output_tag_is_not_a_decimal_point():
    """`plant:output:electricity=1,200 MW` read as 1.2 MW (the comma taken for a decimal point), and the placeholder
    load (a share of placed capacity) shrank with it. A comma before exactly three digits groups thousands; any other
    comma is a decimal comma."""
    assert SRC.output_mw("1,200 MW") == 1200.0
    assert SRC.output_mw("12,500 kW") == pytest.approx(12.5)
    assert SRC.output_mw("1,250,000 W") == pytest.approx(1.25)
    assert SRC.output_mw("1,200.5 MW") == pytest.approx(1200.5)
    assert SRC.output_mw("1,5 MW") == pytest.approx(1.5)  # a decimal comma, as before
    assert SRC.output_mw("0,500 MW") == pytest.approx(0.5)  # a leading 0 never starts a thousands group
    assert SRC.output_mw("12,25") == pytest.approx(12.25)
    assert SRC.output_mw("1200 MW") == 1200.0 and SRC.output_mw("1.2 GW") == 1200.0


def test_output_tags_that_do_not_read_are_counted():
    from chatlmp.osm_region.case import _units

    pts = [shapely.to_wkb(shapely.Point(xy(k, 0))).hex() for k in range(4)]
    plants = pd.DataFrame({"osm_id": [1, 2, 3, 4], "name": ["a", "b", "c", "d"], "source": ["gas"] * 4,
                           "output": ["1,200 MW", "big", "yes", None], "output_mw": [None] * 4, "operator": [None] * 4,
                           "wkb": pts})
    units, rep = _units(Extract(lines=None, substations=None, plants=plants, generators=None))
    assert units.mw.tolist() == [1200.0]
    assert rep["plants_with_output"] == 1 and rep["outputs_unread"] == 1  # 'big'; 'yes' states no number


def test_a_junction_keeps_its_key_when_the_extract_gains_a_way():
    """Three ways meeting away from any yard: a junction node. A new way elsewhere, with a smaller osm_id (so it sorts
    first and shifts every row position), must not relabel it."""
    lines = [way(21, [(0, 0), (10, 0)]), way(22, [(10, 0), (20, 0)]), way(23, [(10, 0), (10, 10)])]
    subs = [yard(30, 0, 0), yard(31, 20, 0), yard(32, 10, 10)]
    before = build(lines, subs)
    after = build([way(5, [(100, 100), (110, 100)]), *lines], [*subs, yard(33, 100, 100), yard(34, 110, 100)])
    junctions = lambda net: sorted(n for n in set(net.buses.node) if n[0] not in "SG")  # noqa: E731
    assert junctions(before) and junctions(after) == junctions(before)
