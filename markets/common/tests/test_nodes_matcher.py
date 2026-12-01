"""The node matcher on synthetic registries: lexicons, scoring, the auto-accept rule and its holdout gate, and the
masked-code guard (a masked offer code never reaches the matcher). No market data: every code and name here is
invented, and `fixtures/nodes_world.py` builds a world whose truth is known."""
from __future__ import annotations

import numpy as np
import pytest

import nodes_world as W
from chatlmp_markets.nodes import graph as G
from chatlmp_markets.nodes import lexicon as L
from chatlmp_markets.nodes import matcher as M

NO_MASKED = M.MatchConfig(masked_patterns=())  # these worlds publish no masked codes, declared (there is no default)


# ---- lexicons ---------------------------------------------------------------------------------------------------
def test_norm_drops_station_words_kv_tags_and_parentheses():
    lex = L.Lexicon()
    assert lex.norm("Cedar Creek Substation (LP&L) 138 kV") == "CEDARCREEK"
    assert lex.norm("Rock & Roll Switchyard 345/138KV") == "ROCKANDROLL"
    assert lex.norm("") == lex.norm("   ") == lex.norm(None) == ""
    assert lex.words("Quarlow Northwest Switch") == lex.words("NORTHWEST QUARLOW") == {"NORTHWEST", "QUARLOW"}


def test_an_owner_lexicon_expands_its_abbreviations_and_suffixes():
    pjm = L.Lexicon(owner="pjm", expand={"JCT": "JUNCTION", "MTN": "MOUNTAIN"})
    assert pjm.norm("Bear Mtn Jct") == "BEARMOUNTAINJUNCTION" == pjm.norm("Bear Mountain Junction")
    assert L.Lexicon().norm("Bear Mtn Jct") == "BEARMTNJCT"  # the default lexicon does not
    ercot = L.Lexicon(suffixes=("SW", "SS", "C"))
    assert ercot.code_names("QXLSW") == ["QXLSW", "QXL"] and ercot.code_names("XSW") == ["XSW"]  # a stem keeps 3
    assert ercot.bus_stem("ZEPHQRY_8") == "ZEPHQRY" and ercot.bus_stem("L_QUILLOX5_1Y") == "QUILLOX"
    assert ercot.bus_stem("XANDPK1_8") == "XANDPK"
    lexes = L.Lexicons(L.Lexicon(), {"QXA": pjm.with_(owner="QXA"), "EES": L.Lexicon(owner="EES")})
    assert lexes.owner_of("QXA ZVB:345 FLOWGATE") == "QXA" and lexes.owner_of("EES:LINE 1") == "EES"
    assert lexes.owner_of("XYZ:LINE") is None and lexes.for_owner("XYZ") is lexes.default
    assert lexes.for_owner("QXA").norm("Jct") == "JUNCTION"


def test_name_tiers():
    t = L.name_tier
    assert t("CEDARCREEK", "CEDARCREEK") == 3
    assert t("CEDAR", "CEDARCREEK") == 2  # a code-side prefix of five or more
    assert t("VELMORNW", "VELMOR") == 0 and t("VELMORS", "VELMOR") == 2  # a longer code is another station
    assert t("ZEPQY", "ZEPHYRQUARRY") == 1  # an abbreviation: first two letters, a subsequence
    assert t("ZEPQY", "EPHYRQUARRY") == 0 and t("ZEP", "ZEPHYR") == 0  # other first letters; too short
    assert t("", "X") == 0
    assert L.kvs("138000;345000") == [138.0, 345.0] and L.kvs("138/69", volts=False) == [138.0, 69.0]
    assert L.kv_match(132.0, 138.0) and not L.kv_match(115.0, 138.0)


def test_code_side_names_from_buses_filings_and_a_decoder():
    rep = {}
    names = L.code_side_names(["CEDSW", "BLU"], L.Lexicon(suffixes=("SW",)), [("CEDSW", "CEDARCRK_8"), ("BLU", "BL_1")],
                              [L.FilingNames("r1", "CEDSW", "BLU", "Cedar Creek Switch", "Blue Lake")],
                              [("BLU", "Blue Lake Substation (TX)")], rep)
    assert names["CEDSW"] == {"CEDSW": "code", "CED": "code", "CEDARCRK": "psse CEDARCRK_8", "CEDARCREEK": "filing r1"}
    assert names["BLU"]["BLUELAKE"] == "filing r1" and "BL" not in names["BLU"]  # a bus stem shorter than four is out
    assert rep["psse_names"] == 1 and rep["decoder_names"] == 0  # the decoder's spelling came in through the filing


# ---- graphs -----------------------------------------------------------------------------------------------------
def test_station_graph_merges_sources_and_drops_bad_rows():
    g = G.StationGraph([("A", "B", 138, 10.0, "ctg"), ("B", "A", 132, 14.0, "bcsf"), ("A", "A", 138), ("A", "C", 12),
                        ("A", "Z", 345)], classes=(345.0, 138.0), stations={"A", "B", "C"})
    assert len(g) == 1 and g.edges[0] == G.StationEdge("A", "B", 138.0, 12.0, ("bcsf", "ctg"))
    assert g.neighbour_codes("A") == {"B"} and g.neighbours("C") == []
    assert G.kv_class(500) == 500.0 and G.kv_class(13.8) is None and G.kv_class("x") is None


# ---- the masked-offer guard ------------------------------------------------------------------------------------
def test_masked_offer_codes_never_feed_the_matcher():
    site = [M.Site(1, -97.0, 31.0, (138.0,), {"CEDAR": "osm"}, "Cedar")]
    with pytest.raises(M.MaskedCodeError, match="masked offer code"):
        M.Matcher([M.Target("12345678", {"12345678": "code"}, origin="masked_offer")], site, config=NO_MASKED)
    with pytest.raises(M.MaskedCodeError, match="undeclared"):
        M.Matcher([M.Target("CEDAR", {"CEDAR": "code"})], site)  # no patterns declared: refused, never silently open
    cfg = M.MatchConfig(masked_patterns=(r"\d{8}",))
    with pytest.raises(M.MaskedCodeError, match="pattern"):
        M.Matcher([M.Target("12345678")], site, config=cfg)
    with pytest.raises(M.MaskedCodeError, match="masked source"):
        M.guard([M.Target("CEDAR", {"CEDAR": "masked_offer 991"})])
    with pytest.raises(M.MaskedCodeError):
        M.place_anchored({"X": M.Target("X", origin="masked_offer")}, site, [], {})
    M.Matcher([M.Target("CEDAR", {"CEDAR": "code"})], site, config=cfg)  # a station name passes


# ---- scoring and the auto-accept rule --------------------------------------------------------------------------
@pytest.fixture(scope="module")
def world():
    return W.build(0)


@pytest.fixture(scope="module")
def matcher(world):
    return M.Matcher(world.targets.values(), world.sites, lexicon=W.LEX, anchors=world.anchors,
                     station_graph=world.sgraph, site_graph=world.graph, placements=world.placed, config=NO_MASKED)


@pytest.fixture(scope="module")
def evaluation(matcher):
    return matcher.holdout(folds=4, thresholds=(0.9, 0.97))


def test_the_model_learns_the_evidence(matcher, world):
    m = matcher.train()
    assert m.report["converged"] and m.n > 100
    w = dict(zip(M.FEATURES, m.w))
    assert w["graph_1hop"] > 1 and w["name_exact"] + w["name_primary"] > 1 and w["occupied"] < 0 and w["locality_far"] < 0
    S = matcher.state()
    t = world.open[0]
    scored = matcher.score(t, S, m)
    p = [s["p"] for s in scored]
    assert p == sorted(p, reverse=True) and 0 < sum(p) < 1  # "none of these" keeps the rest


def test_the_blind_holdout_opens_the_gate(evaluation):
    blind = evaluation["all"]["blind"]["0.97"]
    assert blind["accepted"] >= M.MIN_SAMPLE and blind["right"] / blind["accepted"] >= M.PRECISION
    assert evaluation["all"]["not_in_source"]["0.97"]["accepted"] == 0  # the true site removed: nothing is accepted
    assert set(evaluation["reference"]) <= {"curated", "anchor"} and evaluation["reference"]["curated"] > 100
    assert M.gate(evaluation)["ok"] is True


def test_the_pass_places_only_under_the_auto_accept_rule(matcher, world, evaluation):
    res = matcher.run(gate_report=evaluation)
    placed = res.placements()
    assert len(placed) >= 30
    assert all(p.site == world.truth[t] for t, p in placed.items())  # every automatic placement is right
    assert all(world.placed.get(t) is None for t in placed)  # never a curated target
    for top in res.placed.values():
        assert top["p"] >= M.ACCEPT and top["grade"] == "high" and top["policy_ok"]
        assert {"name", "anchor"} & set(top["classes"].split("+")) and {"adjacency", "locality"} & set(top["classes"].split("+"))
    assert {p.method for p in placed.values()} <= set(M.METHODS) and {p.review for p in placed.values()} == {"auto"}
    assert len({p.site for p in placed.values()}) == len(placed)  # one target per site
    # the rest stay suggestions for the curation queue
    rows = res.suggestions()
    assert {r["target"] for r in rows if not r["accepted"]} == set(res.scored) - {t for t, v in res.scored.items() if not v}
    assert res.report()["placed"] == len(placed)


def test_without_an_open_gate_nothing_is_placed(matcher, evaluation):
    for rep in (None, {**evaluation, "accept": 0.9},
                {**evaluation, "all": {"blind": {"0.97": {"accepted": 100, "right": 95, "precision": 0.95}}}}):
        res = matcher.run(gate_report=rep)
        assert res.placed == {} and res.gate["ok"] is not True
        assert any(v and v[0]["p"] >= M.ACCEPT for v in res.scored.values())  # it would have placed some


def test_auto_accept_needs_every_condition():
    top = {"p": 0.98, "grade": "high", "policy_ok": True}
    assert M.auto_accept(top, True)
    assert not M.auto_accept(top, None) and not M.auto_accept(top, False)
    assert not M.auto_accept({**top, "p": 0.969}, True)
    assert not M.auto_accept({**top, "grade": "medium"}, True)
    assert not M.auto_accept({**top, "policy_ok": False}, True)


# ---- a hand-made world: rivals, adjacency, curated and rejected targets ------------------------------------------
def _small(neighbour_placed: bool, rival: bool = True, barred=None):
    """Target U is called CEDAR; two OSM sites are named Cedar (site 30 here, site 31 60 km away, when `rival`).
    Its published neighbour A sits at Alpha (site 10), one 138 kV hop from site 30."""
    sites = [M.Site(10, -97.0, 31.0, (138.0,), {"ALPHA": "osm"}, "Alpha", graph_key="S10"),
             M.Site(30, -96.9, 31.06, (138.0,), {"CEDAR": "osm"}, "Cedar", graph_key="S30"),
             M.Site(40, -96.8, 31.1, (138.0,), {"DELTA": "osm"}, "Delta", graph_key="S40")]
    if rival:
        sites.append(M.Site(31, -96.4, 31.4, (138.0,), {"CEDAR": "osm"}, "Cedar"))
    g = G.SiteGraph.from_tables([("S10", 138, "station"), ("S30", 138, "station"), ("S40", 138, "station")],
                                [(0, 1, 11.0), (1, 2, 12.0)])
    targets = [M.Target("A", {"ALPHA": "code"}, frozenset({138.0}), "Z"), M.Target("U", {"CEDAR": "code"}, frozenset({138.0}), "Z")]
    placed = {"A": M.Placement("A", 10, -97.0, 31.0, "curated", "curated")} if neighbour_placed else {}
    sg = G.StationGraph([("U", "A", 138.0)])
    m = M.Matcher(targets, sites, anchors=[M.Anchor("U", "locality", -96.91, 31.07, radius_km=20.0, source="county")],
                  station_graph=sg, site_graph=g, placements=placed, barred=barred, config=NO_MASKED)
    return m


def _model(**w):
    base = {"name_exact": 4.0, "name_primary": 2.0, "graph_1hop": 3.0, "locality_far": -20.0, "volt_match": 1.0,
            "zone_share": 1.0, "occupied": -3.0, **w}
    return M.Model(np.array([base.get(f, 0.0) for f in M.FEATURES]), 4.0)


def test_a_same_name_rival_holds_the_grade_unless_adjacency_singles_the_site_out():
    m = _small(neighbour_placed=False)
    top = m.score("U", m.state(), _model())[0]
    assert top["site"] == 30 and top["p"] >= M.ACCEPT and top["policy_ok"] and top["grade"] == "medium"
    assert m.run(_model(), gate_report=None, force=True).placed == {}  # even with the gate forced open
    m = _small(neighbour_placed=True)
    top = m.score("U", m.state(), _model())[0]
    assert top["site"] == 30 and top["grade"] == "high" and "adjacency" in top["classes"]
    res = m.run(_model(), force=True)
    assert list(res.placed) == ["U"] and res.placements()["U"].method == "match-graph"
    assert any(e.startswith("graph: 1-hop 138 kV from A") for e in res.placed["U"]["evidence"])
    assert "A" not in res.placed and "A" not in res.scored  # a curated target is never scored


def test_a_name_alone_is_not_placed():
    m = _small(neighbour_placed=False, rival=False)
    m.anchors.clear()
    top = m.score("U", m.state(), _model(name_exact=12.0))[0]
    assert top["p"] > 0.99 and top["grade"] == "high" and not top["policy_ok"] and top["classes"] == "name"
    assert m.run(_model(name_exact=12.0), force=True).placed == {}


def test_a_rejected_site_is_barred_and_its_target_held():
    m = _small(neighbour_placed=True, barred={"U": [(30, np.nan, np.nan)]})
    assert all(s["site"] != 30 for s in m.score("U", m.state(), _model()))
    m = _small(neighbour_placed=True)
    m.held.add("U")  # a curated reject: still scored for the queue, never placed
    res = m.run(_model(), force=True)
    assert res.placed == {} and res.scored["U"][0]["site"] == 30
    m = _small(neighbour_placed=True, barred={"U": [(None, np.nan, np.nan)]})
    assert m.score("U", m.state(), _model()) == []


def test_an_anchor_id_plus_locality_from_one_record_is_one_class():
    sites = [M.Site(1, -97.0, 31.0, (138.0,), {}, "Unnamed")]
    a = [M.Anchor("U", "site", -97.0, 31.0, 1, "high", "decoder", row="dec:U"),
         M.Anchor("U", "locality", -97.01, 31.0, radius_km=10.0, source="decoder county", row="dec:U")]
    m = M.Matcher([M.Target("U", {}, frozenset({138.0}))], sites, anchors=a, config=NO_MASKED)
    top = m.score("U", m.state(), _model(anchor_id=8.0))[0]
    assert top["classes"] == "anchor+locality" and not top["policy_ok"]
    m = M.Matcher([M.Target("U", {}, frozenset({138.0}))], sites, anchors=[a[0], M.Anchor(**{**a[1].__dict__, "row": "tpit:U"})],
                  config=NO_MASKED)
    assert m.score("U", m.state(), _model(anchor_id=8.0))[0]["policy_ok"]


def test_the_pass_is_deterministic(world):
    a = M.Matcher(world.targets.values(), world.sites, lexicon=W.LEX, anchors=world.anchors, station_graph=world.sgraph,
                  site_graph=world.graph, placements=world.placed, config=NO_MASKED)
    r1, r2 = a.run(_model(), force=True), a.run(_model(), force=True)
    assert {t: v["site"] for t, v in r1.placed.items()} == {t: v["site"] for t, v in r2.placed.items()}
