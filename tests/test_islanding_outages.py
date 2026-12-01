"""Islanding (radial) outages: what they leave live and who picks up (engine/contingency.py `split_after`).

An islanding outage leaves what `topology()` gives for the network without the branch: a part stays live with both
in-service generation and load, with its own reference (the island's, if it holds it); a part without both is
de-energized with its load and units. The yardstick is that topology, re-factorized and re-solved. The bases here
have several live islands (the shape a user cut, an imported case or a time-series hour gives), outages that cut off
a reference other than the system's, outages that leave a part with generation and load on its own, and outages
that leave no part with both, on the N-1 screen, the SCOPF's LP rows on both engines, and N-1-1.
"""
import numpy as np
import pytest
import scipy.sparse as sp
from scipy.sparse.csgraph import connected_components

from chatlmp.engine.contingency import ContingencyOptions, N1Job, dc_screen, post_outage_flows
from chatlmp.engine.dcpf import DCSolver
from chatlmp.engine.network import topology
from chatlmp.engine.opf import solve_dc_opf
from chatlmp.engine.scopf import PostFlows, ScopfOptions, contingency_set, monitored_set, solve_scopf
from chatlmp.engine.scopf_full import solve_full
from chatlmp.model.case import BR_STATUS, BR_X, GEN_STATUS, PD, PG, PMAX, QD, RATE_A

from test_scopf import lmp_gap, rated118  # noqa: F401  (rated118 is a fixture)


@pytest.fixture(scope="module")
def split118(rated118):
    """The rated IEEE 118 with buses 1-30 cut off: three live islands, references 69, 10 and 31 (rows 68, 9, 30)."""
    c = rated118.copy()
    inner = np.zeros(c.nb, bool)
    inner[:30] = True
    c.branch[inner[c.f] != inner[c.t], BR_STATUS] = 0
    assert topology(c).refs.tolist() == [68, 9, 30]
    return c


@pytest.fixture(scope="module")
def texas_two_islands(texas):
    """Texas2k with branches 2210 and 2466 open: a four-bus live island (one 21 MW unit, 7.2 MW of load) beside the
    main one. Its branches 2226 and 2475 each leave no part with both generation and load."""
    c = texas.copy()
    c.branch[[2210, 2466], BR_STATUS] = 0
    assert len(topology(c).refs) == 2
    return c


def _dispatch(case):
    rng = np.random.default_rng(3)
    return case.gen[:, PMAX] * rng.uniform(0.2, 0.9, case.ng), case.bus[:, PD].copy()


def _truth(case, topo, k, pg, pd):
    """The network without branch k, re-factorized: its flows and the buses it de-energizes."""
    on = topo.branch_on.copy()
    on[k] = False
    t2 = topology(case, on, topo.gen_on)
    return DCSolver(case, t2).solve(pg, pd).pf, topo.live & ~t2.live


@pytest.mark.parametrize("name", ["ieee118", "split118", "texas_two_islands"])
def test_every_islanding_outage_equals_the_resolved_network(name, request):
    """Every branch's flow after every islanding outage, live parts and de-energized ones alike, and the buses
    de-energized. On the split IEEE 118, outages 6 and 8 cut off island B's reference (they were 81 and 93 MW off); on
    Texas2k, outage 2475 leaves no part live (2225 and 2226 kept 4.3 and −7.2 MW); on IEEE 118 some leave a part
    with its own generation and load, which the screen used to de-energize."""
    case = request.getfixturevalue(name)
    topo = topology(case)
    s = DCSolver(case, topo)
    pg, pd = _dispatch(case) if name != "texas_two_islands" else (case.gen[:, PG], case.bus[:, PD])
    base = s.solve(pg, pd)
    ks = np.flatnonzero(topo.branch_on)
    post, radial, islands = post_outage_flows(s, base.pf, ks)
    assert radial.sum() >= 3
    for j in np.flatnonzero(radial):
        truth, lost = _truth(case, topo, ks[j], pg, pd)
        assert np.abs(post[:, j] - truth).max() < 1e-6, ks[j]
        assert islands[j].tolist() == np.flatnonzero(lost).tolist(), ks[j]
    if name == "split118":
        assert {6, 8} <= set(ks[radial].tolist())


def test_an_outage_that_leaves_no_part_live_deenergizes_everything(rated118):
    """Only the 550 MW unit on leaf bus 10 in service: opening its branch leaves generation without load on one side
    and load without generation on the other, so nothing stays live. The screen, the N-1 job and the SCOPF with
    islanding included used to raise ("attempt to get argmax of an empty sequence")."""
    c = rated118.copy()
    unit = np.flatnonzero(c.gen_bus == 9)
    c.gen[:, GEN_STATUS] = 0
    c.gen[unit, GEN_STATUS] = 1
    c.bus[:, PD] *= 0.1
    c.bus[:, QD] *= 0.1
    topo = topology(c)
    s = DCSolver(c, topo)
    pg = np.where(topo.gen_on, c.gen[:, PG], 0.0)
    base = s.solve(pg, c.bus[:, PD])
    leaf = np.flatnonzero(topo.branch_on & ((c.f == 9) | (c.t == 9)))
    post, radial, islands = post_outage_flows(s, base.pf, leaf)
    assert radial.all() and np.all(post == 0.0)
    assert islands[0].tolist() == np.flatnonzero(topo.live).tolist()  # all load and generation islanded
    outs = dc_screen(s, base.pf, np.flatnonzero(topo.branch_on), base.pbus, ContingencyOptions())
    (o,) = [o for o in outs if o.branch == leaf[0]]
    assert o.radial and len(o.islanded_buses) == int(topo.live.sum())
    job = N1Job(c, topo, s, base.pf, base.pbus, None, pg, np.ones(c.ng), c.bus[:, PD], c.bus[:, QD],
                ContingencyOptions(ac_top_k=0))
    assert job.run(parallel=False).state == "done"
    r = solve_scopf(c, topo, c.bus[:, PD], c.gencost, None, None, ScopfOptions(islanding="include", penalty=2000.0))
    assert r.certified and r.status == "Optimal"


def test_scopf_rows_reproduce_the_resolved_network(split118):
    """S·(injections) and the scan's flow of every islanding single on the split IEEE 118, against the re-factorized
    network (outages 6 and 8 cut off island B's reference: both were 81 and 93 MW off)."""
    case = split118
    topo = topology(case)
    o = ScopfOptions(islanding="include")
    mon, ctgs = monitored_set(case, topo, o), contingency_set(case, topo, o)
    pf = PostFlows(case, topo, DCSolver(case, topo), mon, ctgs)
    pf.classify()
    pg, pd = _dispatch(case)
    f = DCSolver(case, topo).solve(pg, pd).pf
    rad = np.flatnonzero(ctgs.radial)
    assert {6, 8} <= set(ctgs.single[rad].tolist())
    for c in rad:
        k = int(ctgs.single[c])
        truth, lost = _truth(case, topo, k, pg, pd)
        live = topo.live & ~lost
        inj = np.bincount(case.gen_bus, weights=np.where(live[case.gen_bus], pg, 0.0), minlength=case.nb) - pd
        for e in range(mon.n):
            b = int(mon.branch[e])
            S, _ = pf.row(e, c)
            assert abs(S[live] @ inj[live] - truth[b]) < 1e-8, (k, b)
            assert abs(pf.post_one(e, c, f, pg, pd) - truth[b]) < 1e-8, (k, b)


def _island_b_rated(split118, scale: float):
    """Island B's branches rated at `scale` × their DC-OPF flow (20 MW floor), so its post-contingency rows bind."""
    c = split118.copy()
    topo = topology(c)
    inner = np.zeros(c.nb, bool)
    inner[:30] = True
    inb = inner[c.f] & inner[c.t] & topo.branch_on
    f0 = solve_dc_opf(c, topo).pf
    c.branch[inb, RATE_A] = np.round(np.maximum(np.abs(f0[inb]) * scale, 20.0), 0)
    return c


@pytest.mark.parametrize("engine", ["kernel", "pypsa"])
def test_scopf_on_a_multi_island_base_equals_the_full_formulation(split118, engine):
    """With island B rated at 1.15× its flows, constraint generation certified a dispatch $1.18/h cheaper than the
    full formulation's, priced $4.14/MWh apart, that overloads a line by 0.22 MW after outage 6 or 8."""
    case = _island_b_rated(split118, 1.15)
    topo = topology(case)
    o = ScopfOptions(islanding="include", penalty=2000.0)
    if engine == "kernel":
        r = solve_scopf(case, topo, case.bus[:, PD], case.gencost, None, None, o)
    else:
        pytest.importorskip("pypsa")
        from test_scopf_pypsa import pypsa_scopf

        case, r = pypsa_scopf(case, o)
        topo = topology(case)
    f = solve_full(case, topo, case.bus[:, PD], case.gencost, None, None, o)
    assert r.certified
    assert r.objective == pytest.approx(f["objective"], rel=1e-9)
    assert lmp_gap(case, r.lmp, f["lmp"]) < 1e-6
    for k in (6, 8):  # the returned dispatch, re-solved after each outage, within every rating
        on = topo.branch_on.copy()
        on[k] = False
        post = DCSolver(case, topology(case, on, topo.gen_on)).solve(r.pg, case.bus[:, PD]).pf
        rate = case.branch[:, RATE_A]
        assert np.all(np.abs(post[rate > 0]) <= rate[rate > 0] + 1e-6), k


def _bridges(case, topo) -> set:
    """In-service branches whose opening adds a connected component (graph bridges), by brute force."""
    on = np.flatnonzero(topo.branch_on)

    def parts(keep):
        idx = on[keep]
        g = sp.coo_matrix((np.ones(len(idx)), (case.f[idx], case.t[idx])), shape=(case.nb, case.nb))
        return connected_components(g, directed=False)[0]

    n0 = parts(np.ones(len(on), bool))
    return {int(k) for i, k in enumerate(on) if parts(np.arange(len(on)) != i) > n0}


@pytest.mark.parametrize("name,count", [("ieee118", 9), ("texas", 282)])
def test_the_islanding_outages_are_the_bridges(name, count, request):
    """Exactly the graph's bridges are screened as islanding (9 on IEEE 118, 282 on Texas2k), on the N-1 screen and
    in the SCOPF's contingency set, and no infinite or NaN column reaches a flow."""
    case = request.getfixturevalue(name)
    topo = topology(case)
    s = DCSolver(case, topo)
    base = s.solve(case.gen[:, PG], case.bus[:, PD])
    ks = np.flatnonzero(topo.branch_on)
    post, radial, _ = post_outage_flows(s, base.pf, ks)
    truth = _bridges(case, topo)
    assert len(truth) == count and set(ks[radial].tolist()) == truth
    assert np.isfinite(post).all()
    o = ScopfOptions(islanding="include")
    pf = PostFlows(case, topo, s, monitored_set(case, topo, o), contingency_set(case, topo, o))
    pf.classify()
    assert set(pf.ctgs.single[pf.ctgs.radial].tolist()) == truth


def test_a_meshed_branch_of_zero_reactance_is_not_islanding(rated118):
    """The rated IEEE 118 with branch 37 (Tanners Creek – Sorenson, meshed) at x = 0: the DC model floors it at 1e-9 p.u., so
    1 − Φ_kk is 5e-9, under the islanding tolerance. The outage was screened as islanding and put Sorenson – East
    Lima 274 MW off (292 MW against 18 MW re-solved); it islands nothing, and the LODF stays exact."""
    c = rated118.copy()
    c.branch[37, BR_X] = 0.0
    topo = topology(c)
    s = DCSolver(c, topo)
    pg, pd = c.gen[:, PG], c.bus[:, PD]
    base = s.solve(pg, pd)
    post, radial, islands = post_outage_flows(s, base.pf, np.array([37]))
    truth, lost = _truth(c, topo, 37, pg, pd)
    assert not radial[0] and islands[0] is None and not lost.any()
    assert np.abs(post[:, 0] - truth).max() < 1e-4
    o = ScopfOptions(islanding="skip")  # an islanding outage would be skipped: this one must be screened
    mon, ctgs = monitored_set(c, topo, o), contingency_set(c, topo, o)
    pf = PostFlows(c, topo, s, mon, ctgs)
    pf.classify()
    j = int(np.flatnonzero(ctgs.single == 37)[0])
    assert not ctgs.radial[j] and mon.n > 100
    for e in range(mon.n):
        assert abs(pf.post_one(e, j, base.pf, pg, pd) - truth[int(mon.branch[e])]) < 1e-4
