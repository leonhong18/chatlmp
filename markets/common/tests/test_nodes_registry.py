"""The node and aggregate registry by date, on synthetic rows."""
from __future__ import annotations

from datetime import date

import pytest

from chatlmp_markets.nodes import registry as R

D = date.fromisoformat


def _reg():
    nodes = [R.Node("N1", "pnode", D("2025-01-01"), station="ALPHA", kv=138.0, source="bus model"),
             R.Node("N2", "pnode", D("2025-01-01"), D("2025-06-30"), station="BRAVO", source="bus model"),
             R.Node("N2", "pnode", D("2025-06-30"), station="BRAVO2", source="bus model"),  # renamed: ends the day it starts
             R.Node("N3", "gen", D("2025-03-01"), station="ALPHA", source="bus model")]
    aggs = [R.Aggregate("HUB", "hub", "fixed", D("2025-01-01"), source="hub definitions"),
            R.Aggregate("ZONE", "zone", "equal", D("2025-01-01"), source="zone list")]
    mem = [R.Membership("HUB", "N1", D("2025-01-01"), D("2025-05-31"), 0.5, "hub definitions"),
           R.Membership("HUB", "N2", D("2025-01-01"), D("2025-05-31"), 0.5, "hub definitions"),
           R.Membership("HUB", "N1", D("2025-06-01"), None, 1.0, "hub definitions"),
           R.Membership("ZONE", "N1", D("2025-01-01"), source="zone list"),
           R.Membership("ZONE", "N3", D("2025-03-01"), source="zone list")]
    return R.NodeRegistry("pjm", nodes, aggs, mem)


def test_lookup_by_day_and_the_boundary_rule():
    reg = _reg()
    assert reg.node("N2", D("2025-06-29")).station == "BRAVO"
    assert reg.node("N2", D("2025-06-30")).station == "BRAVO2"  # the later row takes the shared day
    assert [n.id for n in reg.nodes_on(D("2025-02-01"))] == ["N1", "N2"]
    assert [n.id for n in reg.nodes_on(D("2025-04-01"), kind="gen")] == ["N3"]
    assert reg.stations_on(D("2025-07-01")) == ["ALPHA", "BRAVO2"] and [n.id for n in reg.at_station("ALPHA", D("2025-07-01"))] == ["N1", "N3"]
    with pytest.raises(KeyError, match="no node 'N3' on 2025-01-05"):
        reg.node("N3", D("2025-01-05"))
    with pytest.raises(KeyError, match="has no node 'NX'"):
        reg.node("NX", D("2025-01-05"))


def test_weights_by_rule_and_date():
    reg = _reg()
    assert reg.weights("HUB", D("2025-02-01")) == {"N1": 0.5, "N2": 0.5}
    assert reg.weights("HUB", D("2025-07-01")) == {"N1": 1.0}
    assert reg.weights("ZONE", D("2025-02-01")) == {"N1": 1.0}
    assert reg.weights("ZONE", D("2025-04-01")) == {"N1": 0.5, "N3": 0.5}  # equal shares
    assert reg.containing("N1", D("2025-04-01")) == ["HUB", "ZONE"] and reg.containing("N2", D("2025-07-01")) == []
    assert reg.warnings == []


def test_diff_between_two_days():
    got = {(c.what, c.key, c.kind) for c in _reg().diff(D("2025-02-01"), D("2025-07-01"))}
    assert got == {("node", "N2", "changed"), ("node", "N3", "added"), ("membership", ("HUB", "N1"), "changed"),
                   ("membership", ("HUB", "N2"), "removed"), ("membership", ("ZONE", "N3"), "added")}


def test_the_registry_refuses_and_lists_every_error():
    nodes = [R.Node("N1", "pnode", D("2025-01-01"), source="x"), R.Node("N1", "pnode", D("2025-02-01"), source="x")]
    aggs = [R.Aggregate("HUB", "hub", "fixed", D("2025-01-01"), source="x")]
    mem = [R.Membership("HUB", "N1", D("2025-01-01"), source="x"), R.Membership("HUB", "NX", D("2025-01-01"), weight=1.0, source="x"),
           R.Membership("NOPE", "N1", D("2025-01-01"), weight=1.0, source="x"),
           R.Membership("HUB", "N2", D("2024-01-01"), weight=1.0, source="x")]
    nodes.append(R.Node("N2", "pnode", D("2025-01-01"), source="x"))
    with pytest.raises(R.RegistryError) as e:
        R.NodeRegistry("pjm", nodes, aggs, mem)
    msg = "\n".join(e.value.errors)
    assert "node N1: open-ended row from 2025-01-01 but a later one starts 2025-02-01" in msg
    assert "no node (or aggregate) 'NX'" in msg and "no aggregate 'NOPE'" in msg
    assert "is `fixed` and needs a weight" in msg and "membership HUB/N2 from 2024-01-01: outside its aggregate's dates" in msg
    with pytest.raises(Exception, match="kind"):
        R.Node("N1", "pnodes", D("2025-01-01"))  # a Literal is checked on construction
    with pytest.raises(Exception, match="before effective_from"):
        R.Node("N1", "pnode", D("2025-01-02"), D("2025-01-01"))


def test_fixed_weights_that_do_not_sum_to_one_are_a_warning():
    reg = R.NodeRegistry("x", [R.Node("A", "pnode", D("2025-01-01"), source="s"), R.Node("B", "pnode", D("2025-01-01"), source="s")],
                         [R.Aggregate("H", "hub", "fixed", D("2025-01-01"), source="s")],
                         [R.Membership("H", "A", D("2025-01-01"), weight=0.5, source="s"),
                          R.Membership("H", "B", D("2025-01-01"), weight=0.4, source="s")])
    assert reg.warnings == ["aggregate H on 2025-01-01: fixed weights sum to 0.9, not 1"]


def test_load_from_csv_files(tmp_path):
    (tmp_path / "nodes.csv").write_text(",".join(R.NODE_COLUMNS) + "\n"
                                        "N1,pnode,Alpha 138,ALPHA,138,PJM,AEP,,,2025-01-01,,bus model 2025-01\n"
                                        "N2,load,Bravo,BRAVO,,PJM,,,,2025-01-01,2025-12-31,bus model 2025-01\n")
    (tmp_path / "aggregates.csv").write_text(",".join(R.AGGREGATE_COLUMNS) + "\nHUB,hub,fixed,Western Hub,2025-01-01,,hub file\n")
    (tmp_path / "memberships.csv").write_text("﻿" + ",".join(R.MEMBERSHIP_COLUMNS) + "\nHUB,N1,0.25,2025-01-01,,hub file\n"
                                              "HUB,N2,0.75,2025-01-01,2025-12-31,hub file\n")
    reg = R.load(tmp_path, "pjm")
    assert reg.node("N1", D("2025-05-01")).kv == 138.0 and reg.node("N1", D("2025-05-01")).owner == "AEP"
    assert reg.weights("HUB", D("2025-05-01")) == {"N1": 0.25, "N2": 0.75}
    (tmp_path / "nodes.csv").write_text(",".join(R.NODE_COLUMNS) + "\nN1,pnode,,,,,,,,2025-13-01,,x\nN2,pnode,,,,,,,,2025-01-01,,\n")
    with pytest.raises(R.RegistryError) as e:
        R.load(tmp_path, "pjm")
    assert any("nodes.csv:2" in x for x in e.value.errors) and any("nodes.csv:3: `source` is required" in x for x in e.value.errors)
