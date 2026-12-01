"""Area assignment and tie detection on a synthetic two-area grid (docs/interfaces.md, "Area assignment and the
interconnection cores").

Two areas, WEST and EAST, meet along lon = -90. Their polygons overlap in a band 0.2° wide, as service-territory
polygons do at a seam. Stations sit on a 6 × 4 grid; lines join grid neighbours at 138 kV and every third column at
345 kV. One 345 kV line, D–W, runs east to west entirely inside WEST but passes EAST's territory (as a long line may
cross a neighbouring utility's service territory): records keep both its ends in WEST, so it is no tie.
"""
from __future__ import annotations

import numpy as np
import pytest

from chatlmp_markets.nodes import areas as A
from chatlmp_markets.nodes.curation import CurationStore, effective

try:  # `areas.assign` runs the network package's resolver
    import chatlmp_markets.network.assign  # noqa: F401
    NETWORK = True
except ImportError:
    NETWORK = False
needs_network = pytest.mark.skipif(not NETWORK, reason="the network package is not installed")

WEST = [np.array([[-93.0, 39.0], [-89.9, 39.0], [-89.9, 42.0], [-93.0, 42.0], [-93.0, 39.0]])]
EAST = [np.array([[-90.1, 39.0], [-87.0, 39.0], [-87.0, 42.0], [-90.1, 42.0], [-90.1, 39.0]])]
LONS = [-92.5, -91.5, -90.5, -89.5, -88.5, -87.5]  # columns 0-2 west of the seam, 3-5 east
LATS = [39.5, 40.2, 40.9, 41.6]


def _grid():
    pos = {f"S{i}{j}": (LONS[i], LATS[j]) for i in range(6) for j in range(4)}
    branches = []
    for i in range(6):
        for j in range(4):
            if i < 5:
                branches.append(A.Branch(f"L{i}{j}-{i + 1}{j}", f"S{i}{j}", f"S{i + 1}{j}", 138.0))
            if j < 3:
                branches.append(A.Branch(f"L{i}{j}-{i}{j + 1}", f"S{i}{j}", f"S{i}{j + 1}", 138.0))
    for j in range(4):
        branches.append(A.Branch(f"H0{j}-3{j}", f"S0{j}", f"S3{j}", 345.0))  # columns 0 and 3: crosses the seam
    branches.append(A.Branch("D-W", "D", "W", 345.0))
    pos["D"], pos["W"] = (-90.05, 40.0), (-92.8, 40.0)  # D sits in the overlap band
    return pos, branches


def _truth(s: str) -> str:
    return "WEST" if s in ("D", "W") or int(s[1]) <= 2 else "EAST"


@needs_network
def test_records_first_then_operator_tags_then_polygons():
    pos, _ = _grid()
    stations = sorted(pos)
    # records for column 0, 3 and D-W; operator tags for columns 1 and 4; polygons for the rest
    recs = [A.AreaRecord(s, _truth(s), "roster") for s in stations if s in ("D", "W") or s[1] in "03"]
    ops = {s: ("West Power Co" if _truth(s) == "WEST" else "East Grid & Light") for s in stations if s[1:2] in ("1", "4")}
    ops["S10"] = "WEST POWER CO.;Unknown Coop"  # an unknown operator answers nothing
    got = A.assign(stations, recs, ops, {"West Power Co": "WEST", "EAST GRID AND LIGHT": "EAST"},
                   {"WEST": WEST, "EAST": EAST}, pos)
    assert {s: a.area for s, a in got.items()} == {s: _truth(s) for s in stations}
    assert {got[s].tier for s in stations if s[1:2] in ("0", "3")} == {"record"}
    assert got["S10"].tier == "operator" and got["S41"].tier == "operator"
    assert got["S20"].tier == "polygon" and got["S20"].weak and not got["S00"].weak


@needs_network
def test_conflicts_are_never_resolved_by_a_lower_source():
    pos, _ = _grid()
    recs = [A.AreaRecord("S00", "WEST", "roster"), A.AreaRecord("S00", "EAST", "eia-861")]
    got = A.assign(["S00", "S10", "D", "Z"], recs, {"S00": "East Grid", "S10": "West Power;East Grid"},
                   {"West Power": "WEST", "East Grid": "EAST"}, {"WEST": WEST, "EAST": EAST}, pos)
    assert got["S00"].area is None and got["S00"].conflict == ("EAST", "WEST") and got["S00"].tier == "record"
    assert got["S10"].area is None and got["S10"].tier == "operator" and got["S10"].conflict == ("EAST", "WEST")
    assert got["D"].area is None and got["D"].tier == "polygon" and got["D"].conflict == ("EAST", "WEST")  # the overlap
    assert got["Z"].tier == "none" and not got["Z"].assigned  # no position, no record
    # a curated area stands above everything
    got = A.assign(["S00"], recs, curated={"S00": "WEST"})
    assert got["S00"].area == "WEST" and got["S00"].tier == "curated"


@needs_network
def test_ties_are_branches_whose_ends_sit_in_different_areas():
    pos, branches = _grid()
    stations = sorted(pos)
    got = A.assign(stations, [A.AreaRecord(s, _truth(s), "roster") for s in stations])
    rep = A.ties(branches, got)
    assert {t.branch for t in rep.ties} == {f"L2{j}-3{j}" for j in range(4)} | {f"H0{j}-3{j}" for j in range(4)}
    assert "D-W" not in {t.branch for t in rep.ties}  # inside WEST, though it crosses EAST's polygon
    assert rep.internal == {"EAST": 17, "WEST": 18} and rep.unresolved == []
    counts = A.tie_counts(rep.ties)
    assert counts == {("EAST", "WEST", 345.0): 4, ("EAST", "WEST", 138.0): 4}
    published = {("EAST", "WEST", 345.0): 4, ("EAST", "WEST", 138.0): 5, ("EAST", "WEST", 69.0): 1}
    assert A.compare_counts(counts, published) == [
        {"areas": ("EAST", "WEST"), "kv": 138.0, "ours": 4, "published": 5, "diff": -1},
        {"areas": ("EAST", "WEST"), "kv": 69.0, "ours": 0, "published": 1, "diff": -1}]


@needs_network
def test_polygons_alone_give_wrong_ties_that_records_correct():
    """By polygons only, D (in the overlap) is unresolved; and a station mislabelled by geography makes a false tie
    that a record fixes. The tie set is only as good as the assignment."""
    pos, branches = _grid()
    stations = sorted(pos)
    poly = A.assign(stations, polygons={"WEST": WEST, "EAST": EAST}, positions=pos)
    rep = A.ties(branches, poly)
    assert [b.id for b in rep.unresolved] == ["D-W"] and all(t.weak for t in rep.ties)
    pos2 = {**pos, "S20": (-89.5, 39.5)}  # its polygon says EAST
    poly = A.assign(stations, polygons={"WEST": WEST, "EAST": EAST}, positions=pos2)
    wrong = {t.branch for t in A.ties(branches, poly).ties}
    assert "L10-20" in wrong and "L20-30" not in wrong
    fixed = A.assign(stations, [A.AreaRecord("S20", "WEST", "roster")], polygons={"WEST": WEST, "EAST": EAST}, positions=pos2)
    assert {t.branch for t in A.ties(branches, fixed).ties} >= {"L20-30"} and "L10-20" not in {t.branch for t in A.ties(branches, fixed).ties}


@needs_network
def test_curated_area_decisions_flow_from_the_store(tmp_path):
    store = CurationStore(tmp_path / "pjm")
    store.decide([{"target": "D", "action": "area", "area": "WEST"}], actor="owner")
    pos, branches = _grid()
    _, _, _, areas = effective(store.decisions())
    got = A.assign(sorted(pos), polygons={"WEST": WEST, "EAST": EAST}, positions=pos, curated=areas)
    assert got["D"].area == "WEST" and got["D"].tier == "curated"
    assert "D-W" not in {b.id for b in A.ties(branches, got).unresolved}


def test_rings_of_geojson():
    fc = {"type": "FeatureCollection", "features": [
        {"type": "Feature", "geometry": {"type": "Polygon", "coordinates": [WEST[0].tolist()]}},
        {"type": "Feature", "geometry": {"type": "MultiPolygon", "coordinates": [[EAST[0].tolist()], [WEST[0].tolist()]]}}]}
    assert len(A.rings_of(fc)) == 3
    with pytest.raises(ValueError):
        A.rings_of({"type": "Point", "coordinates": [0, 0]})
    assert A.norm_operator("East  Grid & Light, Inc.") == "EAST GRID AND LIGHT INC"
