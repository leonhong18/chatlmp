"""The node registry's parts on invented names and numbers: the location grammar, the lexicon, the electrical locality,
the dated registry rows, the input guard and how the registry is served. Nothing here comes from a market file."""
from __future__ import annotations

import json
import subprocess
import sys
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd
import pytest
from chatlmp_markets.nodes import Anchor, MaskedCodeError, Matcher, Site, Target
from chatlmp_markets.nodes.registry import load

import kit

from chatlmp_ieso.data.market_data import NODES_ENV, IesoData
from chatlmp_ieso.data.prices import NodalPrice
from chatlmp_ieso.nodes import build as B
from chatlmp_ieso.nodes import config as C
from chatlmp_ieso.nodes import electrical as E
from chatlmp_ieso.nodes import lexicon as X
from chatlmp_ieso.nodes import sources as Sr
from chatlmp_ieso.nodes.locations import parse, resource_kind
from chatlmp_ieso.nodes.sources import family_key

GO_LIVE = date(2025, 5, 1)


# ---- the location grammar -------------------------------------------------------------------------------------------
@pytest.mark.parametrize("name,station,kind,kv", [
    ("ALPHAPORT-LT.G1", "ALPHAPORT", "gen", None),
    ("ALPHAPORT-LT.AG_T1", "ALPHAPORT", "gen", None),
    ("ALPHAPORT-LT.BATT_TG2", "ALPHAPORT", "gen", None),
    ("ALPHAPORT-LT.BATT_LF1", "ALPHAPORT", "load", None),
    ("BETAVLE-LT.T1_LF", "BETAVLE", "load", None),
    ("BETAVLE-LT.LFBY", "BETAVLE", "load", None),
    ("BETAVLE-LT_H1", "BETAVLE", "gen", None),
    ("BETACTS-115.T1_LFA", "BETACTS", "load", 115.0),
    ("GAMMA-TWIN-LT.AG12", "GAMMA-TWIN", "gen", None),
    ("DELTA-230:LMP", "DELTA", "bus", 230.0),
    ("DELTA-230.REFERENCE:LMP", "DELTA", "bus", 230.0),
    ("EPSILONMILL-LOADS", "EPSILONMILL", "load", None),
    ("ALPHAPORT-LT.ACMEAGG_DRA", "ALPHAPORT", "other", None),
    ("ALPHAPORT-LT.T1_LF_DRA", "ALPHAPORT", "other", None),
])
def test_a_location_reads_as_station_kind_and_voltage(name, station, kind, kv):
    p = parse(name)
    assert (p.station, p.kind, p.kv) == (station, kind, kv)


@pytest.mark.parametrize("name", ["ONTARIO_ZONAL_PRICE", "ONTARIO_ZONAL_PRICE_REF", "ALPHA_GEN:PZ", "BETA_LOAD:PZ"])
def test_an_aggregate_has_no_station(name):
    p = parse(name)
    assert p.station is None and p.kind == "zone"


def test_a_name_of_no_known_shape_is_kept_and_marked():
    p = parse("STRANGENAME")
    assert (p.station, p.kind) == ("STRANGENAME", "other")


def test_a_resource_that_fits_no_pattern_is_other():
    assert resource_kind("X-1") == "other"


# ---- the lexicon ----------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("name,expected", [
    ("Almost Lake TS", "ALMOSTLAKE"), ("Saint Foo Transformer Station", "STFOO"), ("Foo Generating Station", "FOO"),
    ("Foo Wind Energy Centre", "FOO"), ("Hydro One", ""), ("Foo Jct.", "FOO")])
def test_a_site_name_normalises_to_its_identity(name, expected):
    assert X.LEXICON.norm(name) == expected


def test_a_code_stands_for_its_stem_and_its_long_spelling():
    assert {"BAYVLE", "BAYVILLE"} <= set(X.code_names("BAYVLE"))
    assert "CRESTLAKE" in X.code_names("CRESTLK")
    assert "FOOBAR" in X.code_names("FOOBARCTS")
    assert "MOUNTAINROCK" in X.code_names("MTNROCK")
    assert "FOOBAR" in X.code_names("FOOBAR2")


def test_a_battery_code_does_not_stand_for_the_station_it_is_named_after():
    assert "FOOBAR" not in X.code_names("FOOBARBESS")
    assert X.FAMILY_LEXICON.code_names("FOOBARBESS")[-1] == "FOOBAR"  # but they are one family
    assert X.LEXICON.norm("Foobar BESS") == "FOOBARBESS"  # a published storage name keeps what it is
    assert X.LEXICON.norm("Foobar Energy Storage") == "FOOBARENERGYSTORAGE"


def test_a_site_drops_a_leading_persons_name():
    assert X.site_aliases("Sir Bar Foo 2 Generating Station") == ["FOO 2 GENERATING STATION"]
    assert X.site_aliases("R. H. Foo Generating Station") == ["FOO GENERATING STATION"]  # initials, generic
    assert X.site_aliases("Foo TS") == []


def test_a_plant_tail_is_a_named_weak_source():
    assert X.plant_tails("Ridge Canyon Generating Station") == ["CANYON"]
    assert X.plant_tails("Foo Ridgeway Canyon Wind Farm") == ["CANYON", "RIDGEWAY CANYON"]
    assert X.plant_tails("Foo Bar Baz Wind Farm") == []  # both words too short to identify anything
    assert X.plant_tails("Solo") == []
    assert all(t != "NORTH" for t in X.plant_tails("Grand Bend North"))
    assert X.TAIL_SOURCE not in C.CONFIG.primary_sources  # a tail can never earn a high grade by itself


def _network_files(tmp_path):
    """A tiny rebuilt network in the shape of the core's tables: two yards close together, one far, one junction."""
    pd.DataFrame({"key": ["S1", "S2", "S3", "J1", "X9"], "kind": ["station", "station", "station", "junction", "station"],
                  "name": ["Northfield TS", "Southfield SS", None, None, "Elsewhere TS"], "lon": [-80.0, -80.0, -85.0, -80.0, -70.0],
                  "lat": [44.0, 44.02, 48.0, 44.01, 45.0], "area": ["IESO", "IESO", "IESO", "IESO", "NYISO"]}
                 ).to_parquet(tmp_path / "decisions.parquet")
    pd.DataFrame({"key": ["S1", "S2", "S3", "X9"], "name": ["Northfield TS", "Southfield SS", None, "Elsewhere TS"], "kvs": [[230.0]] * 4}
                 ).to_parquet(tmp_path / "stations.parquet")
    pd.DataFrame({"node": ["S1", "S2", "S3", "J1", "X9"], "kv": [230.0, 230.0, 115.0, 230.0, 230.0]}).to_parquet(tmp_path / "buses.parquet")
    pd.DataFrame({"f": [0, 3, 0], "t": [3, 1, 4], "kind": ["line", "line", "line"], "km": [1.0, 1.5, 9.0]}).to_parquet(tmp_path / "branches.parquet")
    return tmp_path / "decisions.parquet", tmp_path / "stations.parquet", tmp_path / "buses.parquet", tmp_path / "branches.parquet"


def test_a_plants_name_goes_to_its_nearest_yard_only(tmp_path):
    dec, sta, bus, _ = _network_files(tmp_path)
    plant = Sr.Plant(1, "Planta Generating Station", -80.0, 44.004, "hydro", 50.0)  # 0.4 km from S1, 1.8 km from S2
    sites = {s.id: s for s in Sr.network_sites(dec, sta, bus, [plant])}
    assert set(sites) == {"S1", "S2", "S3"}  # another market's yard and the junction are not candidates
    assert sites["S1"].names["PLANTA"] == "osm-plant" and "PLANTA" not in sites["S2"].names
    assert sites["S1"].names["NORTHFIELD"] == "osm" and sites["S1"].graph_key == "S1"


def test_a_plant_between_two_yards_of_one_complex_names_both(tmp_path):
    dec, sta, bus, _ = _network_files(tmp_path)
    plant = Sr.Plant(1, "Planta Generating Station", -80.0, 44.0095, "hydro", 50.0)  # 1.1 and 1.2 km: the same complex
    sites = {s.id: s for s in Sr.network_sites(dec, sta, bus, [plant])}
    assert sites["S1"].names["PLANTA"] == sites["S2"].names["PLANTA"] == "osm-plant"


def test_the_network_graph_keeps_the_market_and_walks_through_junctions(tmp_path):
    dec, _, bus, br = _network_files(tmp_path)
    g = Sr.network_graph(dec, bus, br)
    assert g.sites() == {"S1", "S2", "S3"}
    assert g.reach("S1", 230.0) == {"S2": (1, 2.5)}  # through J1; the line to the other market's yard is gone


def test_a_generator_family_drops_its_unit():
    assert family_key("ALPHA-G1") == "ALPHA"
    assert family_key("ALPHA-LT.AG_T1") == "ALPHA"
    assert family_key("ALPHA-T1") == "ALPHA"
    assert family_key("BOW RIDGE 2") == "BOW RIDGE 2"


# ---- electrical locality --------------------------------------------------------------------------------------------
HOURS = [datetime(2026, 1, 1) + timedelta(hours=h) for h in range(24)]


def _records(loc: str, loss: float, wiggle: float, cong: float = 0.0, reference: float = 50.0):
    out = []
    for i, h in enumerate(HOURS):
        lf = loss + wiggle * np.sin(i)
        out.append(NodalPrice(h, 3600, loc, 0.0, lf * reference, cong * reference, reference))
    return out


def test_factors_divide_by_the_reference_and_skip_small_ones():
    r = _records("A-LT.G1", 0.02, 0.0)
    r.append(NodalPrice(HOURS[-1] + timedelta(hours=1), 3600, "A-LT.G1", 0.0, 9.0, 0.0, 1.0))  # a near-zero reference
    F = E.factors(r, {"A-LT.G1": "A"})
    assert F.stations == ("A",) and F.ell.shape == (1, 24)
    assert np.allclose(F.ell, 0.02)


def _world():
    rec = _records("N1-LT.G1", 0.0200, 0.01) + _records("N2-LT.G1", 0.0204, 0.01) + _records("FAR-LT.G1", -0.05, 0.03)
    rec += _records("CONG-LT.G1", 0.0200, 0.01, 0.2)
    rec += _records("TARGET-LT.T1_LF", 0.0202, 0.01) + _records("TARGETBESS-LT.BATT_LF", 0.0202, 0.01)
    of = {"N1-LT.G1": "N1", "N2-LT.G1": "N2", "FAR-LT.G1": "FAR", "CONG-LT.G1": "CONG", "TARGET-LT.T1_LF": "TARGET",
          "TARGETBESS-LT.BATT_LF": "TARGETBESS"}
    return E.factors(rec, of)


FAMILY = {"N1": "N1", "N2": "N2", "FAR": "FAR", "CONG": "CONG", "TARGET": "TARGET", "TARGETBESS": "TARGET"}


def test_a_locality_sits_on_the_electrical_neighbours():
    F = _world()
    pos = {"N1": (-80.0, 44.0), "N2": (-80.1, 44.1), "FAR": (-90.0, 50.0)}
    a = E.locality(F, pos, FAMILY)["TARGET"]
    assert a.kind == "locality" and a.source == E.SOURCE
    assert -80.15 < a.lon < -79.95 and 43.95 < a.lat < 44.15
    assert a.radius_km >= C.ELECTRICAL.bins[0][1]
    assert "N1" in a.detail and "FAR" not in a.detail


def test_a_locality_names_the_stations_it_rests_on():
    """The anchor's `basis` is the placed neighbours its centre is the median of, so the blind holdout can hide
    it with them."""
    F = _world()
    a = E.locality(F, {"N1": (-80.0, 44.0), "N2": (-80.1, 44.1), "FAR": (-90.0, 50.0)}, FAMILY)["TARGET"]
    assert set(a.basis) == {"N1", "N2"}


def test_a_locality_needs_enough_shared_hours():
    """A station priced in one hour that equals a placed station's there is no neighbour (an RMS of 0.0000 over
    one hour gave a 30 km locality); the same station priced in every hour, close to it, is."""
    full = _records("B-LT.G1", 0.02, 0.01)
    one = _records("C-LT.G1", 0.02, 0.01)[:1]
    F = E.factors(full + one, {"B-LT.G1": "B", "C-LT.G1": "C"})
    fam = {"B": "B", "C": "C"}
    assert np.isnan(E.rms(F.ell[1], F.ell[0], C.ELECTRICAL.min_hours))
    assert "C" not in E.locality(F, {"B": (-80.0, 44.0)}, fam)
    assert E.edges(F, fam) == []
    half = _records("C-LT.G1", 0.0202, 0.01)[: C.ELECTRICAL.min_hours]
    F = E.factors(full + half, {"B-LT.G1": "B", "C-LT.G1": "C"})
    assert E.locality(F, {"B": (-80.0, 44.0)}, fam)["C"].basis == ("B",)


def test_a_station_is_not_its_own_familys_evidence():
    F = _world()
    assert "TARGET" not in E.locality(F, {"TARGETBESS": (-80.0, 44.0)}, FAMILY)


def test_congestion_that_differs_is_not_a_neighbour():
    F = _world()
    assert "TARGET" not in E.locality(F, {"CONG": (-80.0, 44.0)}, FAMILY)


def test_too_far_electrically_means_no_locality():
    F = _world()
    assert "TARGET" not in E.locality(F, {"FAR": (-90.0, 50.0)}, FAMILY)


def test_a_wider_bin_gives_a_wider_radius():
    rec = _records("REF-LT.G1", 0.02, 0.01) + _records("NEAR-LT.G1", 0.0208, 0.01) + _records("MID-LT.G1", 0.0215, 0.01)
    F = E.factors(rec, {"REF-LT.G1": "REF", "NEAR-LT.G1": "NEAR", "MID-LT.G1": "MID"})
    fam = {s: s for s in F.stations}
    out = E.locality(F, {"REF": (-80.0, 44.0)}, fam)
    assert out["NEAR"].radius_km == C.ELECTRICAL.bins[0][1]
    assert out["MID"].radius_km == C.ELECTRICAL.bins[1][1]


# ---- what must never feed the matcher -------------------------------------------------------------------------------
def test_a_masked_offer_code_is_refused():
    site = Site("s", -80.0, 44.0, names={"FOO": "osm"})
    with pytest.raises(MaskedCodeError):
        Matcher([Target("X123", names={"X123": "code"}, origin="masked_offer")], [site], config=C.CONFIG)


def test_the_masked_guard_is_declared_and_covers_anchors():
    """Through IESO's own config: it declares its masked patterns (none: IESO publishes no offers), so the shared
    Matcher builds, an undeclared config is refused, and an anchor drawn from a masked source is refused, not only a
    target (chatlmp-markets' guard at the pin)."""
    from dataclasses import replace

    site = Site("s", -80.0, 44.0, names={"FOO": "osm"})
    target = Target("FOO", names={"FOO": "code"})
    assert C.CONFIG.masked_patterns == ()
    Matcher([target], [site], config=C.CONFIG)
    with pytest.raises(MaskedCodeError, match="undeclared"):
        Matcher([target], [site], config=replace(C.CONFIG, masked_patterns=None))
    leak = Anchor("FOO", "site", -80.0, 44.0, "s", "high", "masked-offer", "a masked offer's position")
    with pytest.raises(MaskedCodeError):
        Matcher([target], [site], anchors=[leak], config=C.CONFIG)


@pytest.mark.parametrize("kind", sorted(C.FORBIDDEN_INPUTS))
def test_a_forbidden_input_kind_is_refused(kind):
    with pytest.raises(ValueError, match="may not feed the matcher"):
        C.check_inputs(["ieso-public-report", kind])


def test_only_the_listed_inputs_are_allowed():
    C.check_inputs(C.ALLOWED_INPUTS)
    assert not C.ALLOWED_INPUTS & C.FORBIDDEN_INPUTS


def test_the_rule_keeps_the_shared_thresholds():
    from chatlmp_markets.nodes import ACCEPT, MIN_SAMPLE, PRECISION
    assert (C.CONFIG.accept, C.CONFIG.precision, C.CONFIG.min_sample) == (ACCEPT, PRECISION, MIN_SAMPLE)


# ---- the dated registry ---------------------------------------------------------------------------------------------
DAYS = [date(2026, 3, 1), date(2026, 3, 2), date(2026, 3, 3)]
SEEN = {"A-LT.G1": DAYS, "B-LT.T1_LF": DAYS[1:], "C-LT.T1_LF": DAYS[:2], "D-230:LMP": DAYS, "BIG:PZ": DAYS,
        "ONTARIO_ZONAL_PRICE": DAYS}


def _rows():
    return B.node_rows(SEEN, GO_LIVE, {"A": B.Placed(-80.0, 44.0)}, externals={"XA.ONE_XASI": DAYS[0]})


def test_dating_follows_the_files():
    rows = {r["id"]: r for r in _rows()}
    assert rows["A-LT.G1"]["effective_from"] == GO_LIVE.isoformat() and rows["A-LT.G1"]["effective_to"] == ""
    assert rows["B-LT.T1_LF"]["effective_from"] == "2026-03-02"
    assert rows["C-LT.T1_LF"]["effective_to"] == "2026-03-02"
    assert rows["A-LT.G1"]["lon"] and not rows["B-LT.T1_LF"]["lon"]
    assert rows["XA.ONE_XASI"]["kind"] == "external"
    assert "BIG:PZ" not in rows and "ONTARIO_ZONAL_PRICE" not in rows


def test_the_rows_load_through_the_shared_registry(tmp_path):
    aggs = B.zone_aggregates(list(SEEN), ["EAST", "WEST"], "<ZONE>:HUB", GO_LIVE, "file", "manual")
    B.write(tmp_path, _rows(), aggs)
    reg = load(tmp_path, market="ieso")
    assert {n.id for n in reg.nodes_on(DAYS[0])} == {"A-LT.G1", "C-LT.T1_LF", "D-230:LMP", "XA.ONE_XASI"}
    assert reg.node("A-LT.G1", DAYS[2]).lon == -80.0
    assert reg.aggregate("EAST:HUB", DAYS[0]).kind == "hub"
    assert reg.aggregate("BIG:PZ", DAYS[0]).kind == "zone"
    assert reg.members("ONTARIO_ZONAL_PRICE", DAYS[0]) == []  # IESO publishes no membership


def _nodes_cli(tmp_path, **extra):
    env = kit.env(tmp_path / "files", CHATLMP_AGENT_DATA=str(tmp_path / "agent"), **extra)
    p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", "markets", "nodes", "--market", "ieso"],
                       capture_output=True, text=True, env=env, timeout=180, stdin=subprocess.DEVNULL)
    return p.returncode, json.loads(p.stdout.strip().splitlines()[-1])


def test_the_op_serves_the_registry_and_refuses_with_the_reason_without_it(tmp_path):
    aggs = B.zone_aggregates(list(SEEN), ["EAST"], "<ZONE>:HUB", GO_LIVE, "file", "manual")
    B.write(tmp_path / "reg", _rows(), aggs)
    code, out = _nodes_cli(tmp_path, CHATLMP_IESO_NODES=str(tmp_path / "reg"))
    assert code == 0, out
    assert out["nodes"] == 4 and out["placed"] == 1
    assert {a["id"] for a in out["aggregates"]} >= {"EAST:HUB", "BIG:PZ", "ONTARIO_ZONAL_PRICE"}
    code, out = _nodes_cli(tmp_path)
    assert code != 0
    assert out["error"]["code"] == "unavailable" and NODES_ENV in out["error"]["message"]


def test_the_registry_is_read_from_its_folder(tmp_path, monkeypatch):
    monkeypatch.delenv(NODES_ENV, raising=False)
    d = IesoData(tmp_path)
    assert d.nodes_dir() is None
    assert NODES_ENV in d.no_data_reason("nodes_dir")
    B.write(tmp_path / "reg", _rows(), [])
    monkeypatch.setenv(NODES_ENV, str(tmp_path / "reg"))
    assert d.nodes_dir() == tmp_path / "reg"
    monkeypatch.setenv(NODES_ENV, str(tmp_path / "missing"))
    assert d.nodes_dir() is None
