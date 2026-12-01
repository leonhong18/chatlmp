"""PJM's node registry and matcher (X.4), on small synthetic inputs. Nothing here reads a market file or the network."""
from __future__ import annotations

import json
import math
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from chatlmp_markets.nodes.curation import CurationStore
from chatlmp_markets.nodes.graph import SiteGraph
from chatlmp_markets.nodes.matcher import MaskedCodeError, Site, Target

from chatlmp_pjm import data as adapters
from chatlmp_pjm.data.common import Parsed
from chatlmp_pjm.data.contingencies import Contingency, Equipment
from chatlmp_pjm.data.model_files import BusRow, MemberRow
from chatlmp_pjm.nodes import build as B
from chatlmp_pjm.nodes import lexicons as L
from chatlmp_pjm.nodes import network as N
from chatlmp_pjm.nodes import pipeline as P
from chatlmp_pjm.nodes import registry as Reg
from chatlmp_pjm.nodes import sources as S

FIXTURES = Path(__file__).parent / "fixtures" / "pjm"
DAY = date(2026, 9, 16)


# ---- names ----------------------------------------------------------------------------------------------------------
# Every station code and name below is invented; the zone owner suffixes are given here, as a user gives their own.
SUFFIXES = {"ZONEA": ("XY",), "ZONEC": ("QZ",)}


@pytest.fixture
def suffixes():
    L.set_zone_suffixes(SUFFIXES)
    yield
    L.set_zone_suffixes({})


@pytest.mark.parametrize("code,zone,name", [("12 FERNA", "ZONEB", "FERNA"), ("QUILLBXY", "ZONEA", "QUILLB"), ("WILLOWB4", "ZONEB", "WILLOWB"),
                                            ("ROOK XY", "ZONEA", "ROOK"), ("N_HAZEL", "ZONEB", "NORTHHAZEL"), ("BRAMBLQZ", "ZONEC", "BRAMBL")])
def test_a_code_goes_by_its_variants_and_keeps_its_own_name(code, zone, name, suffixes):
    v = L.code_variants(code, zone)
    assert name in v and next(iter(v)) == code.replace(" ", "").replace("_", "")


def test_no_owner_suffix_ships():
    assert L.ZONE_SUFFIXES == {} and L.code_variants("QUILLBXY", "ZONEA") == {"QUILLBXY": "code"}


def test_contingency_names_read_as_stations():
    assert L.line_ends("L230.OakMeadow-Wrenford.0001") == ("Oak Meadow", "Wrenford")
    assert L.line_ends("L69.Maplewood-Thornbury.2 + U5 + U6") == ("Maplewood", "Thornbury")
    assert L.line_ends("L138.FernHillEast-Wren (Other Co)") == ("Fern Hill East", "Wren")
    assert L.line_ends("230/138.Larchmont.T2") == ()
    assert L.station_name("230/138.Larchmont.T2") == "Larchmont"
    assert L.station_name("DTX230.Quarrytown.T1") == "Quarrytown"
    assert L.station_name("L138.A-B") is None


def test_a_long_name_goes_only_to_the_code_it_fits():
    z = {"OAKMEADO": "ZONEB", "WRENFORD": "ZONEB", "ALPHA": "ZONEB", "BETA": "ZONEB"}
    rec = [L.NamedRecord("c1", ("WRENFORD", "OAKMEADO"), ("Oak Meadow", "Wrenford")),  # the order of the names is not the codes'
           L.NamedRecord("c2", ("ALPHA", "BETA"), ("Gamma", "Delta"))]  # fits neither way
    out, stats = L.filings(rec, z)
    assert [(f.from_code, L.SITE.norm(f.from_name)) for f in out] == [("WRENFORD", "WRENFORD")]
    assert (out[0].to_code, L.SITE.norm(out[0].to_name)) == ("OAKMEADO", "OAKMEADOW")
    assert stats["two_ended"] == 1 and stats["unfit"] == 1


def test_an_exact_fit_decides_a_lines_name_order():
    # "Hazelby" is a prefix of "Hazelby Road" and HAZELBY of HAZELBYR: without the exact fit the two would cross
    out, _ = L.filings([L.NamedRecord("c", ("HAZELBY", "HAZELBYR"), ("Hazelby", "Hazelby Road"))],
                       {"HAZELBY": "ZONEB", "HAZELBYR": "ZONEB"})
    assert (out[0].from_code, L.SITE.norm(out[0].from_name)) == ("HAZELBY", "HAZELBY")
    assert (out[0].to_code, L.SITE.norm(out[0].to_name)) == ("HAZELBYR", "HAZELBYROAD")


def test_owner_and_station_words_are_not_part_of_a_site_name():
    assert L.SITE.norm("AEP Quillby Station") == "QUILLBY"
    assert L.SITE.norm("Fernwood Mill Substation") == "FERNWOODMILL"


# ---- what must never feed the matcher -------------------------------------------------------------------------------
@pytest.mark.parametrize("path", ["x/energy_market_offers.csv", "x/masked_units.csv", "a/case.raw", "a/ferc715-2024.zip", "a/some-planning-case.xml"])
def test_masked_and_non_public_sources_are_refused(path):
    with pytest.raises(S.ForbiddenSource):
        S.refuse(path)


def test_public_inputs_pass():
    assert S.refuse("a/lmp-bus-model.xlsx") == Path("a/lmp-bus-model.xlsx")


def test_a_masked_offer_code_cannot_be_a_target():
    with pytest.raises(MaskedCodeError):
        P.Matcher([Target("M10001", names={"MTEN": "code"})], [], config=P.CONFIG)


# ---- the station graph ----------------------------------------------------------------------------------------------
def _e(t, st, kv, name="X"):
    return Equipment("OP" if t == "CB" else "L", t, st, kv, f"{kv} KV", name)


def _parsed(*cs):
    return Parsed("pjm_contingency_list", tuple(cs), {}, ())


def _c(seq, name, *eq):
    return Contingency(seq, name, None, True, True, tuple(eq))


def test_edges_read_the_shapes_the_simple_reading_leaves_out():
    simple = _c(1, "L138.A-B", _e("LN", "AA", 138.0), _e("CB", "BB", 138.0))
    parallel = _c(2, "two", _e("LN", "CC", 69.0, "1"), _e("LN", "CC", 69.0, "2"), _e("CB", "DD", 69.0))
    with_tx = _c(3, "line and tx", _e("LN", "EE", 138.0), _e("XF", "EE", 69.0), _e("CB", "FF", 138.0))
    tapped = _c(4, "tap", _e("LN", "GG", 230.0), _e("CB", "HH", 230.0), _e("CB", "II", 230.0))
    too_many = _c(5, "star", _e("LN", "JJ", 345.0), *[_e("CB", s, 345.0) for s in ("K1", "K2", "K3", "K4")])
    two_kvs = _c(6, "mixed", _e("LN", "LL", 138.0), _e("LN", "LL", 69.0), _e("CB", "MM", 138.0))
    got = {(a, b, kv) for a, b, kv, _, _ in S.edges(_parsed(simple, parallel, with_tx, tapped, too_many, two_kvs))}
    assert got == {("AA", "BB", 138.0), ("CC", "DD", 69.0), ("EE", "FF", 138.0), ("GG", "HH", 230.0), ("GG", "II", 230.0)}


# ---- anchors --------------------------------------------------------------------------------------------------------
PNODES = {101: "ALPHA", 102: "BRAVO"}
BY_KEY = {"ALPHA": "ALPHA", "BRAVO": "BRAVO", "12FERNA": "12 FERNA"}


@pytest.mark.parametrize("node,want", [("101", ("ALPHA", "pnode id")), ("PJM/EKPC  102", None), ("pnode_id 00102x", None),
                                       ("90020637 BRAVO 101", ("ALPHA", "pnode id in text")), ("12 FERNA13.5 KV UN-7", ("12 FERNA", "station text")),
                                       ("PJM", None), ("N/A", None)])
def test_a_designation_names_a_station(node, want):
    assert S.designated(node, {**PNODES, 10100: "ALPHA", 90020637: "ALPHA"}, BY_KEY) == want


def _station(code, kvs, types=("GEN",), zone="PPL"):
    return S.Station(code, zones={zone}, kvs=set(kvs), types=set(types))


def _site(i, lon, lat, kvs=(230.0,), name="X Substation"):
    return Site(f"S{i}", lon, lat, kvs, {L.SITE.norm(name): "osm"}, name, graph_key=f"S{i}")


@pytest.mark.parametrize("site,km,grid,zone,ok", [
    (_site(1, 0, 0, (230.0,)), 0.5, 230.0, "PPL", True),
    (_site(1, 0, 0, (230.0,)), 2.0, 230.0, "PPL", False),      # too far from the plant
    (_site(1, 0, 0, (69.0,)), 0.5, 230.0, "PPL", False),       # not at the station's top kV
    (_site(1, 0, 0, (230.0,)), 0.5, 69.0, "PPL", False),       # the plant's grid voltage is not the station's
    (_site(1, 0, 0, (230.0,)), 0.5, 230.0, "PSEG", False),     # the site is in another zone
    (_site(1, 0, 0, (230.0,)), 0.5, None, None, True),
])
def test_a_reference_is_only_a_plant_at_its_station(site, km, grid, zone, ok):
    assert S.reference_ok(_station("ALPHA", (230.0, 13.8)), site, km, grid, zone) is ok


def _plant(code, name, lon, lat, nodes=(), kv=230.0, dispersed=False):
    return S.Plant(code, name, lon, lat, "PA", "PJM", kv, tuple(nodes), dispersed)


def test_anchors_use_the_form_and_the_location_not_a_name():
    st = {"ALPHA": _station("ALPHA", (230.0,)), "BRAVO": _station("BRAVO", (230.0,), types=("GEN", "LOAD")), "CEDAR": _station("CEDAR", (230.0,))}
    sites = [_site(1, -76.0, 40.0), _site(2, -76.2, 40.0), _site(3, -76.4, 40.0)]
    plants = [_plant(1, "Some Other Name", -76.0, 40.005, [("101", 100.0)]),                    # designated: reference
              _plant(2, "Wind Farm", -76.2, 40.002, [("102", 50.0)], dispersed=True),          # no reference: dispersed
              _plant(3, "Cedar Generating Station", -76.4, 40.0),                               # by name, the second class
              _plant(4, "Not In PJM", -76.0, 40.0, [("101", 500.0)])]
    plants[3] = S.Plant(4, "Not In PJM", -76.0, 40.0, "OH", "MISO", 230.0, (("101", 500.0),))
    a, rows = S.anchors(st, plants, sites, {}, PNODES)
    by = {(x.target, x.kind) for x in a}
    assert ("ALPHA", "site") in by and ("BRAVO", "site") not in by and ("CEDAR", "site") in by
    # CEDAR's plant was found by the station's own name, so it gives no locality (that would count the name twice)
    assert {("ALPHA", "locality"), ("BRAVO", "position"), ("CEDAR", "position")} <= by and ("CEDAR", "locality") not in by
    r = {x["station"]: x for x in rows}
    assert r["ALPHA"]["class"] == S.A and r["ALPHA"]["reference"] and r["ALPHA"]["plant"] == 1
    assert r["CEDAR"]["class"] == S.B and not r["BRAVO"]["reference"]
    assert all(str(x.source).startswith(P.CONFIG.blind_sources) for x in a)


# ---- a small network -----------------------------------------------------------------------------------------------
def _world(n=130, step=0.2):
    """A chain of `n` named stations along a 138 kV line: the sites, a site graph, the published edges."""
    names = [f"Stationville {chr(65 + i // 26)}{chr(65 + i % 26)}" for i in range(n)]
    sites, buses, lines = [], [], []
    for i, nm in enumerate(names):
        sites.append(Site(f"S{i}", -80.0 + i * step, 40.0, (138.0,), {L.SITE.norm(nm): "osm"}, nm, graph_key=f"S{i}"))
        buses.append((f"S{i}", 138.0, "station"))
        if i:
            lines.append((i - 1, i, 15.0))
    edges = [(_code(i - 1), _code(i), 138.0, None, f"c{i}") for i in range(1, n)]
    return names, sites, SiteGraph.from_tables(buses, lines), edges


def _code(i):
    return f"STN{chr(65 + i // 26)}{chr(65 + i % 26)}"


def _targets(names):
    return [Target(_code(i), names={L.SITE.norm(nm): "code"}, kvs=frozenset({138.0}), zone="AEP") for i, nm in enumerate(names)]


def _anchors(sites, every=2):
    return [S.Anchor(_code(i), "site", lon=sites[i].lon, lat=sites[i].lat, site=sites[i].id, confidence="high", source=f"eia860 plant {i}", row=f"p{i}")
            for i in range(0, len(sites), every)]


def _net(sites, graph):
    return N.Network(sites, graph, pd.DataFrame({"site": [s.id for s in sites], "zone": [None] * len(sites)}))


def test_the_run_measures_the_gate_then_places_with_a_published_neighbour():
    names, sites, graph, edges = _world()
    targets = [*_targets(names), Target("LONER", names={"LONERSTATION": "code"}, kvs=frozenset({138.0}), zone="AEP"),
               Target("NOSITE", names={"NOSITEHERE": "code"}, kvs=frozenset({138.0}), zone="AEP")]
    # LONER names a site but no published neighbour corroborates it: the queue, whatever its p
    sites = [*sites, Site("S999", -81.0, 41.0, (138.0,), {"LONERSTATION": "osm"}, "Loner Station", graph_key=None)]
    run = P.run(targets, _net(sites, graph), _anchors(sites[:-1]), edges, log=lambda *a: None)
    assert run.gate["ok"] is True and run.gate["precision"] >= P.CONFIG.precision and run.gate["accepted"] >= P.CONFIG.min_sample
    assert run.gate_final["ok"] is True
    assert {_code(i) for i in range(len(names))} <= set(run.placed)
    assert all(run.placed[_code(i)]["site"] == f"S{i}" for i in range(len(names)))
    assert "LONER" not in run.placed and "NOSITE" not in run.placed
    assert P.why_open(run.open["LONER"], True, P.CONFIG.accept) in ("below_p", "policy", "not_grade_high")
    assert P.why_open(run.open.get("NOSITE", []), True, P.CONFIG.accept) == "no_candidate"


def test_a_closed_gate_places_nothing():
    names, sites, graph, edges = _world(30)
    run = P.run(_targets(names), _net(sites, graph), _anchors(sites), edges, log=lambda *a: None)  # too few to measure
    assert run.gate["ok"] is None and not run.placed
    assert {P.why_open(v, run.gate.get("ok"), P.CONFIG.accept) for v in run.open.values()} <= {"gate_closed", "no_candidate"}


def test_a_curated_reject_is_never_placed(tmp_path):
    names, sites, graph, edges = _world()
    store = CurationStore(tmp_path / "pjm")
    victim = _code(40)
    # the user's own decisions (curation writes name their actor)
    store.decide([{"target": victim, "action": "reject", "prior": {"method": "match-graph", "site": "S40", "lon": sites[40].lon, "lat": sites[40].lat}}],
                 actor="owner")
    kept = _code(41)
    store.decide([{"target": kept, "action": "match", "site": "S41", "lon": sites[41].lon, "lat": sites[41].lat, "note": "synthetic"}],
                 actor="owner")
    run = P.run(_targets(names), _net(sites, graph), _anchors(sites), edges, store=store, log=lambda *a: None)
    assert run.gate["ok"] is True
    assert victim not in run.placed and victim in run.open
    assert kept not in run.placed and run.curated[kept].site == "S41"  # curated first; the matcher never touches it


def test_the_holdout_counts_either_end_of_a_plants_tie_as_right():
    """The verdict is "right", "near" or "wrong" since chatlmp-markets' interface version 4 (a truthy string: the
    override's `or` read every "wrong" as right). Sites 0.1 degree apart, about 8.5 km: within a tie's length."""
    names, sites, graph, edges = _world(5, step=0.1)
    m = P.PjmMatcher(_targets(names), sites, site_graph=graph, config=P.CONFIG)
    truth = (sites[1].lon, sites[1].lat, "S1", "anchor")
    assert m._right({"site": "S1", "lon": sites[1].lon, "lat": sites[1].lat}, truth) == "right"
    assert m._right({"site": "S2", "lon": sites[2].lon, "lat": sites[2].lat}, truth) == "right"  # one circuit away: the grid station
    assert m._right({"site": "S3", "lon": sites[3].lon, "lat": sites[3].lat}, truth) == "wrong"


def test_a_site_whose_whole_name_is_another_stations_is_barred():
    short = Target("HAZELBY", names={"HAZELBY": "code"}, kvs=frozenset({138.0}))
    other = Target("HAZELBYR", names={"HAZELBYROAD": "filing c1"}, kvs=frozenset({138.0}))
    road = Site("S1", -80.0, 40.0, (138.0,), {"HAZELBYROAD": "osm"}, "Hazelby Road Substation")
    plain = Site("S2", -80.1, 40.0, (138.0,), {"HAZELBY": "osm"}, "Hazelby Substation")
    bars = P.name_taken([short, other], [road, plain], L.SITE)
    assert {b[0] for b in bars["HAZELBY"]} == {"S1"} and "HAZELBYR" not in bars
    assert P.tentative([short, other], [road, plain], [], barred=bars)["HAZELBY"].site == "S2"


def test_a_name_on_two_far_sites_is_not_tentative():
    t = Target("TWIN", names={"TWINSTATION": "code"}, kvs=frozenset({138.0}))
    a = Site("S1", -80.0, 40.0, (138.0,), {"TWINSTATION": "osm"}, "Twin")
    b = Site("S2", -79.0, 40.0, (138.0,), {"TWINSTATION": "osm"}, "Twin")
    assert P.tentative([t], [a, b], []) == {}
    near = Site("S3", -80.001, 40.0, (138.0,), {"TWINSTATION": "osm"}, "Twin")
    assert set(P.tentative([t], [a, near], [])) == {"TWIN"}


def test_network_load_joins_a_slice_to_its_core(tmp_path):
    core, sl = tmp_path / "core", tmp_path / "slice"
    core.mkdir()
    sl.mkdir()
    buses = pd.DataFrame({"node": ["S1", "J1", "S2", "S3", "G-1"], "kv": [138.0] * 5, "x": [0.0] * 5, "y": [0.0] * 5, "lon": [-80.0, -79.5, -79.0, -60.0, -79.2],
                          "lat": [40.0] * 5, "name": ["Alpha Substation 138", "Junction 7 138", "OSM 2 138", "Far Substation 138", "Quillmore (tie) 138"],
                          "kind": ["station", "junction", "unmapped-station", "station", "plant-tie"]})
    buses.to_parquet(core / "buses.parquet")
    pd.DataFrame({"f": [0, 1, 2], "t": [1, 2, 3], "kind": ["line", "line", "line"], "km": [10.0, 12.0, 9.0]}).to_parquet(core / "branches.parquet")
    pd.DataFrame({"key": ["S1", "S2", "S3"], "name": ["Alpha Substation", None, "Far Substation"], "kvs": [[138.0, 69.0], [], [138.0]], "operators": ["AEP", "", ""]}).to_parquet(core / "stations.parquet")
    pd.DataFrame({"key": ["S1", "S2", "S3", "G-1"], "area": ["PJM", "PJM", "MISO", "PJM"], "sub": ["AEP", None, None, None], "confidence": [0.9] * 4}).to_parquet(tmp_path / "dec.parquet")
    keep = [0, 1, 2, 4]
    (sl / "case.json").write_text(json.dumps({"bus_names": buses["name"].iloc[keep].tolist(), "bus_lon": buses["lon"].iloc[keep].tolist(), "bus_lat": buses["lat"].iloc[keep].tolist()}))
    net = N.load(sl, core, tmp_path / "dec.parquet")
    by = {s.id: s for s in net.sites}
    assert set(by) == {"S1", "S2", "G-1"}  # a junction is no candidate; S3 is outside the slice
    assert by["S1"].names == {"ALPHA": "osm"} and by["S1"].kvs == (69.0, 138.0) and by["S1"].in_footprint
    assert by["G-1"].names == {"QUILLMORE": "osm_plant"}
    assert net.graph.reach("S1", 138.0)["S2"][0] == 1  # through the junction, in the slice
    assert net.graph.reach("S2", 138.0).get("S3") is None  # the line to S3 left the slice


# ---- the registry ----------------------------------------------------------------------------------------------------
def _member(file, aid, name, kind, bus, factor=None):
    return MemberRow(file, aid, name, kind, bus, "ALPHA", 138.0, "T1", "LOAD", factor)


def test_aggregates_take_the_weight_set_id_and_coordinates_stay_empty():
    bus = Parsed("lmp_bus_model", (BusRow(1, "AEP", "ALPHA", 138.0, "T1", "LOAD"), BusRow(2, "AEP", "BRAVO", 69.0, "T1", "LOAD")), {"as_of": DAY}, ())
    hub = Parsed("hub_definitions", (_member("hub_definitions", 7000101, "ALPHA HUB", "HUB", 1, 0.5), _member("hub_definitions", 7000101, "ALPHA HUB", "HUB", 2, 0.5)), {"as_of": DAY}, ())
    agg = Parsed("aggregate_definitions", (_member("aggregate_definitions", 777, "AEP", "ZONE", 1), _member("aggregate_definitions", 778, "SOMETHING", "AGGREGATE", 2)), {"as_of": DAY}, ())
    rows = Reg.build_rows(bus, hub, agg)
    ids = {a["id"]: a for a in rows["aggregates"]}
    assert "hub.ALPHA" in ids and "zone.AEP" in ids and "778" in ids
    assert {m["aggregate"] for m in rows["memberships"]} == set(ids)
    assert all(n["lon"] == "" and n["lat"] == "" for n in rows["nodes"])


def test_the_registry_loads_from_the_fixture_files_and_answers_by_day(tmp_path):
    bus = adapters.model_files.parse_bus_model(FIXTURES / "lmp-bus-model.xlsx")
    defs = [adapters.model_files.parse_definitions(f, FIXTURES / p) for f, p in
            (("hub_definitions", "lmp-hub-definitions.xlsx"), ("aggregate_definitions", "lmp-aggregate-definitions.xlsx"), ("interface_definitions", "lmp-interface-definitions.xlsx"))]
    reg = Reg.write(Reg.build_rows(bus, *defs), tmp_path)
    assert reg.nodes_on(bus.meta["as_of"]) and reg.aggregates_on(bus.meta["as_of"])


def test_nodes_dir_answers_only_with_a_registry(tmp_path, monkeypatch):
    from chatlmp_pjm.backcast.provider import PjmData

    monkeypatch.setenv(Reg.NODES_ENV, str(tmp_path))
    assert PjmData().nodes_dir() is None
    (tmp_path / "nodes.csv").write_text("id\n")
    assert PjmData().nodes_dir() == tmp_path
    monkeypatch.delenv(Reg.NODES_ENV)
    assert PjmData().nodes_dir() is None
    assert Reg.NODES_ENV in PjmData().no_data_reason("nodes_dir")


# ---- the queue and the tables ---------------------------------------------------------------------------------------
def test_the_queue_says_why_and_the_coverage_counts_by_voltage():
    bus = Parsed("lmp_bus_model", (BusRow(1, "AEP", "ALPHA", 138.0, "T1", "LOAD"), BusRow(2, "AEP", "ALPHA", 12.0, "T2", "LOAD"), BusRow(3, "AEP", "BRAVO", 69.0, "T1", "LOAD")), {"as_of": DAY}, ())
    st = S.stations(bus, _parsed())
    cov = B.coverage(st, bus, {"ALPHA"}, {"3": "hub.X"})
    assert cov["totals"] == {"pnodes": 3, "pnodes_placed": 2, "stations": 2, "stations_placed": 1}
    assert cov["kv"]["138"]["placed"] == 1 and cov["kv"]["<60"]["pnodes"] == 1 and cov["kv"]["69"]["placed"] == 0
    assert cov["hub"]["hub.X"]["placed"] == 0
    assert B.kv_class(500.0) == "500" and B.kv_class(0.0) == "unknown" and B.kv_class(161.0) == "161"
    assert math.isclose(cov["share_pnodes"], round(2 / 3, 4))
