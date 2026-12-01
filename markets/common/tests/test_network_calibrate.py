"""The calibration's method pieces on IEEE 118 and on small cases: the exact gradient, the tier rule's precision, the
published reference, the input refusals, and the driver's handling of a market with no usable rows."""
from __future__ import annotations

from dataclasses import replace

import numpy as np
import pytest
from chatlmp.model.case import BR_STATUS, BR_X
from chatlmp_markets import network as net
from chatlmp_markets.network.calibrate import Objective, _catalogue_stamp, setup

import ieee118
import network_world as nw


def _finite_difference(obj, th, eps=1e-6):
    fd = np.zeros(obj.ng)
    for g in range(obj.ng):
        d = np.zeros(obj.ng)
        d[g] = eps
        fd[g] = (obj(th + d, grad=False) - obj(th - d, grad=False)) / (2 * eps)
    return fd


@pytest.fixture(scope="module")
def small_case():
    case = ieee118.load_case()
    return case


def _pair(case, grid, b, k, out, reference, obs=None):
    lu = grid.factor(b, np.array(out, int))
    row = b[k] * grid.solve(lu, grid.unit(k))
    obs = obs if obs is not None else np.arange(0, case.nb, 3)
    return net.Pair(f"p{k}", f"p{k}", k, 1.0, tuple(out), obs, row[obs] + 0.05, reference=reference)


@pytest.mark.parametrize("label,ref", [
    ("offset", net.OFFSET),
    ("published slack", net.published_reference()),
    ("published weights", net.published_reference({0: 2.0, 5: 1.0, 20: 1.0, 44: 4.0})),
])
def test_the_gradient_matches_finite_differences(label, ref, small_case):
    case = small_case
    grid, b = net.Grid(case), 1.0 / net.effective_reactance(case)
    pairs = [_pair(case, grid, b, 7, (), ref), _pair(case, grid, b, 40, (), ref), _pair(case, grid, b, 7, (15,), ref),
             _pair(case, grid, b, 60, (15, 44), ref), _pair(case, grid, b, 100, (), ref)]
    obj, *_ = setup(case, pairs)
    th = np.random.default_rng(3).uniform(-0.3, 0.3, obj.ng)
    L, g = obj(th)
    fd = _finite_difference(obj, th)
    assert np.isclose(L, obj(th, grad=False))
    assert np.max(np.abs(g - fd)) <= 1e-4 * max(1.0, np.max(np.abs(fd))), label


def test_the_gradient_with_a_sign_reversed_and_an_islanding_outage(small_case):
    case = small_case
    grid, b = net.Grid(case), 1.0 / net.effective_reactance(case)
    # a radial branch: opening it islands one bus, which a pair then counts as cut
    degree = np.bincount(np.r_[case.f, case.t], minlength=case.nb)
    radial = next(k for k in range(case.nl) if degree[case.f[k]] == 1 or degree[case.t[k]] == 1)
    cut_bus = int(case.f[radial] if degree[case.f[radial]] == 1 else case.t[radial])
    ref = net.OFFSET
    pairs = [_pair(case, grid, b, 10, (radial,), ref, obs=np.array([cut_bus, 1, 2, 3, 4, 5, 6, 7])),
             net.Pair("rev", "rev", 12, -1.0, (), np.arange(0, 60, 2),
                      -b[12] * grid.solve(grid.factor(b), grid.unit(12))[np.arange(0, 60, 2)], reference=ref)]
    obj, *_ = setup(case, pairs)
    assert obj.rows(np.zeros(obj.ng))[0] is None and obj.rows(np.zeros(obj.ng))[1] is not None
    th = np.random.default_rng(4).uniform(-0.2, 0.2, obj.ng)
    _, g = obj(th)
    fd = _finite_difference(obj, th)
    assert np.max(np.abs(g - fd)) <= 1e-4 * max(1.0, np.max(np.abs(fd)))


def test_the_data_precision_matches_the_jacobian(small_case):
    """`identified` is the exact diag(JᵀΣ⁻¹J), checked against a finite-difference Jacobian of the residuals."""
    case = small_case
    grid, b = net.Grid(case), 1.0 / net.effective_reactance(case)
    obs = np.arange(0, case.nb, 4)
    w = net.published_reference({0: 1.0, 9: 3.0})
    pairs = [_pair(case, grid, b, 7, (), net.OFFSET, obs), _pair(case, grid, b, 40, (15,), w, obs)]
    obj, *_ = setup(case, pairs)
    info = net.identified(obj, np.zeros(obj.ng))

    def residuals(th):
        out = []
        for p, r in zip(obj.pairs, obj.rows(th)):
            res = r[p.buses] - p.y
            if p.reference.kind == "offset":
                res = res - res.mean()
            out.append(res / np.sqrt(obj.method.sigma_sf ** 2 * max(1.0, len(res) / obj.method.n_eff)))
        return np.concatenate(out)

    fd = np.zeros(obj.ng)
    for g in range(obj.ng):
        d = np.zeros(obj.ng)
        d[g] = 1e-6
        fd[g] = np.sum(((residuals(d) - residuals(-d)) / 2e-6) ** 2)
    assert np.max(np.abs(fd - info)) <= 1e-3 * max(1.0, np.max(info))


def test_a_published_reference_is_applied_to_the_models_row(small_case):
    case = small_case
    grid, b = net.Grid(case), 1.0 / net.effective_reactance(case)
    weights = {0: 1.0, 44: 3.0}
    ref = net.published_reference(weights)
    r = b[7] * grid.solve(grid.factor(b), grid.unit(7))
    want = r - (0.25 * r[0] + 0.75 * r[44])
    p = net.Pair("p", "p", 7, 1.0, (), np.arange(0, 60), want[:60], reference=ref)
    obj, *_ = setup(case, [p])
    assert np.allclose(obj.rows(np.zeros(obj.ng))[0], want)
    m = net.pair_metrics(obj, np.zeros(obj.ng), [0])
    assert m["rms_median"] == 0.0
    # an offset read of the same data would need its mean removed instead: a published reference removes nothing
    shifted = net.Pair("q", "q", 7, 1.0, (), np.arange(0, 60), want[:60] + 0.2, reference=ref)
    obj2, *_ = setup(case, [shifted])
    assert abs(net.pair_metrics(obj2, np.zeros(obj2.ng), [0])["rms_median"] - 0.2) < 1e-3


def test_a_reference_weight_islanded_cuts_the_pair():
    case = ieee118.load_case()
    grid, b = net.Grid(case), 1.0 / net.effective_reactance(case)
    degree = np.bincount(np.r_[case.f, case.t], minlength=case.nb)
    radial = next(k for k in range(case.nl) if degree[case.f[k]] == 1 or degree[case.t[k]] == 1)
    far = int(case.f[radial] if degree[case.f[radial]] == 1 else case.t[radial])
    obs = np.array([i for i in range(30) if i != far])
    ref = net.published_reference({far: 1.0, 2: 1.0})
    p = net.Pair("p", "p", 40, 1.0, (radial,), obs, np.zeros(len(obs)), reference=ref)
    obj, *_ = setup(case, [p])
    assert obj.rows(np.zeros(obj.ng))[0] is None


def test_branches_out_of_service_carry_no_susceptance():
    case = ieee118.load_case()
    case.branch[11, BR_STATUS] = 0
    grid = net.Grid(case)
    obj, *_ = setup(case, [net.Pair("p", "p", 20, 1.0, (), np.arange(60), np.zeros(60), reference=net.OFFSET)])
    b = obj.b(np.zeros(obj.ng))
    assert b[11] == 0.0 and grid.nl == case.nl and b[20] > 0.0


@pytest.mark.parametrize("bad,match", [
    (dict(buses=np.arange(3), y=np.zeros(4)), "shift factors"),
    (dict(branch=4, outage=(4, 5)), "own contingency"),
])
def test_a_pair_is_checked(bad, match):
    kw = dict(key="k", element="e", branch=2, sign=1.0, outage=(), buses=np.arange(3), y=np.zeros(3))
    kw.update(bad)
    with pytest.raises(net.NetworkError, match=match):
        net.Pair(**kw)


def test_refusals():
    case = ieee118.load_case()
    with pytest.raises(net.NetworkError, match="branch index"):
        Objective(net.Grid(case), [net.Pair("p", "p", 9999, 1.0, (), np.arange(3), np.zeros(3), reference=net.OFFSET)],
                  net.effective_reactance(case), np.arange(case.nl), np.ones(case.nl))
    with pytest.raises(net.NetworkError, match="no reference"):
        Objective(net.Grid(case), [net.Pair("p", "p", 1, 1.0, (), np.arange(3), np.zeros(3))],
                  net.effective_reactance(case), np.arange(case.nl), np.ones(case.nl))
    bad = case.copy()
    bad.branch[3, BR_X] = 0.0
    with pytest.raises(net.NetworkError, match="zero reactance"):
        net.effective_reactance(bad)
    with pytest.raises(net.NetworkError, match="weights"):
        net.Reference("offset", {1: 1.0})
    with pytest.raises(net.NetworkError, match="non-negative"):
        net.published_reference({1: -1.0, 2: 0.5})
    with pytest.raises(net.NetworkError, match="kind"):
        net.Reference("zone")
    with pytest.raises(net.NetworkError, match="x_tier"):
        setup(case, [], x_tier=["prior"])
    with pytest.raises(net.NetworkError, match="unknown impedance tier"):
        setup(case, [], x_tier=["guess"] * case.nl)
    with pytest.raises(net.NetworkError, match="adapter"):
        net.calibrate(case, object())


def test_a_corridor_held_at_the_bound_stays_at_its_prior():
    """The tier rule's other half: a corridor the data identify but the 4× bound holds is `prior`, not `calibrated`
    (the network there, not its impedance, is the likelier error)."""
    w = nw.build("offset")
    k = w.pairs[0].branch
    true = w.case.copy()
    true.branch[w.group == w.group[k], BR_X] = w.case.branch[w.group == w.group[k], BR_X] * 10.0
    grid, b = net.Grid(true), 1.0 / net.effective_reactance(true)
    lu = grid.factor(b)
    obs = np.arange(0, true.nb)
    pairs = []
    for branch in [k, *sorted({p.branch for p in w.pairs[1:10]})]:
        pairs.append(net.Pair(f"m{branch}", f"m{branch}", int(branch), 1.0, (), obs,
                              b[branch] * grid.solve(lu, grid.unit(int(branch)))[obs], reference=net.OFFSET))

    class Bound:
        name, reference = "bound", net.OFFSET

        def pairs(self, case):
            return pairs, {}

        def events(self, case, ps):
            return []

    res = net.calibrate(w.case, Bound())
    g = res.group[k]
    assert res.summary["clipped_corridors"] >= 1
    assert not res.cal_g[g] and res.th[g] == 0.0 and res.tier[k] == "prior" and res.x[k] == w.case.branch[k, BR_X]


def test_the_catalogue_is_required_for_a_conductor_derived_branch(tmp_path):
    w = nw.build("offset")
    tier = np.array(["prior"] * w.case.nl, dtype=object)
    tier[0] = "conductor-derived"
    with pytest.raises(net.NetworkError, match="conductor_catalog"):
        net.calibrate(w.case, nw.Adapter(w), x_tier=tier)
    with pytest.raises(net.NetworkError, match="not found"):
        net.calibrate(w.case, nw.Adapter(w), x_tier=tier, conductor_catalog=tmp_path / "missing.csv")
    path = tmp_path / "catalog.csv"
    path.write_text("code\nX\n")
    stamped = _catalogue_stamp(path, needed=False)
    assert stamped["file"] == "catalog.csv" and len(stamped["sha256"]) == 64
    assert _catalogue_stamp(None, needed=False) is None


def test_a_market_with_no_usable_rows_ships_nothing():
    case = ieee118.load_case()

    class Empty:
        name, reference = "empty", net.OFFSET

        def pairs(self, c):
            return [net.Pair("short", "e", 1, 1.0, (), np.arange(3), np.zeros(3))], {"note": "too few buses"}

        def events(self, c, ps):
            return []

    res = net.calibrate(case, Empty())
    assert not res.calibrated.any() and np.all(res.x == case.branch[:, BR_X])
    assert res.summary["pairs"] == 0 and res.summary["pairs_dropped_too_few_buses"] == 1
    assert res.sign_test["testable"] == 0 and "not testable" in res.sign_test["verdict"]


def test_the_reference_of_the_adapter_applies_where_a_pair_has_none():
    w = nw.build("offset")
    w.pairs = [replace(p, reference=None) for p in w.pairs]
    res = net.calibrate(w.case, nw.Adapter(w))
    assert all(p.reference is net.OFFSET for p in res.objective.pairs)
    with pytest.raises(net.NetworkError, match="no reference"):
        setup(w.case, w.pairs)


def test_the_sign_test_needs_geography_when_it_has_a_radius():
    case = ieee118.load_case()
    case.bus_lon, case.bus_lat = None, None
    grid, b = net.Grid(case), 1.0 / net.effective_reactance(case)
    obs = np.arange(60)
    row = b[20] * grid.solve(grid.factor(b), grid.unit(20))
    p = net.Pair("p", "p", 20, 1.0, (), obs, row[obs], reference=net.OFFSET)
    obj, *_ = setup(case, [p])
    ev = net.TopologyEvent("p", "d", obs, np.r_[np.full(30, 0.5), np.full(30, -0.5)])
    with pytest.raises(net.NetworkError, match="radius"):
        net.sign_test(case, obj, np.zeros(obj.ng), [ev])
    assert net.sign_test(case, obj, np.zeros(obj.ng), [ev], net.SignTest(radius_km=None))["events"] == 1
