"""DC-OPF: backends agree, LMP decomposition holds, and an independently built PyPSA model gives the same
LMPs (PyPSA network constructed directly, never through pandapower's lossy bridge)."""
import numpy as np
import pytest

from chatlmp.engine.dcpf import DCSolver
from chatlmp.engine.network import topology
from chatlmp.engine.opf import solve_dc_opf
from chatlmp.engine.sensitivity import ptdf_matrix
from chatlmp.session import Session


def windy_session():
    s = Session("texas2k")
    s.apply({"op": "renewables", "fraction": 0.8})
    return s


def test_backends_agree_and_decompose(texas):
    s = windy_session()
    r1 = s.opf("highs")
    r2 = s.opf("linopy")
    assert r1.status == "Optimal"
    assert np.nanmax(np.abs(r1.lmp - r2.lmp)) < 1e-6
    assert abs(r1.objective - r2.objective) < 1e-3 * abs(r1.objective)
    assert (r1.mu > 0).sum() >= 3  # congestion in the windy scenario
    P = ptdf_matrix(DCSolver(s.case, s.topo))
    recon = r1.lam - (r1.mu * r1.mu_dir) @ P
    assert np.nanmax(np.abs(recon - r1.lmp)) < 1e-6
    assert abs(r1.pg.sum() - s.pd.sum()) < 1e-6
    assert np.nanmax(r1.loading) <= 100 + 1e-6


def test_uncongested_case_has_one_price(ieee118):
    r = solve_dc_opf(ieee118, topology(ieee118))
    assert np.nanmax(r.lmp) - np.nanmin(r.lmp) < 1e-6
    assert r.relaxed() == (0, 0.0) and r.status == r.status_label == "Optimal"


def _radial_load_branch(case) -> tuple[int, float]:
    """A branch that alone feeds a bus with load and no unit (its flow is that load: no dispatch can lower it), and
    that load in MW."""
    from chatlmp.model.case import PD

    topo = topology(case)
    on = np.flatnonzero(topo.branch_on)
    degree = np.bincount(np.r_[case.f[on], case.t[on]], minlength=case.nb)
    units = np.zeros(case.nb, bool)
    units[case.gen_bus[topo.gen_on]] = True
    for k in on:
        for leaf in (int(case.f[k]), int(case.t[k])):
            if degree[leaf] == 1 and not units[leaf] and case.bus[leaf, PD] > 10:
                return int(k), float(case.bus[leaf, PD])
    raise AssertionError("no radial load branch")


def test_an_optimum_that_relaxes_limits_says_how_many(ieee118):
    """Branch limits are soft (a penalty per MW over), so HiGHS calls the LP optimal even when it relaxes a limit to
    serve the load, and the prices then carry the penalty: `chatlmp opf --case pjm-osm` read "Optimal" with every
    binding row at the $5,000 penalty. The status now says how many limits were relaxed, `solver_status` keeps the
    solver's own word, and the summary counts them with the MW over them, in the engine and in every output."""
    from chatlmp.agent.ops import run_op
    from chatlmp.model.case import RATE_A

    k, load = _radial_load_branch(ieee118)
    c = ieee118.copy()
    c.branch[:, RATE_A] = 0.0  # only this branch rated: half the load it alone carries
    c.branch[k, RATE_A] = load / 2
    r = solve_dc_opf(c, topology(c))
    n, mw = r.relaxed()
    assert r.status == "Optimal" and n == 1 and mw == pytest.approx(abs(r.pf[k]) - load / 2, abs=1e-6)
    assert mw > load / 2 - 1  # the whole flow over the limit: the load is served, at the penalty
    assert r.status_label == "Optimal (1 limit relaxed at penalty)"
    out = run_op("opf", {"case": "ieee118", "edits": [{"op": "branch_rating", "branch": k, "mva": load / 2}],
                         "no_cache": True})
    assert out["status"] == "Optimal (1 limit relaxed at penalty)" and out["solver_status"] == "Optimal", out["status"]
    assert out["summary"]["relaxed_limits"] == 1 and out["summary"]["relaxed_mw"] == pytest.approx(mw, abs=0.1)
    clean = run_op("opf", {"case": "ieee118"})
    assert clean["status"] == clean["solver_status"] == "Optimal" and clean["summary"]["relaxed_limits"] == 0


def test_the_label_counts_limits_in_words():
    from chatlmp.engine.opf import status_label

    assert status_label("Optimal", 0) == "Optimal"
    assert status_label("Optimal", 1) == "Optimal (1 limit relaxed at penalty)"
    assert status_label("Optimal", 1154) == "Optimal (1,154 limits relaxed at penalty)"
    # a status that claims no optimum stays as it is (`relaxed_limits` still counts them)
    assert status_label("Iteration limit", 3) == "Iteration limit" and status_label("Cancelled", 46) == "Cancelled"


@pytest.mark.slow
def test_lmps_match_pypsa(texas):
    pypsa = pytest.importorskip("pypsa")
    s = windy_session()
    c, topo = s.case, s.topo
    st = s.state
    pmin = np.minimum(c.gen[:, 9], st.pmax)
    ours = solve_dc_opf(c, topo, pd=s.pd, gencost=s.gencost(), pmax=st.pmax, pmin=pmin, segments=4)
    from chatlmp.model.costs import quadratic_coeffs

    c2, c1 = quadratic_coeffs(s.gencost(), c.ng)
    n = pypsa.Network()
    n.set_snapshots([0])
    names = [f"b{i}" for i in range(c.nb)]
    n.add("Bus", names, v_nom=1.0)
    tap = np.where(c.branch[:, 8] == 0, 1.0, c.branch[:, 8])
    # x in ohm at v_nom = 1 kV equals per-unit on a 1 MVA base: x_pu(100 MVA) / 100, taps folded in as in Bbus.
    n.add("Line", [f"l{k}" for k in range(c.nl)], bus0=[names[i] for i in c.f], bus1=[names[i] for i in c.t],
          x=c.branch[:, 3] * tap / c.base_mva, r=0.0, s_nom=c.branch[:, 5])
    n.add("Load", [f"d{i}" for i in range(c.nb)], bus=names, p_set=s.pd)
    gb = c.gen_bus
    for g in np.flatnonzero(topo.gen_on):
        lo, hi = pmin[g], st.pmax[g]
        if lo > 0:
            n.add("Generator", f"g{g}min", bus=names[gb[g]], p_nom=lo, p_min_pu=1.0, marginal_cost=0.0)
        w = (hi - lo) / 4
        for k in range(4):
            mid = lo + w * (k + 0.5)
            n.add("Generator", f"g{g}s{k}", bus=names[gb[g]], p_nom=max(w, 0.0), marginal_cost=c1[g] + 2 * c2[g] * mid)
    n.optimize(solver_name="highs")
    lmp = n.buses_t.marginal_price.loc[0].values
    assert np.nanmax(np.abs(lmp - ours.lmp)) < 1e-3


def _lp_equal(a: dict, b: dict) -> bool:
    for k in ("cost", "lb", "ub", "rl", "ru"):
        if not np.array_equal(a[k], b[k]):
            return False
    x, y = a["A"].tocsc(), b["A"].tocsc()
    return x.shape == y.shape and (x != y).nnz == 0


def test_kept_lp_is_a_fresh_build(texas):
    """engine.opf.DCOPFModel: the LP kept per switching state and re-solved with new loads, limits and costs is the
    one solve_dc_opf builds, entry for entry, and its answer is the fresh build's."""
    from chatlmp.engine.opf import DCOPFModel, _model_arrays

    s = windy_session()
    c, topo, st = s.case, s.topo, s.state
    pmin = np.where(st.gen_on, np.minimum(c.gen[:, 9], st.pmax), 0)
    gc = s.gencost()
    model = DCOPFModel(c, topo)
    first = model.solve(s.pd, gc, st.pmax, pmin)
    assert not first.timings["reused"]
    gc2 = gc.copy()
    poly = gc[:, 0] == 2
    gc2[poly, 5] *= 1.2
    pmax2 = st.pmax * np.where(np.arange(c.ng) % 4 == 0, 0.85, 1.0)
    pmin2 = np.minimum(pmin, pmax2)
    steps = ((s.pd * 1.03, gc, st.pmax, pmin), (s.pd * 0.97, gc2, pmax2, pmin2), (s.pd, gc, st.pmax, pmin))
    for pd, g, hi, lo in steps:
        kept = model.solve(pd, g, hi, lo)
        assert kept.timings["reused"]
        assert _lp_equal(model.lp(), _model_arrays(c, topo, pd, g, hi, lo))
        fresh = solve_dc_opf(c, topo, pd=pd, gencost=g, pmax=hi, pmin=lo)
        assert np.array_equal(kept.pg, fresh.pg) and np.array_equal(kept.lmp, fresh.lmp, equal_nan=True)
        assert kept.objective == fresh.objective and np.array_equal(kept.mu, fresh.mu)


def test_session_reuses_the_kernel_lp(texas):
    s = windy_session()
    s.approx.opf_lp_reuse = True
    a = s.opf(engine="kernel")
    s.apply({"op": "load_scale", "area": int(s.case.bus[0, 6]), "factor": 1.02})
    b = s.opf(engine="kernel")
    assert b.timings.get("reused") and len(s._opf_models) == 1
    s.approx.opf_lp_reuse = False
    c = s.opf(engine="kernel")
    assert "reused" not in c.timings
    assert np.array_equal(b.lmp, c.lmp, equal_nan=True) and np.array_equal(b.pg, c.pg)
    s.apply({"op": "branch_rating", "branch": 0, "mva": 9999})  # a new network: the kept LPs go
    assert not s._opf_models and a.status == "Optimal"


def test_highs_row_duals_are_objective_derivatives():
    """The sign every price rests on: for a minimisation HiGHS's row dual is ∂objective/∂rhs (an equality row +3, a ≤
    row at its bound −2, a ≥ row at its bound +2 below), each equal to a finite difference of the optimum."""
    import highspy

    def solve(c, lo, hi):  # min c·x, x ≥ 0, rows lo ≤ [x1 + x2, x1] ≤ hi
        h = highspy.Highs()
        h.setOptionValue("output_flag", False)
        inf = highspy.kHighsInf
        h.addCols(2, np.array(c, float), np.zeros(2), np.full(2, inf), 0, np.array([], np.int32),
                  np.array([], np.int32), np.array([], float))
        h.addRows(2, np.array(lo, float), np.array(hi, float), 3, np.array([0, 2], np.int32),
                  np.array([0, 1, 0], np.int32), np.ones(3))
        h.run()
        return h.getInfo().objective_function_value, np.array(h.getSolution().row_dual)

    inf, d = highspy.kHighsInf, 1e-3
    obj, y = solve([1, 3], [10, -inf], [10, 4])  # x1 + x2 = 10, x1 ≤ 4 binding: x = (4, 6)
    assert y.tolist() == pytest.approx([3.0, -2.0])
    assert (solve([1, 3], [10 + d, -inf], [10 + d, 4])[0] - obj) / d == pytest.approx(y[0])
    assert (solve([1, 3], [10, -inf], [10, 4 + d])[0] - obj) / d == pytest.approx(y[1])
    obj, y = solve([5, 3], [10, 4], [10, inf])  # x1 ≥ 4 binding with x1 the dearer
    assert y[1] == pytest.approx(2.0)
    assert (solve([5, 3], [10, 4 + d], [10, inf])[0] - obj) / d == pytest.approx(y[1])
