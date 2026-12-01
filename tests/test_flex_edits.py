"""Flexible edits on a pypsa.Network (docs/flexibility.md): the ops, their unit conversions, exact undo, references,
the validation rules (docs/flexibility.md), and replay determinism of the edit log on a Texas2k session."""
from __future__ import annotations

import json
import random

import numpy as np
import pandas as pd
import pytest

pytest.importorskip("pypsa")

from chatlmp.agent.errors import AgentError  # noqa: E402
from chatlmp.agent.target import parse_edit  # noqa: E402
from chatlmp.model.case import BR_X, PD, PMAX, PMIN, RATE_A  # noqa: E402
from chatlmp.pypsa_model import edits, refs  # noqa: E402
from chatlmp.pypsa_model.build import network_from_arrays  # noqa: E402
from chatlmp.pypsa_model.fingerprint import network_fingerprint  # noqa: E402
from chatlmp.pypsa_model.view import View  # noqa: E402

COMPONENTS = ("Bus", "Line", "Transformer", "Generator", "Load", "ShuntImpedance")


def small():
    """Five buses at two voltages: three 138 kV lines (two of them parallel), a rated 345/138 kV transformer, two
    units, three loads and a shunt."""
    bus = np.array([
        # id   type pd   qd  gs  bs   area vm   va   kv   zone vmax vmin
        [101, 3, 0.0, 0.0, 0.0, 0.0, 1, 1.0, 0.0, 345, 1, 1.1, 0.9],
        [102, 1, 80.0, 20.0, 0.0, 12.0, 1, 1.0, 0.0, 138, 1, 1.1, 0.9],
        [103, 2, 40.0, 10.0, 0.0, 0.0, 2, 1.0, 0.0, 138, 2, 1.1, 0.9],
        [104, 1, 30.0, 6.0, 0.0, 0.0, 2, 1.0, 0.0, 138, 2, 1.1, 0.9],
        [105, 1, 0.0, 0.0, 0.0, 0.0, 2, 1.0, 0.0, 138, 2, 1.1, 0.9],
    ])
    gen = np.zeros((2, 21))
    gen[:, :10] = [[101, 100, 0, 200, -100, 1.02, 100, 1, 300, 20],
                   [103, 50, 0, 60, -40, 1.01, 100, 1, 120, 0]]
    branch = np.zeros((5, 13))
    branch[:, :13] = [
        [101, 102, 0.002, 0.08, 0.0, 400, 0, 0, 1.0, 0.0, 1, -360, 360],
        [102, 103, 0.01, 0.05, 0.04, 150, 160, 170, 0.0, 0.0, 1, -360, 360],
        [103, 104, 0.01, 0.06, 0.03, 100, 0, 0, 0.0, 0.0, 1, -360, 360],
        [103, 104, 0.01, 0.06, 0.03, 100, 0, 0, 0.0, 0.0, 1, -360, 360],
        [104, 105, 0.02, 0.10, 0.02, 0, 0, 0, 0.0, 0.0, 1, -360, 360],
    ]
    gencost = np.array([[2, 0, 0, 3, 0.01, 20.0, 0.0], [2, 0, 0, 3, 0.02, 30.0, 0.0]])
    return network_from_arrays(bus, gen, branch, gencost, id="small", branch_ckt=["1", "1", "1", "2", "1"],
                               bus_names=["North 345", "North 138", "Mid 138", "South 138", "Spur 138"],
                               bus_lon=np.array([-97.0, -97.0, -97.2, -97.4, -97.5]),
                               bus_lat=np.array([31.0, 31.0, 30.8, 30.6, 30.5]))


def frames(n) -> dict:
    return {c: n.c[c].static.copy() for c in COMPONENTS}


def assert_same(a: dict, b: dict) -> None:
    for c in COMPONENTS:
        x, y = a[c], b[c]
        assert list(x.columns) == list(y.columns), (c, set(x.columns) ^ set(y.columns))
        assert x.dtypes.to_dict() == y.dtypes.to_dict(), c
        pd.testing.assert_frame_equal(x, y, check_exact=True, obj=c)


def code(fn, *args) -> AgentError:
    with pytest.raises(AgentError) as e:
        fn(*args)
    return e.value


# ---- the ops and their conversions --------------------------------------------------------------------------------
def test_add_bus_branch_gen_load_with_the_builders_units():
    n = small()
    edits.apply(n, parse_edit("add_bus name='West 345' number=900 kv=345 lon=-96.9 lat=31.1"))
    B = n.buses
    assert B.at["West 345", "v_nom"] == 345 and B.at["West 345", "gs_number"] == 900
    assert B.at["West 345", "gs_area"] == 1  # the nearest bus's (North 345)
    assert B["gs_number"].dtype == np.int64 and B["gs_type"].dtype == np.int64  # nothing widened but gs_row
    ch = edits.apply(n, parse_edit("add_branch name=tie from=900 to=101 x=0.01 r=0.001 b=0.1 rate=800"))
    zb = 345.0 ** 2 / 100.0
    L = n.lines
    assert ch.kind == "structure" and L.at["tie", "x"] == pytest.approx(0.01 * zb) and L.at["tie", "b"] == pytest.approx(0.1 / zb)
    assert L.at["tie", "s_nom"] == 800 and not L.at["tie", "s_nom_extendable"] and L.at["tie", "gs_tier"] == "user"
    edits.apply(n, parse_edit("add_branch name=step from=900 to=102 x=0.05 tap=1.05"))  # kV differ: a transformer
    T = n.transformers
    assert T.at["step", "x"] == pytest.approx(0.05) and T.at["step", "s_nom"] == 100 and T.at["step", "s_nom_extendable"]
    assert T.at["step", "tap_ratio"] == 1.05 and T.at["step", "model"] == "pi"
    edits.apply(n, parse_edit("add_gen name=ccgt bus=900 pmax=500 pmin=150 fuel=gas cost=24.5"))
    G = n.generators
    assert G.at["ccgt", "p_nom"] == 500 and G.at["ccgt", "p_min_pu"] == pytest.approx(0.3)
    assert G.at["ccgt", "p_set"] == 150 and G.at["ccgt", "control"] == "PV" and G.at["ccgt", "gs_qmax"] == 250
    assert n.buses.at["West 345", "gs_type"] == 2  # a regulating unit makes the bus PV
    edits.apply(n, parse_edit("add_load name=dc-1 bus=102 pd=120"))
    assert n.loads.at["dc-1", "q_set"] == pytest.approx(120 * 20 / 80)  # the bus's own power factor
    c = View(n).case
    k = list(View(n).branch_names).index("tie")
    assert c.branch[k, BR_X] == pytest.approx(0.01) and c.branch[k, RATE_A] == 800
    assert c.bus[list(View(n).bus_names).index("102"), PD] == pytest.approx(200)
    assert c.gen[list(View(n).gen_names).index("ccgt"), PMAX] == 500


def test_storage_and_default_cost():
    n = small()
    edits.apply(n, parse_edit("add_gen name=bess bus=104 pmax=100 storage=true"))
    G = n.generators
    assert G.at["bess", "p_min_pu"] == -1 and G.at["bess", "p_set"] == 0 and G.at["bess", "carrier"] == "storage"
    edits.apply(n, parse_edit("add_gen name=wind-1 bus=105 pmax=200 fuel=wind"))
    assert 0 < n.generators.at["wind-1", "marginal_cost"] < 3  # the studio fuel table


def test_set_with_conversions_and_a_rerated_transformer():
    n = small()
    t = n.transformers.index[0]
    x0 = n.transformers.at[t, "x"]
    edits.apply(n, {"op": "set", "branch": t, "rate": 600})
    T = n.transformers
    assert T.at[t, "s_nom"] == 600 and T.at[t, "x"] == pytest.approx(x0 * 600 / 400)  # the same ohms
    assert View(n).case.branch[0, BR_X] == pytest.approx(0.08)
    edits.apply(n, parse_edit("set branch=1 x=0.07 rate=0"))  # case row 1, unrated
    L = n.lines
    name = refs.resolve(n, "branch", 1)[1]
    assert L.at[name, "x"] == pytest.approx(0.07 * 138 ** 2 / 100) and L.at[name, "s_nom_extendable"]
    edits.apply(n, parse_edit("set branch=1 x_ohm=12.5"))
    assert L.at[name, "x"] == 12.5
    ch = edits.apply(n, parse_edit("set gen=0 p_nom=250 marginal_cost=21"))  # PyPSA's names
    G = n.generators
    g = refs.resolve(n, "gen", 0)[1]
    assert G.at[g, "p_nom"] == 250 and G.at[g, "p_min_pu"] == pytest.approx(20 / 250) and G.at[g, "marginal_cost"] == 21
    assert ch.state == {"gen": {g: {"pmax": 250.0}}}  # Pmax is also the operating point's
    ch = edits.apply(n, parse_edit("set gen=1 p=40 on=false"))
    assert not ch.changed and ch.state["gen"]["103-1"] == {"p": 40.0, "on": False}
    edits.apply(n, parse_edit("set load=L102 pd=95"))
    assert n.loads.at["L102", "p_set"] == 95
    edits.apply(n, parse_edit("set bus=102 kv=132"))  # a shunt keeps its MVAr at nominal voltage
    assert n.shunt_impedances.at["S102", "b"] * 132 ** 2 == pytest.approx(12.0)


def test_remove_cascades_and_undo_is_exact():
    n = small()
    f0, h0 = frames(n), network_fingerprint(n)
    ch = edits.apply(n, parse_edit("remove bus=103"))
    assert ch.label == "Remove bus Mid 138: 3 branches, 1 unit, 40 MW"
    assert set(ch.removed) == {"bus", "branch", "gen", "load"} and "103" not in n.buses.index
    assert not (n.lines[["bus0", "bus1"]] == "103").any().any()
    edits.revert(n, ch)
    assert_same(f0, frames(n))
    assert network_fingerprint(n) == h0


def test_every_op_undoes_exactly():
    n = small()
    f0 = frames(n)
    log = ["add_bus name=x1 number=901 kv=138 sub=105", "add_branch name=b1 from=901 to=105 x=0.02 rate=90",
           "add_gen name=g1 bus=x1 pmax=40", "add_load name=l1 bus=x1 pd=12", "set branch=b1 rate=120",
           "remove gen=0", "remove branch=103-104-2", "set load=l1 qd=3", "branch_rating branch=2 mva=55 which=b",
           "branch_impedance branch=4 x_scale=1.5", "constraint_limit branch=0 mw=410", "remove bus=x1",
           "remove load=L104", "set bus=104 label=Southside vmin=0.92"]
    done = []
    for e in log:
        done.append(edits.apply(n, parse_edit(e), small()))
    for ch in reversed(done):
        edits.revert(n, ch)
    assert_same(f0, frames(n))


def test_an_op_that_fails_part_way_leaves_the_network_as_it_was(monkeypatch):
    """Every check runs before the first write, so only PyPSA itself can fail part way through an op (here a patched
    `add` and `remove`): `apply` undoes what the op had done before the error propagates."""
    n = small()
    f0 = frames(n)

    def fail(*args, **kwargs):
        raise RuntimeError("PyPSA raised")

    monkeypatch.setattr(n, "add", fail)
    with pytest.raises(RuntimeError):
        edits.apply(n, parse_edit("add_gen name=g1 bus=104 pmax=40"))  # a load bus: it becomes PV before the add
    assert_same(f0, frames(n))
    monkeypatch.undo()
    remove = n.remove
    monkeypatch.setattr(n, "remove", lambda comp, names, **kw: fail() if comp == "Bus" else remove(comp, names, **kw))
    with pytest.raises(RuntimeError):
        edits.apply(n, parse_edit("remove bus=103"))  # its branches, unit and load go before the bus
    assert_same(f0, frames(n))


# ---- references --------------------------------------------------------------------------------------------------
def test_references():
    n = small()
    assert refs.resolve(n, "bus", 104) == ("Bus", "104") and refs.resolve(n, "bus", "104") == ("Bus", "104")
    assert refs.resolve(n, "branch", 0) == ("Transformer", "101-102-1")
    assert refs.resolve(n, "branch", "103-104-2") == ("Line", "103-104-2")
    assert refs.resolve(n, "branch", "105-104") == ("Line", "104-105-1")  # either direction, unique without ckt
    e = code(refs.resolve, n, "branch", "103-104")
    assert e.code == "invalid_input" and "103-104-1" in e.fix
    assert refs.resolve(n, "gen", 1) == ("Generator", "103-1") and refs.resolve(n, "load", 104) == ("Load", "L104")
    assert code(refs.resolve, n, "branch", 99).code == "not_found"
    edits.apply(n, parse_edit("remove branch=2"))
    assert code(refs.resolve, n, "branch", 2).code == "not_found"  # a case row an edit removed
    assert refs.resolve(n, "branch", 3) == ("Line", "103-104-2")  # rows never move


def test_ui_positions_become_references():
    n = small()
    edits.apply(n, parse_edit("add_bus name=x1 number=901 kv=138 sub=105"))
    edits.apply(n, parse_edit("add_branch name=b1 from=901 to=105 x=0.02"))
    edits.apply(n, parse_edit("remove branch=1"))
    v = View(n)
    pos = list(v.branch_names).index("b1")
    assert refs.positional_op(v, {"op": "branch_status", "branch": pos})["branch"] == "b1"
    assert refs.positional_op(v, {"op": "branch_status", "branch": 1})["branch"] == 2  # view row 1 is case row 2
    assert refs.positional_op(v, {"op": "gen_p", "gen": 1, "mw": 3})["gen"] == 1


def test_an_add_keeps_every_case_row_in_place():
    """Elements an edit adds follow the case's rows in the view (pypsa_model/view.py), so adding never moves a case
    element's row: UI positions and result rows of the case's elements stay what they were."""
    n = small()
    before = list(View(n).branch_names)
    edits.apply(n, parse_edit("add_bus name=x1 number=901 kv=138 sub=105"))
    edits.apply(n, parse_edit("add_branch name=b1 from=901 to=105 x=0.02"))
    edits.apply(n, parse_edit("add_branch name=t1 from=901 to=101 x=0.02"))
    after = list(View(n).branch_names)
    assert after[: len(before)] == before and after[len(before):] == ["b1", "t1"]


# ---- validation: code and fix --------------------------------------------------------------------------------
def test_row_indexed_metadata_follows_its_rows():
    """Lists in the case metadata indexed by branch, bus or unit row (the physical case's routes) stay on their
    elements through edits, in the one edited view the session and pool workers both build (`edits.edited_view`)."""
    n = small()
    n.meta["gs"]["meta"] = {**n.meta["gs"]["meta"], "branch_path": [f"route-{k}" for k in range(5)],
                            "gen_note": ["a", "b"]}
    base = View(n)
    m = n.copy()
    for e in ("remove branch=0", "add_branch name=b1 from=104 to=105 x=0.02", "remove gen=0"):
        edits.apply(m, parse_edit(e), n)
    meta = edits.edited_view(m, base).case.meta
    assert meta["branch_path"] == ["route-1", "route-2", "route-3", "route-4", None] and meta["gen_note"] == ["b"]
    assert edits.edited_view(n.copy(), base).case.meta["branch_path"] == base.case.meta["branch_path"]


@pytest.mark.parametrize("edit, want, fix", [
    ("add_bus name=104 number=900 kv=138 lon=-97 lat=31", "invalid_input", "name="),  # numeric name ≠ number
    ("add_bus name=North number=104 kv=138 lon=-97 lat=31", "invalid_input", "number=106"),  # taken bus number
    ("add_gen name=103-1 bus=104 pmax=10", "invalid_input", "name=103-1-2"),  # a taken name
    ("add_branch name=t from=104 to=999 x=0.1", "not_found", "cases show"),  # a branch to a missing bus
    ("set gen=0 pmax=10", "invalid_input", "pmin"),  # pmax below pmin
    ("add_gen name=g9 bus=104 pmax=10 qmin=5 qmax=2", "invalid_input", None),  # swapped reactive limits
    ("set gen=0 qmin=300", "invalid_input", None),  # qmin above the unit's qmax (200)
    ("set branch=1 x=0", "invalid_input", None),
    ("set branch=1 tap=1.05", "invalid_input", "kind=transformer"),
    ("remove load=99", "not_found", "cases show"),
])
def test_validation_rules(edit, want, fix):
    n = small()
    f0 = frames(n)
    e = code(edits.apply, n, parse_edit(edit))
    assert e.code == want and (fix is None or fix in (e.fix or "")), (e.message, e.fix)
    assert_same(f0, frames(n))  # nothing touched


@pytest.mark.parametrize("edit", ["add_branch name=t from=1 to=2 x=0", "add_gen name=g bus=1 pmax=10 pmin=20",
                                  "add_bus name=b number=9 kv=138", "set gen=1", "set bus=1 pmax=3",
                                  "remove gen=1 bus=2", "set gen=1 pmax=1 p_nom=2", "add_load name=12 bus=104 pd=1"])
def test_schema_rejects_before_any_network(edit):
    try:
        op = parse_edit(edit)
    except AgentError as e:
        assert e.code == "invalid_input" and e.fix
        return
    e = code(edits.apply, small(), op)  # the all-digit load name is the network layer's rule
    assert e.code == "invalid_input" and e.fix


def test_removing_the_reference_bus_and_islanding_are_allowed(texas):
    from chatlmp.session import Session

    s = Session("texas2k")
    ref = s.case.ref_bus
    e = s.apply({"op": "remove", "bus": int(s.case.bus_ids[ref])})
    assert e.change.structural and ref not in s.case.bus_ids
    out = s.solve("dc")  # the view re-picks a reference per live island
    assert len(s.topo.refs) >= 1 and np.isfinite(out["dc"].pf).all()
    s = Session("texas2k")
    bus = s.case.bus_ids[int(np.argmax(s.case.bus[:, PD]))]
    hits = [k for k in range(s.case.nl) if bus in (s.case.branch[k, 0], s.case.branch[k, 1])]
    for k in hits[:-1]:
        s.apply({"op": "remove", "branch": k})
    e = s.apply({"op": "remove", "branch": hits[-1]})
    assert e.islanded["buses"][0] == str(int(bus)) and e.islanded["load_mw"] > 0
    out = s.solve("dc")
    assert out["dc"].pf.shape == (s.case.nl,) and (~s.topo.live).sum() >= 1


# ---- the session: replay determinism, undo and redo -----------------------------------------------------------
def _state(s) -> dict:
    st = s.state
    return {"arrays": [a.tolist() for a in (st.branch_on, st.gen_on, st.pg, st.vg, st.pmax)],
            "rest": json.dumps([st.area_scale, st.renewables, st.cost_model, st.zone_scale, st.bus_scale, st.inj],
                               sort_keys=True)}


def _random_log(s, rng: random.Random, count: int) -> list[dict]:
    """`count` ops that apply, drawn from every op kind (ops the network rejects are drawn again)."""
    log: list[dict] = []
    k = 0
    while len(log) < count:
        k += 1
        n, v = s.net, s.view
        buses, branches, gens, loads = list(n.buses.index), list(v.branch_names), list(v.gen_names), list(n.loads.index)
        num = refs.bus_numbers(n)
        pick = rng.random()
        if pick < 0.08:
            op = {"op": "add_bus", "name": f"nb{k}", "number": 90000 + k, "kv": rng.choice([138.0, 345.0]),
                  "sub": num[rng.choice(buses)]}
        elif pick < 0.18:
            a, b = rng.sample(buses, 2)
            op = {"op": "add_branch", "name": f"nl{k}", "from": num[a], "to": num[b], "x": rng.uniform(0.005, 0.1),
                  "rate": rng.choice([0.0, 300.0, 900.0])}
        elif pick < 0.26:
            op = {"op": "add_gen", "name": f"ng{k}", "bus": num[rng.choice(buses)], "pmax": rng.uniform(10, 400),
                  "fuel": rng.choice(["gas", "wind", "solar"])}
        elif pick < 0.32:
            op = {"op": "add_load", "name": f"nd{k}", "bus": num[rng.choice(buses)], "pd": rng.uniform(1, 80)}
        elif pick < 0.42:
            kind = rng.choice(["branch", "gen", "load", "bus"])
            pool = {"branch": branches, "gen": gens, "load": loads, "bus": buses}[kind]
            op = {"op": "remove", kind: str(rng.choice(pool))}
        elif pick < 0.58:
            kind = rng.choice(["branch", "gen", "load", "state", "state"])
            b, g = str(rng.choice(branches)), str(rng.choice(gens))
            if kind == "branch":
                op = {"op": "set", "branch": b, "rate": rng.uniform(100, 1500), "x_scale": rng.uniform(0.8, 1.2)}
            elif kind == "gen":
                op = {"op": "set", "gen": g, "cost": rng.uniform(5, 60), "p": rng.uniform(0, 50)}
            elif kind == "load":
                op = {"op": "set", "load": str(rng.choice(loads)), "pd": rng.uniform(0, 100)}
            else:  # the operating point only, or a limit under the dispatch
                op = rng.choice([{"op": "set", "gen": g, "p": rng.uniform(0, 300)},
                                 {"op": "set", "gen": g, "on": rng.random() < 0.5},
                                 {"op": "set", "gen": g, "v": rng.uniform(0.95, 1.05)},
                                 {"op": "set", "branch": b, "on": rng.random() < 0.3},
                                 {"op": "set", "gen": g, "pmax": rng.uniform(5, 100)}])
        elif pick < 0.70:
            op = {"op": "branch_status", "branch": str(rng.choice(branches)), "on": rng.random() < 0.3}
        elif pick < 0.78:
            op = {"op": "gen_p", "gen": str(rng.choice(gens)), "mw": rng.uniform(0, 300)}
        elif pick < 0.86:
            op = {"op": "load_scale", "area": int(rng.choice(sorted(s.case.area_names))), "factor": rng.uniform(0.9, 1.1)}
        elif pick < 0.90:
            op = {"op": "renewables", "fraction": rng.uniform(0.2, 0.9)}
        elif pick < 0.95:
            op = {"op": "branch_rating", "branch": int(rng.randrange(3000)), "mva": rng.uniform(100, 900)}
        elif pick < 0.985:
            op = {"op": "restore_branches"}
        else:
            op = {"op": "reset"}
        try:
            op = parse_edit(op)
            s.apply(op)
        except AgentError:
            continue
        log.append(op)
    return log


def test_a_random_log_replays_equal_to_its_undo_stack(texas):
    """200 random ops: undoing back to op k gives the network and state that replaying the first k ops gives, bit for
    bit; redo is the op again; the same log gives the same snapshot id."""
    from chatlmp.agent.target import Resolved
    from chatlmp.cases import network_fingerprint as case_fp
    from chatlmp.session import Session

    s = Session("texas2k")
    log = _random_log(s, random.Random(20261019), 200)
    assert {op["op"] for op in log} >= {"add_bus", "add_branch", "add_gen", "add_load", "remove", "set", "reset"}
    assert sum(op["op"] == "set" and not edits.touches_network(op) for op in log) >= 5
    assert s.edit_ops() == log
    at_end = (frames(s.net), _state(s), network_fingerprint(s.net))
    marks = {}
    for k in (150, 97, 40, 0):
        while len(s.history) > k:
            s.undo()
        marks[k] = (frames(s.net), _state(s), network_fingerprint(s.net))
    for k, (f, st, fp) in marks.items():
        r = Session("texas2k")
        for op in log[:k]:
            r.apply(op)
        assert_same(frames(r.net), f)
        assert _state(r) == st and network_fingerprint(r.net) == fp, k
    assert s.net is s.base_net  # every network edit undone: the case's own Network again
    while s.future:
        s.redo()
    assert_same(frames(s.net), at_end[0])
    assert _state(s) == at_end[1] and network_fingerprint(s.net) == at_end[2]
    a = Resolved("texas2k", log, None, case_fp("texas2k"))
    b = Resolved("texas2k", [dict(op) for op in log], None, case_fp("texas2k"))
    assert a.snapshot_id == b.snapshot_id


def test_undo_then_redo_is_bit_identical_and_the_case_is_never_touched(texas):
    from chatlmp.cases import load_network
    from chatlmp.session import Session

    base = frames(load_network("texas2k"))
    s = Session("texas2k")
    for e in ["add_bus name=pw number=90001 kv=345 sub=1858", "add_branch name=tie from=90001 to=1858 x=0.008 rate=900",
              "add_gen name=ccgt bus=pw pmax=500", "remove bus=1857", "set gen=12 pmax=400 cost=22"]:
        s.apply(parse_edit(e))
    after = (frames(s.net), _state(s))
    v = s.net_version
    for _ in range(5):
        s.undo()
    for _ in range(5):
        s.redo()
    assert_same(frames(s.net), after[0])
    assert _state(s) == after[1] and s.net_version == v + 10
    assert_same(base, frames(load_network("texas2k")))


def test_a_rejected_first_edit_leaves_the_case_network_shared(texas):
    from chatlmp.session import Session

    s = Session("texas2k")
    with pytest.raises(AgentError):
        s.apply(parse_edit("add_branch name=t from=1858 to=99999999 x=0.01"))
    assert s.net is s.base_net and s.net_version == 0 and not s.history


# the operating-point `set`s and the older op each one stands for (docs/flexibility.md)
STATE_SETS = [("set gen=0 p=50", {"op": "gen_p", "gen": 0, "mw": 50}),
              ("set gen=0 p_set=40", {"op": "gen_p", "gen": 0, "mw": 40}),
              ("set gen=0 on=false", {"op": "gen_status", "gen": 0, "on": False}),
              ("set gen=0 active=false", {"op": "gen_status", "gen": 0, "on": False}),
              ("set gen=0 v=1.02", {"op": "gen_v", "gen": 0, "pu": 1.02}),
              ("set branch=1 on=false", {"op": "branch_status", "branch": 1, "on": False})]


@pytest.mark.parametrize("edit, older", STATE_SETS)
def test_a_set_of_the_operating_point_only_is_the_older_op(texas, edit, older):
    """`set` of `on`, `p` or `v` alone changes the operating point as `branch_status`, `gen_status`, `gen_p` and
    `gen_v` do, and leaves the network alone (no copy, no new version, not in the workers' log), on a fresh session
    and on an edited one; undo and redo too."""
    from chatlmp.session import Session

    for first in ([], ["set gen=1 pmax=300"]):
        s, r = Session("texas2k"), Session("texas2k")
        for e in first:
            s.apply(parse_edit(e))
            r.apply(parse_edit(e))
        net, v, before = s.net, s.net_version, _state(s)
        e = s.apply(parse_edit(edit))
        r.apply(older)
        assert _state(s) == _state(r) and s.net is net and s.net_version == v
        assert e.label.startswith("Set ") and s.network_edits() == [parse_edit(x) for x in first]
        s.undo()
        assert _state(s) == before and s.net is net
        s.redo()
        assert _state(s) == _state(r) and s.net_version == v


def test_a_lower_pmax_brings_the_dispatch_down_with_it(texas):
    """`set gen=… pmax=…` under the unit's dispatch clips the dispatch (as `gen_p` clips to the limits), so no solve
    runs a unit above its maximum; a `p` over the limit is clipped, and the labels say so."""
    from chatlmp.session import Session

    s = Session("texas2k")
    g = int(np.argmax(np.where(s.case.gen[:, PMIN] <= 0, s.state.pg, -1)))  # the largest unit with no minimum
    pg, low = float(s.state.pg[g]), float(round(s.state.pg[g] / 3))
    e = s.apply(parse_edit(f"set gen={g} pmax={low:g}"))
    assert s.state.pg[g] == s.state.pmax[g] == s.case.gen[g, PMAX] == low
    assert e.label.endswith(f"; dispatch {pg:g} → {low:g} MW")
    s.undo()
    assert s.state.pg[g] == pg
    e = s.apply(parse_edit(f"set gen={g} p={10 * pg:g}"))
    top = float(s.case.gen[g, PMAX])
    assert s.state.pg[g] == top and e.label.endswith(f"(clipped to {top:g} MW)")
    e = s.apply(parse_edit(f"set gen={g} pmax={10 * pg:g}"))  # a higher limit leaves the dispatch where it is
    assert s.state.pg[g] == top and "dispatch" not in e.label


def test_a_reset_says_what_it_put_back_and_took_away(texas):
    from chatlmp.session import Session

    s = Session("texas2k")
    s.apply(parse_edit("add_bus name=pw number=90001 kv=345 sub=1858"))
    gone = s.apply(parse_edit("remove branch=1855-1858-1")).change.removed["branch"]
    e = s.apply({"op": "reset"})
    assert s.net is s.base_net
    assert e.structure()["added"] == {"branch": gone} and e.structure()["removed"] == {"bus": ["pw"]}
    u = s.undo()
    assert u.structure(undone=True)["added"] == {"bus": ["pw"]} and "pw" in s.net.buses.index
    s.redo()
    assert s.net is s.base_net and s.history[-1].structure()["removed"] == {"bus": ["pw"]}
