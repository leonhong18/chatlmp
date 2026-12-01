"""AC results on networks with dead islands and units that are off (engine/acpf.py).

A dead island (no generation or no load) never enters the AC equations, so the voltages there are only the warm
start. Its branches carry nothing and units that are off (tripped, or in a dead island) give no reactive power, as in
DC; the raw V is kept for the next warm start. The losses are the live network's.
"""
import numpy as np
import pytest

from chatlmp.engine import contingency as C
from chatlmp.engine.acpf import ac_power_flow
from chatlmp.engine.network import topology
from chatlmp.model.case import GEN_STATUS, PD, PG, QD, VG


def _without(case, topo, ks):
    on = topo.branch_on.copy()
    on[list(ks)] = False
    t2 = topology(case, on, topo.gen_on)
    return t2, np.flatnonzero(on & ~(t2.live[case.f] & t2.live[case.t]))


def test_dead_island_branches_carry_nothing(ieee300):
    """IEEE 300 outages 87, 242 and 2 leave dead islands with branches inside (87 reported 523 MVA on one, 2 put
    19 branches and 0.5 MW of phantom losses into the result)."""
    topo = topology(ieee300)
    base = ac_power_flow(ieee300, topo)
    for k in (87, 242, 2):
        t2, inner = _without(ieee300, topo, [k])
        assert len(inner)
        r = ac_power_flow(ieee300, t2, V0=base.V, q_start=(base.q_limited, base.qg[base.q_limited]))
        assert r.converged
        assert np.all(r.sf[inner] == 0) and np.all(r.st[inner] == 0), k
        assert np.all(np.nan_to_num(r.loading[inner]) == 0), k
        live = ~np.isin(np.arange(ieee300.nl), inner)
        assert r.losses_mw == pytest.approx(float(np.sum(r.sf[live].real + r.st[live].real)), abs=1e-12)
        assert np.any(r.V[~t2.live] != 0)  # the warm start is kept for the next solve


def test_a_stale_warm_start_reaches_no_result(texas):
    """Texas2k: two outages leave a dead two-bus pocket with a rated branch inside. Its loading was the warm start's
    (82.5% from the base case; 424.9% with that start rotated 20° at one pocket bus, reported converged), and
    `ac_confirm` ranked from it."""
    topo = topology(texas)
    base = ac_power_flow(texas, topo)
    t2, inner = _without(texas, topo, [14, 107])
    assert 2407 in inner
    V0 = base.V.copy()
    V0[texas.f[2407]] *= np.exp(1j * np.deg2rad(20))
    r = ac_power_flow(texas, t2, V0=V0)
    assert r.converged and r.loading[2407] == 0 and r.sf[2407] == 0
    o = C.Outage(branch=14, radial=True, branches=(14, 107))
    res = C.ac_confirm(texas, topo, base, o, texas.gen[:, PG], texas.gen[:, VG], texas.bus[:, PD], texas.bus[:, QD],
                       C.ContingencyOptions())
    assert res["converged"] and res["worst_branch"] not in set(inner.tolist())


def test_units_that_are_off_give_no_reactive_power(texas):
    """Texas2k with unit 241 tripped reported its stored 435.5 MVAr, so the units' Q summed 435.5 MVAr more than
    the in-service units give."""
    on = texas.gen[:, GEN_STATUS] > 0
    on[241] = False
    topo = topology(texas, gen_on=on)
    r = ac_power_flow(texas, topo)
    assert r.converged and r.qg[241] == 0.0
    assert np.all(r.qg[~(topo.gen_on & topo.live[texas.gen_bus])] == 0.0)
