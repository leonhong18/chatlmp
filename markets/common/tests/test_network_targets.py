"""The observables a market declares and the residual report: `pairs_from_fit`, the AC loss factors (against finite
differences of the core's AC solve), limits and flows, ties, the yardsticks, and the refusals."""
from __future__ import annotations

import numpy as np
import pytest
from chatlmp.engine.acpf import ac_power_flow
from chatlmp.engine.network import topology
from chatlmp.model.case import BR_R, PD
from chatlmp_markets import infer
from chatlmp_markets import network as net
from chatlmp_markets.losses import LossFactors, rereference
from chatlmp_markets.model._frozen import FrozenMap

import ieee118
import network_world as nw


def test_ac_loss_factors_match_a_finite_difference_of_the_ac_solve():
    case = ieee118.load_case()
    ell, base = net.ac_loss_factors(case)
    topo = topology(case)
    assert ell[case.ref_bus] == 0.0 and np.isfinite(ell).all()
    # a load bus, a generator bus and a far bus: one more MW injected (less load) moves losses by ℓ
    for bus in (2, 11, 60, 116):
        d = 1e-2
        pd = case.bus[:, PD].astype(float).copy()
        pd[bus] -= d  # an injection is a negative load, at the same reactive load
        up = ac_power_flow(case, topo, pd=pd)
        pd[bus] += 2 * d
        dn = ac_power_flow(case, topo, pd=pd)
        fd = (up.losses_mw - dn.losses_mw) / (2 * d)
        assert abs(fd - ell[bus]) <= 1e-4, bus


def test_loss_factors_refuse_a_dc_only_case():
    case = ieee118.load_case()
    case.branch[:, BR_R] = 0.0
    with pytest.raises(net.NetworkError, match="AC-capable"):
        net.ac_loss_factors(case)


def test_loss_factor_residual_is_zero_at_the_truth_and_counts_what_it_leaves_out():
    w = nw.build("offset")
    pub = LossFactors(FrozenMap({**w.published_losses.factors, "no-such-node": 0.01}), "bus:slack")
    r = net.loss_factor_residuals(w.true_case, pub, w.node_bus)
    assert r["rms"] < 1e-7 and r["unmapped_nodes"] == 1 and r["nodes"] == int(w.area_a.sum())


def test_loss_factor_residual_uses_the_published_reference():
    w = nw.build("load")
    # the same published factors stated on another reference disagree with the true case unless the weights say so
    assert net.loss_factor_residuals(w.true_case, w.published_losses, w.node_bus, weights=w.loss_weights)["rms"] < 1e-7
    assert net.loss_factor_residuals(w.true_case, w.published_losses, w.node_bus)["rms"] > 1e-3
    with pytest.raises(net.NetworkError, match="no model bus"):
        net.loss_factor_residuals(w.true_case, w.published_losses, w.node_bus, weights={"nope": 1.0})


def test_rereference_is_consistent_with_the_losses_module():
    # ℓ against a load-weighted reference averages to zero over it, as `losses.rereference` documents
    w = nw.build("load")
    tot = sum(w.loss_weights.values())
    avg = sum(w.published_losses.factors[n] * v / tot for n, v in w.loss_weights.items() if n in w.published_losses.factors)
    assert abs(avg) < 1e-12


def _fit(keys, y, locs, n=120):
    M = np.abs(np.random.default_rng(1).normal(0, 30, (n, len(keys))))
    sf = np.array(y).T
    return infer.regress(-M @ sf.T, M, keys, locs, train=np.ones(n, bool))


def test_pairs_from_fit_maps_rows_and_counts_what_is_left_out():
    keys, locs = ["a", "b", "c"], [f"n{i}" for i in range(12)]
    y = np.random.default_rng(2).normal(0, 0.2, (3, 12))
    fit = _fit(keys, y, locs)
    nb = {loc: i for i, loc in enumerate(locs)}
    nb["n0"] = 5  # n0 and n5 are one model bus: averaged
    con = {"a": net.ConstraintMap(3, -1.0, (7,), "elem"), "b": net.ConstraintMap(9)}
    pairs, stats = net.pairs_from_fit(fit, con, nb, reference=net.OFFSET, min_buses=8)
    assert [p.key for p in pairs] == ["a", "b"] and stats["unmapped"] == ["c"] and not stats["too_few_buses"]
    p = pairs[0]
    assert p.element == "elem" and p.sign == -1.0 and p.outage == (7,) and p.reference is net.OFFSET
    assert np.allclose(p.y[list(p.buses).index(5)], (y[0, 0] + y[0, 5]) / 2)


def test_pairs_from_fit_leaves_unidentified_constraints_out():
    locs = [f"n{i}" for i in range(12)]
    M = np.abs(np.random.default_rng(1).normal(0, 30, (60, 1)))
    M = np.c_[M, M * 2.0]  # the two shadow prices are collinear: neither shift factor is identified
    Y = -M @ np.ones((12, 2)).T * 0.1
    fit = infer.regress(Y, M, ["a", "b"], locs, train=np.ones(60, bool))
    assert fit.identifiability.unidentified
    pairs, stats = net.pairs_from_fit(fit, {"a": net.ConstraintMap(1), "b": net.ConstraintMap(2)},
                                      {loc: i for i, loc in enumerate(locs)})
    assert pairs == [] and set(stats["unidentified"]) == {"a", "b"}


def test_too_few_buses_are_left_out():
    keys, locs = ["a"], [f"n{i}" for i in range(4)]
    fit = _fit(keys, np.random.default_rng(2).normal(0, 0.2, (1, 4)), locs)
    pairs, stats = net.pairs_from_fit(fit, {"a": net.ConstraintMap(3)}, {loc: i for i, loc in enumerate(locs)})
    assert pairs == [] and stats["too_few_buses"] == ["a"]


def test_shift_factor_residuals_use_the_calibrated_reactances():
    w = nw.build("offset")
    res = net.calibrate(w.case, nw.Adapter(w))
    prior = net.shift_factor_residuals(w.case, w.pairs)
    after = net.shift_factor_residuals(w.case, w.pairs, x=res.x)
    truth = net.shift_factor_residuals(w.true_case, w.pairs)
    assert truth["rms_median"] == 0.0 and after["rms_median"] < prior["rms_median"]
    with pytest.raises(net.NetworkError, match="rows"):
        net.shift_factor_residuals(w.case, w.pairs, x=np.zeros(3))


def test_limit_and_flow_residuals():
    case = ieee118.load_case()
    case.branch[4, 5] = 200.0
    flows = np.full(case.nl, 50.0)
    rows = [net.LimitFlow("a", 4, limit_mw=100.0, flow_mw=60.0), net.LimitFlow("b", 0, sign=-1.0, flow_mw=-40.0),
            net.LimitFlow("c", 1, limit_mw=80.0)]
    r = net.limit_flow_residuals(case, rows, flows)
    assert r["limits_compared"] == 1 and r["rating_over_limit_median"] == 2.0
    assert r["rows"][0]["flow_error_mw"] == -10.0 and r["rows"][1]["model_flow_mw"] == -50.0
    assert r["rows"][1]["flow_error_mw"] == -10.0 and "rating_over_limit" not in r["rows"][2]
    assert r["flow_error_rms_mw"] == 10.0
    with pytest.raises(net.NetworkError, match="rows"):
        net.limit_flow_residuals(case, rows, np.zeros(3))


def test_tie_flow_residuals():
    flows = np.array([100.0, -30.0, 20.0])
    r = net.tie_flow_residuals([net.TieFlow("A-B", ((0, 1.0), (1, -1.0)), 120.0)], flows)
    assert r["rows"][0]["model_mw"] == 130.0 and r["rows"][0]["error_mw"] == 10.0 and r["error_rms_mw"] == 10.0


def test_a_yardstick_is_judged_only_with_an_official_figure():
    ys = [net.Yardstick("miles", "circuit miles", 100.0, 0.9, 1.05, "fast facts"),
          net.Yardstick("subs", "substations", 50.0, 0.9, 1.1),
          net.Yardstick("osm", "route km", None, 0.9, 1.1)]
    rows = net.yardstick_report(ys, {"miles": 96.0, "subs": 30.0, "osm": 123.0})
    assert rows[0]["ok"] is True and rows[1]["ok"] is False and rows[2]["ok"] is None
    assert rows[1]["ratio"] == 0.6 and net.yardstick_report(ys, {})[0]["ok"] is None
    with pytest.raises(net.NetworkError, match="above"):
        net.Yardstick("x", "x", 1.0, 1.2, 1.1)


TARGETS = net.MarketTargets("mkt", (
    net.Published("shift_factors", "regression", bars={"rms_median": 0.03}),
    net.Published("loss_factors", "MLC/MEC"),
    net.Published("limits_flows", "constraint feed", status="gated"),
    net.Published("topology", "contingency list"),
    net.Published("tie_flows", "none", status="none"),
))


def test_the_report_has_one_row_per_observable():
    rep = net.report(TARGETS, {"shift_factors": {"rms_median": 0.02, "pairs": 5}},
                     yardsticks=[net.Yardstick("miles", "m", 100.0, 0.9, 1.1)], measured={"miles": 105.0})
    obs = rep["observables"]
    assert obs["shift_factors"]["status"] == "measured" and obs["shift_factors"]["ok"] is True
    assert obs["loss_factors"]["status"] == "missing" and obs["loss_factors"]["ok"] is None
    assert obs["limits_flows"]["status"] == "gated"
    assert obs["topology"]["status"] == "missing"
    assert obs["tie_flows"]["status"] == "not_published"
    assert rep["market"] == "mkt" and rep["yardsticks"][0]["ok"] is True


def test_the_report_judges_only_by_the_markets_bars():
    bad = net.report(TARGETS, {"shift_factors": {"rms_median": 0.05}})
    assert bad["observables"]["shift_factors"]["ok"] is False
    unmeasured = net.report(TARGETS, {"shift_factors": {"pairs": 2}})
    assert unmeasured["observables"]["shift_factors"]["ok"] is None
    no_bar = net.report(TARGETS, {"loss_factors": {"rms": 0.5}})
    assert no_bar["observables"]["loss_factors"]["ok"] is None and no_bar["observables"]["loss_factors"]["status"] == "measured"


@pytest.mark.parametrize("residuals,match", [
    ({"tie_flows": {"ties": 1}}, "does not publish"),
    ({"voltages": {}}, "unknown observable"),
])
def test_the_report_refuses_evidence_for_an_observable_not_published(residuals, match):
    with pytest.raises(net.NetworkError, match=match):
        net.report(TARGETS, residuals)


def test_declarations_are_checked():
    with pytest.raises(net.NetworkError, match="unknown observable"):
        net.Published("congestion")
    with pytest.raises(net.NetworkError, match="status"):
        net.Published("topology", status="maybe")
    with pytest.raises(net.NetworkError, match="twice"):
        net.MarketTargets("m", (net.Published("topology"), net.Published("topology")))


def test_a_rereference_never_loses_a_published_node():
    # a reference the published file carries nowhere still gives every node a value
    lf = LossFactors(FrozenMap({"a": 0.02, "b": -0.01}))
    assert set(rereference(lf, {"a": 1.0}).factors) == {"a", "b"}
