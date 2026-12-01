"""PTDF, LODF and N-1 screening: exact against re-solves and against pandapower's makePTDF/makeLODF."""
import numpy as np
import pytest

from chatlmp.engine.contingency import ContingencyOptions, dc_screen, post_outage_flows
from chatlmp.engine.dcpf import DCSolver
from chatlmp.engine.network import topology
from chatlmp.engine.sensitivity import lodf, make_group, ptdf_matrix, transfer_ptdf


def test_ptdf_matches_pandapower(ieee118):
    from pandapower.pypower import idx_brch, idx_bus
    from pandapower.pypower.makePTDF import makePTDF

    c = ieee118
    topo = topology(c)
    br = np.zeros((c.nl, idx_brch.branch_cols))
    br[:, :13] = c.branch[:, :13]
    br[:, 0], br[:, 1] = c.f, c.t
    bus = np.zeros((c.nb, idx_bus.bus_cols))
    bus[:, :13] = c.bus[:, :13]
    bus[:, 0] = np.arange(c.nb)
    ref = makePTDF(c.base_mva, bus, br, slack=c.ref_bus)
    ours = ptdf_matrix(DCSolver(c, topo))
    assert np.abs(ref - ours).max() < 1e-9


def test_transfer_ptdf_is_superposition(texas):
    topo = topology(texas)
    s = DCSolver(texas, topo)
    P = ptdf_matrix(s)
    a = make_group(texas, topo.gen_on, "bus", int(texas.bus_ids[100]))
    b = make_group(texas, topo.gen_on, "bus", int(texas.bus_ids[1500]))
    v = transfer_ptdf(s, a, b)
    assert np.abs(v - (P[:, 100] - P[:, 1500])).max() < 1e-10


def test_area_transfer_flow_conservation(texas):
    topo = topology(texas)
    s = DCSolver(texas, topo)
    src = make_group(texas, topo.gen_on, "area", 6)
    snk = make_group(texas, topo.gen_on, "area", 7)
    assert abs(src.weights.sum() - 1) < 1e-12
    v = transfer_ptdf(s, src, snk)
    # net PTDF injection at every bus equals the transfer weights
    inj = texas.f, texas.t
    net = np.bincount(inj[0], weights=v, minlength=texas.nb) - np.bincount(inj[1], weights=v, minlength=texas.nb)
    x = np.zeros(texas.nb)
    np.add.at(x, src.buses, src.weights)
    np.add.at(x, snk.buses, -snk.weights)
    assert np.abs(net - x).max() < 1e-9


def test_lodf_equals_resolve(texas):
    topo = topology(texas)
    s = DCSolver(texas, topo)
    base = s.solve(texas.gen[:, 1])
    rng = np.random.default_rng(0)
    for k in rng.choice(np.flatnonzero(texas.branch_kind == "line"), 12, replace=False):
        col, radial = lodf(s, int(k))
        if radial:
            continue
        on = topo.branch_on.copy()
        on[k] = False
        r = DCSolver(texas, topology(texas, on)).solve(texas.gen[:, 1])
        pred = base.pf + col * base.pf[k]
        pred[k] = 0
        assert np.abs(pred - r.pf).max() < 1e-6


def test_post_outage_flows_including_radial(texas):
    topo = topology(texas)
    s = DCSolver(texas, topo)
    base = s.solve(texas.gen[:, 1])
    kv = texas.bus[:, 9]
    gsu = np.flatnonzero((kv[texas.f] == 13.8) | (kv[texas.t] == 13.8))[:3]
    lines = np.flatnonzero(texas.branch_kind == "line")[:3]
    ks = np.r_[gsu, lines]
    post, radial, _ = post_outage_flows(s, base.pf, ks)
    assert radial[:3].all() and not radial[3:].any()
    for j, k in enumerate(ks):
        on = topo.branch_on.copy()
        on[k] = False
        t2 = topology(texas, on)
        r = DCSolver(texas, t2).solve(texas.gen[:, 1])
        main = ~(np.isin(texas.f, np.flatnonzero(~t2.live)) | np.isin(texas.t, np.flatnonzero(~t2.live)))
        assert np.abs(post[main, j] - r.pf[main]).max() < 1e-6


def test_dc_screen_covers_every_branch(ieee118):
    topo = topology(ieee118)
    s = DCSolver(ieee118, topo)
    base = s.solve(ieee118.gen[:, 1])
    outs = dc_screen(s, base.pf, np.flatnonzero(topo.branch_on), base.pbus, ContingencyOptions())
    assert len(outs) == int(topo.branch_on.sum())
    assert all(o.dc_max_loading >= 0 for o in outs)


@pytest.mark.slow
def test_full_ac_n1_finds_unsolvable_outages(texas):
    from chatlmp.engine import parallel
    from chatlmp.session import Session

    s = Session("texas2k")
    out = s.contingency(ac_top_k=10**6)
    parallel.shutdown()
    assert out["ac_confirmed"] == out["screened"] == 3043
    assert sum(1 for o in out["outages"] if o.ac and not o.ac["converged"]) >= 5
