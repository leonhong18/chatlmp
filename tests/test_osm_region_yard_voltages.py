"""A way that carries two voltages through a yard (`osm_region/network.py`, mid-span splits) is cut there only for the
voltages the yard supports: its OSM voltage tag, or a line of that voltage ending in it. The whole way was cut, so a
345/138 kV way passing a yard tagged 138 kV gave the yard a 345 kV bus and a 345/138 kV 600 MVA bank no record
shows."""
import numpy as np

from test_osm_region import key, net_of, way, yard


def _transformers_at(net, node: str) -> int:
    b = net.branches
    names = net.buses.node.to_numpy()
    return int(np.sum((b.kind == "transformer") & (names[b.f.to_numpy()] == node)))


def _levels(net, node: str) -> set[float]:
    return set(net.buses.kv[net.buses.node == node])


def test_a_two_voltage_way_through_a_single_voltage_yard_makes_no_transformer_there():
    subs = [yard(100, 0, 0, v="345000;138000"), yard(101, 10, 0, v="138000"), yard(102, 20, 0, v="345000;138000")]
    net = net_of([way(1, [(0, 0), (20, 0)], v="345000;138000", circuits="2")], subs)
    assert _levels(net, key(101)) == {138.0}
    assert _transformers_at(net, key(101)) == 0
    lines = net.branches[net.branches.kind == "line"]
    names = net.buses.node.to_numpy()
    ends = {(names[f], names[t], kv) for f, t, kv in zip(lines.f, lines.t, lines.kv)}
    assert {frozenset(e[:2]) for e in ends if e[2] == 345.0} == {frozenset({key(100), key(102)})}  # 345 passes by
    assert {frozenset(e[:2]) for e in ends if e[2] == 138.0} == {frozenset({key(100), key(101)}),
                                                                   frozenset({key(101), key(102)})}


def test_a_yard_tagged_with_both_voltages_is_still_cut_for_both():
    subs = [yard(100, 0, 0, v="345000;138000"), yard(101, 10, 0, v="345000;138000"),
            yard(102, 20, 0, v="345000;138000")]
    net = net_of([way(1, [(0, 0), (20, 0)], v="345000;138000", circuits="2")], subs)
    assert _levels(net, key(101)) == {345.0, 138.0}
    assert _transformers_at(net, key(101)) >= 1


def test_a_voltage_whose_own_line_ends_in_the_yard_is_cut_there_too():
    """The yard's tag lists 138 kV only, but a 345 kV line ends in it: 345 kV is there, so the passing way is cut for
    345 kV as well, and the yard keeps its bank."""
    subs = [yard(100, 0, 0, v="345000;138000"), yard(101, 10, 0, v="138000"), yard(102, 20, 0, v="345000;138000"),
            yard(103, 10, 10, v="345000")]
    lines = [way(1, [(0, 0), (20, 0)], v="345000;138000", circuits="2"), way(2, [(10, 0), (10, 10)], v="345000")]
    net = net_of(lines, subs)
    assert _levels(net, key(101)) == {345.0, 138.0}
    assert _transformers_at(net, key(101)) >= 1
