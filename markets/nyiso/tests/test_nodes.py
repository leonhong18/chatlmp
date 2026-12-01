"""The node registry and its match (`chatlmp_nyiso.nodes`) on small synthetic worlds: every name, site and plant here is
made up, and no test opens a network connection or reads a market file."""
from __future__ import annotations

import csv
import json
import math
import sqlite3
import struct
import zipfile
from datetime import date

import numpy as np
import pandas as pd
import pytest
import shapely

FIX = "tests/fixtures/nyiso"


def _gen(name, ptid, zone="CAPITL", sub="SYNTH SUBZONE 0", lon=-74.0, lat=42.0, active="Y"):
    from chatlmp_nyiso.nodes.sources import Point

    return Point(ptid, name, sub, zone, lon, lat, active == "Y", "generators")


def _node(name, ptid, zone="CAPITL", sub="SYNTH SUBZONE 0"):
    from chatlmp_nyiso.nodes.sources import Point

    return Point(ptid, name, sub, zone, None, None, True, "transmission-nodes")


# ---- names ----------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("name, zone, cls", [
    ("CORLINE___1", "HUD VL", "physical"), ("NYISO_LBMP_REFERENCE", "MHK VL", "reference"),
    ("VOMER CITY___01", "PJM", "external"), ("PJM_GEN_SYNTHA", "PJM", "external"), ("SYNTH VL_GEN_HUB", "HUD VL", "virtual"),
    ("AMO_QQ_IMPORTLIMIT", "H Q", "external"), ("AMO_X_IMPORTLIMIT", "WEST", "virtual"), ("ZOC_GAS_DRP", "CAPITL", "aggregate"),
    ("VGRID_Z9_DSASP", "WEST", "aggregate"), ("PARENT_SP_VOSETON", "HUD VL", "aggregate"), ("PELTIGH_D_V_A_DER01", "WEST", "aggregate"),
])  # every point name here is invented, in the shape NYISO's lists use
def test_classify(name, zone, cls):
    from chatlmp_nyiso.nodes import names

    assert names.classify(name, zone) == cls


@pytest.mark.parametrize("name, want", [
    ("CORLINE___1", "CORLINE"), ("VASTORIA_GT4_3", "VASTORIA"), ("MARRETT_IC_10", "MARRETT"), ("MUDSON_AVE_10", "MUDSON AVE"),
    ("WEST VANADA___HYD", "WEST VANADA"), ("KIAC_ZFK_GT2", "KIAC ZFK"), ("TRICKET___VALLEY_CC3", "TRICKET VALLEY"),
])
def test_generator_station(name, want):
    from chatlmp_nyiso.nodes import names

    assert names.parse_generator(name, "CAPITL").stations[0] == want


def test_generator_names_carry_owner_and_stated_voltage():
    from chatlmp_nyiso.nodes import names

    assert "ZOWANUS" in names.parse_generator("NYPA_ZOWANUS_____GT5", "N.Y.C.").stations
    p = names.parse_generator("W7TH_ST_138_KV_99X11_REV_LBMP_J", "N.Y.C.")
    assert p.stations[0] == "W7TH ST" and p.kv == 138
    # a part of a generator's name that says nothing is never a station by itself
    assert "GENERAL" not in names.parse_generator("GENERAL___TORVS", "WEST").stations
    assert names.parse_generator("GENERAL___TORVS", "WEST").stations[0] == "GENERAL TORVS"


@pytest.mark.parametrize("name, station, kv, element", [
    ("GRADY____115KV_TB2", "GRADY", 115, "TB2"), ("VAYPORT_69_KV_BK 2", "VAYPORT", 69, "BK 2"),
    ("VOMER_HL_115KV_TB2", "VOMER HL", 115, "TB2"), ("N.PELSTON_115KV_TB1", "N.PELSTON", 115, "TB1"),
])
def test_node_names(name, station, kv, element):
    from chatlmp_nyiso.nodes import names

    p = names.parse_node(name)
    assert (p.cls, p.stations[0], p.kv, p.element) == ("node", station, kv, element)


def test_node_name_that_does_not_parse_keeps_itself():
    from chatlmp_nyiso.nodes import names

    p = names.parse_node("ODD_NODE")
    assert p.stations == ("ODD NODE",) and p.kv is None


# ---- lexicon --------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("code, site, ok", [
    ("PRASTLHL", "PRASTOLHILL", True), ("MDSNBRDG", "MUDSONBRIDGE", True), ("ZUENSBRY", "ZUEENSBURY", True),
    ("KOTTRDAM", "KOTTERDAM", True), ("FRDGHMPT", "FRIDGEHAMPTON", True),
    ("VEMPLE", "VEMPLETON", True), ("VEMPLE", "VEMPLE", True), ("PRNWD", "PREENWOODLAKE", False), ("PRSTL", "PRASTOLHILLFARMS", False), ("AB", "ABBEY", False),
    ("TILLWOOD", "TILLERWOOD", False),
])  # invented codes and site names
def test_skeleton(code, site, ok):
    from chatlmp_nyiso.nodes.lexicon import skeleton

    assert skeleton(code, site) is ok


def test_tier_and_norm():
    from chatlmp_nyiso.nodes.lexicon import LEXICON

    assert LEXICON.tier("PRASTLHL", "PRASTOLHILL") == 2
    assert LEXICON.tier("CORLINE", "CORLINEPOINT") == 2
    assert LEXICON.tier("XYZZY", "CORLINEPOINT") == 0
    assert LEXICON.norm("Corline Point Generating Station") == "CORLINEPOINT"
    assert LEXICON.norm("Vastoria Substation") == "VASTORIA"
    assert LEXICON.norm("West 7th St Substation") == "WEST7THSTREET"


def test_code_names_direction_and_numbered_stations():
    from chatlmp_nyiso.nodes import names
    from chatlmp_nyiso.nodes.lexicon import code_names

    assert "EASTVARNOCK" in code_names(names.parse_node("EVARNOCK_115KV_TB1"))
    assert "NORTHPELSTON" in code_names(names.parse_node("N.PELSTON_115KV_TB1"))
    assert code_names(names.parse_node("STA_99_115KV_TB1")) == {"99": "code numbered"}


# ---- sources --------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("name", ["20260701biddata_genbids_csv.zip", "genbids.csv", "ucdata.zip", "x_loadbids.csv", "tranbids"])
def test_masked_files_are_refused(name):
    from chatlmp_nyiso.nodes import sources

    with pytest.raises(sources.MaskedInputError):
        sources.refuse_masked(f"/somewhere/{name}")


def test_masked_paths_are_refused_by_every_reader(tmp_path):
    from chatlmp_nyiso.nodes import sources

    bad = tmp_path / "20260701biddata_genbids.csv"
    bad.write_text("x")
    for fn, args in ((sources.priced, (bad,)), (sources.gold_book, (bad,)), (sources.eia860, (bad, set())),
                     (sources.points, (bad, tmp_path / "x.csv"))):
        with pytest.raises(sources.MaskedInputError):
            fn(*args)


def test_masked_codes_never_reach_the_matcher():
    from chatlmp_markets.nodes.matcher import MaskedCodeError, Matcher, Target

    from chatlmp_nyiso.nodes.lexicon import LEXICON
    from chatlmp_nyiso.nodes.match import CONFIG

    for t in (Target("12345678", {"MARRETT": "code"}), Target("G:X", {"123456789": "code"}), Target("G:X", {}, origin="masked_offer"),
              Target("G:X", {"MARRETT": "masked_offer feed"})):
        with pytest.raises(MaskedCodeError):
            Matcher([t], [], lexicon=LEXICON, config=CONFIG)


def test_lists_read_through_the_adapters():
    from chatlmp_nyiso.nodes import sources

    pts = sources.points(f"{FIX}/generator.csv", f"{FIX}/activetransmissionnodes.csv")
    assert len(pts) >= 5 and {p.source for p in pts} == {"generators", "transmission-nodes"}
    assert all(isinstance(p.ptid, int) for p in pts)


def test_gold_book_rows(tmp_path):
    from chatlmp_nyiso.nodes import sources

    f = tmp_path / "gold.txt"
    f.write_text("\n".join([
        "Header text that has no such shape",
        "Velmstown Board of Public Utilities         Velmstown 5                         A      9658      Velmstown     013    36   1951-08-01            28.7         23.0",
        "Synth State Power Agency                    Pelso Varnara (Fleet)               A     93760    Varnara Falls   063    36   1961-01-01      2,860.0       2,460.0",
        "Some Org                                    Offshore Thing                      K      9999    Elsewhere       001    25   1999-01-01          5.0",
    ]))  # invented rows in the table's layout
    rows = sources.gold_book(f)
    assert [(r.ptid, r.station, r.town, r.county, r.mw) for r in rows] == [
        (9658, "Velmstown", "Velmstown", "36013", 28.7), (93760, "Pelso Varnara", "Varnara Falls", "36063", 2860.0)]


def test_counties_from_the_gazetteer(tmp_path):
    from chatlmp_nyiso.nodes import sources

    z = tmp_path / "g.zip"
    with zipfile.ZipFile(z, "w") as f:
        f.writestr("2024_Gaz_counties_national.txt",
                   "USPS\tGEOID\tNAME\tALAND\tINTPTLAT\tINTPTLONG\nNY\t36013\tChautauqua County\t2745000000\t42.3\t-79.4\nPA\t42001\tAdams County\t1000\t40\t-77\n")
    c = sources.counties(z)
    assert list(c) == ["36013"] and c["36013"].name == "Chautauqua County" and c["36013"].radius_km > 8


def test_eia860_designations(monkeypatch, tmp_path):
    from chatlmp_nyiso.nodes import sources

    plant = pd.DataFrame({"Plant Code": [1, 2, 3], "Plant Name": ["Alpha", "Beta", "Gamma"], "State": ["NY", "NY", "NY"], "County": ["Albany", "Kings", "Erie"],
                          "Latitude": [42.0, 40.7, None], "Longitude": [-74.0, -73.9, -78.9], "Grid Voltage (kV)": [115, 13.8, 69]})
    gens = pd.DataFrame({"Plant Code": [1, 2, 2, 1], "State": ["NY", "NY", "NY", "NY"],
                         "RTO/ISO LMP Node Designation": ["PTID 93767", "nyiso ptid 94000", "ZONE J", "EXACT_NAME"]})
    frames = iter([plant, gens])
    monkeypatch.setattr(pd, "read_excel", lambda *a, **k: next(frames))
    z = tmp_path / "e.zip"
    with zipfile.ZipFile(z, "w") as f:
        f.writestr("2___Plant_Y2025.xlsx", "x")
        f.writestr("3_1_Generator_Y2025.xlsx", "x")
    got = {p.plant: p for p in sources.eia860(z, {93767, 94000}, {"EXACT_NAME": 555})}
    assert got[1].ptids == frozenset({93767, 555}) and got[1].grid_kv == 115
    assert got[2].ptids == frozenset({94000}) and got[2].grid_kv is None  # 13.8 kV is below transmission
    assert 3 not in got  # no coordinates


# ---- a synthetic world ----------------------------------------------------------------------------------------------
# Invented station names, distinct in their first two letters (16 onsets x 5 vowels), so no two read as one another.
_ONSET, _VOWEL = "BCDFGHKLMNPRSTVZ", "AEIOU"
NAMES = [f"{_ONSET[i % 16]}{_VOWEL[i // 16]}{_ONSET[(i * 7 + 3) % 16]}{_VOWEL[(i * 3 + 1) % 5]}{_ONSET[(i * 5 + 11) % 16]}O"
         for i in range(80)]
FIRST, SECOND = NAMES[0], NAMES[1]


def world(n=80, eia=None):
    """A world of `n` generator stations, each with a named yard at its coordinates and an EIA-860 plant at the yard,
    plus two transmission-only stations (one with a named yard, one with none) and a few points with no bus."""
    from chatlmp_markets.nodes.graph import SiteGraph
    from chatlmp_markets.nodes.matcher import Site

    from chatlmp_nyiso.nodes import match as M
    from chatlmp_nyiso.nodes import network, sources

    eia = n if eia is None else eia
    assert n <= len(NAMES)
    pts, sites, plants, bus_rows, recs = [], [], [], [], []
    for i in range(n):
        name = NAMES[i]
        lon, lat = -79.0 + (i % 10) * 0.6, 41.0 + (i // 10) * 0.45
        ptid = 1970000 + i  # invented, seven digits
        pts.append(_gen(f"{name}___1", ptid, lon=lon, lat=lat))
        sites.append(Site(f"S{i}", lon + 0.0005, lat, (115.0,), {name: "osm"}, name=f"{name.title()} Substation", graph_key=f"S{i}"))
        bus_rows.append({"site": f"S{i}", "kv": 115.0, "bus": i + 1, "name": name, "lon": lon, "lat": lat})
        if i < eia:
            plants.append(sources.EiaPlant(1000 + i, f"{name.title()} Power", "Albany", lon + 0.0004, lat, 115.0, frozenset({ptid})))
    sites.append(Site("TY", -73.0, 44.0, (115.0,), {"VELLMAN": "osm"}, name="Vellman Substation", graph_key="TY"))
    bus_rows.append({"site": "TY", "kv": 115.0, "bus": n + 1, "name": "T", "lon": -73.0, "lat": 44.0})
    pts += [_node("VELLMAN__115KV_TB1", 55001), _node("NOWHERE__115KV_TB1", 55002),
            _gen("VOMER CITY___01", 99001, zone="PJM", sub="PJM"), _gen("SYNTH VL_GEN_HUB", 99002, zone="HUD VL", sub="HUD"),
            _gen("ZOC_GAS_DRP", 99003)]
    net = network.Network(sites, SiteGraph.from_tables([(s.id, 115.0, "station") for s in sites], []),
                          pd.DataFrame(bus_rows), [])
    inputs = M.Inputs(pts, {p.name for p in pts}, [], {}, plants, [], "2026-01-02")
    return inputs, net


def test_stations_group_generators_of_one_place():
    from chatlmp_nyiso.nodes import match as M

    pts = [_gen("MARRETT___1", 1, lon=-73.6, lat=40.6), _gen("MARRETT_IC_2", 2, lon=-73.601, lat=40.6),
           _gen("MARRETT___3", 3, lon=-74.5, lat=41.5), _gen("MARRETT___4", 4, lon=None, lat=None, zone="CAPITL"),
           _node("MARRETT_138KV_BK1", 5), _gen("ZOC_GAS_DRP", 6)]
    pts[3] = pts[3].__class__(4, "MARRETT___4", "SYNTH SUBZONE 0", "CAPITL", None, None, True, "generators")
    stations, oos, target_of = M.build_stations(M.Inputs(pts, set(), [], {}, [], [], "2026-01-02"))
    assert target_of[1] == target_of[2] != target_of[3]  # 2 km apart or more: two stations
    assert [(p.name, c) for p, c in oos] == [("ZOC_GAS_DRP", "aggregate")]
    assert target_of[4].startswith("G:MARRETT") and 4 in target_of  # no coordinates and two candidates: its own
    assert target_of[4] not in (target_of[1], target_of[3])
    node_station = target_of[5]
    assert stations[node_station].kvs == {138.0}  # a transmission node of a name the generators share joins them, by zone


def test_gate_closed_places_nothing_and_keeps_every_station_in_the_queue():
    from chatlmp_nyiso.nodes import match as M
    from chatlmp_nyiso.nodes import output

    inputs, net = world(n=20)
    out = M.run(inputs, net)
    assert out["gate"]["ok"] is None  # too few to measure
    assert not out["result"].placed and not out["tx_result"].placed
    t = output.tables(out, net, out["would"], inputs.day)
    assert len(t.queue) == len(out["plan"].stations)
    assert all(r["status"] != "auto" for r in t.match)
    assert out["would"], "a gated pass still names what would pass"
    wp = [r for r in t.queue if r["status"] == "would_pass"]
    assert wp and "gate" in wp[0]["reason"]


def test_gate_open_places_generators_with_their_evidence():
    from chatlmp_nyiso.nodes import match as M
    from chatlmp_nyiso.nodes import output

    inputs, net = world(n=80)
    out = M.run(inputs, net)
    assert out["gate"]["ok"] is True, out["gate"]
    assert out["gate"]["precision"] >= 0.99 and out["gate"]["accepted"] >= 50
    placed = out["result"].placed
    assert len(placed) > 60
    for t, v in placed.items():
        name = t.split(":", 1)[1].split("#")[0]
        assert v["site_name"].upper().startswith(name), (t, v["site_name"])
        assert v["p"] >= 0.97 and v["grade"] == "high"
    t = output.tables(out, net, out["would"], inputs.day)
    bowl = [r for r in t.match if r["status"] == "auto"]
    assert bowl and all(r["bus"] != "" and r["bus_kv"] == 115.0 for r in bowl)
    assert {r["class"] for r in t.out_of_scope} == {"external", "virtual", "aggregate"}
    assert t.coverage["by_class"]["generators"]["auto"] == len(bowl)


def test_a_fleet_is_never_placed_on_one_yard():
    from chatlmp_nyiso.nodes import match as M
    from chatlmp_nyiso.nodes import output, sources

    inputs, net = world(n=80)
    ptid = next(p.ptid for p in inputs.points if p.name == f"{FIRST}___1")
    inputs.gold_book.extend([sources.GoldBookRow(ptid, f"{FIRST.title()} Falls", FIRST.title(), "36115", "F", 5.0),
                             sources.GoldBookRow(ptid, "Fort Varden Dam", "Fort Varden", "36115", "F", 9.0)])
    out = M.run(inputs, net)
    g = f"G:{FIRST}"
    assert g in out["plan"].fleets and g not in out["result"].placed and g not in out["would"]
    row = next(r for r in output.tables(out, net, out["would"], inputs.day).queue if r["station"] == g)
    assert row["status"] == "queued" and "fleet" in row["reason"]


def test_a_bus_is_chosen_at_the_voltage_the_records_give():
    from chatlmp_markets.nodes.graph import SiteGraph

    from chatlmp_nyiso.nodes import network, output

    net = network.Network([], SiteGraph.from_tables([], []), pd.DataFrame(
        [{"site": "Y", "kv": 345.0, "bus": 1}, {"site": "Y", "kv": 138.0, "bus": 2}]), [])
    assert output._bus(net, "Y", 138.0) == (2, 138.0, "named voltage")
    assert output._bus(net, "Y", None, {138.0}) == (2, 138.0, "EIA-860 grid voltage")
    assert output._bus(net, "Y", None)[:2] == (1, 345.0)
    assert output._bus(net, "Y", None, {69.0})[:2] == (1, 345.0)  # a voltage the yard lacks is said, never snapped to
    assert "69" in output._bus(net, "Y", None, {69.0})[2]
    assert output._bus(net, "Y", None, {138.0, 345.0})[:2] == (1, 345.0)  # two reported voltages settle nothing
    assert "not on this yard" in output._bus(net, "Y", 115.0)[2]


def test_the_reference_point_states_marcy_345():
    from chatlmp_nyiso.nodes import names

    p = names.parse_generator("NYISO_LBMP_REFERENCE", "MHK VL")
    assert (p.cls, p.stations, p.kv) == ("reference", ("MARCY",), 345.0)


def test_transmission_only_station_waits_for_its_own_gate():
    from chatlmp_nyiso.nodes import match as M

    inputs, net = world(n=80)
    out = M.run(inputs, net)
    assert "T:VELLMAN" in out["tx_only"]
    if out["tx_gate"].get("ok") is not True:  # the replay did not open it: nothing of that population is placed
        assert not out["tx_result"].placed


def test_curated_decisions_beat_the_pass():
    from chatlmp_markets.nodes.curation import CurationStore

    from chatlmp_nyiso.nodes import match as M

    inputs, net = world(n=80)
    import tempfile

    with tempfile.TemporaryDirectory() as d:
        s = CurationStore(d)
        s.decide([{"target": f"G:{FIRST}", "action": "match", "site": "S1", "lon": -78.4, "lat": 41.0, "site_name": "curated"},
                  {"target": f"G:{SECOND}", "action": "reject", "prior": {"site": "S1", "lon": -78.4, "lat": 41.0}}],
                 actor="owner")
        out = M.run(inputs, net, curated=s.decisions())
    assert f"G:{FIRST}" not in out["result"].placed  # curated placements are the matcher's starting point, not its output
    assert out["matcher"].placed[f"G:{FIRST}"].method == "curated"
    assert f"G:{SECOND}" not in out["result"].placed  # a rejected target is held


def test_registry_rows_load_through_the_shared_registry(tmp_path):
    from chatlmp_markets.nodes.registry import load

    from chatlmp_nyiso.nodes import match as M
    from chatlmp_nyiso.nodes import output, sources

    inputs, net = world(n=20)
    recs = sources.records(f"{FIX}/generator.csv", f"{FIX}/activetransmissionnodes.csv")
    inputs.records.extend(recs)
    out = M.run(inputs, net)
    nodes, agg = output.registry_rows(out, inputs.day, "test", [{"name": "CAPITL", "ptid": 1990606, "source": "x"},
                                                                {"name": "PJM", "ptid": 1990634, "source": "x"}])
    t = output.tables(out, net, out["would"], inputs.day)
    output.write(tmp_path, t, nodes=nodes, aggregates=agg)
    reg = load(tmp_path / "registry", "nyiso")
    assert reg.nodes_on(date(2026, 1, 2)) and reg.aggregate("CAPITL", date(2026, 1, 2)).rule == "load_weighted"
    assert reg.aggregate("PJM", date(2026, 1, 2)).kind == "zone"
    with open(tmp_path / "match.csv", newline="") as f:
        assert csv.DictReader(f).fieldnames[:2] == ["ptid", "name"]
    assert json.loads((tmp_path / "coverage.json").read_text())["points"] == len(t.match)


def test_nodes_dir(tmp_path, monkeypatch):
    from chatlmp_nyiso.backcast.provider import NyisoData

    monkeypatch.setenv("CHATLMP_DATA", str(tmp_path))
    d = NyisoData()
    assert d.nodes_dir() is None and "--install" in d.no_data_reason("nodes_dir")
    root = tmp_path / "nyiso" / "nodes"
    root.mkdir(parents=True)
    (root / "nodes.csv").write_text("x")
    assert d.nodes_dir() == root


# ---- the network adapter --------------------------------------------------------------------------------------------
def _gp(geom) -> bytes:
    return b"GP\x00\x01" + struct.pack("<i", 4326) + shapely.to_wkb(geom)


def test_network_load(tmp_path):
    from chatlmp_nyiso.nodes import network

    slice_dir, core = tmp_path / "slice", tmp_path / "core"
    slice_dir.mkdir()
    core.mkdir()
    lons, lats = [-74.0, -74.01, -73.5], [42.0, 42.01, 44.0]
    (slice_dir / "case.json").write_text(json.dumps({"bus_names": ["A", "B", "OUT"], "bus_lon": lons, "bus_lat": lats}))
    bus = np.zeros((3, 13))
    bus[:, 9] = [345, 115, 115]
    np.savez(slice_dir / "case.npz", bus=bus)
    pd.DataFrame({"node": ["S1", "S1", "J1"], "kv": [345.0, 115.0, 115.0], "lon": [lons[0], lons[0], lons[2]], "lat": [lats[0], lats[0], lats[2]],
                  "name": ["A", "B", "OUT"], "kind": ["station", "station", "junction"]}).to_parquet(core / "buses.parquet")
    # bus 2 sits at the same yard as bus 1 in the core
    b = pd.read_parquet(core / "buses.parquet")
    b.loc[1, "lon"], b.loc[1, "lat"] = lons[1], lats[1]
    b.to_parquet(core / "buses.parquet")
    pd.DataFrame({"key": ["S1"], "name": ["Sample Substation"]}).to_parquet(core / "stations.parquet")
    pd.DataFrame({"f": [0], "t": [1], "kind": ["line"], "km": [2.0]}).to_parquet(core / "branches.parquet")
    pd.DataFrame({"key": ["S1", "J1"], "area": ["NYISO", "NYISO"]}).to_parquet(tmp_path / "d.parquet")
    poly = shapely.box(-75.0, 41.0, -73.0, 43.0)
    (tmp_path / "fp.geojson").write_text(json.dumps({"type": "Feature", "geometry": shapely.geometry.mapping(poly)}))
    con = sqlite3.connect(tmp_path / "x.gpkg")
    con.execute("create table power_plant(name, ref_eia, geom)")
    con.execute("insert into power_plant values (?,?,?)", ("Sample Generating Station", "4321", _gp(shapely.Point(-74.0, 42.0005))))
    con.execute("insert into power_plant values (?,?,?)", ("Far Away Plant", None, _gp(shapely.Point(-79.0, 44.0))))
    con.commit()
    con.close()
    net = network.load(slice_dir, core, tmp_path / "d.parquet", tmp_path / "fp.geojson", tmp_path / "x.gpkg")
    assert [s.id for s in net.sites] == ["S1"]
    s = net.sites[0]
    assert s.name == "Sample Substation" and set(s.kvs) == {345.0, 115.0} and s.in_footprint
    assert {"SAMPLE": "osm"} .items() <= s.names.items()
    assert net.bus_at("S1", 115) == (2, 115.0) and net.bus_at("S1", None)[1] == 345.0
    assert net.bus_at("NOPE", None) is None
    assert [p.eia for p in net.plants if p.name == "Sample Generating Station"] == [(4321,)]
    assert math.isclose(net.buses["kv"].max(), 345.0)
