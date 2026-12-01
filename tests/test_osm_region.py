"""The public OpenStreetMap region builder: the read-only sources, each cleaning rule and collapse on small hand-built
frames, the synthetic GeoPackage end to end (`tests/fixtures/osm_region/make_fixture.py`), and that the module stays
public (nothing private imported or named)."""
from __future__ import annotations

import ast
import hashlib
import json
import re
import sqlite3
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import shapely
from pyproj import Transformer
from shapely.geometry import LineString, Point, box

from chatlmp.model import typical as T
from chatlmp.model.case import BASE_KV
from chatlmp.osm_region import (AreaRow, AreaTable, Extract, Hooks, RegionConfig, TypicalParameters, build_network, dc_check,
                                extract, load_config, operator_cut, outside_polygon_cut, seam_cut, summary, ties, to_case,
                                voltage_cut, write_case)
from chatlmp.osm_region import network as N
from chatlmp.osm_region import region as RG
from chatlmp.osm_region import source as SRC
from chatlmp.osm_region.__main__ import build as cli_build

from fixtures.osm_region import make_fixture as FX  # noqa: E402

FIXTURE_XML = Path(__file__).parent / "fixtures" / "osm_region" / "synthetic.osm"
CRS = 5070
TO_M = Transformer.from_crs(4326, CRS, always_xy=True)
TO_LL = Transformer.from_crs(CRS, 4326, always_xy=True)
OX, OY = TO_M.transform(-90.0, 40.0)


def xy(x_km: float, y_km: float) -> tuple[float, float]:
    return OX + x_km * 1000.0, OY + y_km * 1000.0


def _hex(g) -> str:
    return shapely.to_wkb(g).hex()


def way(i, pts, v="138000", kind="line", **tags) -> dict:
    row = dict(osm_id=i, type=kind, line=None, voltage=v, frequency=None, circuits=None, cables=None, wires=None, operator=None,
               name=None, ref=None, location=None)
    row.update(tags)
    row["wkb"] = _hex(LineString([xy(*p) for p in pts]))
    return row


def yard(i, x, y, v="138000", name=None, r=0.05, **tags) -> dict:
    (a, b) = xy(x, y)
    row = dict(osm_id=i, name=name, voltage=v, substation=None, operator=None, ref=None)
    row.update(tags)
    row["wkb"] = _hex(box(a - r * 1000, b - r * 1000, a + r * 1000, b + r * 1000))
    return row


def plant(i, x, y, name="Plant") -> dict:
    return dict(osm_id=i, name=name, source=None, output=None, operator=None, wkb=_hex(Point(xy(x, y))))


def frames(lines, subs, plants=()) -> Extract:
    L = pd.DataFrame(lines, columns=[*way(0, [(0, 0), (1, 0)]).keys()])
    S = pd.DataFrame(subs, columns=[*yard(0, 0, 0).keys()])
    P = pd.DataFrame(list(plants), columns=[*plant(0, 0, 0).keys()])
    return Extract(lines=L, substations=S, plants=P)


def cfg(**kw) -> RegionConfig:
    west, south = TO_LL.transform(*xy(-500, -500))
    east, north = TO_LL.transform(*xy(500, 500))
    kw.setdefault("polygon", box(west, south, east, north))
    kw.setdefault("crs", CRS)
    kw.setdefault("params", TypicalParameters((345.0, 138.0, 69.0)))
    return RegionConfig(name="t", **kw)


def net_of(lines, subs, plants=(), hooks=None, **kw):
    return build_network(frames(lines, subs, plants), cfg(**kw), hooks=hooks, log=lambda *a, **k: None)


def key(i) -> str:
    return f"S{i}"


# ---- the source --------------------------------------------------------------------------------------------------------

@pytest.fixture(scope="module")
def gpkg(tmp_path_factory) -> Path:
    return FX.write(tmp_path_factory.mktemp("osm") / "synthetic.gpkg")


@pytest.fixture(scope="module")
def region() -> RegionConfig:
    return RegionConfig(name="synthetic", polygon=box(*FX.polygon_bbox()))


@pytest.fixture(scope="module")
def built(gpkg, region):
    ext = extract(SRC.GeoPackageSource(gpkg), region, log=lambda *a, **k: None)
    return ext, build_network(ext, region, log=lambda *a, **k: None)


def test_geopackage_reads_the_layers_and_filters_what_is_not_built(built):
    ext, _ = built
    ids = set(ext.lines.osm_id)
    assert 16 not in ids, "a way under construction is not read"
    assert 19 not in ids, "a minor_line is not a transmission line"
    assert {1, 13, 14, 17} <= ids
    assert set(ext.lines[ext.lines.osm_id == 17].type) == {"cable"}
    assert 114 not in set(ext.substations.osm_id), "a yard under construction is not read"
    assert 120 in set(ext.substations.osm_id), "the point layer is read too"
    assert set(ext.plants.osm_id) == {200, 201, 202}
    assert 301 not in set(ext.generators.osm_id), "units below the size threshold stay out"
    for f in (ext.lines, ext.substations, ext.plants):
        assert re.fullmatch(r"[0-9a-f]+", f["wkb"].iat[0])
    # projected to the config's metric CRS: Alpha--Bravo is 20 km
    g = shapely.from_wkb(bytes.fromhex(ext.lines[ext.lines.osm_id == 1].wkb.iat[0]))
    assert g.length == pytest.approx(20_000.0, rel=0.02)


def test_geopackage_is_opened_read_only_and_changes_nothing(gpkg, region, tmp_path):
    before = hashlib.sha256(gpkg.read_bytes()).hexdigest()
    src = SRC.GeoPackageSource(gpkg)
    extract(src, region, log=lambda *a, **k: None)
    with pytest.raises(sqlite3.OperationalError):
        src.con.execute("CREATE TABLE t (a)")
    assert hashlib.sha256(gpkg.read_bytes()).hexdigest() == before
    assert not list(gpkg.parent.glob(f"{gpkg.name}-*")), "no journal or WAL file beside the source"


def test_only_select_statements_can_run():
    con = sqlite3.connect(":memory:")
    assert SRC._select(con, "  SELECT 1").fetchone() == (1,)
    assert SRC._select(con, "select 1").fetchone() == (1,)
    for sql in ("INSERT INTO t VALUES (1)", "DROP TABLE x", "PRAGMA journal_mode=DELETE", "CREATE TABLE y (a)"):
        with pytest.raises(ValueError):
            SRC._select(con, sql)


def test_a_geometry_column_with_an_unusable_name_is_refused(tmp_path):
    bad = tmp_path / "bad.gpkg"
    con = sqlite3.connect(bad)
    con.executescript("""CREATE TABLE gpkg_geometry_columns (table_name TEXT, column_name TEXT, srs_id INTEGER);
        INSERT INTO gpkg_geometry_columns VALUES ('power_plant', 'geom" FROM x; --', 4326);
        CREATE TABLE power_plant (fid INTEGER PRIMARY KEY, osm_id INTEGER);""")
    con.close()
    with pytest.raises(ValueError, match="geometry column"):
        SRC.GeoPackageSource(bad).read("plants", (0.0, 0.0, 1.0, 1.0))


def test_no_write_statement_appears_in_the_source_reader():
    text = (Path(SRC.__file__)).read_text()
    assert not re.search(r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|CREATE)\b\s+(INTO|TABLE|FROM|INDEX)", text)


def test_snapshot_is_reused_until_refreshed(gpkg, region, tmp_path):
    src = SRC.GeoPackageSource(gpkg)
    first = extract(src, region, out=tmp_path, log=lambda *a, **k: None)

    class Unreadable:
        def read(self, *a):
            raise AssertionError("the source was read again")

    again = extract(Unreadable(), region, out=tmp_path, log=lambda *a, **k: None)
    assert list(again.lines.osm_id) == list(first.lines.osm_id)
    (tmp_path / "extract" / SRC.COMPLETE).unlink()
    with pytest.raises(AssertionError):
        extract(Unreadable(), region, out=tmp_path, log=lambda *a, **k: None)


def test_osm_extract_reads_the_same_tables(tmp_path):
    pytest.importorskip("pyogrio")
    region = RegionConfig(name="x", polygon=box(-90.2, 39.9, -89.6, 40.1))
    ext = extract(SRC.OsmFileSource(FIXTURE_XML), region, log=lambda *a, **k: None)
    assert list(ext.lines.osm_id) == [100, 101], "the way under construction stays out, the rest are read"
    assert ext.lines.set_index("osm_id").at[100, "circuits"] == "2"
    assert ext.lines.set_index("osm_id").at[100, "name"] == "West - East"
    assert ext.lines.set_index("osm_id").at[101, "frequency"] == "25"
    assert ext.substations.osm_id.tolist() == [20, 103], "a closed way counts as a polygon yard, a node as a point"
    g = shapely.from_wkb(bytes.fromhex(ext.substations.set_index("osm_id").at[103, "wkb"]))
    assert g.geom_type == "Polygon"
    assert ext.generators.output_mw.tolist() == ["12.0"]


def test_output_tag_parsing():
    assert SRC.output_mw("1.5 MW") == 1.5
    assert SRC.output_mw("800 kW") == pytest.approx(0.8)
    assert SRC.output_mw("2 GW") == 2000.0
    assert SRC.output_mw("40") == 40.0
    assert SRC.output_mw("yes") is None
    assert SRC.output_mw(None) is None


# ---- typical parameters ---------------------------------------------------------------------------------------------

def test_typical_parameters_are_the_public_table():
    P = TypicalParameters()
    table = {r["kv"]: r for r in T.public_table()["lines"]}
    for kv, row in table.items():
        t = P.line_type(kv, None)
        assert (t.r, t.x, t.b, t.mva) == (row["r"], row["x"], row["b"], row["rate"])
    r, x, b = P.line_pu(345.0, 100.0, P.line_type(345.0, None))
    zb = 345.0 ** 2 / 100.0
    assert r == pytest.approx(table[345.0]["r"] * 100 / zb)
    assert b == pytest.approx(table[345.0]["b"] * 1e-6 * 100 * zb)
    assert P.line_type(138.0, None, cable=True).label == "XLPE cable"
    mva, r_pu, x_pu = P.xfmr_pu(345.0, 138.0)
    assert mva == 600.0 and x_pu == pytest.approx(0.12 * 100 / 600)
    assert r_pu == pytest.approx(x_pu / 30)
    assert P.xfmr_pu(765.0, 138.0)[0] == 1500.0, "a pair the table lacks borrows the same high side's nearest row"


def test_voltage_classes():
    P = TypicalParameters((345.0, 138.0, 69.0))
    assert P.kv_class(345000) == 345.0 and P.kv_class(132000) == 138.0
    assert P.kv_class(46000) is None, "more than 12% from every class"
    with pytest.raises(ValueError):
        TypicalParameters((345.0, 330.0))


def test_tag_parsing():
    assert N.parse_volts("345000;138000") == [345000.0, 138000.0]
    assert N.parse_volts("yes;12") == []
    assert N.circuits_per_voltage("3", None, 2) == [2, 1]
    assert N.circuits_per_voltage(None, "6", 1) == [2]
    assert N.circuits_per_voltage(None, None, 2) == [1, 1]
    assert N.wires_per_voltage("double;single", 2) == ["double", "single"]
    assert N.wires_per_voltage("double", 2) == ["double", "double"]
    assert N.name_stem("Alpha 345/138 kV Substation (North)") == "ALPHA"


# ---- cleaning rules --------------------------------------------------------------------------------------------------

def test_a_tap_splits_the_way_it_lands_on():
    lines = [way(1, [(0, 0), (20, 0)]), way(2, [(10, 0), (10, 10)])]
    subs = [yard(10, 0, 0), yard(11, 20, 0), yard(12, 10, 10)]
    net = net_of(lines, subs)
    assert net.report["taps"] == 1
    assert len(net.branches) == 3
    assert sum(net.buses.kind == "junction") == 1
    assert net.branches.km.sum() == pytest.approx(30.0, abs=0.1)


def test_dangling_chains_are_pruned():
    lines = [way(1, [(0, 0), (20, 0)]), way(2, [(20, 0), (20, 30)]), way(3, [(20, 30), (20, 55)])]
    subs = [yard(10, 0, 0), yard(11, 20, 0)]
    net = net_of(lines, subs)
    assert len(net.branches) == 1
    assert net.report["dangling_edges_pruned"] == 2


def test_islands_are_dropped_and_seeds_choose_which_to_keep():
    lines = [way(1, [(0, 0), (20, 0)]), way(2, [(20, 0), (40, 0)]), way(3, [(100, 100), (110, 100)])]
    subs = [yard(10, 0, 0), yard(11, 20, 0), yard(12, 40, 0), yard(13, 100, 100), yard(14, 110, 100)]
    net = net_of(lines, subs)
    assert len(net.branches) == 2 and net.report["dropped_islands"] == 1
    assert {key(10), key(11), key(12)} == set(net.buses.node)
    seeded = net_of(lines, subs, seeds=[TO_LL.transform(*xy(100, 100))])
    assert set(seeded.buses.node) == {key(13), key(14)}


def test_non_60hz_and_dc_are_excluded():
    lines = [way(1, [(0, 0), (20, 0)]), way(2, [(0, 0), (-10, 0)], frequency="25"), way(3, [(0, 0), (0, -10)], "400000", frequency="0"),
             way(4, [(20, 0), (20, 10)], frequency="50"), way(5, [(20, 0), (30, 0)], name="West HVDC link"),
             way(6, [(20, 0), (20, -10)], frequency="60")]
    subs = [yard(10, 0, 0), yard(11, 20, 0), yard(12, -10, 0), yard(13, 0, -10), yard(14, 20, 10), yard(15, 30, 0), yard(16, 20, -10)]
    net = net_of(lines, subs)
    assert net.report["cut"]["non_60hz_or_dc"] == 4
    assert net.report["ways_considered"] == 6
    assert len(net.branches) == 2, "ways 1 and 6 remain (the 60 Hz tag counts as 60 Hz)"


def test_non_60hz_yards_are_not_snapped_to():
    lines = [way(1, [(0, 0), (20, 0)])]
    subs = [yard(10, 0, 0), yard(11, 20, 0), yard(12, 20.01, 0, frequency="25", name="Traction")]
    # a yard of another frequency, on top of 11: it must not join the network
    S = pd.DataFrame(subs).assign(frequency=[None, None, "25"])
    ext = Extract(lines=pd.DataFrame(lines), substations=S, plants=pd.DataFrame(columns=["osm_id", "name", "wkb"]))
    net = build_network(ext, cfg(), log=lambda *a, **k: None)
    assert net.report["stations_after_yard_merge"] == 2


def test_operator_voltage_and_polygon_cuts_count_in_order():
    lines = [way(1, [(0, 0), (20, 0)]), way(2, [(0, 0), (0, 10)], operator="Other Grid Inc"), way(3, [(0, 0), (-10, 0)], "230000"),
             way(4, [(0, 0), (0, -10)], "500000", operator="Other Grid Inc"), way(5, [(20, 0), (20, 400)])]
    subs = [yard(10, 0, 0), yard(11, 20, 0), yard(12, 20, 400)]
    west, south = TO_LL.transform(*xy(-50, -50))
    east, north = TO_LL.transform(*xy(50, 50))
    poly = box(west, south, east, north)
    c = RegionConfig(name="t", polygon=poly, crs=CRS, params=TypicalParameters((500.0, 345.0, 230.0, 138.0, 69.0)))
    cuts = [operator_cut("other grid", "op"), voltage_cut((500, 230), "kv"), outside_polygon_cut(c.polygon_m(), "out")]
    c.cuts = cuts
    net = build_network(frames(lines, subs), c, log=lambda *a, **k: None)
    assert net.report["cut"] == {"op": 2, "kv": 1, "out": 1}, "the 500 kV way is counted once, under the first rule"
    assert len(net.branches) == 1


def test_a_seam_cut_keeps_the_high_voltage_and_listed_operators():
    fp = box(*xy(-5, -5), *xy(50, 5))
    lines = [way(1, [(0, 0), (20, 0)]), way(2, [(100, 0), (120, 0)], "345000"), way(3, [(100, 10), (120, 10)]),
             way(4, [(100, 20), (120, 20)], operator="Border Coop")]
    subs = [yard(10, 0, 0), yard(11, 20, 0)]
    c = cfg(params=TypicalParameters((345.0, 138.0, 69.0)))
    c.cuts = [seam_cut("seam", fp, below_kv=300.0, keep_operators="border")]
    net = build_network(frames(lines, subs), c, log=lambda *a, **k: None)
    assert net.report["cut"]["seam"] == 1, "only the untagged 138 kV way outside the polygon goes"


def test_a_converter_yard_and_its_neighbours_are_not_snapped_to():
    lines = [way(1, [(0, 0), (20, 0)]), way(2, [(20, 0), (22, 1)]), way(3, [(0, 0), (-1, 1)])]
    subs = [yard(10, 0, 0), yard(11, 20, 0), yard(12, 25, 1, "138000", "Back to Back Converter", substation="converter"), yard(13, 22, 1),
            yard(14, -1, 1, name="Beside")]
    net = net_of(lines, subs)
    assert net.report["stations_excluded_near_converters"] == 2, "the converter and the yard 3 km from it"
    assert key(13) not in set(net.buses.node), "the trace does not cross the DC tie"
    assert key(14) in set(net.buses.node), "a yard away from any converter stays"
    assert net.report["converters"] == ["Back to Back Converter"]
    kept = net_of(lines, subs, converter_keep_osm_ids=frozenset({13}))
    assert key(13) in set(kept.buses.node) and kept.report["converter_zone_kept"] == ["(unnamed)"]


@pytest.mark.parametrize("dtype", ["str", "string"])
def test_an_untagged_way_ending_in_a_converter_zone_reads_as_no_operator(dtype):
    """A missing tag read with a pandas string dtype is NaN (or NA), not None: the converter-zone test must take it for
    no operator, not crash on it (`... or ""` keeps a NaN)."""
    lines = [way(1, [(0, 0), (20, 0)]), way(2, [(40, 0), (24, 1.5)]), way(3, [(60, 0), (25.5, 2)], operator="Border Coop")]
    subs = [yard(10, 0, 0), yard(11, 20, 0), yard(12, 25, 1, "138000", "Back to Back Converter", substation="converter")]
    ext = frames(lines, subs)
    ext = Extract(lines=ext.lines.astype({c: dtype for c in ("operator", "name", "ref", "line", "location")}),
                  substations=ext.substations, plants=ext.plants)
    net = build_network(ext, cfg(converter_zone_operators=re.compile("border", re.I)), log=lambda *a, **k: None)
    outcomes = {e["way"]: e.get("outcome") for e in net.report["far_snap"]["ends"]}
    assert outcomes.get(2) == RG.LABELS["converter_zone"], "an untagged way's end is held by the zone"
    assert outcomes.get(3) != RG.LABELS["converter_zone"], "a listed operator's way is not held by the zone"


def test_yards_merge_when_touching_or_sharing_a_name():
    lines = [way(1, [(0, 0), (20, 0)]), way(2, [(20, 0.2), (40, 0)])]
    subs = [yard(10, 0, 0), yard(11, 20, 0), yard(12, 20, 0.2, name="Bravo East"), yard(13, 40, 0)]
    net = net_of(lines, subs)
    assert net.report["stations_after_yard_merge"] == 3
    assert len(net.branches) == 2
    far = [yard(10, 0, 0), yard(11, 20, 0, name="Bravo"), yard(12, 20.5, 0, name="Bravo Substation"), yard(13, 40, 0), yard(14, 20.5, 0.5, name="Other")]
    merged = net_of([way(1, [(0, 0), (20, 0)]), way(2, [(20.5, 0), (40, 0)])], far)
    assert merged.report["stations_after_yard_merge"] == 4, "a shared name stem within 600 m merges; Other does not"


def test_a_free_end_snaps_to_a_station_or_a_plant():
    lines = [way(1, [(0, 0), (20, 0)]), way(2, [(20, 0), (40, 0)]), way(3, [(20, 0), (20, 30.0)]), way(4, [(0, 0), (0, 40)])]
    subs = [yard(10, 0, 0), yard(11, 20, 0), yard(12, 40.7, 0), yard(13, 20, 30.7)]
    net = net_of(lines, subs, plants=[plant(20, 0.1, 40.2, "Sun Farm")])
    assert net.report["free_ends_snapped_to_station"] == 2
    assert net.report["free_ends_plant_stub"] == 1
    assert (net.buses.kind == "plant-tie").sum() == 1
    assert net.buses.loc[net.buses.kind == "plant-tie", "name"].iat[0] == "Sun Farm (tie) 138"


def test_continuity_gives_an_untagged_way_its_neighbours_voltage():
    lines = [way(1, [(0, 0), (20, 0)]), way(2, [(20, 0), (30, 0)]), way(3, [(30, 0), (40, 0)], None), way(4, [(40, 0), (50, 0)], None)]
    subs = [yard(10, 0, 0), yard(11, 20, 0), yard(12, 50, 0)]
    net = net_of(lines, subs)
    rep = net.report["continuity_voltage"]
    assert rep["untagged_ways"] == 2 and rep["inferred_ways"] == 2
    assert rep["inferred_by_kv"]["138"]["ways"] == 2
    assert len(net.branches) == 2 and net.branches.voltage_src.str.contains("continuity").sum() == 1


def test_continuity_refuses_an_ambiguous_end():
    lines = [way(1, [(0, 0), (20, 0)]), way(2, [(20, 0), (20, 10)], "69000"), way(3, [(20, 0), (20, -10)], None)]
    subs = [yard(10, 0, 0), yard(12, 20, 10), yard(13, 20, -10)]
    net = net_of(lines, subs)
    assert net.report["continuity_voltage"]["inferred_ways"] == 0, "lines of two classes meet there"


def test_a_hook_can_supply_voltages_before_continuity():
    lines = [way(1, [(0, 0), (20, 0)]), way(2, [(20, 0), (40, 0)], None)]
    subs = [yard(10, 0, 0), yard(11, 20, 0), yard(12, 40, 0)]

    def fill(st):
        st.L.at[1, "voltage"] = "138000"
        st.L.at[1, "voltage_src"] = "evidence A"
        st.voltage_reports["evidence"] = {}

    net = net_of(lines, subs, hooks=Hooks(fill_voltages=fill))
    assert net.report["continuity_voltage"]["inferred_ways"] == 0
    assert len(net.branches) == 2


CHAIN = [way(1, [(0, 0), (20, 0)]), way(2, [(20, 0), (40, 0)]), way(3, [(20, 0), (40, 3)])]  # 3 ends 3 km short of the yard at (40, 0)
CHAIN_YARDS = [yard(10, 0, 0), yard(11, 20, 0), yard(12, 40, 0)]


def test_far_snap_restores_a_chain_within_reach_and_says_so():
    net = net_of(CHAIN, CHAIN_YARDS)
    assert net.report["far_snap"]["outcomes"].get("station") == 1
    assert len(net.branches) == 3
    fixed = net.branches[net.branches.topo_fix != ""]
    assert len(fixed) == 1 and fixed.topo_fix.iat[0].startswith("far-snap")
    assert net.buses.node.iat[int(fixed.t.iat[0])] == key(12)
    assert fixed.km.iat[0] == pytest.approx(20.2 + 3.0, abs=0.3), "the gap counts in its length"


def test_far_snap_stays_inside_the_region():
    area = box(*xy(-5, -5), *xy(25, 25))
    shapely.prepare(area)
    net = net_of(CHAIN, CHAIN_YARDS, far_snap_within=area)
    assert net.report["far_snap"]["outcomes"] == {"outside the region": 1}
    assert len(net.branches) == 2


def test_a_far_end_with_no_network_station_stays_out():
    lines, subs = [way(1, [(0, 0), (20, 0)]), way(2, [(20, 0), (20, 40)])], [yard(10, 0, 0), yard(11, 20, 0), yard(12, 20, 43)]
    net = net_of(lines, subs)
    assert net.report["far_snap"]["outcomes"] == {"no station or plant in reach": 1}, "a target must already be on the network"
    assert len(net.branches) == 1


# ---- collapse: branches, transformers, buses --------------------------------------------------------------------------

def test_a_chain_through_a_junction_collapses_to_one_branch():
    lines = [way(1, [(0, 0), (10, 0)], circuits="1"), way(2, [(10, 0), (20, 0)], circuits="2")]
    subs = [yard(10, 0, 0), yard(11, 20, 0)]
    net = net_of(lines, subs)
    assert net.report["junctions_collapsed"] == 1
    assert len(net.branches) == 2 and net.branches.circuit.tolist() == [1, 2], "the larger circuit count passes through"
    assert net.branches.km.tolist() == [pytest.approx(20.0, abs=0.1)] * 2
    assert net.branches.ways.iat[0] == "1;2"
    P = TypicalParameters((345.0, 138.0, 69.0))
    t = P.line_type(138.0, None)
    assert net.branches.x.iat[0] == pytest.approx(P.line_pu(138.0, 20.0, t)[1], rel=1e-3)


def test_a_cable_and_a_line_do_not_merge():
    lines = [way(1, [(0, 0), (10, 0)]), way(2, [(10, 0), (20, 0)], kind="cable")]
    subs = [yard(10, 0, 0), yard(11, 20, 0)]
    net = net_of(lines, subs)
    assert net.report["junctions_collapsed"] == 0 and len(net.branches) == 2
    assert set(net.branches.type) == {T.public_table()["lines"][2]["label"], "XLPE cable"}


def test_a_loop_through_junctions_is_dropped():
    # a triangle off Bravo through two junctions: each has two neighbours, so the dangling-chain pruning leaves it to collapse
    lines = [way(1, [(0, 0), (20, 0)]), way(2, [(20, 0), (25, 5)]), way(3, [(25, 5), (30, 0)]), way(4, [(30, 0), (20, 0)])]
    subs = [yard(10, 0, 0), yard(11, 20, 0)]
    net = net_of(lines, subs)
    assert net.report["loop_edges_dropped"] >= 1 and len(net.branches) == 1


def test_transformers_join_adjacent_levels_inside_a_station():
    lines = [way(1, [(0, 0), (20, 0)], "345000"), way(2, [(0, 0), (0, 20)]), way(3, [(0, 0), (-20, 0)]), way(4, [(0, 0), (0, -20)]),
             way(5, [(20, 0), (20, 20)], "69000")]
    subs = [yard(10, 0, 0, "345000;138000"), yard(11, 20, 0, "345000;69000"), yard(12, 0, 20), yard(13, -20, 0), yard(14, 0, -20), yard(15, 20, 20, "69000")]
    net = net_of(lines, subs)
    xf = net.branches[net.branches.kind == "transformer"]
    a = net.buses.index[net.buses.node == key(10)]
    at_a = xf[xf.f.isin(a) & xf.t.isin(a)]
    assert len(at_a) == 2 and at_a.of.tolist() == [2, 2], "two banks when at least three circuits leave the lower level"
    b = net.buses.index[net.buses.node == key(11)]
    at_b = xf[xf.f.isin(b) & xf.t.isin(b)]
    assert len(at_b) == 1 and at_b.type.iat[0] == "345/69 kV 300 MVA", "one bank otherwise, sized by the public table"


def test_buses_are_node_and_voltage_class():
    lines = [way(1, [(0, 0), (20, 0)], "345000"), way(2, [(0, 0), (0, 20)])]
    subs = [yard(10, 0, 0, "345000;138000"), yard(11, 20, 0, "345000"), yard(12, 0, 20)]
    net = net_of(lines, subs)
    assert sorted(net.buses.loc[net.buses.node == key(10), "kv"]) == [138.0, 345.0]
    assert net.buses.loc[net.buses.node == key(11), "name"].iat[0].endswith("345")
    assert len(net.buses) == 4 and net.report["buses"] == 4


def test_each_circuit_is_a_branch():
    lines = [way(1, [(0, 0), (20, 0)], circuits="2"), way(2, [(0, 0), (20, 0.05)])]
    subs = [yard(10, 0, 0), yard(11, 20, 0)]
    net = net_of(lines, subs)
    assert len(net.branches) == 3
    assert net.branches.circuit.tolist() == [1, 2, 3], "circuit ids count per bus pair across parallel ways"
    assert (net.branches.of == 3).all()


def test_a_shared_tower_split_gets_no_transformer_unless_it_is_the_only_link():
    E = pd.DataFrame([("S1", "P1", 345.0, "7"), ("S1", "P1", 138.0, "7"), ("P1", "S2", 345.0, "8"), ("P1", "S3", 138.0, "9"),
                      ("S2", "S3", 138.0, "10")], columns=["a", "b", "kv", "ways"])
    # 345 and 138 kV ride way 7 to P1 outside any yard; S2's bank is the real link between the levels
    assert N._tower_splits(E, {"S1", "S2", "S3"}, {})[0] == {("P1", 345.0, 138.0)}
    # S4 hangs off 138 kV only, so way 7's split at P1 is the only link between the two levels: it stays a bank
    only = pd.DataFrame([("S1", "P1", 345.0, "7"), ("P1", "S4", 138.0, "7")], columns=["a", "b", "kv", "ways"])
    out, counts = N._tower_splits(only, {"S1", "S4"}, {})
    assert out == set() and counts["kept_as_only_link"] == 1


# ---- end to end -------------------------------------------------------------------------------------------------------

def test_the_synthetic_region_builds_end_to_end(built, region):
    ext, net = built
    nodes = set(net.buses.node)
    assert {key(i) for i in (100, 101, 102, 103, 104, 105, 106, 107)} <= nodes
    assert not {key(108), key(109)} & nodes, "the island"
    assert key(110) not in nodes, "the 25 Hz yard"
    assert key(111) not in nodes and key(112) not in nodes, "the converter and the yard beside it"
    assert net.report["cut"]["non_60hz_or_dc"] == 2
    assert net.report["cut"]["outside_region"] == 1
    assert net.report["taps"] == 1
    assert net.report["free_ends_snapped_to_station"] == 1
    assert net.report["junctions_collapsed"] >= 2
    assert net.report["continuity_voltage"]["inferred_ways"] == 1
    assert net.report["dropped_islands"] >= 1 and net.report["dangling_edges_pruned"] >= 1
    assert ((net.branches.kv == 345.0) & (net.branches.kind == "line")).sum() == 2, "the double circuit"
    # the cable does not merge with the line it meets
    assert (net.branches.type == "XLPE cable").sum() == 1
    assert (net.branches.kind == "transformer").sum() == 2

    case = to_case(net, region, ext)
    assert case.geo and case.nb == len(net.buses) and case.nl == len(net.branches)
    assert set(np.unique(case.bus[:, BASE_KV])) == {345.0, 138.0}
    assert sorted(case.gen[:, 8].tolist()) == [40.0, 150.0, 300.0], "stated output only; Inside Alpha is part of the plant"
    assert set(case.gen_fuel) == {"gas", "wind", "solar"}
    assert case.meta["caveats"] == list(__import__("chatlmp.osm_region.case", fromlist=["CAVEATS"]).CAVEATS)
    dc = dc_check(case)
    assert dc["balance_mw"] == pytest.approx(0.0, abs=1e-6)
    assert abs(dc["angle_max_deg"]) < 90 and abs(dc["angle_min_deg"]) < 90
    assert dc["islands"] in (None, 1)
    rep = summary(net)
    assert rep["circuit_km_by_kv"]["345"] == pytest.approx(40.0, abs=0.5), "two circuits of 20 km"
    assert rep["route_km_by_kv"]["345"] == pytest.approx(20.0, abs=0.3)
    assert rep["substations_by_kv"]["345"] == 2


def test_the_cli_writes_a_case_and_a_report(gpkg, tmp_path):
    cfg_file = tmp_path / "region.yaml"
    w, s, e, n = FX.polygon_bbox()
    cfg_file.write_text(f"name: synthetic\npolygon: {{bbox: [{w}, {s}, {e}, {n}]}}\nkv_classes: [345, 138]\n"
                        "areas:\n  - {kind: operator, match: northern, area: NORTH}\n  - {kind: operator, match: southern, area: SOUTH}\n")
    out = tmp_path / "region"
    rep = cli_build(cfg_file, gpkg, out, log=lambda *a, **k: None)
    assert (out / "case.npz").is_file() and (out / "extract" / "SOURCE.txt").is_file()
    saved = json.loads((out / "report.json").read_text())
    assert saved["dc"]["balance_mw"] == pytest.approx(0.0, abs=1e-6)
    assert saved["ties"]["count"] == 2 and saved["ties"]["by_kv"] == {"345.0": 2}, "the two 345 kV circuits from North to South"
    assert rep["summary"]["substations_by_kv"]["138"] >= 7
    case_meta = json.loads((out / "case.json").read_text())
    assert case_meta["area_names"] == {"1": "NORTH", "2": "SOUTH"}


def test_a_config_rejects_unknown_keys(tmp_path):
    f = tmp_path / "r.yaml"
    f.write_text("name: r\npolygon: {bbox: [0, 0, 1, 1]}\nseed_polygon: [1, 2]\n")
    with pytest.raises(ValueError, match="seed_polygon"):
        load_config(f)


def test_area_table_first_answer_wins():
    net = net_of([way(1, [(0, 0), (20, 0)]), way(2, [(20, 0), (40, 0)])],
                 [yard(10, 0, 0, operator="Grid North"), yard(11, 20, 0, operator="Grid North; Far South"), yard(12, 40, 0, operator=None)])
    t = AreaTable([AreaRow("osm_id", 10, "A"), AreaRow("operator", "north", "B"), AreaRow("operator", "south", "C")], default="NONE")
    got = t.assign(net.stations, CRS)
    assert got == {key(10): "A", key(11): "B", key(12): "NONE"}
    assert ties(net, got)["count"] == 2
    poly = box(*TO_LL.transform(*xy(30, -5)), *TO_LL.transform(*xy(45, 5)))
    assert AreaTable([AreaRow("polygon", poly, "P")]).assign(net.stations, CRS) == {key(10): None, key(11): None, key(12): "P"}


def test_local_crs_is_metric_and_stable():
    poly = box(-109.06, 36.99, -102.04, 41.0)
    crs = RG.local_crs(poly)
    assert crs == RG.local_crs(box(-109.06, 36.99, -102.04, 41.0))
    t = Transformer.from_crs(4326, crs, always_xy=True)
    x0, y0 = t.transform(-105.0, 39.0)
    x1, y1 = t.transform(-105.0, 39.1)
    assert np.hypot(x1 - x0, y1 - y0) == pytest.approx(11_100.0, rel=0.01)
    assert RegionConfig(name="x", polygon=poly).crs == crs
    with pytest.raises(ValueError, match="polygon"):
        RegionConfig(name="x")


# ---- the public line ---------------------------------------------------------------------------------------------------

MODULE = Path(N.__file__).parent
PUBLIC_ROOTS = {"chatlmp"}
THIRD_PARTY = {"numpy", "pandas", "shapely", "pyproj", "scipy", "networkx", "pyogrio", "yaml"}
STDLIB = {"__future__", "argparse", "collections", "dataclasses", "datetime", "json", "logging", "math", "os", "pathlib", "re",
          "sqlite3", "struct", "sys", "tempfile", "time", "typing"}


def test_the_module_imports_nothing_private():
    for f in MODULE.glob("*.py"):
        tree = ast.parse(f.read_text())
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and not node.level and node.module:
                names = [node.module]
            for n in names:
                top = n.split(".")[0]
                assert top in PUBLIC_ROOTS | THIRD_PARTY | STDLIB, f"{f.name} imports {n}"
                if top == "chatlmp":
                    assert not n.startswith("chatlmp_"), n


def test_the_module_names_no_market_or_private_source():
    """The builder names no market (a market's differences are its config and hooks), no database or container tool
    (it reads extract files) and no home folder. Words that would name a private source are checked across every
    tracked file by tests/test_no_private_paths.py, from a list kept outside the repository."""
    banned = ["ercot", "pjm", "miso", "nyiso", "caiso", "ieso", "spp", "postgis", "psql", "docker",
              "/" + "Users/", "/" + "home/"]
    for f in MODULE.glob("*.py"):
        text = f.read_text()
        for word in banned:
            assert not re.search(rf"(?<![A-Za-z]){re.escape(word)}", text, re.I), f"{f.name} names {word}"
