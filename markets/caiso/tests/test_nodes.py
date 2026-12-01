"""CAISO's node matching on small invented rows: every node id, constraint id, station and plant name here is made up in
CAISO's id formats, and nothing here reads a real market file or the network."""
from __future__ import annotations

import subprocess
import sys

from datetime import date, datetime, timezone

import numpy as np
import pandas as pd
import pytest
from chatlmp_markets.nodes import MaskedCodeError, load
from chatlmp_markets.nodes.graph import SiteGraph
from chatlmp_markets.nodes.matcher import Site, Target, guard

from chatlmp_caiso.backcast.provider import NODES_ENV, CaisoData
from chatlmp_caiso.data.registry import ApNode
from chatlmp_caiso.nodes import anchors as AN
from chatlmp_caiso.nodes import names as NM
from chatlmp_caiso.nodes import registry as RG
from chatlmp_caiso.nodes import run as R
from chatlmp_caiso.nodes import sites as ST
from chatlmp_caiso.nodes.config import CONFIG, KV_CLASSES, LEXICON
from conftest import sandbox_env

DAY = date(2026, 11, 1)


@pytest.mark.parametrize("node,station,kind,code,kvs,baa", [
    ("ALMEND_2_PL1X3", "ALMEND", "pnode", "2", (), None),  # no digit table ships: the digit gives no voltage
    ("0042XY_7_N001", "0042XY", "pnode", "7", (), None),
    ("POD_LARCHM_2_UNIT 4-APND", "LARCHM", "gen", "2", (), None),
    ("POD_PINE C_7_UNIT 1-APND", "PINE C", "gen", "7", (), None),
    ("ASPX_LNODEBR2", "ASPX", "load", None, (), None),
    ("OKPX_GNODE011", "OKPX", "gen", None, (), None),
    # a GNODE/LNODE part makes a generator or load node, its digit read as no voltage (never a pnode at 230 kV)
    ("P_RIV_SW_2_SYNSHAREGNODE", "P_RIV_SW", "gen", "2", (), None),
    ("9OAKS_1_BESS1GNODE", "9OAKS", "gen", "1", (), None),
    ("AXL_CS_5_LNODE1", "AXL_CS", "load", "5", (), None),
    ("HZLN1-1_7_B1", "HZLN1-1", "pnode", "7", (), None),  # a hyphenated station token
    ("HOLLYX_NODET", "HOLLYX", "other", None, (), None),
    ("TH_SYN_GEN-APND", None, "aggregate", None, (), None),
    ("SLAP_SYN1-APND", None, "aggregate", None, (), None),
    ("AVA_AVA.SYN-APND", None, "interface", None, (), "AVA"),
    ("AZPS_SAGEPEAK500-APND", "SAGEPEAK", "pnode", None, (500.0,), "AZPS"),
    ("AZPS_TWINBUTTE345_TEPC-APND", "TWINBUTTE", "pnode", None, (345.0,), "AZPS"),
    ("AZPS_JUNIPR-APND", "JUNIPR", "pnode", None, (), "AZPS"),
])
def test_a_node_id_says_its_station_kind_and_voltage(node, station, kind, code, kvs, baa):
    p = NM.parse(node)
    assert (p.station, p.kind, p.code, p.kvs, p.baa) == (station, kind, code, kvs, baa)


def test_a_pricing_node_whose_token_is_an_aggregate_prefix_is_a_node():
    """`INT` and `RUN` are aggregate prefixes, yet `INT_GNODEX7` and `RUN_LNODEZZ9` are priced nodes with no `-APND`:
    read as aggregates, the registry would leave them out and the matcher would get no station. OASIS marks every
    aggregate pricing node `-APND`; without it the id is read by its node form."""
    assert (NM.parse("INT_GNODEX7").station, NM.parse("INT_GNODEX7").kind) == ("INT", "gen")
    assert (NM.parse("RUN_LNODEZZ9").station, NM.parse("RUN_LNODEZZ9").kind) == ("RUN", "load")
    assert NM.parse("INT_GNODEX7-APND").kind == "aggregate" and NM.parse("RUN_X-APND").aggregate
    ids = ["INT_GNODEX7", "RUN_LNODEZZ9", "TH_SYN_GEN-APND", "DLAP_SYN-APND"]
    assert [n.id for n in RG.nodes(ids, date(2026, 11, 1))] == ["INT_GNODEX7", "RUN_LNODEZZ9"]
    assert sorted(NM.stations(ids)) == ["INT", "RUN"]


def test_a_hyphenated_station_shares_its_target_and_aggregates_are_not_stations():
    """`HZLN1-1_7_B1` must not be its whole id as the station (kind other), which would keep it from its siblings, and
    -APND aggregates are not matched as stations."""
    by = NM.stations(["HZLN1-1_7_B1", "HZLN1-1_7_B2", "POD_LARCHM_2_UNIT 4-APND", "AZPS_SAGEPEAK500-APND",
                      "LARCHM_2_N001"])
    assert sorted(by) == ["HZLN1-1", "LARCHM"]
    assert [p.id for p in by["HZLN1-1"]] == ["HZLN1-1_7_B1", "HZLN1-1_7_B2"]
    assert [p.id for p in by["LARCHM"]] == ["LARCHM_2_N001"]


def test_the_package_ships_no_digit_table_and_a_table_you_build_gives_voltages():
    """The voltage digit is undocumented; a table measured on real node ids would be derived from CAISO's data, so the
    package ships none (`KV_DIGIT` is empty) and a digit reads as no voltage unless you pass a table built on your own
    files (`anchors.kv_digit_table`, `names.digit_map`)."""
    assert NM.KV_DIGIT == {}
    assert NM.parse("X_2_N1").kvs == () and NM.parse("X_7_N1").kvs == ()
    mine = {"2": (230.0,), "6": (60.0, 69.0)}  # an invented table
    assert NM.parse("X_2_N1", mine).kvs == (230.0,) and NM.parse("X_7_N1", mine).kvs == ()
    assert [p.kvs for p in NM.stations(["X_6_N1"], mine)["X"]] == [(60.0, 69.0)]
    t = pd.DataFrame({"digit": ["2", "2", "7", "7"], "kv": [230.0, 115.0, 230.0, 500.0], "rows": [9, 1, 2, 2]})
    assert NM.digit_map(t) == {"2": (230.0,)}  # a digit whose rows mostly report one voltage; 7 is split


def test_the_kv_digit_table_counts_generator_rows_by_grid_voltage():
    d = pd.DataFrame({"node": ["A_1_N1", "B_1_N1", "C_7_N1", "D_LNODE1"], "kv": [(115.0,), (115.0, 60.0), (), (69.0,)]})
    t = AN.kv_digit_table(d)
    assert {(r.digit, r.kv): r.rows for r in t.itertuples()} == {("1", 115.0): 2, ("1", 60.0): 1}


# ---- the bus dictionary and the station graph -----------------------------------------------------------------------
def test_constraint_ids_give_buses_and_edges_and_a_contingency_is_an_edge():
    ids = ["90750_OSPREY _230_90797_WILLOWBK_230_BR_1 _1", "92020- 93497 CYPRES-MAPLEF_69_BR_1_1", "7001_TL90001_XY_SPS_NG", "92208_EL CEDRO_69.0_92408_BIRCHGLN_69.0_BR_1 _1"]
    assert AN.bus_names(ids)["90750"] == ("OSPREY", 230.0)
    assert AN.bus_names(ids)["92408"] == ("BIRCHGLN", 69.0)
    targets = ["OSPREY", "WILLOWBK", "CYPRES", "MAPLEF", "ELCEDRO", "BIRCHGLN", "PINEFL", "OAKBNS"]
    rows = AN.graph_edges(ids, ["PG1 OAKBNS-PINEFL 230", "Base Case"], ["OMS 1: OSPREY-OAKBNS 500 kV Line-Osprey-500.00-ACLINESEGMENT"], targets)
    assert {(a, b, kv) for a, b, kv, _, _ in rows} == {("OSPREY", "WILLOWBK", 230.0), ("CYPRES", "MAPLEF", 69.0), ("BIRCHGLN", "ELCEDRO", 69.0), ("OAKBNS", "PINEFL", 230.0), ("OAKBNS", "OSPREY", 500.0)}
    assert all(src for *_, src in rows)


def test_a_transformer_constraint_is_not_a_line_edge():
    assert AN.graph_edges(["111_AAAAA_230_222_BBBBB_115_XF_1"], [], [], ["AAAAA", "BBBBB"]) == []


def test_station_voltages_come_from_the_bus_dictionary():
    assert AN.station_kvs(["90750_OSPREY _230_90797_WILLOWBK_230_BR_1 _1"], ["OSPREY", "OTHER"]) == {"OSPREY": {230.0}}


# ---- EIA-860 ----------------------------------------------------------------------------------------------------------
PLANTS = pd.DataFrame({"plant": [1, 2, 3, 4, 5, 6], "name": ["Almendra", "Harbors Point", "Delta Energy Center", "Desert Star Energy Center", "Desert Sun", "Far Away"],
                       "state": ["CA", "CA", "CA", "NV", "CA", "AK"], "lat": [33.77, 37.7, 38.0, 35.8, 33.5, 60.0], "lon": [-118.1, -122.4, -121.8, -115.0, -116.0, -150.0],
                       "ba": ["CISO", "CISO", "CISO", "NEVP", "CISO", "AK"], "kv": [(230.0,), (115.0,), (230.0,), (230.0,), (115.0,), ()]})


def test_a_designation_is_read_however_its_owner_typed_it():
    gens = pd.DataFrame({AN.DESIGNATION[0]: ["almend_2_pl1x3-APND", "None", "AB_1_X"], AN.DESIGNATION[1]: ["ALMEND  2  PL1X3", "ALMEND_2_PL1X3", "ZZZ"],
                         "Plant Code": ["1", "2", "3"], "Plant Name": ["Almendra", "Harbors Point", "Delta"], "Generator ID": ["1", "1", "1"], "Nameplate Capacity (MW)": ["100", "5", "9"],
                         "Technology": ["gas", "gas", "gas"]})
    d = AN.designations(gens, PLANTS, ["ALMEND_2_PL1X3", "AB_1_X", "AB1_X"])  # AB_1_X and AB1_X normalise alike: not used
    assert sorted(set(zip(d.node, d.plant))) == [("ALMEND_2_PL1X3", 1), ("ALMEND_2_PL1X3", 2)]
    assert set(d.link) == {"designation"} and set(d.station) == {"ALMEND"}


def test_a_station_token_links_to_the_one_plant_it_names():
    zones = {"ALMEND": "CISO", "DESERT": None, "HARBOR": "CISO", "DESER": "NEVP", "DESERTS": "CISO", "AB": "CISO"}
    links = AN.plant_name_links(PLANTS, ["ALMEND", "DESERT", "HARBOR", "DESER", "DESERTS", "AB"], zones)
    # DESERT (no zone) names two plants far apart; AB is too short; DESER is NEVP's, and in CISO's zone only California counts
    assert set(links.station) == {"ALMEND", "HARBOR", "DESER", "DESERTS"}
    assert set(links[links.station == "DESER"].plant) == {4} and set(links[links.station == "DESERTS"].plant) == {5}


def test_a_name_link_reads_the_plants_leading_words_only():
    """If every word of five letters or more, and every inner run of words, were a key, a token could link to a plant
    named after a street. A name link reads the plant name's leading words only."""
    assert AN.plant_variants("Palomara Wilmot Avenue Solar") == ["PALOMARAWILMOTAVENUE", "PALOMARA", "PALOMARAWILMOT"]
    plants = pd.DataFrame({"plant": [1, 2], "name": ["Palomara Wilmot Avenue Solar", "Wilmot Creek"], "state": ["CA", "CA"],
                           "lat": [34.1, 36.0], "lon": [-118.1, -120.0], "ba": ["CISO", "CISO"], "kv": [(), ()]})
    links = AN.plant_name_links(plants, ["WILMOT", "PALOMA"], {"WILMOT": "CISO", "PALOMA": "CISO"})
    assert {(r.station, r.plant) for r in links.itertuples()} == {("WILMOT", 2), ("PALOMA", 1)}


def test_name_link_references_never_build_another_stations_locality(monkeypatch):
    """A name link is weaker than a designation, so its position must not feed every other station's price locality.
    Only designation references build localities."""
    inp, _ = _inputs()
    seen = {}

    def spy(profiles, refs, *a, **k):
        seen["refs"] = dict(refs)
        return []
    real = AN.reference_positions

    def one_by_name(links):  # STATIONF's reference as a plant-name link would give it
        out = real(links)
        out["STATIONF"] = {**out["STATIONF"], "link": "name"}
        return out
    monkeypatch.setattr(AN, "reference_positions", one_by_name)
    monkeypatch.setattr(AN, "price_locality", spy)
    o = R.match(inp, folds=2)
    assert o.references["STATIONF"]["link"] == "name"  # still the station's own reference
    assert seen["refs"] and "STATIONF" not in seen["refs"] and {v["link"] for v in seen["refs"].values()} == {"designation"}


def test_a_name_link_does_not_follow_the_string_hash_seed():
    """Keys tried in a set's order would follow Python's per-process string hashing, and the first key that linked
    would win: KERNO1 (invented) would link to plants [1, 2] under some seeds and [1] under others. The exact code key
    is tried first, then the others in sorted order, so every seed gives the exact key's link."""
    code = ("import pandas as pd; from chatlmp_caiso.nodes import anchors as AN; "
            "p = pd.DataFrame({'plant': [1, 2], 'name': ['Kerno1 Solar', 'Kernos'], 'state': ['CA', 'CA'], "
            "'lat': [35.0, 35.009], 'lon': [-115.7, -115.7], 'ba': ['CISO', 'CISO'], 'kv': [(), ()]}); "
            "print(sorted(AN.plant_name_links(p, ['KERNO1'], {'KERNO1': 'CISO'}).plant))")
    got = set()
    for seed in ("0", "1", "2", "3", "5", "8"):
        out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120,
                             env=sandbox_env(PYTHONHASHSEED=seed))
        assert out.returncode == 0, out.stderr[-800:]
        got.add(out.stdout.strip())
    assert got == {"[1]"}, got


def test_a_designation_outranks_a_name_link_and_spread_plants_have_no_position():
    near = dict(lon=[-118.0, -118.001], lat=[34.0, 34.0], plant=[1, 2], plant_name=["A", "A2"], kv=[(), ()], station=["X", "X"], link=["designation", "name"])
    far = dict(lon=[-118.0, -119.0], lat=[35.0, 35.0], plant=[3, 4], plant_name=["B", "C"], kv=[(), ()], station=["Y", "Y"], link=["designation", "designation"])
    refs = AN.reference_positions(pd.DataFrame({k: near[k] + far[k] for k in near}))
    assert set(refs) == {"X"} and refs["X"]["plants"] == [1] and refs["X"]["link"] == "designation"


def _site(i, name, lon=-118.0, lat=34.0, kvs=(230.0,)):
    return Site(id=str(i), lon=lon, lat=lat, kvs=kvs, names={LEXICON.norm(name): "osm"} if name else {}, name=name)


def test_a_reference_needs_a_nearby_site_with_its_own_name():
    r = {"lon": -118.0, "lat": 34.0, "plants": [1], "names": ["Almendra"], "kv": [230.0], "link": "designation"}
    named = _site(1, "Almendra Substation", lon=-118.002)
    other = _site(2, "Other Substation", lon=-118.001)
    assert [(a.kind, a.site) for a in AN.eia_anchors({"ALMEND": r}, [named, other]).anchors] == [("site", "1")]
    assert [a.kind for a in AN.eia_anchors({"ALMEND": r}, [other]).anchors] == ["position"]  # the nearest yard is not the station
    assert [a.kind for a in AN.eia_anchors({"ALMEND": r}, [_site(3, "Almendra", kvs=(69.0,))]).anchors] == ["position"]  # a voltage contradiction
    two = [_site(1, "Almendra A", lon=-118.002), _site(2, "Almendra B", lon=-118.003)]
    assert AN.eia_anchors({"ALMEND": r}, two).report == {"position_two_named_sites": 1}


def test_the_price_locality_never_uses_a_station_or_a_reference_beside_it():
    refs = {s: {"lon": lon, "lat": 34.0, "plants": [i], "names": [s], "kv": [], "link": "designation"} for i, (s, lon) in enumerate((("A", -118.0), ("A2", -118.001), ("B", -117.5), ("C", -117.4), ("D", -117.3)))}
    x = np.array([[1.0, 0.0], [1.0, 0.0], [1.1, 0.0], [1.2, 0.0], [1.3, 0.0], [1.05, 0.0]])
    anchors = {a.target: a for a in AN.price_locality(AN.Profiles(["A", "A2", "B", "C", "D", "UNSEEN"], x), refs, k=2)}
    assert set(anchors) == {"A", "A2", "B", "C", "D", "UNSEEN"}
    assert "A2" not in anchors["A"].detail and "A " not in anchors["A"].detail  # A's twin 0.1 km away is not used for A, so A's locality stays honest
    assert anchors["UNSEEN"].kind == "locality" and anchors["UNSEEN"].source == "prices"


def test_profiles_are_per_station_and_a_station_with_no_signal_is_left_out():
    t = datetime(2026, 11, 1, 8, tzinfo=timezone.utc)
    frame = pd.DataFrame({"node": ["A_2_N1", "A_2_N2", "Z_1_N1"], "interval_end": [t, t, t], "energy": [40.0, 40.0, 0.0], "loss": [1.0, 2.0, 0.0], "congestion": [0.0, 0.0, 0.0]})
    p = AN.profiles(frame)
    assert p.station == ["A"] and p.x.tolist() == [[1.5, 0.0]]


# ---- the slice --------------------------------------------------------------------------------------------------------
def _world(names, *, lon=None, kv=230.0):
    """A chain of stations, with a junction in between the first two, as a slice's case.json and arrays."""
    n = len(names)
    lon = lon or [-118.0 - i * 0.2 for i in range(n)]
    bus_names = [*(f"{s} {kv:g}" for s in names), f"Junction 900 {kv:g}"]
    sub_names = {str(i): s for i, s in enumerate(names)} | {str(n): "P99"}
    bus = np.zeros((n + 1, 13))
    bus[:, 0], bus[:, 9] = np.arange(1, n + 2), kv
    br = [(i + 1, i + 2) for i in range(1, n - 1)] + [(1, n + 1), (n + 1, 2)]
    branch = np.zeros((len(br), 13))
    branch[:, :2] = br
    return {"bus_names": bus_names, "bus_lon": [*lon, -118.1], "bus_lat": [34.0] * (n + 1), "bus_sub": [*range(n), n], "sub_names": sub_names, "branch_kind": ["line"] * len(br), "meta": {}}, bus, branch


def test_a_slice_gives_sites_without_junctions_and_keeps_its_line_graph():
    c, bus, br = _world(["Alpha Substation", "OSM 123", "Gamma Substation"])
    sl = ST.build(c, bus, br)
    assert [s.name for s in sl.sites] == ["Alpha Substation", "", "Gamma Substation"] and sl.sites[0].names == {"ALPHA": "osm"} and sl.sites[1].names == {}
    assert isinstance(sl.graph, SiteGraph) and sl.graph.reach("0", 230.0)["1"][0] == 1  # through the junction: one hop
    assert sl.graph.reach("1", 230.0).keys() >= {"0", "2"}
    assert 60.0 in KV_CLASSES and 287.0 in KV_CLASSES


# ---- masked codes never feed the matcher: a masked offer is never attributed to a unit or a location -------------
def test_a_masked_code_is_refused():
    with pytest.raises(MaskedCodeError):
        guard([Target("800001", {"800001": "code"})], CONFIG.masked_patterns)
    guard([Target("0042XY", {"0042XY": "code"})], CONFIG.masked_patterns)  # a station token with letters is not a masked code


def test_caisos_matcher_declares_its_masked_codes_and_refuses_them_everywhere():
    """The shared guard refuses a Matcher with undeclared masked patterns, so CAISO's
    config must declare them; with it, a masked code is refused as a target, as an anchor's key, and as evidence drawn
    from a masked source, and a station token passes."""
    from chatlmp_markets.nodes import matcher as M

    sites = [Site(1, -118.0, 34.0, (230.0,), {"ALMEND": "osm"}, "Almendra")]
    assert CONFIG.masked_patterns is not None and CONFIG.masked_patterns
    M.Matcher([Target("ALMEND", {"ALMEND": "code"})], sites, config=CONFIG, lexicon=LEXICON)
    with pytest.raises(MaskedCodeError, match="undeclared"):
        M.Matcher([Target("ALMEND", {"ALMEND": "code"})], sites, config=M.MatchConfig(), lexicon=LEXICON)
    for target, anchor in ((Target("910001"), None),
                           (Target("ALMEND"), M.Anchor("910001", "position", -118.0, 34.0, source="eia860")),
                           (Target("ALMEND"), M.Anchor("ALMEND", "site", site=1, source="masked_offer:910001"))):
        with pytest.raises(MaskedCodeError):
            M.Matcher([target], sites, anchors=[anchor] if anchor else (), config=CONFIG, lexicon=LEXICON)


def test_no_target_is_ever_built_from_a_masked_id():
    with pytest.raises(MaskedCodeError):
        R.build_targets(["123456_7_N1"], {}, pd.DataFrame(columns=["station", "plant_name"]), [])


# ---- the pass ---------------------------------------------------------------------------------------------------------
def _inputs(n=6):
    """Stations with exact names at their sites, EIA-860 references, and no adjacency: too few references to measure a gate."""
    names = [f"Station{chr(65 + i)}" for i in range(n)]
    c, bus, br = _world([f"{s} Substation" for s in names])
    sl = ST.build(c, bus, br)
    t = datetime(2026, 11, 1, 8, tzinfo=timezone.utc)
    nodes = [f"{s.upper()}_2_N001" for s in names] + ["TH_SYN_GEN-APND"]
    prices = pd.DataFrame({"node": nodes, "interval_end": [t] * len(nodes), "energy": [40.0] * len(nodes),
                           "loss": [float(i) for i in range(len(nodes))], "congestion": [0.0] * len(nodes)})
    d = pd.DataFrame({"node": nodes[:n], "plant": range(1, n + 1), "plant_name": names, "lon": [s.lon for s in sl.sites], "lat": [s.lat for s in sl.sites], "kv": [(230.0,)] * n, "ba": ["CISO"] * n,
                      "station": [x.upper() for x in names], "link": ["designation"] * n, "generator": ["1"] * n, "designation": nodes[:n], "mw": [10.0] * n, "technology": ["x"] * n})
    plants = PLANTS.iloc[0:0]
    ap = [ApNode("TH_SYN_GEN-APND", "TH", "SYN", "", False, None, date(2010, 1, 1), None)]
    return R.Inputs(nodes, DAY, prices, ap, ["90750_STATIONA_230_90797_STATIONB_230_BR_1 _1"], [], [], d, plants, sl), names


def test_when_the_gate_cannot_be_measured_nothing_is_placed_and_every_station_goes_to_the_queue(tmp_path):
    inp, names = _inputs()
    o = R.match(inp, folds=2)
    assert o.gate["ok"] is None and o.result.placed == {}
    q = R.queue_rows(o)
    assert sorted(q.station) == sorted(x.upper() for x in names)
    assert q.reason.str.contains("gate not open").all() and (q.site_1 != "").all()
    summary = R.write(o, tmp_path)
    assert summary["placed"] == 0 and summary["queue"] == len(names) and (tmp_path / "queue.csv").is_file() and (tmp_path / "registry" / "nodes.csv").is_file()
    assert pd.read_csv(tmp_path / "matches.csv").empty and pd.read_csv(tmp_path / "bus_dictionary.csv").name.tolist() == ["STATIONA", "STATIONB"]


def test_a_curated_decision_is_placed_and_barred_sites_are_respected():
    inp, names = _inputs()
    s = inp.slice.sites[0]
    decisions = {"STATIONA": {"target": "STATIONA", "action": "match", "site": s.id, "lon": s.lon, "lat": s.lat, "site_name": s.name, "note": None, "provenance": "owner-curated", "decided_at": "2026-11-08T00:00:00", "actor": "owner"},
                 "STATIONB": {"target": "STATIONB", "action": "reject", "prior_site": inp.slice.sites[1].id, "prior_lon": inp.slice.sites[1].lon, "prior_lat": inp.slice.sites[1].lat, "provenance": "owner-curated", "decided_at": "2026-11-08T00:00:00", "actor": "owner"}}
    o = R.match(inp, decisions, folds=2)
    assert set(o.placements()) == {"STATIONA"} and "STATIONA" not in set(R.queue_rows(o).station)
    assert inp.slice.sites[1].id not in [x["site"] for x in o.result.scored.get("STATIONB", [])]  # the rejected site is never a candidate
    t = R.node_table(o)
    assert t[t.station == "STATIONA"].placed.all() and R.coverage(o, t)["stations"]["placed"] == 1


def test_a_curated_placement_says_who_placed_it_and_carries_no_p(tmp_path):
    """The same station placed by the owner and by an agent must not give identical matches, node_matches and registry
    rows (p 1.0, a source naming only the OASIS node list). Each names the placement's provenance (the shared
    curation's owner-curated or agent-curated), a curated row has no numeric p, and the registry's source says how its
    coordinates came."""
    inp, _ = _inputs()
    s = inp.slice.sites[0]
    out = {}
    for actor, prov in (("owner", "owner-curated"), ("some-agent", "agent-curated")):
        dec = {"STATIONA": {"target": "STATIONA", "action": "match", "site": s.id, "lon": s.lon, "lat": s.lat,
                            "site_name": s.name, "note": None, "provenance": prov, "decided_at": "2026-11-08T00:00:00",
                            "actor": actor}}
        d = tmp_path / actor
        R.write(R.match(inp, dec, folds=2), d)
        out[prov] = {f: pd.read_csv(d / f, keep_default_na=False) for f in ("matches.csv", "node_matches.csv")}
        out[prov]["registry"] = pd.read_csv(d / "registry" / "nodes.csv", keep_default_na=False)
    for prov, files in out.items():
        m = files["matches.csv"].set_index("station").loc["STATIONA"]
        assert m["review"] == prov and m["p"] == "" and m["method"] == "curated", m
        n = files["node_matches.csv"]
        assert set(n[n.station == "STATIONA"].review) == {prov}
        r = files["registry"]
        assert all(prov in x and "2026-11-08" in x for x in r[r.station == "STATIONA"].source), list(r.source)
        assert not any("curated" in x for x in r[r.station != "STATIONA"].source)
    assert not out["owner-curated"]["registry"].equals(out["agent-curated"]["registry"])


def test_why_names_the_rule_a_station_failed():
    inp, _ = _inputs()
    o = R.match(inp, folds=2)
    o.gate = {"ok": True}
    top = {"p": 0.9, "grade": "high", "policy_ok": True, "classes": "name+locality"}
    o.result.scored["STATIONA"] = [top]
    assert R.why(o, "STATIONA").startswith("p 0.900")
    o.result.scored["STATIONA"] = [{**top, "p": 0.98, "grade": "medium"}]
    assert "grade medium" in R.why(o, "STATIONA")
    o.result.scored["STATIONA"] = [{**top, "p": 0.98, "policy_ok": False}]
    assert "not two independent classes" in R.why(o, "STATIONA")
    o.result.scored["STATIONA"] = []
    assert R.why(o, "STATIONA") == "no candidate site"


def test_the_registry_loads_and_the_provider_finds_it(tmp_path, monkeypatch):
    ap = [ApNode("TH_SYN_GEN-APND", "TH", "SYN hub", "", False, None, date(2010, 1, 1), None)]
    from chatlmp_caiso.data.registry import to_registry
    reg = RG.build(["ALMEND_2_PL1X3", "ASPX_LNODEBR2", "TH_SYN_GEN-APND"], to_registry(ap), DAY, {"ALMEND_2_PL1X3": "CISO"}, {"ALMEND_2_PL1X3": (-118.1, 33.77, "Almendra")})
    path = RG.write(tmp_path / "reg", reg, DAY)
    back = load(path, "caiso")
    assert {n.id for n in back.nodes_on(DAY)} == {"ALMEND_2_PL1X3", "ASPX_LNODEBR2"}
    assert back.node("ALMEND_2_PL1X3", DAY).lon == -118.1 and back.node("ALMEND_2_PL1X3", DAY).kv is None and back.node("ALMEND_2_PL1X3", DAY).area == "CISO" and back.node("ASPX_LNODEBR2", DAY).kind == "load"
    assert back.has_aggregate("TH_SYN_GEN") and not back.nodes_on(date(2026, 10, 31))  # a node's row starts on the day it was listed
    monkeypatch.setenv(NODES_ENV, str(tmp_path / "reg"))
    assert CaisoData().nodes_dir() == path
    monkeypatch.setenv(NODES_ENV, str(tmp_path / "nowhere"))
    assert CaisoData().nodes_dir() is None
