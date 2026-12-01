"""The hosting heatmap (engine/hosting.py) against FCITC bus by bus.

Injection capability at bus b is fcitc(b → system) and load hosting is fcitc(system → b), with the same monitored
set, contingencies, min_tdf and pre-existing rule; `test_transfer.py` pins fcitc itself to brute force. The pruned
screen must reproduce it at every sampled bus, on its default path, on the path that evaluates far contingency
families exactly, with list contingencies (two branches, branch + unit, unit only), and on the worker pool.
"""
import numpy as np
import pytest

from chatlmp.engine.contingency import Contingency
from chatlmp.engine.dcpf import DCSolver
from chatlmp.engine.hosting import HostingOptions, build_index, hosting, index_candidates
from chatlmp.engine.network import topology
from chatlmp.engine.sensitivity import make_group
from chatlmp.engine.sensitivity_service import cached_solver
from chatlmp.engine.transfer import AtcOptions, build_screen, fcitc
from chatlmp.model.case import PD, PG, QD, RATE_A, VG


def setup(case):
    topo = topology(case)
    return topo, cached_solver(case, topo), case.gen[:, PG].copy(), case.bus[:, PD].copy()


def check_against_fcitc(case, r, opts, n=12, seed=0):
    topo, solver, pg, pd = setup(case)
    ao = AtcOptions(**{k: getattr(opts, k) for k in ("contingencies", "monitored", "monitor_min_kv",
                                                     "contingency_min_kv", "rating", "min_tdf")}, limiters=1)
    sc = build_screen(case, topo, solver, pg, pd, ao)
    sysg = make_group(case, topo.gen_on, "system", 0, basis=opts.balance)
    idx = np.random.default_rng(seed).choice(len(r.buses), size=min(n, len(r.buses)), replace=False)
    for i in idx:
        b = make_group(case, topo.gen_on, "bus", int(case.bus[r.buses[i], 0]))
        g, ld = fcitc(sc, [(b, sysg), (sysg, b)], ao)
        for side, res in (("gen", g), ("load", ld)):
            ref = min(res.fcitc if res.fcitc is not None else np.inf, opts.max_mw)
            assert getattr(r, side).mw[i] == pytest.approx(ref, abs=1e-6), (side, i)
            if ref < opts.max_mw:  # the limiter it names is the one fcitc names (or ties with it)
                lim = r.limiter(side, int(i))
                assert lim.mw == pytest.approx(res.limiters[0].mw, abs=1e-6)


@pytest.fixture(scope="module")
def tx(texas):
    topo, solver, pg, pd = setup(texas)
    o = HostingOptions(min_kv=115, ac_top=0)
    return o, hosting(texas, topo, solver, pg, pd, o, parallel=False)


def test_hosting_equals_fcitc_per_bus(texas, tx):
    o, r = tx
    assert len(r.buses) == int((texas.bus[:, 9] >= 115).sum())
    assert r.counts["skipped"]["islanding"] > 0 and r.state == "done"
    check_against_fcitc(texas, r, o, n=16)


def test_far_families_evaluated_exactly(texas):
    """A small near set (ε = 2 × min_tdf) leaves strong contingencies to the bounded far family: still exact."""
    topo, solver, pg, pd = setup(texas)
    o = HostingOptions(min_kv=115, ac_top=0, near=2.0, contingency_min_kv=345)
    r = hosting(texas, topo, solver, pg, pd, o, parallel=False)
    assert r.counts["refined"] > 100
    check_against_fcitc(texas, r, o, n=12, seed=3)


def test_list_contingencies_and_load_balance(texas):
    c = texas.copy()
    kv = c.branch_kv()
    br = np.flatnonzero(kv >= 345)
    g = int(np.argmax(c.gen[:, PG]))
    c.meta = dict(c.meta)
    c.meta["contingencies"] = [Contingency("double", (int(br[3]), int(br[40]))),
                               Contingency("line+unit", (int(br[10]),), (g,)),
                               Contingency("unit", (), (g,)),
                               Contingency("single", (int(br[7]),))]
    topo, solver, pg, pd = setup(c)
    o = HostingOptions(min_kv=345, ac_top=0, contingencies="imported", balance="load")
    r = hosting(c, topo, solver, pg, pd, o, parallel=False)
    assert r.counts["contingencies"] == 4
    check_against_fcitc(c, r, o, n=20, seed=5)


def _doubles(case, topo, min_kv=138.0):
    """Every pair of parallel circuits at `min_kv` and above, as list contingencies (94 on Texas2k)."""
    kv = case.branch_kv()
    seen: dict = {}
    for k in np.flatnonzero(topo.branch_on & (kv >= min_kv)):
        seen.setdefault((min(case.f[k], case.t[k]), max(case.f[k], case.t[k])), []).append(int(k))
    return [Contingency(f"d{i}", (v[0], v[1])) for i, v in enumerate(v for v in seen.values() if len(v) >= 2)]


def test_list_entries_whose_terms_exceed_one(texas):
    """A list entry's term |Lv_j|·|C| can exceed 1 (two parallel circuits: up to 2 × 0.74), so a bus can qualify with
    |F| below the index's min_tdf/2. With Munday–Weinert 115 #1 derated to 2 MW above its flow after the double d39,
    load hosting at bus 352 read 67.05 MW limited by Fruitvale–Van after d3, where FCITC gives 63.67 MW limited by
    Munday–Weinert after d39 (OTDF −0.0314 = 0.0143 + 2 · 0.735 · 0.0116)."""
    c = texas.copy()
    c.meta = dict(c.meta)
    topo, solver, pg, pd = setup(c)
    c.meta["contingencies"] = _doubles(c, topo)
    assert len(c.meta["contingencies"]) == 94
    d39 = c.meta["contingencies"][39]
    assert d39.branches == (2263, 2264)
    near = [int(n) for n in c.bus[c.bus[:, 9] >= 115, 0][::400]]  # a few other sites, across the case
    o = HostingOptions(buses=[352, *near], ac_top=0, contingencies="imported")
    sc = build_screen(c, topo, solver, pg, pd, o, skip_islanding_lists=True)
    m = next(i for i, x in enumerate(sc.ctgs.multi) if x.name == "d39")
    c.branch[732, RATE_A] = abs(sc.pf.multi_post(m, sc.f0, sc.pg, sc.pd)[732]) + 2.0
    topo, solver, pg, pd = setup(c)
    r = hosting(c, topo, solver, pg, pd, o, parallel=False)
    i = int(np.flatnonzero(c.bus[r.buses, 0] == 352)[0])
    lim = r.limiter("load", i)
    assert r.load.mw[i] == pytest.approx(63.666, abs=1e-3)
    assert r.screen.mon.names[lim.element] == "Munday 115 – Weinert 115 #1"
    assert r.screen.ctg_name(lim.contingency) == "d39"
    check_against_fcitc(c, r, o, n=len(r.buses))


def _ieee300_rated(ieee300):
    """IEEE 300 with its unrated branches rated at 1.3 × their flow + 20 MW, so the corridor through its negative
    reactance (row 178, x = −0.37, |F| up to 2.14) is monitored."""
    c = ieee300.copy()
    topo = topology(c)
    f0 = DCSolver(c, topo).solve(c.gen[:, PG], c.bus[:, PD]).pf
    z = c.branch[:, RATE_A] <= 0
    c.branch[z, RATE_A] = np.abs(f0[z]) * 1.3 + 20.0
    return c


def test_index_holds_any_magnitude(ieee300):
    """The sorted index against brute force on every row of IEEE 300, where a negative reactance takes |F| past 2:
    the index's key (row·2 + 1 − |F|) let row 178's largest entry sort into row 177's slice, so a query on either
    row missed a bus and returned another row's."""
    topo, solver, pg, pd = setup(ieee300)
    B = np.flatnonzero(topo.live)
    grp = make_group(ieee300, topo.gen_on, "system", 0, basis="gen")
    w = np.zeros(ieee300.nb)
    w[grp.buses] = grp.weights
    unit = np.eye(ieee300.nb)
    F = np.column_stack([solver.mat.Bf @ solver.solve_vector(unit[b] - w) for b in B])  # what `hosting` builds
    F[~topo.branch_on] = 0.0
    A = np.abs(F)
    assert A.max() > 2.0
    t = 0.03
    indptr, cols, keys, index = build_index(F, A.max(axis=0), t)
    for r in range(ieee300.nl):
        for tau in (t / 4, t / 2, 0.1, 0.5, 1.0, 2.0):
            got = set(index_candidates(F, indptr, cols, keys, index, np.array([r]), np.array([t / (2 * tau)]),
                                       t).tolist())
            # every bus at or above tau, none below it (to rounding: a candidate is evaluated exactly anyway)
            assert set(np.flatnonzero(A[r] >= tau + 1e-12).tolist()) <= got, (r, tau)
            assert got <= set(np.flatnonzero(A[r] >= tau - 1e-12).tolist()), (r, tau)


@pytest.mark.parametrize("min_tdf,near", [(0.03, 1.0), (0.01, 1.0), (0.03, 4.0)])
def test_negative_reactance_every_bus(ieee300, min_tdf, near):
    """Every bus of the rated IEEE 300, with its negative reactance monitored, against FCITC."""
    c = _ieee300_rated(ieee300)
    topo, solver, pg, pd = setup(c)
    o = HostingOptions(min_kv=0, ac_top=0, min_tdf=min_tdf, near=near)
    r = hosting(c, topo, solver, pg, pd, o, parallel=False)
    assert len(r.buses) == int(topo.live.sum())
    check_against_fcitc(c, r, o, n=len(r.buses))


def test_pool_equals_serial(texas, tx):
    o, r = tx
    topo, solver, pg, pd = setup(texas)
    rp = hosting(texas, topo, solver, pg, pd, o, parallel=True)
    for side in ("gen", "load"):
        a, b = getattr(r, side), getattr(rp, side)
        np.testing.assert_allclose(a.mw, b.mw, rtol=0, atol=1e-9)
        assert np.array_equal(a.element, b.element) and np.array_equal(a.contingency, b.contingency)


def test_ac_confirmation_of_best_sites(texas):
    topo, solver, pg, pd = setup(texas)
    o = HostingOptions(min_kv=345, ac_top=2)
    r = hosting(texas, topo, solver, pg, pd, o, vg=texas.gen[:, VG].copy(), qd=texas.bus[:, QD].copy(),
                parallel=False)
    for side in ("gen", "load"):
        s = getattr(r, side)
        assert len(s.ac) == 2
        best = np.flatnonzero(s.element >= 0)
        assert s.ac[0]["index"] in best[np.argsort(-s.mw[best])][:2]
        assert all(a["status"] in ("converged", "collapse", "not_reached", "pre_existing", "base_diverged")
                   for a in s.ac)
        assert any(a["status"] == "converged" for a in s.ac)


def test_cancel_during_the_ac_check_is_cancelled(texas):
    """A cancel that arrives once the DC screen is complete stops the AC confirmations: the result must say
    `cancelled` (an agent job then marks it partial and never caches it), not `done` with sites unconfirmed."""
    topo, solver, pg, pd = setup(texas)
    o = HostingOptions(min_kv=345, ac_top=2)
    screened = []

    def progress(done, total):
        if done >= total:
            screened.append(True)

    r = hosting(texas, topo, solver, pg, pd, o, vg=texas.gen[:, VG].copy(), qd=texas.bus[:, QD].copy(),
                parallel=False, cancel=lambda: bool(screened), progress=progress)
    assert screened and r.state == "cancelled"
    assert len(r.gen.ac) + len(r.load.ac) < 4
