"""The calibration gate on IEEE 118 split into two areas, with known reactance perturbations and published-style shift
factors and loss factors generated from the true case.

Tolerance, stated: on every corridor the data identify (tier `calibrated`), the recovered reactance ratio is within a
log error of 0.11 (about 12%) of the truth, and within 0.04 RMS. The prior (typical σ = 0.3) shrinks a corridor by
1/(1 + precision ratio) of its true log-change, so a corridor barely above the identification bar keeps some shrinkage:
the tolerance is what the shipped MAP gives on noise-free rows. Held-out error beats the uncalibrated case; corridors
the data do not identify stay exactly at their priors, whatever their truth."""
from __future__ import annotations

import numpy as np
import pytest
from chatlmp.model.case import BR_X
from chatlmp_markets import infer
from chatlmp_markets import network as net

import network_world as nw

LOG_TOL, RMS_TOL = 0.11, 0.04


@pytest.fixture(scope="module", params=["offset", "load"])
def world(request):
    w = nw.build(request.param)
    return w, net.calibrate(w.case, nw.Adapter(w)), request.param


def _corridor_info(res):
    info = np.zeros(res.cal_g.size)
    info[res.group] = res.info
    return info


def test_a_gate_world_has_observable_and_unobservable_corridors(world):
    w, res, _ = world
    perturbed = np.abs(w.th_true) > 1e-12
    assert (perturbed & res.cal_g).sum() >= 15
    assert (perturbed & ~res.cal_g).sum() >= 10


def test_observable_corridors_recover_the_true_reactance_ratio(world):
    w, res, _ = world
    err = res.th[res.cal_g] - w.th_true[res.cal_g]
    assert np.max(np.abs(err)) <= LOG_TOL
    assert np.sqrt(np.mean(err ** 2)) <= RMS_TOL
    ratio = res.x / w.case.branch[:, BR_X]
    want = np.exp(w.th_true[res.group])
    assert np.max(np.abs(np.log(ratio[res.calibrated]) - np.log(want[res.calibrated]))) <= LOG_TOL


def test_the_recovered_corridors_are_the_perturbed_ones(world):
    """The fit moves the perturbed corridors: an unperturbed one the data identify stays close to its prior."""
    w, res, _ = world
    calm = res.cal_g & (np.abs(w.th_true) < 1e-12)
    assert np.max(np.abs(res.th[calm])) <= LOG_TOL


def test_held_out_error_beats_the_uncalibrated_case(world):
    _, res, _ = world
    h = res.summary["heldout"]
    assert h["calibrated"]["rms_median"] < 0.5 * h["prior"]["rms_median"]
    assert res.summary["all"]["calibrated"]["rms_median"] < 0.5 * res.summary["all"]["prior"]["rms_median"]


def test_unobservable_corridors_stay_at_their_priors_with_the_right_tier(world):
    w, res, _ = world
    info = _corridor_info(res)
    # the tier rule's data share, below the bar for every corridor left at its prior
    assert np.all(info[~res.cal_g] * res.sig_g[~res.cal_g] ** 2 < net.Method().id_ratio)
    held = ~res.calibrated
    assert np.all(res.x[held] == w.case.branch[:, BR_X][held])
    assert set(res.tier[held]) == {"prior"}
    assert set(res.tier[res.calibrated]) == {"calibrated"}
    # a corridor perturbed in the area nobody observes is left alone, its truth unknown to the data
    unseen = ~res.cal_g & (np.abs(w.th_true) > 1e-12)
    assert unseen.sum() >= 5 and np.all(res.th[unseen] == 0.0)


def test_sourced_corridors_keep_their_tier_and_value(world):
    w, _, _ = world
    rng = np.random.default_rng(5)
    res0 = net.calibrate(w.case, nw.Adapter(w))
    target = rng.choice(np.flatnonzero(res0.calibrated), size=6, replace=False)
    tier = np.array(["prior"] * w.case.nl, dtype=object)
    tier[target] = "filed"
    res = net.calibrate(w.case, nw.Adapter(w), x_tier=tier)
    filed = res.group[target]
    assert not res.cal_g[filed].any()
    assert np.all(res.x[target] == w.case.branch[target, BR_X]) and set(res.tier[target]) == {"filed"}


def test_the_published_losses_are_matched_by_the_true_case_and_better_after_calibration(world):
    """The loss-factor residual: zero at the truth, and calibrating reactances brings the model's closer. Resistance is
    never touched, so the shrink is the reactance change's alone."""
    w, res, kind = world
    published, nodes = w.published_losses, w.node_bus
    args = {"weights": w.loss_weights} if kind == "load" else {}
    truth = net.loss_factor_residuals(w.true_case, published, nodes, **args)
    assert truth["rms"] < 1e-7, truth
    prior = net.loss_factor_residuals(w.case, published, nodes, **args)
    fitted = w.case.copy()
    fitted.branch[:, BR_X] = res.x
    after = net.loss_factor_residuals(fitted, published, nodes, **args)
    assert after["nodes"] == prior["nodes"] and prior["nodes"] >= 50
    assert after["rms"] < prior["rms"]


def test_published_shift_factors_are_read_through_infer():
    """The full route: congestion prices and shadow prices, regressed by `infer`, become calibration pairs that recover
    the corridors as the direct rows do. Regressing a location's congestion on its shadow prices recovers the SF rows on
    the area's nodes, because T ≫ K and the shadow prices are not collinear, so the fit on them is the direct fit."""
    w = nw.build("offset")
    keys = [p.key for p in w.pairs if not p.outage][:30]
    rows = {p.key: p for p in w.pairs}
    rng = np.random.default_rng(2)
    n_t = 200
    M = np.abs(rng.normal(0, 40, (n_t, len(keys))))
    obs = rows[keys[0]].buses
    locations = [nw.node(w.case, i) for i in obs]
    sf = np.array([rows[k].y for k in keys]).T
    Y = -M @ sf.T
    fit = infer.regress(Y, M, keys, locations, train=np.ones(n_t, bool))
    assert fit.identifiability.ok
    constraints = {k: net.ConstraintMap(rows[k].branch, rows[k].sign, rows[k].outage, rows[k].element) for k in keys}
    node_bus = {nw.node(w.case, i): int(i) for i in obs}
    pairs, stats = net.pairs_from_fit(fit, constraints, node_bus, reference=net.OFFSET)
    assert len(pairs) == len(keys) and not any(stats.values())
    for p in pairs:
        assert np.allclose(p.y, rows[p.key].y, atol=1e-9)

    class Infer:
        name, reference = "infer", net.OFFSET

        def pairs(self, case):
            return pairs, stats

        def events(self, case, ps):
            return []

    res = net.calibrate(w.case, Infer())

    class Direct:
        name, reference = "direct", net.OFFSET

        def pairs(self, case):
            return [rows[k] for k in keys], {}

        def events(self, case, ps):
            return []

    direct = net.calibrate(w.case, Direct())
    assert res.cal_g.sum() >= 40
    assert np.array_equal(res.cal_g, direct.cal_g)
    assert np.max(np.abs(res.th - direct.th)) <= 1e-4


def test_the_sign_test_scores_real_steps_and_refuses_unmapped_ones():
    w = nw.build("offset")
    grid, b = net.Grid(w.true_case), 1.0 / net.effective_reactance(w.true_case)
    lu = grid.factor(b)
    events = []
    rng = np.random.default_rng(7)
    obs = w.pairs[0].buses
    outs = [int(k) for k in rng.permutation(w.case.nl)]
    for p in [q for q in w.pairs if not q.outage][:25]:
        for k_out in outs:
            if k_out == p.branch:
                continue
            lu_c = grid.factor(b, np.array([k_out], int))
            if lu_c is None or lu_c.islanded.any():
                continue
            d = b[p.branch] * (grid.solve(lu_c, grid.unit(p.branch)) - grid.solve(lu, grid.unit(p.branch)))
            steps = d[obs]
            if (np.abs(steps - np.median(steps)) > 0.02).sum() >= 8:
                events.append(net.TopologyEvent(p.key, "2025-06-01", obs, steps))
                break
    assert len(events) >= 20
    events.append(net.TopologyEvent("nope", "2025-06-02", obs, np.ones(len(obs))))
    events.append(net.TopologyEvent(w.pairs[0].key, "2025-06-03", why="pair did not bind that day"))
    res = net.calibrate(w.case, nw.Adapter(w, events=events), sign=net.SignTest(radius_km=None))
    st = res.sign_test
    assert st["testable"] >= 20 and st["sign_agreement"] >= 0.8 and st["passes"]
    why = {d.get("why") for d in st["detail"] if not d["testable"]}
    assert "pair not mapped to the model" in why and "pair did not bind that day" in why
