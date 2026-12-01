"""Transfer capability with contingencies (engine/transfer.py) against brute force.

The brute force (`lab/transfer.brute_fcitc`, also the lab's yardstick) re-factorizes every post-contingency network and ramps the transfer with real DC solves: a
bisection on "is any monitored element over its limit, in the base case or after any contingency, on the side the
transfer pushes it towards", with the same min_tdf rule (each pair's transfer distribution factor taken from two
solves) and pre-existing violations in the transfer's direction skipped. FCITC must equal it to 1e-6 MW, and the limiter it names must sit exactly at its limit.
"""
import numpy as np
import pytest

from chatlmp.engine.dcpf import DCSolver
from chatlmp.engine.network import topology
from chatlmp.engine.sensitivity import make_group
from chatlmp.engine.sensitivity_service import cached_solver
from chatlmp.engine.transfer import AtcOptions, ac_transfer_limit, build_screen, fcitc, injection
from chatlmp.lab.transfer import brute_fcitc
from chatlmp.model.case import PD, PG, QD, VG


@pytest.fixture(scope="module")
def tx(texas):
    topo = topology(texas)
    return texas, topo, cached_solver(texas, topo), texas.gen[:, PG].copy(), texas.bus[:, PD].copy()


@pytest.mark.parametrize("src,snk", [(5, 8), (8, 5), (6, 7)])
def test_fcitc_equals_brute_force(tx, src, snk):
    case, topo, solver, pg, pd = tx
    o = AtcOptions(contingency_min_kv=345)
    sc = build_screen(case, topo, solver, pg, pd, o)
    d = (make_group(case, topo.gen_on, "area", src), make_group(case, topo.gen_on, "area", snk))
    r = fcitc(sc, [d], o)[0]
    x = injection(case, *d)
    ref, _ = brute_fcitc(case, topo, pg, pd, x, sc, o.min_tdf)
    assert r.fcitc == pytest.approx(ref, abs=1e-6)
    # the named limiter is exactly at its limit at the FCITC, in its own re-factorized network
    lim = r.limiters[0]
    br, gens = sc.ctg_elements(lim.contingency)
    on = topo.branch_on.copy()
    on[br] = False
    f = DCSolver(case, topology(case, on, topo.gen_on)).solve(pg, pd - r.fcitc * x).pf
    flow = float((sc.mon.W[lim.element] @ f)[0])
    assert abs(flow) == pytest.approx(lim.limit, abs=1e-6)
    assert lim.mw <= r.limiters[-1].mw  # most limiting first


def test_multi_direction_shares_the_scan(tx):
    case, topo, solver, pg, pd = tx
    o = AtcOptions()
    sc = build_screen(case, topo, solver, pg, pd, o)
    g = lambda a: make_group(case, topo.gen_on, "area", a)  # noqa: E731
    both = fcitc(sc, [(g(5), g(8)), (g(8), g(5))], o)
    one = fcitc(sc, [(g(8), g(5))], o)
    assert both[1].fcitc == pytest.approx(one[0].fcitc, abs=1e-9)
    assert both[0].fcitc != pytest.approx(both[1].fcitc)
    assert {(l.element, l.contingency) for l in both[1].limiters[:10]} == \
        {(l.element, l.contingency) for l in one[0].limiters[:10]}


def test_bus_to_system_and_pre_existing(tx):
    """A POI (bus) against the whole system, and a pre-existing violation that must be skipped, not limit."""
    case, topo, solver, pg, pd = tx
    o = AtcOptions(contingencies="none")
    sc = build_screen(case, topo, solver, pg, pd, o)
    poi = make_group(case, topo.gen_on, "bus", int(case.bus[1500, 0]))
    sysg = make_group(case, topo.gen_on, "system", 0)
    assert sysg.weights.sum() == pytest.approx(1.0)
    r = fcitc(sc, [(poi, sysg)], o)[0]
    lim = r.limiters[0]
    # overload that element in the direction the transfer pushes it: it becomes pre-existing, the FCITC moves on
    k = int(sc.mon.branch[lim.element])
    c2 = case.copy()
    c2.branch[k, 5] = abs(lim.p0) * 0.5
    s2 = cached_solver(c2, topo)
    sc2 = build_screen(c2, topo, s2, pg, pd, o)
    r2 = fcitc(sc2, [(poi, sysg)], o)[0]
    assert r2.n_pre_existing >= 1 and any(p.element == lim.element for p in r2.pre_existing)
    assert r2.fcitc > 0 and r2.limiters[0].element != lim.element


def test_ac_confirmation_finds_the_ac_limit(tx):
    case, topo, solver, pg, pd = tx
    o = AtcOptions(contingency_min_kv=345)
    sc = build_screen(case, topo, solver, pg, pd, o)
    d = (make_group(case, topo.gen_on, "area", 8), make_group(case, topo.gen_on, "area", 5))
    r = fcitc(sc, [d], o)[0]
    lim = r.limiters[0]
    br, wt = sc.element_branches(lim.element)
    cb, cg = sc.ctg_elements(lim.contingency)
    vg, qd = case.gen[:, VG].copy(), case.bus[:, QD].copy()
    x = injection(case, *d)
    a = ac_transfer_limit(case, topo, pg, vg, pd, qd, x, br, wt, cb, cg, lim.limit, lim.mw, lim.otdf)
    assert a["status"] == "converged"
    # check it independently: the AC solve at the reported transfer has the element at its limit (0.1%)
    from chatlmp.engine.acpf import ac_power_flow

    on = topo.branch_on.copy()
    on[cb] = False
    rr = ac_power_flow(case, topology(case, on, topo.gen_on), pg=pg, vg=vg, pd=pd - a["mw"] * x, qd=qd)
    k = int(br[0])
    s = max(abs(rr.sf[k]), abs(rr.st[k]))
    assert s == pytest.approx(lim.limit, rel=2e-3)
    assert abs(a["mw"] - lim.mw) < 0.5 * lim.mw  # AC and DC agree to first order
