"""Security-constrained dispatch (engine/scopf.py) against independent references.

- the base case equals the existing DC-OPF;
- constraint generation equals the brute-force full formulation (engine/scopf_full.py: one B-θ network per
  contingency, every row present) in λ and every LMP, over the complete N-1 set of a rated IEEE 118 and over
  imported multi-element / unit-trip lists with an interface;
- every LP row reproduces the post-contingency flow of the re-factorized network;
- reserves, the reference choice and determinism.
"""
import numpy as np
import pytest

from chatlmp.engine.contingency import Contingency, Monitor
from chatlmp.engine.dcpf import DCSolver
from chatlmp.engine.network import topology
from chatlmp.engine.opf import solve_dc_opf
from chatlmp.engine.reserves import PRODUCTS, UP
from chatlmp.engine.scopf import PostFlows, ScopfOptions, contingency_set, monitored_set, result_payload, solve_scopf
from chatlmp.engine.scopf_full import solve_full
from chatlmp.model.case import PD, PMAX, PMIN, RATE_A


@pytest.fixture(scope="module")
def rated118(ieee118):
    """IEEE 118 with ratings at 2.5× its unconstrained OPF flows (100 MW floor): N-1 binds, every row enforceable."""
    c = ieee118.copy()
    c.branch[:, RATE_A] = 9999.0
    f0 = solve_dc_opf(c, topology(c)).pf
    c.branch[:, RATE_A] = np.round(np.maximum(np.abs(f0) * 2.5, 100.0), 0)
    return c


def _run(case, **kw):
    topo = topology(case)
    o = ScopfOptions(**kw)
    r = solve_scopf(case, topo, case.bus[:, PD], case.gencost, None, None, o)
    return case, topo, o, r


def priced(case) -> np.ndarray:
    """Buses with load or generation. A bus with neither can sit between two series elements that bind together
    (identical rows over the units): which of them takes the shadow price, and so that bus's price, is not unique."""
    has_gen = np.zeros(case.nb, bool)
    has_gen[case.gen_bus] = True
    return (case.bus[:, PD] != 0) | has_gen


def lmp_gap(case, a, b) -> float:
    m = priced(case)
    return float(np.nanmax(np.abs(a[m] - b[m])))


def _full(case, topo, o, r):
    ids = np.flatnonzero(~r.ctgs.radial) if o.islanding == "skip" else None
    if ids is not None:
        ids = np.r_[ids, np.arange(len(r.ctgs.single), r.ctgs.n)]
    return solve_full(case, topo, case.bus[:, PD], case.gencost, None, None, o, ctg_ids=ids)


def test_base_case_equals_dc_opf(texas):
    topo = topology(texas)
    gc = texas.meta["cost_models"]["studio"]
    pmin = np.minimum(texas.gen[:, PMIN], texas.gen[:, PMAX])
    ref = solve_dc_opf(texas, topo, gencost=gc, pmin=pmin)
    r = solve_scopf(texas, topo, texas.bus[:, PD], gc, None, pmin, ScopfOptions(contingencies="none", penalty=5000.0))
    assert r.certified and r.status == "Optimal"
    assert abs(r.lam - ref.lam) < 1e-6
    assert np.nanmax(np.abs(r.lmp - ref.lmp)) < 1e-6
    assert r.objective == pytest.approx(ref.objective, rel=1e-10)
    assert np.allclose(r.pg, ref.pg, atol=1e-6)


@pytest.mark.parametrize("kw", [
    {},
    {"islanding": "include"},
    {"slack": "pair", "penalty": 2000.0},
    {"reserves": "fixed"},
    {"reserves": "asdc", "reference": "load"},
])
def test_matches_full_formulation_n1(rated118, kw):
    case, topo, o, r = _run(rated118, **kw)
    assert r.certified
    assert sum(1 for p in r.pairs if p.mu and p.ctg >= 0) >= 3  # contingency rows bind
    assert not any(p.violation > 1e-6 for p in r.pairs)  # every row enforceable: unique duals
    f = _full(case, topo, o, r)
    assert abs(r.lam - f["lam"]) < 1e-6
    assert lmp_gap(case, r.lmp, f["lmp"]) < 1e-6
    assert r.objective == pytest.approx(f["objective"], rel=1e-9)
    # the same total shadow price: identical rows (series elements, or outages with the same effect) may split it
    cg = sum(abs(p.mu) for p in r.pairs)
    assert cg > 0 and cg == pytest.approx(sum(abs(v) for v in f["mu"].values()), abs=1e-6)


def test_imported_list_and_interface(rated118):
    """A .con-style list (two-branch, unit trip, branch + unit, an islanding pair) and a .mon interface."""
    case = rated118.copy()
    topo = topology(case)
    deg = np.bincount(np.r_[case.f, case.t], minlength=case.nb)
    leaf = int(np.flatnonzero(deg == 2)[0])  # a bus with two branches: opening both islands it
    two = tuple(int(k) for k in np.flatnonzero((case.f == leaf) | (case.t == leaf)))
    big = int(np.argmax(case.gen[:, PMAX]))
    case.meta["contingencies"] = [
        Contingency("DBL 7+8", (7, 8)), Contingency("UNIT big", (), (big,)), Contingency("LINE+UNIT", (20,), (3,)),
        Contingency("ISLAND leaf", two), Contingency("SGL 30", (30,)), Contingency("SGL 37", (37,))]
    mon = Monitor.everything(case)
    mon.interfaces = [{"name": "IF A", "branches": np.array([0, 1, 2]), "weights": np.array([1.0, -1.0, 1.0]),
                       "rating": 150.0}]
    case.meta["monitor"] = mon
    o = ScopfOptions(contingencies="imported", monitored="imported", reserves="fixed")
    r = solve_scopf(case, topo, case.bus[:, PD], case.gencost, None, None, o)
    assert r.certified and r.ctgs.n == 6 and len(r.ctgs.multi) == 4 and r.mon.names[-1] == "IF A"
    f = solve_full(case, topo, case.bus[:, PD], case.gencost, None, None, o)
    assert abs(r.lam - f["lam"]) < 1e-6
    assert lmp_gap(case, r.lmp, f["lmp"]) < 1e-6
    assert r.objective == pytest.approx(f["objective"], rel=1e-9)


def test_rows_reproduce_refactored_flows(rated118):
    """S·(injection) of every kind of row equals the flow of the re-factorized post-contingency network."""
    case = rated118.copy()
    topo = topology(case)
    case.meta["contingencies"] = [Contingency("DBL", (7, 8)), Contingency("UNIT", (), (5,)), Contingency("L+U", (20,), (3,))]
    rng = np.random.default_rng(3)
    pg = case.gen[:, PMAX] * rng.uniform(0.2, 0.9, case.ng)
    pd = case.bus[:, PD].copy()
    for src in ("n1", "imported"):
        o = ScopfOptions(contingencies=src, islanding="include")
        mon, ctgs = monitored_set(case, topo, o), contingency_set(case, topo, o)
        pf = PostFlows(case, topo, DCSolver(case, topo), mon, ctgs)
        pf.classify()
        f = DCSolver(case, topo).solve(pg, pd).pf
        ns = len(ctgs.single)
        picks = list(range(ctgs.n)) if src == "imported" else list(np.flatnonzero(ctgs.radial)[:4]) + list(range(0, ns, 23))
        for c in picks:
            if c < ns:
                C, gens = [int(ctgs.single[c])], []
            else:
                C, gens = list(ctgs.multi[c - ns].branches), list(ctgs.multi[c - ns].gens)
            on = topo.branch_on.copy()
            on[C] = False
            t2 = topology(case, on, topo.gen_on)
            lost = topo.live & ~t2.live  # de-energized: a part left without both generation and load
            pg2 = pg.copy()
            pg2[gens] = 0.0
            pg2[lost[case.gen_bus]] = 0.0
            pd2 = np.where(lost, 0.0, pd)
            # brute force: the post-contingency network alone, its reference picking up what is lost
            keep = topo.live & ~lost
            t3 = topology(case, on & keep[case.f] & keep[case.t], topo.gen_on & keep[case.gen_bus])
            truth = DCSolver(case, t3).solve(pg2, pd2).pf
            inj = np.bincount(case.gen_bus, weights=pg2, minlength=case.nb) - pd2
            for e in range(0, mon.n, 17):
                k = int(mon.branch[e])
                if not keep[case.f[k]] or not keep[case.t[k]]:
                    continue
                S, tripped = pf.row(e, c)
                assert set(tripped.tolist()) <= set(gens)
                assert abs(S @ inj - truth[k]) < 1e-8, (src, c, e)
                assert abs(pf.post_one(e, c, f, pg, pd) - truth[k]) < 1e-8, (src, c, e)


def test_reserves_coupling_and_prices(rated118):
    case, topo, o, r = _run(rated118, reserves="asdc")
    rv = r.reserves
    pmax = case.gen[:, PMAX]
    up = sum(rv["awards"][q] for q in UP)
    assert np.all(r.pg + up <= pmax + 1e-6)
    assert np.all(r.pg - rv["awards"]["REGDN"] >= np.minimum(case.gen[:, PMIN], pmax) - 1e-6)
    for q in PRODUCTS:
        assert rv["mcpc"][q] >= -1e-9
        assert rv["awards"][q].sum() == pytest.approx(rv["cleared"][q], abs=1e-6)
    # fixed requirements are bought in full when capacity allows
    _, _, _, rf = _run(rated118, reserves="fixed")
    for q in PRODUCTS:
        assert rf.reserves["cleared"][q] == pytest.approx(rf.reserves["requirement"][q], abs=1e-6)


def test_reference_changes_lambda_not_lmps(rated118):
    _, _, _, a = _run(rated118)
    _, _, _, b = _run(rated118, reference="load")
    assert np.nanmax(np.abs(a.lmp - b.lmp)) < 1e-9
    pd = rated118.bus[:, PD]
    w = np.clip(pd, 0, None) / np.clip(pd, 0, None).sum()
    assert b.lam == pytest.approx(float(np.nansum(w * b.lmp)), abs=1e-9)
    assert np.nanmax(np.abs(b.energy + b.congestion - b.lmp)) < 1e-9
    assert a.lam == pytest.approx(a.lam_slack)


def test_deterministic_and_payload(rated118):
    _, _, _, a = _run(rated118, reserves="fixed")
    _, _, _, b = _run(rated118, reserves="fixed")
    assert a.inputs_hash == b.inputs_hash
    assert np.array_equal(a.lmp, b.lmp, equal_nan=True) and np.array_equal(a.pg, b.pg)
    d = result_payload(rated118, a)
    assert d["certified"] and d["binding_pairs"] >= 3 and d["reserves"]["mcpc"].keys() == set(PRODUCTS)
    top = d["pairs"][0]
    assert top["shadow_price"] > 0 and top["contingency"] and top["outaged_branches"]
    assert len(d["bus"]["lmp"]) == rated118.nb


def test_texas2k_n1_certified_and_matches_full_on_active_set(texas):
    """Full N-1 on Texas2k: the run certifies the full set, and the brute-force formulation over the contingencies the
    LP used (plus others) has the same optimum, λ and prices (a relaxation between the CG LP and the full one)."""
    topo = topology(texas)
    gc = texas.meta["cost_models"]["studio"]
    o = ScopfOptions(monitor_min_kv=345)
    r = solve_scopf(texas, topo, texas.bus[:, PD], gc, None, None, o)
    assert r.certified and r.counts["active"] > 2500
    act = sorted({p.ctg for p in r.pairs if p.ctg >= 0})
    extra = np.setdiff1d(np.flatnonzero(~r.ctgs.radial), act)[::300]
    f = solve_full(texas, topo, texas.bus[:, PD], gc, None, None, o, ctg_ids=np.r_[act, extra])
    assert abs(r.lam - f["lam"]) < 1e-6
    assert lmp_gap(texas, r.lmp, f["lmp"]) < 1e-6
