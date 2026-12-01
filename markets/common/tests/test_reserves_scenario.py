"""The reserve framework's gate: a scenario-row toy where deployment deliverability binds.

CAISO's imbalance reserve up (IRU) must be deliverable: a deployment scenario copies the network rows with the IRU
awards injecting at the deployment factor δ = 45% (T §31.3.1.6.3). Two nodes and one line (n1 → n2, shift factor 1
at n1 against the reference n2, limit 130 MW). The cheap unit g1 at n1 serves the 120 MW load at n2, so the base
row does not bind; its cheap IRU, deployed, would push the line past its limit, so the scenario row binds, IRU
moves to the dearer unit at n2, and:
- the IRU price differs by node by −δ·SF·μ of the scenario row (n1: g1's own $1 offer; n2: the requirement's $3);
- the scenario row's dual enters the LMPs as congestion, as CAISO's MCC holds the deployment-scenario terms
  (App. C A.2): n1 stays at g1's $20, n2 pays for the IRU the extra MW of flow displaces;
- both prices equal the probes' marginal values.
"""
from __future__ import annotations

import math

import pytest

from reserve_toys import Toy, probe_value

from chatlmp_markets.clearing import Row, Scenario, assemble, identity_residual

DELTA = 0.45


def caiso(scenario: bool = True) -> Toy:
    t = Toy("CISO")
    t.node("n1").node("n2", load=120)
    t.product("IRU", minutes=15)
    t.unit("g1", "n1", 300, 20, reserves={"IRU": (100, 1.0)})
    t.unit("g2", "n2", 300, 40, reserves={"IRU": (100, 3.0)})
    t.req("iru", {"IRU"}, 80, 55)  # the IR procurement curve caps at $55

    def net(p):
        p.add_row(Row("line:+", {"n1": 1.0}, 130.0))
        p.add_row(Row("line:-", {"n1": -1.0}, 130.0))
        if scenario:
            p.add_scenario(Scenario("iru_up", {"IRU"}, DELTA))
    t.extra.append(net)
    return t


def test_without_the_scenario_the_cheap_reserve_sits_behind_the_line():
    s = caiso(False).solve()
    assert s.reserve[("g1", "IRU")] == pytest.approx(80.0)
    assert s.mcp("IRU", "n1") == pytest.approx(s.mcp("IRU", "n2")) == pytest.approx(1.0)
    assert s.lmp("n1") == pytest.approx(20.0) and s.lmp("n2") == pytest.approx(20.0)


def test_deployment_deliverability_binds_and_prices_by_node():
    t = caiso()
    s = t.solve()
    p = s.problem
    assert set(p.reserves.copies) == {"line:+@iru_up", "line:-@iru_up"}
    mu = s.mu["line:+@iru_up"]
    # the base row is slack; its deployed copy binds at 130 MW = flow + δ · g1's IRU
    assert s.row_flow["line:+"] == pytest.approx(120.0) and s.mu["line:+"] == pytest.approx(0.0)
    assert mu > 1.0
    g1 = s.reserve[("g1", "IRU")]
    assert 120.0 + DELTA * g1 == pytest.approx(130.0)
    assert g1 == pytest.approx(10.0 / DELTA) and s.reserve[("g2", "IRU")] == pytest.approx(80.0 - 10.0 / DELTA)
    # MCP = σ − δ·SF·μ: g1's node is priced at its own offer, g2's at the requirement's marginal $3
    assert s.sigma["iru"] == pytest.approx(3.0)
    assert s.mcp("IRU", "n2") == pytest.approx(3.0)
    assert s.mcp("IRU", "n1") == pytest.approx(3.0 - DELTA * 1.0 * mu) == pytest.approx(1.0)
    assert s.mcp_terms("IRU", "n1") == {("requirement", "iru"): pytest.approx(3.0),
                                        ("constraint", "line:+@iru_up"): pytest.approx(-DELTA * mu),
                                        ("constraint", "line:-@iru_up"): pytest.approx(0.0)}
    assert mu == pytest.approx(2.0 / DELTA)
    for n in ("n1", "n2"):
        assert s.mcp("IRU", n) == pytest.approx(probe_value(t, "IRU", n), abs=1e-6)
    # the scenario's dual is congestion in every LMP (CAISO's MCC); the components still sum
    assert s.lmp("n1") == pytest.approx(20.0)
    assert s.lmp("n2") == pytest.approx(20.0 + mu)
    prices = assemble(s)
    assert prices["n2"]["congestion"] == pytest.approx(0.0) and prices["n1"]["congestion"] == pytest.approx(-mu)
    assert identity_residual(prices) < 1e-9
    assert s.node_price["n2"] == pytest.approx(s.lmp("n2"))
    # the scenario's duals are constraint duals with flags
    kinds = {(d.kind, d.id) for d in s.duals()}
    assert ("constraint", "line:+@iru_up") in kinds and ("requirement", "iru") in kinds


def test_a_scenario_copy_can_carry_its_own_limit_and_names_only_its_deploying_products():
    """MISO's post-deployment constraints may use another rating: `limits` replaces a copy's limits. A product not in
    the scenario's set does not deploy, and a down product withdraws (−δ·SF)."""
    t = caiso(False)
    t.product("IRD", "down", 15)

    def net(p):
        p.add_row(Row("line:+", {"n1": 1.0}, 130.0))
        out = p.add_scenario(Scenario("dep", {"IRU", "IRD"}, DELTA, rows=("line:+",), limits={"line:+": (150.0, None)}))
        assert [r.id for r in out] == ["line:+@dep"] and out[0].upper == 150.0
    t.extra = [net]
    p = t.build()
    assert p.reserves.deploy(p, "line:+@dep", "g1", "IRU") == pytest.approx(DELTA)
    assert p.reserves.deploy(p, "line:+@dep", "g1", "IRD") == pytest.approx(-DELTA)
    assert p.reserves.deploy(p, "line:+@dep", "g2", "IRU") == 0.0  # SF 0 at the reference
    s = t.solve(p)
    # 120 + 0.45 · 80 = 156 MW would pass the copy's 150: it binds there, not at the base row's 130
    assert s.row_flow["line:+"] + DELTA * s.reserve[("g1", "IRU")] == pytest.approx(150.0)
    assert s.reserve[("g1", "IRU")] == pytest.approx(30.0 / DELTA)
    assert s.mu["line:+@dep"] == pytest.approx(2.0 / DELTA)
    # no IRD requirement: its price is the scenario term alone, which a withdrawal at n1 earns (+δ·μ)
    assert s.mcp("IRD", "n1") == pytest.approx(DELTA * s.mu["line:+@dep"])
    assert math.isfinite(s.mcp("IRD", "n2")) and s.mcp("IRD", "n2") == 0.0
