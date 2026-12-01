"""The matching pipeline on an invented province: stations, yards, plants and price series all made up here, with a
known answer. It holds the rule end to end: nothing is placed behind a shut gate, an accepted match needs its second
evidence class, a same-name yard far from a station's electrical neighbours is not accepted, and what is left over
reaches the queue with a reason."""
from __future__ import annotations

from datetime import datetime, timedelta

import numpy as np
import pytest
from chatlmp_markets.nodes import Placement, Site

from chatlmp_ieso.data.prices import NodalPrice
from chatlmp_ieso.nodes import config as C
from chatlmp_ieso.nodes import electrical as E
from chatlmp_ieso.nodes import pipeline as Pl
from chatlmp_ieso.nodes.locations import parse

HOURS = [datetime(2026, 1, 1) + timedelta(hours=h) for h in range(96)]
PREFIX = "BCDFGHJKLMNPRSTVWZ"
N_PAIRS = 70  # pairs of stations next to each other on one piece of network


def _word(i: int) -> str:
    """A made-up station name, the same for the same number."""
    a, b, c = PREFIX[i % 18], PREFIX[(i // 18) % 18], PREFIX[(i // 324) % 18]
    return f"{a}OR{b}AL{c}EN"


def _series(group: int, rng) -> np.ndarray:
    """A group's loss factors: its own level and its own hour-to-hour shape."""
    base = 0.002 + 0.0035 * group
    return base + 0.0015 * np.sin(np.arange(96) * (0.3 + group * 0.11))


def _records(loc: str, ell: np.ndarray, reference: float = 50.0) -> list[NodalPrice]:
    return [NodalPrice(h, 3600, loc, reference * (1 + e), e * reference, 0.0, reference) for h, e in zip(HOURS, ell)]


class World:
    """Each group has two stations about 8 km apart on one piece of network, a yard per station, and a decoy."""

    def __init__(self, n_pairs: int = N_PAIRS):
        rng = np.random.default_rng(3)
        self.locations, self.records, self.sites, self.gens, self.plants_at = [], [], [], [], {}
        self.truth: dict[str, str] = {}
        for g in range(n_pairs):
            lon, lat = -82.0 + 0.25 * (g % 14), 43.0 + 0.3 * (g // 14)
            ell = _series(g, rng)
            for k in (0, 1):
                st = _word(g * 2 + k)
                sid = f"S{g}_{k}"
                self.truth[st] = sid
                x, y = lon + 0.05 * k, lat + 0.05 * k
                self.sites.append(Site(sid, x, y, (230.0,), {st: "osm"}, st.title() + " TS"))
                loc = f"{st}-LT.G1"
                self.locations.append(loc)
                self.records += _records(loc, ell + rng.normal(0, 1e-5, 96))
                if k == 0 or g < n_pairs - 12:  # the rest are loads with no generator record
                    self.gens.append(Pl.GenFamily(st, "HYDRO", 60.0 + g))
                    self.plants_at[sid] = [Pl.SitePlant(f"{st} GS", "hydro", 60.0 + g, 0.4)]

    def parsed(self):
        return {l: parse(l) for l in self.locations}

    def run(self, **kw):
        return Pl.match(self.parsed(), self.records, self.gens, self.sites, self.plants_at, **kw)


@pytest.fixture(scope="module")
def world():
    return World()


@pytest.fixture(scope="module")
def outcome(world):
    return world.run()


def test_the_references_come_from_records(world, outcome):
    assert len(outcome.references) == len(world.gens)
    assert all(r["record"] == "gen-capability+osm-plant" for r in outcome.references.values())
    assert all(outcome.references[t]["site"] == world.truth[t] for t in outcome.references)


def test_the_blind_holdout_opens_the_gate(outcome):
    g = outcome.gate
    assert g["ok"] is True and g["accepted"] >= C.CONFIG.min_sample and g["precision"] >= C.CONFIG.precision


def test_every_accepted_match_is_right_and_has_two_classes(world, outcome):
    placed = outcome.result.placed
    assert len(placed) >= 100
    assert all(top["site"] == world.truth[t] for t, top in placed.items())
    assert all("locality" in top["classes"] and "name" in top["classes"] for top in placed.values())
    assert all(top["p"] >= C.CONFIG.accept and top["grade"] == "high" for top in placed.values())


def test_a_shut_gate_places_nothing(world):
    few = World(n_pairs=8)  # too few references for the holdout to measure anything
    out = few.run()
    assert out.gate["ok"] is None and "fewer than" in out.gate["why"]
    assert not out.result.placed


def test_a_same_name_yard_far_from_the_neighbours_is_not_accepted():
    w = World()
    st = _word(1)  # the second station of the first group, far from the decoy's position
    w.sites.append(Site("DECOY", -88.0, 49.0, (230.0,), {st: "osm"}, st.title() + " Mill TS"))
    out = w.run()
    top = out.result.placed.get(st)
    assert top is None or top["site"] != "DECOY"
    assert all(x["site"] != "DECOY" for x in out.result.placed.values())


def test_a_station_with_no_named_yard_reaches_the_queue_with_its_reason():
    w = World()
    w.locations.append("QQQQPLACE-LT.T1_LF")
    w.records += _records("QQQQPLACE-LT.T1_LF", _series(3, np.random.default_rng(0)))
    out = w.run()
    assert "QQQQPLACE" not in out.result.placed
    assert "no candidate" in Pl.queue_reason("QQQQPLACE", out.result, out.result.placed) or \
           "p " in Pl.queue_reason("QQQQPLACE", out.result, out.result.placed)


def _curated_world(review: str):
    """No generator records: every reference there is comes from curation, by `review`, on all but 30 stations."""
    w = World()
    w.gens, w.plants_at = [], {}
    by_id = {s.id: s for s in w.sites}
    stations = sorted(w.truth)[:-30]
    curated = {t: Placement(t, w.truth[t], by_id[w.truth[t]].lon, by_id[w.truth[t]].lat, "curated", "curated", "test",
                            review, by_id[w.truth[t]].name) for t in stations}
    return w, curated


def test_a_persons_decisions_are_references_and_can_open_the_gate():
    w, curated = _curated_world("owner-curated")
    out = w.run(curated=curated)
    assert out.holdout["reference"]["curated"] == len(curated)
    assert out.gate["ok"] is True and out.diagnostic is None
    assert not set(curated) & set(out.result.placed)  # never moved by the pass


def test_agent_curated_references_alone_never_open_the_gate():
    w, curated = _curated_world("agent-curated")
    out = w.run(curated=curated)
    assert out.gate["ok"] is not True and not out.result.placed
    assert "curated" not in out.holdout["reference"]
    assert out.diagnostic["reference"]["curated"] == len(curated)  # measured, and it opens nothing
    assert set(curated) <= set(out.result.scored)  # they wait in the queue with their evidence


def test_agent_labels_do_not_shape_the_evidence_for_the_gate():
    w, curated = _curated_world("agent-curated")
    alone, with_labels = w.run(), w.run(curated=curated)
    assert alone.holdout == with_labels.holdout and alone.gate == with_labels.gate


def _plant_world():
    """One target whose only record is a plant that lies beside two differently named yards."""
    gens = [Pl.GenFamily("PLANTA", "HYDRO", 100.0)]
    parsed = {"PLANTA-LT.G1": parse("PLANTA-LT.G1")}
    targets = Pl.build_targets(parsed, gens, {"PLANTA": "PLANTA"})
    return gens, targets


def test_a_plant_beside_two_differently_named_yards_is_no_reference():
    gens, targets = _plant_world()
    yards = [Site("Y1", -80.0, 44.00, (230.0,), {"PLANTA": "osm-plant"}, "Northfield TS"),
             Site("Y2", -80.0, 44.02, (230.0,), {"PLANTA": "osm-plant"}, "Southfield SS")]
    plant = Pl.SitePlant("Planta Storage", "hydro", 100.0, 1.0)
    refs, _ = Pl.references(targets, yards, gens, {"PLANTA": "PLANTA"}, {"Y1": [plant], "Y2": [plant]})
    assert refs == {}


def test_a_yard_named_for_the_plant_is_a_reference_even_with_another_yard_beside_it():
    gens, targets = _plant_world()
    yards = [Site("Y1", -80.0, 44.00, (230.0,), {"PLANTA": "osm"}, "Planta GS"),
             Site("Y2", -80.0, 44.02, (230.0,), {"OTHER": "osm"}, "Southfield SS")]
    plant = Pl.SitePlant("Planta GS", "hydro", 100.0, 0.5)
    refs, anchors = Pl.references(targets, yards, gens, {"PLANTA": "PLANTA"}, {"Y1": [plant], "Y2": [plant]})
    assert refs["PLANTA"]["site"] == "Y1" and anchors[0].kind == "site"


def test_a_plant_of_another_fuel_or_size_is_no_reference():
    gens, targets = _plant_world()
    yards = [Site("Y1", -80.0, 44.00, (230.0,), {"PLANTA": "osm"}, "Planta GS")]
    wind = Pl.SitePlant("Planta", "wind", 100.0, 0.5)
    tiny = Pl.SitePlant("Planta", "hydro", 1.0, 0.5)
    assert Pl.references(targets, yards, gens, {"PLANTA": "PLANTA"}, {"Y1": [wind]})[0] == {}
    assert Pl.references(targets, yards, gens, {"PLANTA": "PLANTA"}, {"Y1": [tiny]})[0] == {}


def test_a_bus_node_needs_its_voltage_on_the_yard():
    parsed = {"GAMMA-230:LMP": parse("GAMMA-230:LMP")}
    targets = Pl.build_targets(parsed, [], {})
    right = Site("R", -80.0, 44.0, (230.0, 115.0), {"GAMMA": "osm"}, "Gamma TS")
    wrong = Site("W", -85.0, 48.0, (115.0,), {"GAMMA": "osm"}, "Gamma DS")
    refs, _ = Pl.references(targets, [right, wrong], [], {}, {})
    assert refs["GAMMA"]["site"] == "R"


def test_electrical_pairs_become_network_adjacency():
    """Two yards joined by a line: a target electrically next to a placed one is adjacent to the other yard."""
    from chatlmp_markets.nodes import SiteGraph

    rec = _records("AA1-LT.G1", _series(1, None)) + _records("BB1-LT.G1", _series(1, None) + 2e-5)
    F = E.factors(rec, {"AA1-LT.G1": "AA1", "BB1-LT.G1": "BB1"})
    pairs = E.edges(F, {"AA1": "AA1", "BB1": "BB1"})
    assert {(a, b) for a, b, *_ in pairs} == {("AA1", "BB1"), ("BB1", "AA1")}
    assert {kv for *_ab, kv, _km, _src in pairs} == {500.0, 230.0, 115.0}
    g = SiteGraph.from_tables([("YA", 230.0, "yard"), ("YB", 230.0, "yard"), ("", 230.0, "junction")], [(0, 2, 5.0), (2, 1, 5.0)])
    assert g.reach("YA", 230.0)["YB"] == (1, 10.0)


def test_a_family_is_never_its_own_electrical_neighbour():
    rec = _records("AA-LT.G1", _series(1, None)) + _records("AABESS-LT.BATT_LF", _series(1, None))
    F = E.factors(rec, {"AA-LT.G1": "AA", "AABESS-LT.BATT_LF": "AABESS"})
    assert E.edges(F, {"AA": "AA", "AABESS": "AA"}) == []


def test_zones_group_stations_that_move_together():
    rec = []
    of = {}
    for g in range(4):
        for k in range(3):
            loc = f"Z{g}X{k}-LT.G1"
            rec += _records(loc, _series(g * 10, None))
            of[loc] = f"Z{g}X{k}"
    z = E.zones(E.factors(rec, of), 4)
    assert len(set(z.values())) == 4
    assert all(z[f"Z{g}X0"] == z[f"Z{g}X1"] == z[f"Z{g}X2"] for g in range(4))


def test_a_curated_reject_keeps_a_station_out_of_every_automatic_pass(world):
    from math import nan

    t = sorted(world.truth)[0]
    out = world.run(barred={t: [(None, nan, nan)]}, held={t})
    assert t not in out.result.placed
    assert Pl.queue_reason(t, out.result, out.result.placed, out.held) == "held by a curated reject"


def test_an_agents_rejects_never_move_the_holdout_or_open_the_gate(world, outcome, tmp_path):
    """An agent's label file rejecting references the holdout measures: AGENTS.md says agent labels never open
    the gate and an agent's reject can only withhold a placement. So the gate's holdout is the one without them, the
    pass still withholds every station rejected, and the diagnostic counts them under the all-curated rule. Wired as
    `nodes.run` wires it (`_curated`, then `match`)."""
    from chatlmp_ieso.nodes.run import _curated

    refs = sorted(outcome.references)[:20]
    labels = tmp_path / "labels.csv"
    labels.write_text("station,site,decision,note\n" + "".join(f"{t},,reject,an agent's doubt\n" for t in refs))
    placed, barred, held, *agent = _curated(labels, tmp_path / "out", world.sites)
    out = world.run(curated=placed, barred=barred, held=held, **dict(zip(("agent_barred", "agent_held"), agent)))
    assert out.holdout == outcome.holdout and out.gate == outcome.gate
    assert not set(refs) & set(out.result.placed)
    assert all(Pl.queue_reason(t, out.result, out.result.placed, out.held) == "held by a curated reject" for t in refs)
    assert out.diagnostic is not None and out.diagnostic["reference_rule"] == "all-curated"


def test_an_agents_label_never_replaces_a_persons_decision(world, outcome, tmp_path):
    """Through the label store: the store keeps one row per target, so an agent's label written over a
    person's decision would take it out of the gate's references (three person placements, then rejects of them in a
    label file, opened the gate). A person's decision stands; the run is the one with the person's rows alone."""
    from chatlmp_markets.nodes.curation import CurationStore

    from chatlmp_ieso.nodes.run import _curated

    by_id = {s.id: s for s in world.sites}
    mine = sorted(set(world.truth) - set(outcome.references))[:3]
    CurationStore(tmp_path / "out" / "curation").decide(
        [{"target": t, "action": "match", "site": world.truth[t], "lon": by_id[world.truth[t]].lon,
          "lat": by_id[world.truth[t]].lat, "site_name": by_id[world.truth[t]].name, "note": "a person's"} for t in mine],
        actor="owner", op="test")
    empty, labels = tmp_path / "none.csv", tmp_path / "labels.csv"
    empty.write_text("station,site,decision,note\n")
    labels.write_text("station,site,decision,note\n" + "".join(f"{t},,reject,an agent's doubt\n" for t in mine))

    def run(path):
        cur = _curated(path, tmp_path / "out", world.sites)
        return cur, world.run(curated=cur.placed, barred=cur.barred, held=cur.held, agent_barred=cur.agent_barred,
                              agent_held=cur.agent_held)

    alone, persons = run(empty)
    cur, out = run(labels)
    assert all(cur.placed[t].review == "owner-curated" for t in mine) and not set(mine) & cur.agent_held
    assert out.holdout == persons.holdout and out.gate == persons.gate
    assert alone.placed == cur.placed


def test_the_holdout_hides_a_locality_with_the_references_it_rests_on(outcome):
    """Every locality names the placed stations it was built from (`Anchor.basis`), so the shared holdout hides
    it whenever one of them is hidden in the fold: a held-out station is never located from a fold-mate."""
    loc = [a for a in outcome.anchors if a.kind == "locality"]
    assert loc
    for a in loc:
        assert a.basis and a.target not in a.basis and set(a.basis) <= set(outcome.references), a
        assert all(t in a.detail for t in a.basis), a


def test_a_label_file_records_matches_and_rejects_and_ignores_the_rest(tmp_path):
    from chatlmp_ieso.nodes.run import _curated

    sites = [Site("Y1", -80.0, 44.0, (230.0,), {"AA": "osm"}, "Aa TS")]
    labels = tmp_path / "labels.csv"
    labels.write_text("station,site,decision,note\nAA,Y1,match,fits\nBB,,reject,another place\nCC,,unsure,not clear\n")
    cur = _curated(labels, tmp_path / "out", sites)
    assert set(cur.placed) == {"AA"} and cur.placed["AA"].review == "agent-curated"
    # a label file is an agent's (actor agent-seed): its reject withholds a placement and is never a person's
    assert cur.agent_held == {"BB"} and "BB" in cur.agent_barred and not cur.held and not cur.barred
    again = _curated(labels, tmp_path / "out", sites)  # a second run adds nothing
    assert set(again.placed) == {"AA"} and again.agent_held == {"BB"}
    assert len((tmp_path / "out" / "curation" / "journal.jsonl").read_text().splitlines()) == 1


def test_a_label_for_a_site_not_in_the_network_is_refused(tmp_path):
    from chatlmp_ieso.nodes.run import _curated

    labels = tmp_path / "labels.csv"
    labels.write_text("station,site,decision,note\nAA,GHOST,match,fits\n")
    with pytest.raises(ValueError, match="not in the network"):
        _curated(labels, tmp_path / "out", [])


def test_a_forbidden_input_stops_the_run(world):
    with pytest.raises(ValueError, match="may not feed the matcher"):
        Pl.match(world.parsed(), world.records, world.gens, world.sites, world.plants_at,
                 input_kinds=["ieso-public-report", "non-public-model"])


def test_coverage_counts_stations_locations_and_kinds(outcome, world):
    cov = Pl.coverage(outcome.result, outcome.targets, world.sites, outcome.locations)
    assert cov["stations_total"] == N_PAIRS * 2 and cov["locations_total"] == N_PAIRS * 2
    assert cov["auto"]["stations_placed"] == len(outcome.result.placed) == cov["all"]["stations_placed"]
    assert cov["auto"]["by_kind"]["gen"]["total"] == N_PAIRS * 2
    assert cov["auto"]["stations_by_site_kv"] and cov["network_sites_by_kv"]


def test_coverage_counts_curated_stations_apart(outcome, world):
    t = next(iter(world.truth))
    s = next(x for x in world.sites if x.id == world.truth[t])
    p = Placement(t, s.id, s.lon, s.lat, "curated", "curated", "note", "agent-curated", s.name)
    cov = Pl.coverage(outcome.result, outcome.targets, world.sites, outcome.locations, {t: p})
    assert cov["all"]["stations_placed"] >= cov["auto"]["stations_placed"]
    assert cov["all"]["locations_placed"] >= cov["auto"]["locations_placed"]


def test_a_demand_response_aggregator_never_shapes_its_stations_series():
    p = {l: parse(l) for l in ("A1-LT.G1", "A1-LT.X_DRA", "B1-LT.Y_DRA")}
    stations = {l: x.station for l, x in p.items()}
    assert set(Pl.usable_for_series(p, stations)) == {"A1-LT.G1", "B1-LT.Y_DRA"}  # kept when the station has nothing else


def test_family_ties_a_battery_to_its_station():
    assert Pl.family("BETABESS1") == Pl.family("BETA")
    assert Pl.family("BETA2") == "BETA"


def test_electrical_config_bins_grow_with_distance():
    bins = C.ELECTRICAL.bins
    assert all(a[0] < b[0] and a[1] < b[1] for a, b in zip(bins, bins[1:]))
    assert E.SOURCE not in C.CONFIG.blind_sources  # a locality is what the blind holdout measures the pass with
