"""MISO's rules adopted onto the shared clearing core (the file's name: MISO's runs on chatlmp-markets interface version
3): the Pricing VOLL cap on every MCP,
sloped three-part offers cut into SCED steps, over-relaxation by the violation and the voltage tiers of the TCDC
table. Each case is small enough to solve by hand; the source is in its docstring."""
from __future__ import annotations

import math
from datetime import date

import pytest

from chatlmp_markets.clearing import (AreaSpec, Chain, ConstraintError, Curve, Demand, Node, Offer, Problem,
                                      ReserveRequirement, Row, ThreePart)
from chatlmp_markets.clearing.reserves import DemandCurve
from chatlmp_miso import market as M
from chatlmp_miso.rules import circuit_breakers as CB
from chatlmp_miso.rules import runs, schedules

REQS = {"reg": "regulating", "reg_spin": "regulating_spinning", "operating_reserve": "ordc"}


def _short(day: date):
    """One $20 unit (300 MW) and 150 MW of load at one node, no reserve offers: Reg, Reg+Spin and Operating Reserve
    are all short, each priced at the top of MISO's own curve for the day (`schedules.curve`: a full shortage prices
    at the curve's first point). The area's energy cap is the day's Pricing VOLL (no emergency)."""
    mk = M.market_on(day)
    p = Problem()
    p.add_area(AreaSpec("MISO", price_cap=CB.pricing_voll(day)))
    p.add_node(Node("n1", "MISO"))
    for prod in mk.products:
        if prod.id in ("reg", "spin", "supp"):
            p.add_product(prod)
    p.add_offer(Offer("g1", "n1", Curve(((300.0, 20.0),), "block")))
    tops = {}
    for r in mk.requirements:
        if r.id in REQS:
            tops[r.id] = schedules.curve(REQS[r.id], day).points[0][1]
            p.add_requirement(ReserveRequirement(r.id, frozenset(r.products), "min", 100.0,
                                                 DemandCurve(((math.inf, tops[r.id]),))))
    return mk, p, {"bids": Demand(fixed={"n1": 150.0}), "forecast_avg": Demand(fixed={"n1": 150.0})}, tops


@pytest.mark.parametrize("day, state, process", [
    (date(2026, 6, 15), CB.EmergencyState(da_closes_in_shortage=2), "da"),  # the extended circuit breaker: $2,000
    (date(2025, 6, 16), CB.NONE, "da"),                                    # before 2025-09-30: $3,500
    (date(2025, 6, 16), CB.NONE, "rt"),
])
def test_every_reserve_mcp_is_capped_at_pricing_voll(day, state, process):
    """Pricing VOLL "caps every LMP and MCP" (Tariff Schedule 28 as amended by ER25-579; BPM-002 r26 section 5.2.1,
    5.2.1.1; params/shortage.csv voll.pricing and voll.circuit_breaker.*). The cascade sums the duals: by hand
    MCP(reg) = OR + RS + RR tops, MCP(spin) = OR + RS, MCP(supp) = OR. Uncapped, the sum would be published above the
    cap: under the extended breaker ($2,000) reg 6,198, spin 6,098, supp 6,000; under the legacy $3,500 cap reg 3,598.
    Each MCP is min(sum, cap); the uncapped sum is still `capped=False`; the LMP was already capped
    through the area's price cap and is unchanged."""
    mk, p, dem, tops = _short(day)
    cap = CB.pricing_voll(day, state, process)
    hand = {"reg": sum(tops.values()), "spin": tops["reg_spin"] + tops["operating_reserve"],
            "supp": tops["operating_reserve"]}
    assert max(hand.values()) > cap  # the case is one where the cap binds
    da = runs.graph(mk, "da", day, state=state if process == "da" else CB.NONE).solve(p, dem)
    res = da if process == "da" else runs.graph(mk, "rt", day, state=state).solve(p, dem, prior=da)
    cr = res.result
    for prod, v in hand.items():
        assert cr.mcp(prod, "n1") == pytest.approx(min(v, cap)), prod
        assert cr.mcp(prod, "n1", capped=False) == pytest.approx(v), prod
    assert res.prices()["n1"]["total"] <= CB.pricing_voll(day) + 1e-6


def test_one_pass_chain_caps_its_mcps_too():
    """The same cap on `runs.chain` (one pass), which a caller uses on its own."""
    day = date(2026, 6, 15)
    state = CB.EmergencyState(da_closes_in_shortage=2)
    mk, p, dem, tops = _short(day)
    ch = runs.chain(mk, "da_market", day, state=state)
    assert ch.mcp_caps == {prod.id: 2000.0 for prod in mk.products}
    assert runs.chain(mk, "rt", day).mcp_caps["reg"] == CB.pricing_voll(day)


def test_a_sloped_three_part_offer_with_a_minimum_commits_and_prices_at_its_curve():
    """`SteppedOffers` cuts a sloped offer into $0.10 SCED steps that start at its minimum, which says nothing of what
    the minimum costs, so the clearing core would refuse such an offer under a commitment the MIP chooses (and the
    ELMP relaxation). The transform states the minimum's cost, the curve's own cost to it. Case: g1 three-part, min 50
    MW, curve 10 -> 20 $/MWh linear over 0-100 MW; g2 $100 block; 80 MW of load. By hand: min_energy = integral 0-50 of
    (10 + 0.1 q) dq = 500 + 125 = $625/h; g1 runs 80 MW (cheaper than g2 there), LMP = 10 + 0.1 x 80 = $18 (to the
    $0.10 step, BPM-002 Att. B 5.3)."""
    day = date(2026, 3, 2)
    mk = M.market_on(day)
    curve = Curve(((0.0, 10.0), (100.0, 20.0)), "slope")
    stepped = runs.transforms(day, "da")["pwl_steps"](_fresh(curve, day), None)  # the transform reads no context
    assert stepped.offers["g1"].three_part.min_energy == pytest.approx(625.0)
    assert stepped.offers["g1"].segments and stepped.offers["g1"].curve is None
    res = runs.chain(mk, "da_market", day).solve(_fresh(curve, day))
    assert res.quantities.dispatch["g1"] == pytest.approx(80.0, abs=1e-6)
    assert res.prices()["n1"]["total"] == pytest.approx(18.0, abs=0.1)


def _fresh(curve, day):
    p = Problem()
    p.add_area(AreaSpec("A", price_cap=CB.pricing_voll(day)))
    p.add_node(Node("n1", "A", load=80.0))
    p.add_offer(Offer("g1", "n1", curve, three_part=ThreePart(min_mw=50.0, status="free")))
    p.add_offer(Offer("g2", "n1", Curve(((100.0, 100.0),), "block")))
    return p


def test_an_activated_m2m_row_is_over_relaxed_by_its_violation():
    """BPM-002 r26 Att. B 6.3: a violated row is "relaxed by the violation plus about 1%"
    (params/penalties.csv relaxation.over_relax_fraction 0.01, unit fraction_of_violation); the core took 1% of the
    flow. Case (real time, which relaxes activated M2M rows): g1 $20 at n1, g2 $300 (30 MW) at n2, 150 MW load at
    n2, an M2M flowgate limiting n1's injection to 100 MW, priced at the monitoring RTO's $500. By hand: relieving it
    with g2 costs $280/MW < $500, so g2 runs 30 MW and the other 20 MW are violated: flow 120. Relaxed limit = 120 +
    0.01 x 20 = 120.2 MW (it was 120 + 0.01 x 120 = 121.2), so the pricing run dispatches g1 = 120.2, g2 = 29.8."""
    day = date(2026, 3, 2)
    mk = M.market_on(day)
    p = Problem()
    p.add_area(AreaSpec("A"))
    p.add_node(Node("n1", "A"))
    p.add_node(Node("n2", "A", load=150.0))
    p.add_offer(Offer("g1", "n1", Curve(((300.0, 20.0),), "block")))
    p.add_offer(Offer("g2", "n2", Curve(((30.0, 300.0),), "block")))
    p.add_row(Row("fg1", {"n1": 1.0}, 100.0, lower=-100.0, cls="m2m", kv=345.0))
    assert runs.transforms(day, "rt")["relax_and_resolve"].over_of == "violation"
    ch = Chain.for_pass(mk, "rt", transforms=runs.transforms(day, "rt"), tables=runs.tables_for(),
                        options=runs.options(mk, day, external={schedules.M2M_EXTERNAL: 500.0}))
    res = ch.solve(p)
    assert res.quantities.dispatch == pytest.approx({"g1": 120.0, "g2": 30.0})
    assert res.solutions["rt_sced_pricing"].dispatch["g1"] == pytest.approx(120.2)


def test_a_tcdc_row_with_no_voltage_is_refused_not_priced_at_a_guess():
    """Schedule 28A prices group 1 and 2 rows by voltage tier (`runs._TIERS`): a row with no
    `kv` used to fall through to whichever tier matched first; the core now refuses it. Rows priced the same at every
    voltage (IROL, TLR, RPE, M2M) are tier "*" and need none."""
    day = date(2026, 3, 2)
    mk = M.market_on(day)
    p = Problem()
    p.add_area(AreaSpec("A"))
    p.add_node(Node("n1", "A"))
    p.add_node(Node("n2", "A", load=150.0))
    p.add_offer(Offer("g1", "n1", Curve(((300.0, 20.0),), "block")))
    p.add_row(Row("l", {"n1": 1.0}, 100.0, lower=-100.0, cls="group1"))
    with pytest.raises(ConstraintError, match="kv"):
        runs.chain(mk, "rt", day).solve(p)
    t = runs.penalty_table()
    assert t.lookup("tlr", None) == "tcdc_tlr" and t.lookup("irol", None) == "tcdc_group1_irol"
