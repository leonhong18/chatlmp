"""Editable sessions: edits, undo/redo exactness, redispatch, scenario knobs."""
import numpy as np
import pytest

from chatlmp.session import Session

pytestmark = pytest.mark.cases("texas2k", "ieee118")  # every test here opens a built case


def test_undo_redo_is_exact(texas):
    s = Session("texas2k")
    base = s.solve("dc")["dc"].pf.copy()
    k = int(np.flatnonzero((s.case.branch_kv() >= 345) & (s.case.branch_kind == "line"))[3])
    s.apply({"op": "branch_status", "branch": k, "on": False})
    after = s.solve("dc")["dc"].pf.copy()
    assert after[k] == 0 and np.abs(after - base).max() > 1
    s.undo()
    assert np.array_equal(s.solve("dc")["dc"].pf, base)
    s.redo()
    assert np.array_equal(s.solve("dc")["dc"].pf, after)


def test_load_scaling_redispatches(texas):
    s = Session("texas2k")
    p0 = s.state.pg.sum()
    s.apply({"op": "load_scale", "area": 7, "factor": 1.1})
    added = s.pd.sum() - s.case.bus[:, 2].sum()
    assert added > 100
    assert abs((s.state.pg.sum() - p0) - added) < 1e-6  # spread across units, not dumped on the slack
    r = s.solve("ac")["ac"]
    assert r.converged


def test_renewables_and_costs(texas):
    s = Session("texas2k")
    s.apply({"op": "renewables", "fraction": 0.9})
    wind = np.array([f == "wind" for f in s.case.gen_fuel])
    assert abs(s.state.pmax[wind].sum() - 0.9 * s.case.meta["pmax_nameplate"][wind].sum()) < 1e-6
    s.apply({"op": "cost_model", "model": "case"})
    assert s.state.cost_model == "case"
    s.apply({"op": "reset"})
    assert s.state.cost_model == "studio" and s.state.renewables is None
    assert len(s.history) == 3


def test_generator_edits(ieee118):
    s = Session("ieee118")
    g = 5
    s.apply({"op": "gen_p", "gen": g, "mw": 50})
    assert s.state.pg[g] == 50
    s.apply({"op": "gen_v", "gen": g, "pu": 1.02})
    r = s.solve("ac")["ac"]
    assert abs(r.vm[s.case.gen_bus[g]] - 1.02) < 1e-6 or g in r.q_limited
    s.apply({"op": "gen_status", "gen": g})
    assert not s.state.gen_on[g]


def test_tripping_the_slack_generator_moves_the_reference(texas):
    s = Session("texas2k")
    s.apply({"op": "gen_status", "gen": 0, "on": False})
    assert s.topo.ref != s.case.ref_bus
    r = s.solve("ac")["ac"]
    assert r.converged
    assert abs(r.pg[s.topo.gen_on].sum() - (s.pd.sum() + r.losses_mw)) < 1e-3


def test_wind_redispatch_ignores_tripped_units(texas):
    s = Session("texas2k")
    wind = [g for g, f in enumerate(s.case.gen_fuel) if f == "wind"]
    s.apply({"op": "gen_status", "gen": wind[0], "on": False})
    p0 = s.state.pg[s.state.gen_on].sum()
    s.apply({"op": "renewables", "fraction": 0.9})
    assert abs(s.state.pg[s.state.gen_on].sum() - p0) < 1e-6
