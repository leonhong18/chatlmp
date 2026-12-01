"""Price assembly, post-hoc aggregates, post-processing, and exogenous loss factors."""
from __future__ import annotations

from datetime import date

import pytest

from chatlmp_markets.clearing import (AreaSpec, Curve, Node, Offer, PriceError, Problem, Row, aggregate, assemble,
                                      cap, clip_resplit, fill, identity_residual, lag_day, nearest_energized, weights)
from chatlmp_markets.losses import (LossError, LossFactors, from_components, from_delivery_factors, from_loss_price,
                                    linear_losses, loss_offset, rereference)
from chatlmp_markets.model import Citation, Param, WeightSet
from chatlmp_markets.params import ParamTable


def lossy_congested():
    """One lossy area, a network row and a GHG-style aggregate row priced into its own component: g3 relieves the row
    cheapest but the aggregate row caps it, so g2 finishes the job and both rows bind."""
    p = Problem()
    p.add_area(AreaSpec("A", offset=12.0))
    p.add_node(Node("ref", "A", loss=0.0))
    p.add_node(Node("n2", "A", loss=0.04, load=300.0))
    p.add_node(Node("n3", "A", loss=-0.02, load=100.0))
    p.add_offer(Offer("g1", "ref", Curve.blocks([(500, 20.0)])))
    p.add_offer(Offer("g3", "n3", Curve.blocks([(500, 35.0)])))
    p.add_row(Row("ref-n2", {"n2": -0.7, "n3": -0.3}, 200.0))
    p.add_offer(Offer("g2", "n2", Curve.blocks([(500, 60.0)])))
    p.add_row(Row("ghg", {"n3": 1.0}, 20.0, kind="aggregate", component="ghg"))
    return p


def test_components_sum_to_the_lmp_and_match_the_duals():
    p = lossy_congested()
    s = p.solve()
    pr = assemble(s)
    assert identity_residual(pr) < 1e-9
    assert s.mu["ref-n2"] > 0 and s.eta["ghg"] > 0
    for n, comp in pr.items():
        assert comp["lmp"] == pytest.approx(s.lmp(n))
        if n in s.node_price:
            assert comp["lmp"] == pytest.approx(s.node_price[n])
    assert pr["n3"]["ghg"] == pytest.approx(-s.eta["ghg"])
    assert pr["n2"].get("ghg", 0.0) == 0.0
    assert pr["n2"]["loss"] == pytest.approx(-0.04 * s.lam["A"])
    assert pr["n2"]["congestion"] == pytest.approx(0.7 * s.mu["ref-n2"])
    # the lossy balance holds with the offset
    lhs = sum((1 - p.nodes[n].loss) * s.injection[n] for n in p.nodes)
    assert lhs == pytest.approx(12.0)
    with pytest.raises(PriceError):
        assemble(s, ["nope"])


def test_distributed_reference_reexpression_keeps_lmps():
    s = lossy_congested().solve()
    base = assemble(s)
    w = {"n2": 3.0, "n3": 1.0}
    moved = assemble(s, references={"A": w})
    for n in base:
        assert moved[n]["lmp"] == pytest.approx(base[n]["lmp"])
    assert moved["n2"]["energy"] == pytest.approx((3 * base["n2"]["lmp"] + base["n3"]["lmp"]) / 4)
    # against weights, the weighted loss and congestion components vanish
    for comp in ("loss", "congestion", "ghg"):
        assert sum(w[n] * moved[n].get(comp, 0.0) for n in w) == pytest.approx(0.0, abs=1e-9)
    with pytest.raises(PriceError):
        assemble(s, references={"A": {"nope": 1.0}})


def table(rows, market="toy"):
    cite = Citation("toy", "2026-01-01", "§1")
    return ParamTable(market, [Param(market, k, v, date(2026, 1, 1), None, cite, "high") for k, v in rows])


def test_weight_sets_and_post_hoc_aggregates():
    t = table([("hub.members", ["n1", "n2", "n3"]), ("zone.fixed", {"n1": 2, "n2": 1}),
               ("zone.lagged", ["n1", "n2"])])
    day = date(2026, 3, 10)
    assert weights(WeightSet("hub", "equal", "hub.members"), t, day) == pytest.approx({"n1": 1 / 3, "n2": 1 / 3,
                                                                                         "n3": 1 / 3})
    assert weights(WeightSet("z", "fixed", "zone.fixed"), t, day) == pytest.approx({"n1": 2 / 3, "n2": 1 / 3})
    loads = {date(2026, 3, 3): {"n1": 300.0, "n2": 100.0}}
    assert lag_day(day, "OD-7") == date(2026, 3, 3)
    assert weights(WeightSet("zl", "load_lagged", "zone.lagged", lag="OD-7"), t, day, loads=loads) == \
        pytest.approx({"n1": 0.75, "n2": 0.25})
    assert weights(WeightSet("zs", "sensitivity", "zone.lagged"), t, day, values={"n1": 0.2, "n2": 0.6}) == \
        pytest.approx({"n1": 0.25, "n2": 0.75})
    with pytest.raises(PriceError):
        weights(WeightSet("zl", "load_lagged", "zone.lagged", lag="OD-7"), t, day)
    with pytest.raises(PriceError):
        weights(WeightSet("io", "in_opt", "hub.members"), t, day)
    prices = {"n1": {"energy": 30.0, "loss": 1.0, "congestion": -2.0, "lmp": 29.0},
              "n2": {"energy": 30.0, "loss": -1.0, "congestion": 6.0, "lmp": 35.0}}
    agg = aggregate(prices, {"n1": 0.75, "n2": 0.25})
    assert agg == pytest.approx({"energy": 30.0, "loss": 0.5, "congestion": 0.0, "lmp": 30.5})
    assert identity_residual({"hub": agg}) < 1e-12


def test_ieso_clipping_and_resplit():
    # within range: unchanged
    c = {"energy": 50.0, "loss": 2.0, "congestion": 10.0, "lmp": 62.0}
    assert clip_resplit(c, -100, 2000) == c
    # the LMP above MMCP: congestion absorbs the cut
    c = {"energy": 1900.0, "loss": 40.0, "congestion": 300.0, "lmp": 2240.0}
    out = clip_resplit(c, -100, 2000)
    assert out["lmp"] == 2000 and out["energy"] == 1900 and out["loss"] == 40 and out["congestion"] == 60
    # PRef clipped: loss rescaled; congestion keeps its sign
    c = {"energy": 2500.0, "loss": 100.0, "congestion": -50.0, "lmp": 2550.0}
    out = clip_resplit(c, -100, 2000)
    assert out["energy"] == 2000 and out["loss"] == pytest.approx(80.0)
    assert out["congestion"] == pytest.approx(-80.0) and out["lmp"] == 2000
    # the residual flips the sign of congestion: congestion set to 0, the rest to loss
    c = {"energy": 2500.0, "loss": 100.0, "congestion": 20.0, "lmp": 1950.0 + 670.0}
    out = clip_resplit(c, -100, 2000)
    assert out["congestion"] == 0.0 and out["loss"] == pytest.approx(0.0) and out["lmp"] == 2000
    c = {"energy": -150.0, "loss": -3.0, "congestion": 1.0, "lmp": -152.0}
    out = clip_resplit(c, -100, 2000)
    assert out["energy"] == -100 and out["lmp"] == -100 and out["loss"] == pytest.approx(-2.0)
    for o in (out,):
        assert o["lmp"] == pytest.approx(o["energy"] + o["loss"] + o["congestion"])


def test_cap_fill_and_nearest_energized():
    c = {"energy": 9500.0, "loss": 10.0, "congestion": 800.0, "lmp": 10310.0}
    out = cap(c, ceiling=10000.0)
    assert out["lmp"] == 10000 and out["uncapped"] == 10310 and out["energy"] == pytest.approx(9190.0)
    assert cap(c, floor=-250, ceiling=20000) == c
    prices = {"a": {"energy": 30.0, "lmp": 30.0}, "b": {"energy": 40.0, "lmp": 40.0}}
    filled = fill(prices, {"dead1": [("x", "y"), ("a", "b")], "dead2": ["zz", {"energy": 25.0}], "dead3": ["zz"],
                           "a": [{"energy": 1.0}]})
    assert filled["dead1"]["lmp"] == pytest.approx(35.0)
    assert filled["dead2"] == {"energy": 25.0, "lmp": 25.0}
    assert "dead3" not in filled and filled["a"]["lmp"] == 30.0
    edges = [("d", "a", 0.5), ("d", "b", 0.2), ("b", "c", 0.1), ("e", "f", 1.0)]
    near = nearest_energized(edges, energized=["a", "c"], nodes=["d", "e"])
    assert near == {"d": "c"}  # d→b→c is 0.3, d→a 0.5; e is in an island without energized nodes


def test_loss_factors_from_published_components():
    lf = from_components({"n1": -1.5, "n2": 2.0, "n3": 0.0}, 50.0, reference="bus:R")
    assert lf["n1"] == pytest.approx(0.03) and lf["n2"] == pytest.approx(-0.04) and lf["n3"] == 0.0
    assert lf["unknown"] == 0.0
    assert from_components({"n": 1.0}, {"n": 0.0}).missing == ("n",)
    assert from_delivery_factors({"n": 0.97})["n"] == pytest.approx(0.03)
    assert from_loss_price({"n": -0.6}, 40.0)["n"] == pytest.approx(0.015)
    assert lf.delivery("n1") == pytest.approx(0.97) and lf.penalty("n1") == pytest.approx(1 / 0.97)
    with pytest.raises(LossError):
        LossFactors({"n": 1.2})
    with pytest.raises(LossError):
        LossFactors({}, default=None).at("x")


def test_rereferenced_factors_average_to_zero_and_keep_prices():
    lf = LossFactors({"a": 0.0, "b": 0.03, "c": -0.02})
    w = {"b": 0.6, "c": 0.4}
    lf2 = rereference(lf, w, "weights:load")
    assert sum(v * lf2[n] for n, v in w.items()) == pytest.approx(0.0, abs=1e-15)
    lam = 40.0
    lbar = sum(v * lf[n] for n, v in w.items())
    lam2 = lam * (1 - lbar)  # the price at the new reference
    for n in "abc":
        assert lam * (1 - lf[n]) == pytest.approx(lam2 * (1 - lf2[n]))


def test_loss_offset_makes_the_linear_balance_charge_actual_losses():
    lf = LossFactors({"g": 0.05, "l": -0.01})
    inj0 = {"g": 500.0, "l": -480.0}
    loss0 = 20.0
    off = loss_offset(loss0, lf, inj0)
    # at the operating point the lossy balance Σ (1 − ℓ)·inj = offset holds exactly
    assert sum((1 - lf[n]) * v for n, v in inj0.items()) == pytest.approx(off)
    inj = {"g": 520.0, "l": -499.0}
    assert linear_losses(loss0, lf, inj0, inj) == pytest.approx(20 + 0.05 * 20 + -0.01 * -19)
    # and the clearing balance with that offset reproduces it
    p = Problem()
    p.add_area(AreaSpec("A", offset=off))
    p.add_node(Node("g", "A", loss=0.05))
    p.add_node(Node("l", "A", loss=-0.01, load=480.0))
    p.add_offer(Offer("gen", "g", Curve.blocks([(900, 25.0)])))
    s = p.solve()
    assert s.dispatch["gen"] == pytest.approx(500.0)
    assert s.lmp("g") == pytest.approx(25.0) and s.lmp("l") == pytest.approx(25.0 / 0.95 * 1.01)
