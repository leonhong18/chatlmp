"""Contingency lists (imported .con) and monitored sets (.mon) through the N-1 engine."""
import numpy as np

from chatlmp.engine.acpf import ACOptions, ac_power_flow
from chatlmp.engine.contingency import Contingency, ContingencyOptions, Monitor, N1Job
from chatlmp.engine.dcpf import DCSolver
from chatlmp.engine.network import topology
from chatlmp.model.case import PD, PG, QD, RATE_A, VG


def _job(case, ctgs=None, monitor=None, candidates=None):
    topo = topology(case)
    solver = DCSolver(case, topo)
    pg, pd, qd, vg = case.gen[:, PG], case.bus[:, PD], case.bus[:, QD], case.gen[:, VG]
    dc = solver.solve(pg, pd)
    base = ac_power_flow(case, topo, opts=ACOptions())
    assert base.converged
    job = N1Job(case, topo, solver, base.sf.real, dc.pbus, base, pg, vg, pd, qd,
                ContingencyOptions(monitor=monitor), candidates=candidates, contingencies=ctgs, dc_base=dc.pf)
    return job.run(parallel=False).result(), base


def test_single_branch_list_matches_n1(ieee118):
    ks = np.arange(0, 40)
    n1, _ = _job(ieee118, candidates=ks)
    lst, _ = _job(ieee118, ctgs=[Contingency(f"C{k}", (int(k),)) for k in ks])
    a = {o.branch: o for o in n1["outages"]}
    b = {o.branch: o for o in lst["outages"]}
    assert set(a) == set(b)
    for k in a:
        assert b[k].name == f"C{k}"
        assert abs(a[k].dc_max_loading - b[k].dc_max_loading) < 1e-9
        assert a[k].ac["converged"] == b[k].ac["converged"]
        if a[k].ac["converged"]:
            assert abs(a[k].ac["max_loading"] - b[k].ac["max_loading"]) < 1e-9


def test_multi_element_and_generator_trip_match_direct_solves(ieee118):
    case = ieee118
    g = int(np.argmax(case.gen[:, PG]))
    ctgs = [Contingency("double", (3, 7)), Contingency("gen", (), (g,)), Contingency("both", (10,), (g,))]
    out, base = _job(case, ctgs=ctgs)
    by = {o.name: o for o in out["outages"]}
    assert set(by) == {"double", "gen", "both"}
    for c in ctgs:
        on = case.branch[:, 10] > 0
        on[list(c.branches)] = False
        gon = case.gen[:, 7] > 0
        gon[list(c.gens)] = False
        pg = np.where(gon, case.gen[:, PG], 0.0)
        t2 = topology(case, on, gon)
        q = [i for i in base.q_limited if gon[i]]
        r = ac_power_flow(case, t2, pg=pg, opts=ACOptions(), V0=base.V, q_start=(q, base.qg[q]) if q else None)
        o = by[c.name]
        assert o.ac["converged"] == r.converged
        rated = case.branch[:, RATE_A] > 0
        if r.converged and rated.any():
            assert abs(o.ac["max_loading"] - np.nan_to_num(np.where(rated, r.loading, 0)).max()) < 1e-9
        # the DC screen equals a direct DC re-solve applied to the AC base
        dc0 = DCSolver(case, topology(case)).solve(case.gen[:, PG], case.bus[:, PD]).pf
        dc1 = DCSolver(case, t2).solve(pg, case.bus[:, PD]).pf
        post = base.sf.real + dc1 - dc0
        post[~on] = 0
        if rated.any():
            ld = np.where(rated, np.abs(post) / np.where(rated, case.branch[:, RATE_A], 1) * 100, 0)
            assert abs(o.dc_max_loading - ld.max()) < 1e-6


def test_monitor_restricts_violations_and_rates_interfaces(texas):
    case = texas
    ks = list(range(0, 300))
    full, base = _job(case, ctgs=[Contingency(f"C{k}", (k,)) for k in ks])
    viol = [o for o in full["outages"] if o.ac and o.ac["converged"] and o.ac["overloads"]]
    assert viol, "expected some post-contingency overloads in the first 300 Texas2k outages"
    worst = viol[0].ac["overloads"][0][0]
    mon = Monitor.everything(case)
    mon.branches[:] = False
    mon.buses[:] = False
    # one interface over the worst-overloaded branch, rated at its base flow: any increase violates it
    f0 = float(base.sf.real[worst])
    mon.interfaces = [{"name": "TEST", "branches": np.array([worst]), "weights": np.array([np.sign(f0) or 1.0]),
                       "rating": abs(f0) * 1.0001}]
    out, _ = _job(case, ctgs=[Contingency(f"C{k}", (k,)) for k in ks], monitor=mon)
    for o in out["outages"]:
        if o.ac and o.ac["converged"]:
            assert o.ac["overloads"] == [] and o.ac["voltage"] == []
    hit = {o.name for o in out["outages"] if o.ac and o.ac.get("interfaces")}
    assert viol[0].name in hit
