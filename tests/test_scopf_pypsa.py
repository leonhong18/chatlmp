"""SCOPF on PyPSA's LOPF (pypsa_model/scopf.py) against the references the kernel's SCOPF is held to (docs/scopf.md
"Validation"), and the linopy model and frames it leaves on the network.

- the base case equals the DC-OPF;
- constraint generation over PyPSA's LOPF equals the brute-force full formulation (engine/scopf_full.py) in λ, every
  LMP at a bus with load or generation, the objective and the total shadow price: over the complete N-1 set of a rated
  IEEE 118 (plain, islanding included, per-pair slacks, fixed reserves, ASDC with a load reference), over an imported
  list with an interface, and over Texas2k's full 345 kV N-1;
- every kind of row, written over the base-case flows (`PostFlows.terms`), gives the re-factorized network's flow;
- the model the run leaves (`n.model`) is the LP it certified, and PyPSA's frames hold its results.
"""
import numpy as np
import pytest

from chatlmp.engine.contingency import Contingency, Monitor
from chatlmp.engine.dcpf import DCSolver
from chatlmp.engine.network import topology
from chatlmp.engine.opf import solve_dc_opf
from chatlmp.engine.reserves import PRODUCTS
from chatlmp.engine.scopf import PostFlows, ScopfOptions, contingency_set, monitored_set, solve_scopf
from chatlmp.engine.scopf_full import solve_full
from chatlmp.model.case import PD, PMAX, PMIN

from test_scopf import lmp_gap, priced, rated118  # noqa: F401  (rated118 is a fixture)

pytest.importorskip("pypsa")
_ENGINES: dict = {}


def pypsa_scopf(case, opts: ScopfOptions, pd=None, gencost=None, pmax=None, pmin=None, **kw):
    """(the case as the Network's view, the SCOPF on PyPSA's LOPF over it): the case is built into a Network once."""
    from chatlmp.pypsa_model.build import network_from_case
    from chatlmp.pypsa_model.scopf import lopf_model
    from chatlmp.pypsa_model.solve import PypsaEngine
    from chatlmp.pypsa_model.view import View

    hit = _ENGINES.get(id(case))
    if hit is None or hit[0] is not case:
        net = network_from_case(case)
        view = View(net)
        hit = _ENGINES[id(case)] = (case, view, PypsaEngine(net, view, topology(view.case)))
    _, view, eng = hit
    c = view.case
    r = solve_scopf(c, eng.topo, c.bus[:, PD] if pd is None else pd, c.gencost if gencost is None else gencost, pmax,
                    pmin, opts, model=lopf_model(eng, eng.n.copy()), **kw)
    assert r.engine == "pypsa" and r.network is not None
    return c, r


def _full(case, o, r):
    topo = topology(case)
    ids = np.flatnonzero(~r.ctgs.radial) if o.islanding == "skip" else None
    if ids is not None:
        ids = np.r_[ids, np.arange(len(r.ctgs.single), r.ctgs.n)]
    return solve_full(case, topo, case.bus[:, PD], case.gencost, None, None, o, ctg_ids=ids)


def test_base_case_equals_dc_opf(texas):
    gc = texas.meta["cost_models"]["studio"]
    pmin = np.minimum(texas.gen[:, PMIN], texas.gen[:, PMAX])
    ref = solve_dc_opf(texas, topology(texas), gencost=gc, pmin=pmin)
    _, r = pypsa_scopf(texas, ScopfOptions(contingencies="none", penalty=5000.0), gencost=gc, pmin=pmin)
    assert r.certified and r.status == "Optimal"
    assert abs(r.lam - ref.lam) < 1e-6
    assert np.nanmax(np.abs(r.lmp - ref.lmp)) < 1e-6
    assert r.objective == pytest.approx(ref.objective, rel=1e-9)


@pytest.mark.parametrize("kw", [
    {},
    {"islanding": "include"},
    {"slack": "pair", "penalty": 2000.0},
    {"reserves": "fixed"},
    {"reserves": "asdc", "reference": "load"},
])
def test_matches_full_formulation_n1(rated118, kw):
    o = ScopfOptions(**kw)
    _, r = pypsa_scopf(rated118, o)
    assert r.certified
    assert sum(1 for p in r.pairs if p.mu and p.ctg >= 0) >= 3  # contingency rows bind
    assert not any(p.violation > 1e-6 for p in r.pairs)
    f = _full(rated118, o, r)
    assert abs(r.lam - f["lam"]) < 1e-6
    assert lmp_gap(rated118, r.lmp, f["lmp"]) < 1e-6
    assert r.objective == pytest.approx(f["objective"], rel=1e-9)
    cg = sum(abs(p.mu) for p in r.pairs)
    assert cg > 0 and cg == pytest.approx(sum(abs(v) for v in f["mu"].values()), abs=1e-6)
    # and the kernel's own LP, row for row
    topo = topology(rated118)
    k = solve_scopf(rated118, topo, rated118.bus[:, PD], rated118.gencost, None, None, o)
    assert len(k.pairs) == len(r.pairs) and len(k.iterations) == len(r.iterations)
    assert lmp_gap(rated118, r.lmp, k.lmp) < 1e-6
    if o.reserves != "off":
        for q in PRODUCTS:
            assert r.reserves["mcpc"][q] == pytest.approx(k.reserves["mcpc"][q], abs=1e-6)
            if o.reserves == "fixed":  # on a demand curve the step priced at the MCPC may clear any part of itself
                assert r.reserves["cleared"][q] == pytest.approx(k.reserves["cleared"][q], abs=1e-6)


def _imported(rated118):
    case = rated118.copy()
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
    return case


def test_imported_list_and_interface(rated118):
    """A .con-style list (two-branch, unit trip, branch + unit, an islanding pair) and a .mon interface, through the
    Network's own stored contingency and monitored sets."""
    case = _imported(rated118)
    o = ScopfOptions(contingencies="imported", monitored="imported", reserves="fixed")
    c, r = pypsa_scopf(case, o)
    assert r.certified and r.ctgs.n == 6 and len(r.ctgs.multi) == 4 and r.mon.names[-1] == "IF A"
    f = solve_full(case, topology(case), case.bus[:, PD], case.gencost, None, None, o)
    assert abs(r.lam - f["lam"]) < 1e-6
    assert lmp_gap(case, r.lmp, f["lmp"]) < 1e-6
    assert r.objective == pytest.approx(f["objective"], rel=1e-9)


def test_terms_reproduce_refactored_flows(rated118):
    """Every kind of row over the base-case flows and the tripped units (`PostFlows.terms`, PyPSA's row form) equals
    the flow of the re-factorized post-contingency network, at any dispatch."""
    case = _imported(rated118)
    case.meta["contingencies"] = case.meta["contingencies"][:4]
    topo = topology(case)
    rng = np.random.default_rng(5)
    pg = case.gen[:, PMAX] * rng.uniform(0.2, 0.9, case.ng)
    pd = case.bus[:, PD] * rng.uniform(0.8, 1.2, case.nb)
    for src in ("n1", "imported"):
        o = ScopfOptions(contingencies=src, monitored="imported" if src == "imported" else "all", islanding="include")
        mon, ctgs = monitored_set(case, topo, o), contingency_set(case, topo, o)
        pf = PostFlows(case, topo, DCSolver(case, topo), mon, ctgs)
        pf.classify()
        f = DCSolver(case, topo).solve(pg, pd).pf
        ns = len(ctgs.single)
        picks = list(range(ctgs.n)) if src == "imported" else list(np.flatnonzero(ctgs.radial)[:4]) + list(range(0, ns, 23))
        pairs = [(e, c) for c in [-1] + picks for e in range(0, mon.n, 13)] + [(mon.n - 1, c) for c in picks]
        for (e, c), (br, bc, units, uc, const) in zip(pairs, pf.terms(pairs, pd)):
            got = bc @ f[br] + uc @ pg[units] + const
            assert abs(got - pf.post_one(e, c, f, pg, pd)) < 1e-8, (src, e, c)
            if c < 0:
                continue
            if c < ns:
                C, gens = [int(ctgs.single[c])], []
            else:
                C, gens = list(ctgs.multi[c - ns].branches), list(ctgs.multi[c - ns].gens)
            on = topo.branch_on.copy()
            on[C] = False
            t2 = topology(case, on, topo.gen_on)
            lost = topo.live & ~t2.live  # de-energized: a part left without both generation and load
            ks = mon.W[e].indices
            if lost[case.f[ks]].any() or lost[case.t[ks]].any() or np.isin(ks, C).any():
                continue  # an element the outage de-energizes: the scan counts it as 0
            pg2 = pg.copy()
            pg2[gens] = 0.0
            pg2[lost[case.gen_bus]] = 0.0
            keep = topo.live & ~lost
            t3 = topology(case, on & keep[case.f] & keep[case.t], topo.gen_on & keep[case.gen_bus])
            truth = mon.W[e] @ DCSolver(case, t3).solve(pg2, np.where(lost, 0.0, pd)).pf
            assert abs(got - truth[0]) < 1e-8, (src, e, c)


def test_texas2k_n1_matches_full_on_active_set(texas):
    """Full N-1 on Texas2k at 345 kV with fixed reserves: certified over every contingency, and the brute-force
    formulation over the contingencies the LP used (plus others) has the same optimum."""
    gc = texas.meta["cost_models"]["studio"]
    o = ScopfOptions(monitor_min_kv=345, reserves="fixed")
    c, r = pypsa_scopf(texas, o, gencost=gc)
    assert r.certified and r.counts["active"] > 2500
    act = sorted({p.ctg for p in r.pairs if p.ctg >= 0})
    extra = np.setdiff1d(np.flatnonzero(~r.ctgs.radial), act)[::300]
    f = solve_full(texas, topology(texas), texas.bus[:, PD], gc, None, None, o, ctg_ids=np.r_[act, extra])
    assert abs(r.lam - f["lam"]) < 1e-6
    assert lmp_gap(texas, r.lmp, f["lmp"]) < 1e-6
    assert r.objective == pytest.approx(f["objective"], rel=1e-9)


def test_texas2k_unenforceable_rows_match_the_kernel(texas):
    """Every rated branch at Att. P penalties (about 60 pairs that no dispatch can enforce, prices up to $1.3M/MWh):
    the same certified optimum, λ, penalty-priced LMPs and dispatch as the kernel's LP (identical offers are
    tie-broken, so the dispatch is unique: the engines were 25 MW apart on tied units before). The brute-force full
    formulation for this row (1.5 million rows, minutes) is the lab's `scopf_cg_penalty`, which holds both engines to
    it."""
    gc = texas.meta["cost_models"]["studio"]
    o = ScopfOptions()
    _, r = pypsa_scopf(texas, o, gencost=gc)
    k = solve_scopf(texas, topology(texas), texas.bus[:, PD], gc, None, None, o)
    assert r.certified and k.certified
    assert sum(1 for p in r.pairs if p.violation > 1e-6) > 10  # rows that bind whatever the dispatch
    m = priced(texas)
    assert np.max(np.abs(r.lmp[m] - k.lmp[m]) / np.maximum(1.0, np.abs(k.lmp[m]))) < 1e-6
    assert abs(r.lam - k.lam) < 1e-6 * max(1.0, abs(k.lam))
    assert r.objective == pytest.approx(k.objective, rel=1e-9)
    assert np.max(np.abs(r.pg - k.pg)) < 1e-6


def test_model_is_the_lp_it_certified_and_frames(rated118):
    """`n.model` holds every generated row and slack: its own matrices, solved from scratch, give the run's optimum
    and prices. PyPSA's frames and the `gs_` frames hold the results."""
    from chatlmp.engine.opf import _solve_highs
    from chatlmp.pypsa_model.solve import NOW

    o = ScopfOptions(reserves="fixed", slack="pair", penalty=2000.0)
    c, r = pypsa_scopf(rated118, o)
    view = _ENGINES[id(rated118)][1]
    n = r.network
    m = n.model
    assert "gs-scopf-flow" in m.constraints and m.constraints["gs-scopf-flow"].labels.size == len(r.pairs)
    assert "gs-scopf-pair-violation" in m.variables and "Kirchhoff-Voltage-Law" in m.constraints
    M = m.matrices
    x, y, status, obj = _solve_highs({"A": M.A.tocsc(), "cost": M.c, "lb": M.lb, "ub": M.ub,
                                      "rl": np.where(M.sense != "<", M.b, -np.inf),
                                      "ru": np.where(M.sense != ">", M.b, np.inf)})
    assert status == "Optimal"
    assert obj + (r.objective - m.objective.value) == pytest.approx(r.objective, rel=1e-9)
    # the frames are PyPSA's: marginal prices are the run's LMPs, dispatch and AS awards per unit
    lmp = n.buses_t.marginal_price.loc[NOW]
    live = np.isfinite(r.lmp)
    assert live.sum() == len(n.buses)
    assert np.max(np.abs(lmp[list(view.bus_names[live])].to_numpy() - r.lmp[live])) < 1e-9
    gp = n.generators_t.p.loc[NOW]
    assert np.max(np.abs(gp[list(view.gen_names)].to_numpy() - r.pg)) < 1e-6
    for q in PRODUCTS:
        a = n.generators_t[f"gs_reserve_{q}"].loc[NOW]
        assert np.max(np.abs(a[list(view.gen_names)].to_numpy() - r.reserves["awards"][q])) < 1e-6
    assert n.gs_reserves.loc["RRS", "mcpc"] == pytest.approx(r.reserves["mcpc"]["RRS"])
    binding = sum(1 for p in r.pairs if p.mu)
    assert len(n.gs_scopf_pairs) >= binding > 0
    assert (n.gs_scopf_pairs["shadow_price"] >= 0).all()


def test_deterministic_and_hash(rated118):
    o = ScopfOptions(reserves="fixed")
    _, a = pypsa_scopf(rated118, o)
    _, b = pypsa_scopf(rated118, o)
    assert a.inputs_hash == b.inputs_hash
    assert np.array_equal(a.lmp, b.lmp, equal_nan=True) and np.array_equal(a.pg, b.pg)
    k = solve_scopf(rated118, topology(rated118), rated118.bus[:, PD], rated118.gencost, None, None, o)
    assert k.inputs_hash != a.inputs_hash  # the model is part of the hash


def test_cancel_stops_on_the_lp_it_solved(rated118):
    calls = []
    _, r = pypsa_scopf(rated118, ScopfOptions(), cancel=lambda: calls.append(1) or len(calls) > 1)
    assert r.status == "Cancelled" and not r.certified and len(r.iterations) == 2
    assert np.isfinite(r.lam) and r.network.model.constraints["gs-scopf-flow"].labels.size == len(r.pairs)


def test_session_api_and_agent_op(texas):
    """The engine through every surface: the session, POST .../scopf and the `scopf` op (provenance names it)."""
    from fastapi.testclient import TestClient

    from chatlmp.agent.ops import run_op
    from chatlmp.api.app import app
    from chatlmp.session import Session

    o = ScopfOptions(monitor_min_kv=345, reserves="fixed")
    s = Session("texas2k")
    k, p = s.scopf(o, engine="kernel"), s.scopf(o, engine="pypsa")
    assert (k.engine, p.engine) == ("kernel", "pypsa") and s.last_network is p.network
    assert abs(k.lam - p.lam) < 1e-6 and lmp_gap(s.case, k.lmp, p.lmp) < 1e-6
    with TestClient(app, base_url="http://127.0.0.1") as client:
        sid = client.post("/api/sessions", json={"case": "texas2k", "mode": "dc"}).json()["network"]["session"]
        body = {"monitor_min_kv": 345, "reserves": "fixed", "limit": 5, "engine": "pypsa"}
        res = client.post(f"/api/sessions/{sid}/scopf", json=body).json()
        assert res["summary"]["engine"] == "pypsa" and res["scopf"]["engine"] == "pypsa" and res["scopf"]["certified"]
        assert res["lambda"] == pytest.approx(p.lam, abs=1e-3)
        assert "engine" in client.get("/api/scopf/schema").json()["properties"]
    out = run_op("scopf", {"case": "texas2k", "monitor_min_kv": 345, "reserves": "fixed", "limit": 3,
                           "engine": "pypsa"})
    assert out["certified"] and out["provenance"]["engine"]["name"] == "pypsa"
    assert out["summary"]["engine"] == "pypsa" and out["lambda"] == pytest.approx(p.lam, abs=1e-3)


# ---- PyPSA's own security-constrained LOPF ---------------------------------------------------------------------
def _linear(case, cid: str):
    """The case with linear costs (c2 = 0): PyPSA's `optimize` prices `marginal_cost` alone, and the SCOPF's segments
    of a linear cost are that cost (with the tie-break between identical offers, which `_sclopf` gives PyPSA too)."""
    c = case.copy()
    c.id = cid
    c.gencost = c.gencost.copy()
    assert (c.gencost[:, 0] == 2).all() and (c.gencost[:, 3] == 3).all()
    c.gencost[:, 4] = 0.0
    return c


def _sclopf(case, outages: np.ndarray):
    """PyPSA's `optimize_security_constrained` on the SCOPF's own network (`optimisation_copy`: the same units, loads
    and branches; its limits hard at rate A) over the single-branch `outages` (rows of the case): (LMP per bus in
    case order, the total of the branch-limit duals, the objective)."""
    import pandas as pd

    from chatlmp.engine.scopf import build_inputs
    from chatlmp.pypsa_model.scopf import optimisation_copy
    from chatlmp.pypsa_model.solve import NOW

    _, view, eng = _ENGINES[id(case)]
    c = view.case
    n = eng.n.copy()
    inp = build_inputs(c, eng.topo, c.bus[:, PD], c.gencost)
    optimisation_copy(eng, n, inp)
    # the SCOPF's own offers: a linear cost's pieces all cost its marginal cost, identical offers tie-broken
    n.generators.loc[list(view.gen_names[inp.gens]), "marginal_cost"] = inp.slope[:, 0]
    n.determine_network_topology()  # its BODF is per PyPSA sub-network
    idx = pd.MultiIndex.from_tuples([(view.branch_comp[k], view.branch_names[k]) for k in outages])
    status, cond = n.optimize.optimize_security_constrained(
        branch_outages=idx, model_kwargs={"include_objective_constant": False}, solver_name="highs",
        solver_options={"threads": 1, "output_flag": False})
    assert (status, cond) == ("ok", "optimal")
    lmp = np.full(c.nb, np.nan)
    live = eng.live_buses
    lmp[live] = n.buses_t.marginal_price.loc[NOW, eng.live_names].to_numpy(float)
    mu = sum(float(np.nansum(np.abs(con.dual.values))) for name, con in n.model.constraints.items()
             if "-fix-s-" in name)
    return lmp, mu, float(n.objective)


def _compare_sclopf(case, r, outages):
    lmp, mu, obj = _sclopf(case, outages)
    assert r.certified and not any(p.violation > 1e-6 for p in r.pairs)
    assert lmp_gap(case, r.lmp, lmp) < 1e-6
    assert abs(r.lam - lmp[topology(case).ref]) < 1e-6
    assert r.objective == pytest.approx(obj, rel=1e-9)
    assert sum(abs(p.mu) for p in r.pairs) == pytest.approx(mu, rel=1e-6, abs=1e-6)


def test_matches_pypsa_sclopf_ieee118(rated118):
    """Rated IEEE 118, its complete N-1 less the outages that island buses (PyPSA's BODF has no column for them):
    PyPSA builds every (branch, outage) row, constraint generation finds the few that bind; the same optimum."""
    case = _linear(rated118, "ieee118-rated-linear")
    o = ScopfOptions()
    _, r = pypsa_scopf(case, o)
    assert sum(1 for p in r.pairs if p.mu and p.ctg >= 0) >= 3
    _compare_sclopf(case, r, r.ctgs.single[~r.ctgs.radial])


def test_matches_pypsa_sclopf_texas2k(texas):
    """Texas2k over 30 outages (every rated branch monitored): those that bind in its full N-1 SCOPF and are all
    enforceable, then others whose rows all hold, as an imported list. Texas2k's full N-1 is not attempted in PyPSA's
    form (2,761 × 3,043 rows per direction; docs/scopf.md)."""
    from chatlmp.engine.contingency import Contingency

    case = _linear(texas, "texas2k-linear")
    full = solve_scopf(case, topology(case), case.bus[:, PD], case.gencost, None, None, ScopfOptions())
    bad = {p.ctg for p in full.pairs if p.violation > 1e-6}
    ns = len(full.ctgs.single)
    binding = [c for c in dict.fromkeys(p.ctg for p in full.pairs if p.mu and 0 <= p.ctg < ns) if c not in bad]
    rest = [c for c in np.flatnonzero(~full.ctgs.radial) if c not in bad and c not in binding]
    pick = (binding + rest[::97])[:30]
    rows = full.ctgs.single[pick]
    case.meta["contingencies"] = [Contingency(f"OUT {k}", (int(k),)) for k in rows]
    _, r = pypsa_scopf(case, ScopfOptions(contingencies="imported"))
    assert r.ctgs.n == 30 and sum(1 for p in r.pairs if p.mu and p.ctg >= 0) >= 3
    _compare_sclopf(case, r, rows)


def test_imported_extendable_and_committable_units_are_dispatched(rated118):
    """A PyPSA network can carry extendable or committable units (pypsa-io's imports keep them): the SCOPF dispatches
    each between Pmin and Pmax, never sizes or commits it, so its optimum is the kernel's."""
    from chatlmp.pypsa_model.build import network_from_case
    from chatlmp.pypsa_model.scopf import lopf_model
    from chatlmp.pypsa_model.solve import PypsaEngine
    from chatlmp.pypsa_model.view import View

    net = network_from_case(rated118)
    net.generators["p_nom_extendable"] = True
    net.generators["committable"] = True
    view = View(net)
    eng = PypsaEngine(net, view, topology(view.case))
    o = ScopfOptions(reserves="fixed")
    c = view.case
    r = solve_scopf(c, eng.topo, c.bus[:, PD], c.gencost, None, None, o, model=lopf_model(eng, eng.n.copy()))
    k = solve_scopf(rated118, topology(rated118), rated118.bus[:, PD], rated118.gencost, None, None, o)
    assert r.certified and "Generator-p_nom" not in r.network.model.variables
    assert lmp_gap(rated118, r.lmp, k.lmp) < 1e-6
    assert r.objective == pytest.approx(k.objective, rel=1e-9)
