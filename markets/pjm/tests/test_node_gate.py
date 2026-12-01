"""The node-placement gate (`nodes/pipeline.py`, `nodes/sources.py`), on small synthetic worlds (`test_nodes.py`'s). Every
station, plant, pnode id and coordinate here is invented. Each test says the defect it guards against.
"""
from __future__ import annotations

import json

from test_nodes import PNODES, _anchors, _net, _plant, _site, _station, _targets, _world

from chatlmp_pjm.nodes import build as B
from chatlmp_pjm.nodes import pipeline as P
from chatlmp_pjm.nodes import sources as S


def _st(code):
    return S.Station(code, zones={"AEP"}, kvs={138.0}, types={"GEN"})


def test_a_tie_end_counts_as_right_only_within_a_ties_length():
    """A site one circuit from the reference must not count as right at any distance (a verdict rescued 19 km from its
    plant). The far end of a tie is right within `TIE_KM` (the locality radius, 15 km) of the plant."""
    for step, want in ((0.1, "right"), (0.25, "wrong")):  # about 8.5 km and 21 km between neighbouring sites
        names, sites, graph, _ = _world(5, step=step)
        m = P.PjmMatcher(_targets(names), sites, site_graph=graph, config=P.CONFIG)
        truth = (sites[1].lon, sites[1].lat, "S1", "anchor")
        assert m._right({"site": "S2", "lon": sites[2].lon, "lat": sites[2].lat}, truth) == want, step
        m.tie_end_rule = False  # the shared rule: only the reference's own site
        assert m._right({"site": "S2", "lon": sites[2].lon, "lat": sites[2].lat}, truth) == "wrong"


def test_a_closed_gate_on_the_final_placements_places_nothing(monkeypatch):
    """`gate_final` must be enforced, not only computed. With the first gate open and the final one closed, every
    placement goes back to the queue as `gate_closed`."""
    real, finals = P.gate, []

    def gate(rep, *a, **k):  # the final holdout's gates close; the first ones are what the holdout measured
        g = real(rep, *a, **k)
        return {**g, "ok": False, "why": "closed by the test"} if any(x is rep for x in finals) else g

    holdout = P.PjmMatcher.holdout

    def tagged(self, *a, **k):
        rep = holdout(self, *a, **k)
        if any(p.method == P.ACCEPTED for p in self.placed.values()):  # the final matcher: trained on the passes
            finals.append(rep)
        return rep

    monkeypatch.setattr(P, "gate", gate)
    monkeypatch.setattr(P.PjmMatcher, "holdout", tagged)
    names, sites, graph, edges = _world()
    run = P.run(_targets(names), _net(sites, graph), _anchors(sites), edges, log=lambda *a: None)
    assert run.gate["ok"] is True and run.gate_final["ok"] is False and finals
    assert run.placed == {} and run.gate_open is False
    assert run.report["withdrawn_by_final_gate"] > 0
    reasons = {r["reason"] for r in B.queue_rows(run, {t.id: _st(t.id) for t in _targets(names)}, {})}
    assert reasons <= {"gate_closed", "no_candidate"} and "gate_closed" in reasons


def test_a_plant_found_by_name_gives_no_second_class():
    """A plant-name anchor must not also write a locality anchor: the station's name would agree with itself as name
    and as locality, the two independent classes the auto-accept rule needs. A designation keeps its locality."""
    st = {"ALPHA": _station("ALPHA", (230.0,)), "CEDAR": _station("CEDAR", (230.0,))}
    a, _ = S.anchors(st, [_plant(1, "Other", -76.0, 40.0, [("101", 100.0)]), _plant(3, "Cedar Generating Station", -76.4, 40.0)],
                     [_site(1, -76.0, 40.0), _site(3, -76.4, 40.0)], {}, PNODES)
    kinds = {(x.target, x.kind) for x in a}
    assert ("ALPHA", "locality") in kinds and ("CEDAR", "site") in kinds and ("CEDAR", "locality") not in kinds


def test_a_plant_name_two_plants_fit_at_different_places_is_no_reference():
    """Two plants fit the station's name 19 km apart ("Fern Vale" and "Fern Vale Peaker Plant"): which one is at the
    station is unknown, so neither is an anchor, and the row says why. Two plants of one name at one place still anchor
    the station."""
    st = {"FERNVALE": _station("FERNVALE", (138.0,))}
    sites = [_site(1, -79.62, 39.17, (138.0,)), _site(2, -79.59, 39.34, (138.0,))]
    two = [_plant(90001, "Fern Vale", -79.6176, 39.1707, kv=138.0),
           _plant(90002, "Fern Vale Peaker Plant", -79.5938, 39.3441, [("90418571 AEP Fern Vale CT1", 58.9)], kv=138.0)]
    a, rows = S.anchors(st, two, sites, {}, PNODES)
    assert not [x for x in a if x.target == "FERNVALE"]
    assert rows and rows[0]["station"] == "FERNVALE" and "ambiguous" in rows[0]["how"] and not rows[0]["reference"]
    near = [two[0], _plant(90003, "Fern Vale Peaker", -79.6180, 39.1712, kv=138.0)]  # about 70 m apart: one place
    a, rows = S.anchors(st, near, sites, {}, PNODES)
    assert ("FERNVALE", "site") in {(x.target, x.kind) for x in a} and rows[0]["reference"]


def test_pjms_run_refuses_a_masked_code_anchor_and_declares_its_patterns():
    """An anchor keyed by a masked offer code, or drawn from a masked source, must never feed PJM's matcher (the guard is
    chatlmp-markets'). PJM's run refuses both, and its config declares its masked patterns (an undeclared config is
    refused)."""
    import pytest
    from chatlmp_markets.nodes.matcher import MaskedCodeError, MatchConfig

    assert P.CONFIG.masked_patterns == S.MASKED and S.MASKED
    names, sites, graph, edges = _world(60)
    good = _anchors(sites)
    for bad in (S.Anchor("M10001", "site", lon=sites[0].lon, lat=sites[0].lat, site=sites[0].id, confidence="high",
                         source="eia860 plant 1", row="p1"),
                S.Anchor(good[0].target, "site", lon=sites[0].lon, lat=sites[0].lat, site=sites[0].id, confidence="high",
                         source="energy_market_offers masked", row="p1")):
        with pytest.raises(MaskedCodeError):
            P.run(_targets(names), _net(sites, graph), [*good, bad], edges, log=lambda *a: None)
    with pytest.raises(MaskedCodeError):
        P.PjmMatcher(_targets(names), sites, config=MatchConfig(blind_sources=("eia860",)))


def test_the_gate_is_reported_under_both_rules_with_what_the_reference_is(tmp_path, monkeypatch):
    """`holdout.json` carries the shared rule's verdicts beside PJM's (which decides), whether placements stand, and the
    note on what the reference can show (generator stations only; rules set after misses were read)."""
    names, sites, graph, edges = _world()
    run = P.run(_targets(names), _net(sites, graph), _anchors(sites), edges, log=lambda *a: None)
    assert run.gate_shared is not None and run.gate_final_shared is not None
    assert run.gate_shared["ok"] is True and run.gate_shared["accepted"] == run.gate["accepted"]
    assert "generator stations only" in run.holdout["reference_note"] and "after earlier holdout misses" in P.REFERENCE_NOTE
    monkeypatch.setattr(B, "coverage", lambda *a, **k: {})  # no bus model in this world
    B.outputs(run, {t.id: _st(t.id) for t in _targets(names)}, type("Bus", (), {"records": ()})(), {}, [], tmp_path,
              log=lambda *a: None)
    saved = json.loads((tmp_path / "holdout.json").read_text())
    assert {"gate", "gate_shared", "gate_final", "gate_final_shared", "placing", "reference_note"} <= set(saved)
    assert saved["placing"] is True
