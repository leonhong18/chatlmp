"""PSS/E .con / .mon / .sub: parsing, round trips, and resolution against a small synthetic case."""
from pathlib import Path

import numpy as np
import pytest

from chatlmp.importers.psse_aux import (Action, Contingency, Selector, load_aux, read_con, read_mon, read_sub,
                                           resolve_contingencies, resolve_monitor, resolve_subsystem, write_con,
                                           write_mon, write_sub)
from chatlmp.model.case import BR_STATUS, F_BUS, T_BUS, Case

FIX = Path(__file__).parent / "fixtures" / "psse"


def _text(name: str) -> str:
    return (FIX / name).read_text()


@pytest.fixture
def case() -> Case:
    """Ten buses: 1-4 in area 1; 5-8 in area 2; 90 is a 3-winding star bus, 91 a multi-section dummy bus."""
    #            bus  type  Pd  Qd Gs Bs area Vm Va  kV   zone Vmax Vmin
    bus = np.array([
        [1, 3, 0, 0, 0, 0, 1, 1, 0, 345, 1, 1.1, 0.9],
        [2, 1, 20, 5, 0, 0, 1, 1, 0, 345, 1, 1.1, 0.9],
        [3, 1, 50, 10, 0, 0, 1, 1, 0, 345, 1, 1.1, 0.9],
        [4, 1, 0, 0, 0, 0, 1, 1, 0, 345, 1, 1.1, 0.9],
        [5, 2, 0, 0, 0, 0, 2, 1, 0, 345, 10, 1.1, 0.9],
        [6, 1, 0, 0, 0, 0, 2, 1, 0, 345, 10, 1.1, 0.9],
        [7, 1, 30, 5, 0, 0, 2, 1, 0, 138, 10, 1.1, 0.9],
        [8, 2, 0, 0, 0, 0, 2, 1, 0, 13.8, 2, 1.1, 0.9],
        [90, 1, 0, 0, 0, 0, 2, 1, 0, 1.0, 2, 1.1, 0.9],
        [91, 1, 0, 0, 0, 0, 2, 1, 0, 345, 2, 1.1, 0.9],
    ], dtype=float)
    #            bus  Pg Qg Qmax Qmin Vg mBase status Pmax Pmin
    gen = np.array([
        [1, 50, 0, 50, -50, 1, 100, 1, 100, 0],
        [1, 30, 0, 50, -50, 1, 100, 1, 100, 0],
        [5, 40, 0, 50, -50, 1, 100, 1, 100, 0],
        [8, 0, 0, 50, -50, 1, 100, 0, 100, 0],
    ], dtype=float)
    pairs = [(1, 2), (1, 2), (2, 3), (3, 4), (4, 91), (91, 5), (5, 6), (90, 6), (90, 7), (90, 8), (2, 4), (3, 6)]
    branch = np.zeros((len(pairs), 13))
    for k, (f, t) in enumerate(pairs):
        branch[k, :5] = [f, t, 0.01, 0.1, 0.0]
        branch[k, 5] = 100.0  # RATE_A
        branch[k, 8] = 1.0  # TAP
        branch[k, BR_STATUS] = 1.0
    branch[9, 5] = 0.0  # unrated leg
    branch[10, BR_STATUS] = 0.0  # 2-4 out of service
    names = ["GEN ONE", "B2", "B3", "B4", "B5", "B6", "B7", "B8", "STAR", "MID"]
    return Case(
        id="t", name="t", base_mva=100.0, bus=bus, gen=gen, branch=branch, bus_names=names,
        branch_ckt=["1", "2", "1", "1", "1", "1", "1", "1", "1", "1", "1", "A"],
        meta={"gen_ids": ["1", "2", "G1", "1"],
              "psse": {"xfmr3": [{"i": 6, "j": 7, "k": 8, "ckt": "1", "star": 90, "legs": [7, 8, 9]}],
                       "multisection": [{"i": 4, "j": 5, "id": "&1", "branches": [4, 5]}]}},
    )


def _buses(case, mask):
    return sorted(case.bus_ids[mask].tolist())


# ---- parsing and round trips --------------------------------------------------------------------------
def test_sub_parse_and_round_trip():
    subs, rep = read_sub(_text("sample.sub"))
    assert [s.name for s in subs] == ["AREA1", "ALLSYS", "HV-WEST", "EXT NAMES"]
    assert subs[1].areas == {1, 2}
    hv = subs[2]
    assert hv.buses == {7} and hv.bus_ranges == [(90, 91)]
    assert hv.joins[0].name == "west 345" and hv.joins[0].zones == {10} and hv.joins[0].kv_ranges == [(300, 400)]
    assert subs[3].buses == {"GEN ONE     345.00"} and subs[3].kv_ranges == [(13.8, 13.8)]
    assert rep.counts == {"subsystems": 4, "joins": 1}
    again, _ = read_sub(write_sub(subs))
    assert again == subs


def test_mon_parse_and_round_trip():
    spec, rep = read_mon(_text("sample.mon"))
    assert spec.branch_sets == [Selector("subsystem", "AREA1"), Selector("subsystem", "ALLSYS", (300, 400))]
    assert spec.tie_sets == [Selector("subsystem", "AREA1")]
    assert [b.buses for b in spec.branches] == [(6, 7, 8), (5, 6)]
    vr = spec.voltage_ranges[1]
    assert vr.selector == Selector("subsystem", "AREA1", (345, 345))
    assert (vr.low, vr.high, vr.emergency) == (0.97, 1.03, (0.92, 1.08))
    assert spec.voltage_deviations[1].high is None
    we, north = spec.interfaces
    assert (we.name, we.rating, north.name, north.rating) == ("WEST-EAST", 750, "NORTH", 300)
    assert we.members[0].branch.ckt == "&1" and we.members[1].weight == 0.5
    assert any(w["key"] == "include" for w in rep.warnings)
    again, rep2 = read_mon(write_mon(spec))
    assert again == spec
    assert not rep2.warnings


def test_con_parse_and_round_trip():
    cons, autos, rep = read_con(_text("sample.con"))
    assert [a.kind for a in autos] == ["single_branch", "single_tie", "single_unit", "other"]
    assert autos[1].selector == Selector("subsystem", "AREA1")
    assert [c.name for c in cons] == ["LINE 1-2 #1", "TWOLINES", "XFMR3", "MSLINE", "GENS", "BUS6", "MIXED",
                                      "LOADONLY"]
    a = cons[1].actions[0]
    assert (a.verb, a.element, a.buses, a.ident) == ("TRIP", "branch", (2, 3), "1")
    assert cons[2].actions[0].element == "transformer3"
    assert cons[3].actions[0].ident == "&1"
    g = cons[4].actions
    assert [(x.element, x.ident, x.buses) for x in g] == [
        ("unit", "2", (1,)), ("unit", "G1", (5,)), ("unit", "1", ("GEN ONE     345.00",))]
    mixed = {x.verb + " " + x.element: x for x in cons[6].actions}
    assert mixed["OPEN bus"].supported and not mixed["CLOSE branch"].supported
    assert (mixed["SET load"].value, mixed["SET load"].unit) == (50, "MW")
    assert (mixed["INCREASE load"].value, mixed["INCREASE load"].unit) == (10, "PERCENT")
    assert mixed["MOVE load"].buses == (2, 3) and mixed["MOVE load"].value == 20
    assert mixed["REMOVE shunt"].ident == "1" and mixed["REMOVE load"].ident == "1"
    assert rep.counts["contingencies"] == 8 and rep.counts["automatic specs"] == 4
    assert rep.counts["action:OPEN"] == 4 and rep.counts["unsupported actions"] == 7
    keys = {w["key"] for w in rep.warnings}
    assert {"after-end", "auto-other", "unsupported"} <= keys

    text = write_con(cons, autos)
    cons2, autos2, _ = read_con(text)
    assert cons2 == cons and autos2 == autos
    assert write_con(cons2, autos2) == text


def test_tolerant_lexing():
    text = """
    com   a comment line
    Contingency   "it's odd"      / double-quoted label with an apostrophe
        open    Branch From Bus 1   To Bus 2 Ckt '01'
        trip line from bus 1, to bus 2, circuit 2
    end
      END
    """
    cons, autos, rep = read_con(text)
    assert cons == [Contingency("it's odd", [Action("OPEN", "branch", (1, 2), "01"),
                                             Action("TRIP", "branch", (1, 2), "2")])]
    assert not autos and not rep.warnings
    assert read_con(write_con(cons))[0] == cons


# ---- resolution ---------------------------------------------------------------------------------------
def test_subsystem_masks(case):
    subs, _ = read_sub(_text("sample.sub"))
    assert _buses(case, resolve_subsystem(case, "area1", subs)) == [1, 2, 3, 4]
    assert _buses(case, resolve_subsystem(case, subs[1], subs)).__len__() == case.nb
    assert _buses(case, resolve_subsystem(case, subs[2], subs)) == [5, 6, 7, 90, 91]
    assert _buses(case, resolve_subsystem(case, subs[3], subs)) == [1, 8]


def test_contingency_resolution(case):
    subs, _ = read_sub(_text("sample.sub"))
    cons, autos, rep = read_con(_text("sample.con"))
    out = resolve_contingencies(case, cons, autos, subs, rep)
    by = {c.name: c for c in out}
    assert by["LINE 1-2 #1"].branches == [0]
    assert by["TWOLINES"].branches == [2]  # bus 102 is unknown: warned, the rest kept
    assert by["XFMR3"].branches == [7, 8, 9]
    assert by["MSLINE"].branches == [4, 5]
    assert by["GENS"].gens == [1, 2, 0]
    assert by["BUS6"].branches == [6, 7, 11] and by["BUS6"].other == []
    mixed = by["MIXED"]
    assert mixed.branches == [2, 3, 11] and len(mixed.other) == 7  # 6 unsupported + bus 3's load note
    assert "LOADONLY" not in by and rep.skipped[0]["examples"] == ["LOADONLY"]
    assert any(w["key"] == "unknown-branch" and "102" in w["examples"][0] for w in rep.warnings)

    single = [c for c in out if c.name.startswith("SINGLE BRANCH")]
    assert [c.branches for c in single] == [[0], [1], [2], [3]]  # 2-4 is out of service
    assert [c.name for c in single][:2] == ["SINGLE BRANCH 1-2(1)", "SINGLE BRANCH 1-2(2)"]
    ties = [c for c in out if c.name.startswith("SINGLE TIE")]
    assert [c.branches for c in ties] == [[4, 5], [11]]
    units = [c for c in out if c.name.startswith("SINGLE UNIT")]
    assert [c.gens for c in units] == [[0], [1], [2]]  # gen at bus 8 is off
    assert units[2].name == "SINGLE UNIT 5(G1)"
    assert len(out) == 7 + 4 + 2 + 3
    assert any(s["record"] == "automatic contingency spec" for s in rep.skipped)


def test_automatic_double_parallel_and_whole_system(case):
    subs, _ = read_sub(_text("sample.sub"))
    text = """SINGLE BRANCH IN SUBSYSTEM ALLSYS
PARALLEL BRANCHES IN AREA 1
DOUBLE BRANCH IN SUBSYSTEM 'AREA1'
SINGLE BRANCH IN SUBSYSTEM 'AREA1'
END"""
    cons, autos, rep = read_con(text)
    out = resolve_contingencies(case, cons, autos, subs, rep)
    single = [c for c in out if c.name.startswith("SINGLE")]
    # every in-service element once: 4 area-1 lines, the multi-section line, 5-6, the 3-winding unit, 3-6
    assert [c.branches for c in single] == [[0], [1], [2], [3], [4, 5], [6], [7, 8, 9], [11]]
    assert len([c for c in out if c.name.startswith("DOUBLE")]) == 5  # 6 pairs; 1-2 #1 + #2 is PARALLEL 1-2
    par = [c for c in out if c.name.startswith("PARALLEL")]
    assert [(c.name, c.branches) for c in par] == [("PARALLEL 1-2", [0, 1])]
    assert rep.counts["duplicate automatic contingencies skipped"] == 5  # that pair, and the area-1 singles


def test_monitor_resolution(case):
    subs, _ = read_sub(_text("sample.sub"))
    spec, rep = read_mon(_text("sample.mon"))
    mon = resolve_monitor(case, spec, subs, rep)
    assert mon.branches.all() and mon.buses.all()
    vmin = dict(zip(case.bus_ids, mon.vmin))
    vmax = dict(zip(case.bus_ids, mon.vmax))
    assert (vmin[1], vmax[1]) == (0.97, 1.03) and (vmin[5], vmax[5]) == (0.95, 1.05)
    assert (vmin[8], vmax[8]) == (0.9, 1.1)
    assert mon.dv_drop[0] == 0.03 and np.isnan(mon.dv_rise[0]) and mon.dv_rise[5] == 0.05
    we, north = mon.interfaces
    assert we == {"name": "WEST-EAST", "branches": [4, 11], "weights": [1.0, -0.5], "rating": 750,
                  "missing": []}
    assert north == {"name": "NORTH", "branches": [1], "weights": [-1.0], "rating": 300, "missing": []}

    # Discriminating sets: branches inside area 1 vs ties out of it vs one explicit element.
    def rows(text):
        return np.flatnonzero(resolve_monitor(case, read_mon(text)[0], subs).branches).tolist()

    assert rows("MONITOR BRANCHES IN SUBSYSTEM 'AREA1'\nEND") == [0, 1, 2, 3, 10]
    assert rows("MONITOR TIES FROM SUBSYSTEM 'AREA1'\nEND") == [4, 5, 11]
    assert rows("MONITOR BRANCHES IN AREA 2 KVRANGE 300 400\nEND") == [6]
    assert rows("MONITOR LINE FROM BUS 8 TO BUS 6 TO BUS 7\nEND") == [7, 8, 9]
    default = resolve_monitor(case, read_mon("MONITOR VOLTAGE RANGE BUS 3 0.9 1.1\nEND")[0])
    assert np.flatnonzero(~default.branches).tolist() == [9]  # every rated branch
    assert _buses(case, default.buses) == [3]


def test_unknown_elements_warn(case):
    spec, rep = read_mon("""MONITOR BRANCH FROM BUS 1 TO BUS 3
MONITOR BRANCHES IN SUBSYSTEM NOPE
MONITOR VOLTAGE RANGE BUS 999 0.9 1.1
INTERFACE 'GHOST'
  BRANCH FROM BUS 1 TO BUS 7
END
END""")
    resolve_monitor(case, spec, [], rep)
    keys = {w["key"] for w in rep.warnings}
    assert {"unknown-branch", "unknown-sub", "unknown-bus", "unknown-itf-member"} <= keys
    assert rep.skipped[0]["record"] == "interface"

    cons, autos, rep = read_con("""CONTINGENCY 'A'
 OPEN BRANCH FROM BUS 1 TO BUS 2 CKT 9
 REMOVE MACHINE 7 FROM BUS 1
 TRIP MACHINE 1 FROM BUS 'NO SUCH  345'
END
END""")
    assert resolve_contingencies(case, cons, autos, [], rep) == []
    keys = {w["key"] for w in rep.warnings}
    assert {"unknown-branch", "unknown-gen"} <= keys


def test_tolerant_ids_and_missing_meta(case):
    cons, _, _ = read_con("""CONTINGENCY 'A'
 OPEN BRANCH FROM BUS 2 TO BUS 1 CKT '02'
 OPEN BRANCH FROM BUS 2 TO BUS 3
 OPEN BRANCH FROM BUS 4 TO BUS 5 CKT 1
 REMOVE MACHINE '01' FROM BUS 1
END
END""")
    (c,) = resolve_contingencies(case, cons)
    assert c.branches == [1, 2, 4, 5] and c.gens == [0]

    bare = case.copy()
    bare.meta = {}
    cons, _, _ = read_con("CONTINGENCY X\n REMOVE MACHINE 2 FROM BUS 1\n OPEN BRANCH FROM BUS 6 TO BUS 7 TO BUS 8\nEND")
    rep = read_con("")[2]
    (c,) = resolve_contingencies(bare, cons, report=rep)
    assert c.gens == [1] and c.branches == []  # ids fall back to per-bus order; no 3-winding meta
    assert any(w["key"] == "unknown-branch" for w in rep.warnings)


def test_load_aux(case):
    out = load_aux(case, con_text=_text("sample.con"), mon_text=_text("sample.mon"), sub_text=_text("sample.sub"))
    assert len(out["contingencies"]) == 16
    assert out["monitor"].interfaces[0]["name"] == "WEST-EAST"
    assert [s["name"] for s in out["subsystems"]] == ["AREA1", "ALLSYS", "HV-WEST", "EXT NAMES"]
    assert out["subsystems"][0]["buses"] == [1, 2, 3, 4]
    rep = out["report"]
    assert rep.format == "psse-con"
    assert rep.counts["contingencies"] == 8 and rep.counts["interfaces"] == 2 and rep.counts["subsystems"] == 4
    assert all(w["examples"] for w in rep.warnings if "include" in w.get("key", ""))


def test_ieee118_n1_round_trip(ieee118):
    case = ieee118
    on = np.flatnonzero(case.branch[:, BR_STATUS] > 0)
    cons = [Contingency(f"N1 {k}", [Action("OPEN", "branch", (int(case.branch[k, F_BUS]),
                                                               int(case.branch[k, T_BUS])), case.branch_ckt[k])])
            for k in on]
    text = write_con(cons)
    parsed, autos, rep = read_con(text)
    assert parsed == cons and not autos
    out = resolve_contingencies(case, parsed, autos, [], rep)
    assert [c.branches for c in out] == [[int(k)] for k in on]
    assert not rep.warnings

    # The automatic form over the whole system gives the same set.
    auto = resolve_contingencies(case, *read_con("SINGLE BRANCH IN SUBSYSTEM 'ALL'\nEND")[:2],
                                 read_sub("SUBSYSTEM 'ALL'\n AREAS 0 TO 999\nEND\nEND")[0])
    assert sorted(c.branches[0] for c in auto) == on.tolist()


# ---- SKIP blocks, element words, empty monitors -------------------------------------------------------------------
def test_skip_blocks_exclude_and_never_end_the_file(case):
    """SKIP as the PSS/E forum posts write it: in a .con a block of branches the automatic contingencies leave out, in
    a .mon a block of branches left unmonitored, in a .sub `SKIP n` lines that leave a bus out. A SKIP block's END
    closes the block, not the file."""
    sub = """SUBSYSTEM 'ABC'
  AREA 1
  SKIP 4
END
SUBSYSTEM 'J'
  JOIN 'HV'
    AREA 1
    KVRANGE 100 999
    SKIP 4
  END
END
END
"""
    con = """SINGLE BRANCH IN SUBSYSTEM 'ABC'
SKIP
1 TO 2 CKT 1
END
CONTINGENCY 'LINE 2-3'
  OPEN BRANCH FROM BUS 2 TO BUS 3 CKT 1
END
CONTINGENCY 'UNIT 5'
  REMOVE UNIT G1 FROM BUS 5
END
END
"""
    mon = """SKIP
3 TO 4
END
MONITOR BRANCHES IN AREA 1
INTERFACE 'I' 50
  MONITOR BRANCH FROM BUS 1 TO BUS 2 CKT 1
END
END
"""
    out = load_aux(case, con_text=con, mon_text=mon, sub_text=sub)
    assert [s["buses"] for s in out["subsystems"]] == [[1, 2, 3], [1, 2, 3]]
    assert [(c.name, c.branches, c.gens) for c in out["contingencies"]] == [
        ("LINE 2-3", [2], []), ("UNIT 5", [], [2]), ("SINGLE BRANCH 1-2(2)", [1], []),
        ("SINGLE BRANCH 2-3(1)", [2], [])]
    m = out["monitor"]
    assert np.flatnonzero(m.branches).tolist() == [0, 1, 2, 10] and len(m.interfaces) == 1
    assert not {"after-end", "outside", "sub-record"} & {w["key"] for w in out["report"].warnings}

    subs, _ = read_sub(sub)
    assert read_sub(write_sub(subs))[0] == subs
    spec, _ = read_mon(mon)
    assert read_mon(write_mon(spec))[0] == spec
    cons, autos, _ = read_con(con)
    assert read_con(write_con(cons, autos))[:2] == (cons, autos)
    # the one-line form a forum post uses, and a SKIP inside a contingency (its END does not close the contingency)
    _, autos, rep = read_con("SKIP LINE FROM BUS 2 TO BUS 3 CKT 1 FROM BUS 3 TO BUS 2 CKT 1 END\nEND\n")
    assert [[b.buses for b in a.branches] for a in autos] == [[(2, 3), (3, 2)]] and not rep.warnings
    cons, _, rep = read_con("CONTINGENCY 'A'\n SKIP\n 1 TO 2\n END\n OPEN BRANCH FROM BUS 2 TO BUS 3\nEND\nEND\n")
    assert len(cons) == 1 and len(cons[0].actions) == 1 and "skip-in-block" in {w["key"] for w in rep.warnings}


def test_an_unknown_element_word_after_the_verb_is_not_a_bus_outage(case):
    cons, autos, rep = read_con("""CONTINGENCY 'G'
 TRIP GENERATOR 1 AT BUS 6
END
CONTINGENCY 'IM'
 REMOVE INDUCTION MACHINE 1 FROM BUS 5
END
CONTINGENCY 'B'
 DISCONNECT BUS 6
END
END""")
    assert [(a.element, a.supported) for c in cons for a in c.actions] == [
        ("other", False), ("other", False), ("bus", True)]
    out = resolve_contingencies(case, cons, autos, [], rep)
    assert [c.name for c in out] == ["B"]
    assert rep.warnings[0]["key"] == "unsupported" and rep.warnings[0]["count"] == 2


def test_sub_kv_takes_one_value(case):
    subs, rep = read_sub("SUBSYSTEM 'K'\n KV 138\nEND\nEND\n")
    assert subs[0].kv_ranges == [(138, 138)] and not rep.warnings
    assert _buses(case, resolve_subsystem(case, subs[0])) == [7]


def test_a_monitor_that_selects_nothing_falls_back_to_the_default_set(case):
    """A .mon whose subsystem is not defined (its .sub left out of the upload) must not monitor nothing, which would
    make every contingency look clean: it monitors every rated branch (or every bus) and says so loudly."""
    from chatlmp.model.case import RATE_A

    spec, rep = read_mon("MONITOR BRANCHES IN SUBSYSTEM 'WEST'\nMONITOR VOLTAGE RANGE SUBSYSTEM 'WEST' 0.95 1.05\n"
                         "MONITOR VOLTAGE DEVIATION ALL BUSES 0.05\nEND\n")
    m = resolve_monitor(case, spec, [], rep)
    assert m.branches.tolist() == (case.branch[:, RATE_A] > 0).tolist() and m.buses.all()
    w = {x["key"]: x for x in rep.warnings}
    assert {"mon-empty-branches", "mon-empty-buses", "dv-unchecked"} <= set(w), rep.warnings


def test_a_skip_block_without_end_closes_at_the_next_statement(case):
    """A SKIP whose END is missing must not swallow the contingencies, monitors or interfaces after it."""
    cons, autos, rep = read_con("SINGLE BRANCH IN AREA 1\nSKIP 1 TO 3\nCONTINGENCY 'X'\n OPEN BRANCH FROM BUS 4 TO BUS 5"
                                "\nEND\nEND\n")
    assert [c.name for c in cons] == ["X"] and [[b.buses for b in a.branches] for a in autos if a.kind == "skip"] \
        == [[(1, 3)]]
    assert {w["key"] for w in rep.warnings} == {"skip-no-end"}, rep.warnings
    spec, rep = read_mon("SKIP\n3 TO 4\nMONITOR BRANCHES IN AREA 1\nINTERFACE 'I' 50\n BRANCH FROM BUS 1 TO BUS 2\nEND\n"
                         "END\n")
    assert [b.buses for b in spec.skipped] == [(3, 4)] and len(spec.branch_sets) == 1 and len(spec.interfaces) == 1
    assert {w["key"] for w in rep.warnings} == {"skip-no-end"}, rep.warnings
