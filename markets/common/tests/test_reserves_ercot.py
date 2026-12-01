"""The reserve framework's gate: ERCOT-shaped single-product sets reproduce the duals of the core's
`engine/reserves.py`.

The toy case is IEEE 118 with binding branch limits (fixtures/ieee118.py), as in the clearing core's IEEE 118 gates
(test_clearing_ieee118.py). The core co-optimises ERCOT's five products in its network dispatch
(`engine/scopf.solve_scopf`, base case only, reserves `fixed` or `asdc`: one balance row per product whose dual is the
MCPC). The same case in the framework's terms
(fixtures/ercot_reserves.py): one requirement per product over the whole system, the core's demand steps as the
product's `DemandCurve`, its capabilities and offers as `ReserveOffer`s, and its coupling (`p + Σ up ≤ Pmax`,
`p − RegDown ≥ Pmin`) from the framework's own rows.

Six variants: the 2026 AS Plan (scaled to the case), a stressed plan that makes capacity scarce enough to give
opportunity costs, and one past what the units can carry (scarcity, priced on the demand curve), each with the
`fixed` demand and with ERCOT's ASDC. Every MCPC and every LMP agrees to 1e-6, so do the cleared totals and the
objective (less the violation steps' constant). Per-unit awards are not compared: the case's units share cost shapes,
so they are degenerate (both solvers pick an optimal split).
"""
from __future__ import annotations

import numpy as np
import pytest

import ercot_reserves as E
import ieee118 as T

from chatlmp_markets.clearing import SolveOptions

STRESSED = {"REGUP": 250, "RRS": 700, "ECRS": 1100, "NSPIN": 1800, "REGDN": 280}
SCARCE = {"REGUP": 500, "REGDN": 450, "RRS": 900, "ECRS": 1400, "NSPIN": 2600}
CASES = [("fixed", None), ("asdc", None), ("fixed", STRESSED), ("asdc", STRESSED), ("fixed", SCARCE),
         ("asdc", SCARCE)]


@pytest.fixture(scope="module")
def rated():
    return T.rated_case()


def solve_both(rated, demand, req):
    from chatlmp.engine.scopf import ScopfOptions, solve_scopf
    from chatlmp.model.case import PD

    case, topo = rated
    core = solve_scopf(case, topo, case.bus[:, PD].copy(), case.gencost,
                       opts=ScopfOptions(contingencies="none", reserves=demand, as_requirement=req))
    assert core.status == "Optimal" and core.certified
    inp = E.core_inputs(case, topo, demand, req)
    p = T.to_problem(case, topo)
    E.add_ercot_reserves(p, inp)
    s = p.solve(SolveOptions(classes=[T.opf_penalty()]))
    assert s.ok, s.status
    return core, inp, p, s


@pytest.mark.parametrize("demand,req", CASES, ids=["plan-fixed", "plan-asdc", "stressed-fixed", "stressed-asdc",
                                                   "scarce-fixed", "scarce-asdc"])
def test_single_product_sets_reproduce_the_core_reserve_duals(rated, demand, req):
    case, topo = rated
    core, inp, p, s = solve_both(rated, demand, req)
    for q, mcpc in core.reserves["mcpc"].items():
        assert s.sigma[q] == pytest.approx(mcpc, abs=1e-6), q
        # the MCP at any node is that one dual (one system location, no scenario rows)
        for n in ("b1", "b69", "b118"):
            assert s.mcp(q, n) == pytest.approx(mcpc, abs=1e-6)
            assert s.mcp_terms(q, n) == {("requirement", q): s.sigma[q]}
        assert s.procured[q] == pytest.approx(core.reserves["cleared"][q], abs=1e-6), q
    lmp = np.array([s.lmp(T.bus_name(case, b)) for b in range(case.nb)])
    assert np.max(np.abs(lmp - core.lmp)) < 1e-6
    viol = sum(w * pr for r in p.reserves.requirements.values()
               for w, pr in r.curve.resolve(r.quantity, "min")[0])
    assert s.objective - viol == pytest.approx(core.objective, rel=1e-9, abs=1e-6)
    # every award respects the core's coupling and capabilities
    r = inp.reserves
    for k, g in enumerate(inp.gens):
        aw = {q: s.reserve.get((f"g{g}", q), 0.0) for q in E.PRODUCTS}
        assert all(aw[q] <= r.cap[k, i] + 1e-6 for i, q in enumerate(E.PRODUCTS))
        pg = s.dispatch[f"g{g}"]
        assert pg + aw["REGUP"] + aw["RRS"] + aw["ECRS"] + aw["NSPIN"] <= inp.hi[k] + 1e-6
        assert pg - aw["REGDN"] >= inp.lo[k] - 1e-6


def test_the_variants_exercise_supply_opportunity_cost_and_scarcity(rated):
    """The gate is only as strong as its cases: the stressed plan prices opportunity cost above every offer, and
    the scarce plan prices REGUP, REGDN and RRS on their demand curves (flagged penalty-priced)."""
    from chatlmp.engine.asdc import MAX_PRICE_ADDER

    _, inp, _, s = solve_both(rated, "fixed", STRESSED)
    assert s.sigma["REGDN"] > float(inp.reserves.offer[:, 1].max()) + 1e-3  # above every Reg-Down offer
    _, _, _, s = solve_both(rated, "fixed", SCARCE)
    for q in ("REGUP", "REGDN", "RRS"):
        assert s.sigma[q] == pytest.approx(5000.0 + MAX_PRICE_ADDER.get(q, 0.0))
        assert s.reserve_shortfall[q] > 1.0 and s.penalty_priced[("requirement", q)]
    assert not s.penalty_priced[("requirement", "ECRS")]
