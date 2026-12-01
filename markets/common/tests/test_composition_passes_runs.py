"""Compositions across clearing modules that none of their own tests cover: a mitigation step (`clearing.mitigation`)
through the pass graph's hook (`clearing.passes`), and the look-ahead's `Chain._prepare` split with passes and run
chains (`clearing.runs`).

A mitigation hook is `lambda ctx: Mitigated(step.run(ctx.problem).offers)` (docs/interfaces.md, "Mitigation steps").

The toy is that of tests/test_mitigation_shapes.py: one node, load L; C 100 at $20, B 50 at $40 (reference $30), A 50 at
$150 (reference $30). Conduct, the lower of 300% ($120) and $100 above reference ($130): B passes, A fails.
- Load 170: A is marginal at $150. At A's reference, C 100, A 50 at $30, B 20 at $40: LMP $40. Impact, the lower of 200%
  of $40 above ($120) and $100 above ($140): $150 fails, so A is mitigated.
- Load 120: as offered C 100, B 20 at $40; at reference A 20 at $30. Impact: $40 is below min(30 + 60, 130) = $90, so A
  keeps its offer and the step changes nothing.
"""
from __future__ import annotations

import pytest

from chatlmp_markets.clearing import (AreaSpec, Chain, ConductImpact, Curve, Demand, Lookahead, Mitigated, Node, Offer,
                                      PassGraph, PenaltyRule, PenaltyTable, Problem, Relaxation, Row, SolveOptions,
                                      ThreePart, Threshold, solve_chain)
from chatlmp_markets.model import Area, Location, Market, Pass, PenaltyClass, Reference, Run

BUS = Reference("bus", bus="n")


def step() -> ConductImpact:
    return ConductImpact({"f": Threshold(pct=3.0, adder=100.0)}, {"f": Threshold(pct=2.0, adder=100.0)},
                         groups={"A": "f", "B": "f"}, references={"A": 30.0, "B": 30.0}, scope="own_node")


def hook(ctx):
    return Mitigated(step().run(ctx.problem).offers)


def supply(three_part: ThreePart | None = None, peaker: bool = False) -> Problem:
    """The supply and network only: a pass adds its `Demand`. `peaker`: D, 30 MW at $200."""
    p = Problem(hours=1.0)
    p.add_area(AreaSpec("sys"))
    p.add_node(Node("n", "sys"))
    p.add_offer(Offer("C", "n", Curve.blocks([(100.0, 20.0)])))
    p.add_offer(Offer("B", "n", Curve.blocks([(50.0, 40.0)])))
    p.add_offer(Offer("A", "n", Curve.blocks([(50.0, 150.0)]), three_part=three_part))
    if peaker:
        p.add_offer(Offer("D", "n", Curve.blocks([(30.0, 200.0)])))
    return p


def two_pass_market(on: str, later: str = "bids") -> Market:
    """Pass 1 and a carry Pass 2 on demand `later`, which sets the prices; `on` holds the mitigation."""
    def run(id, publishes=()):
        return Run(id, "dispatch", (), "t", "free", None, frozenset(publishes))

    return Market("toy", "toy", "UTC", areas=(Area("sys", "east", BUS, BUS, "LBMP"),),
                  locations=(Location("n", "node", "sys"),), runs=(run("r1"), run("r2", {"lmp"})),
                  da_passes=(Pass("p1", "bids", "free", None, ("r1",), "amp" if on == "p1" else None, False),
                             Pass("p2", later, "carry", "p1", ("r2",), "amp" if on == "p2" else None, True)))


def demand(mw: float) -> dict:
    return {"bids": Demand(fixed={"n": mw})}


# ---- a mitigation step through the pass hook ------------------------------------------------------------------------
def test_a_mitigation_step_runs_through_the_pass_hook():
    base = supply()
    res = PassGraph(two_pass_market("p1"), "da", tables={"t": None}, mitigations={"amp": hook}).solve(base, demand(170.0))
    assert res.ok
    assert res["p1"].unmitigated["r1"].lam["sys"] == pytest.approx(150.0, abs=1e-6)  # as offered: A sets the price
    assert res["p1"]["r1"].lam["sys"] == pytest.approx(40.0, abs=1e-6)  # re-solved on the mitigated offer
    assert res["p1"].notes["mitigation"]["offers"] == ["A"] and res["p1"].notes["mitigation"]["carried"]
    assert res["p1"]["r1"].dispatch["A"] == pytest.approx(50.0, abs=1e-6)

    # A later pass clears on the mitigated offer, and the hook's problem was a copy
    assert res["p2"]["r2"].lam["sys"] == pytest.approx(40.0, abs=1e-6)
    assert res.prices()["n"]["lmp"] == pytest.approx(40.0, abs=1e-6)
    assert base.offers["A"].pieces()[0].price == 150.0


def test_the_hook_matches_the_step_run_on_its_own():
    p = supply()
    p.add_fixed("load", "n", -170.0)
    alone = step().run(p)
    res = PassGraph(two_pass_market("p1"), "da", tables={"t": None}, mitigations={"amp": hook}).solve(supply(), demand(170.0))
    assert res["p1"]["r1"].lam["sys"] == pytest.approx(alone.final.lam["sys"], abs=1e-6)
    assert res["p1"]["r1"].dispatch["A"] == pytest.approx(alone.final.dispatch["A"], abs=1e-6)


def test_a_step_that_changes_nothing_leaves_the_prices():
    res = PassGraph(two_pass_market("p1"), "da", tables={"t": None}, mitigations={"amp": hook}).solve(supply(), demand(120.0))
    assert res["p1"].notes["mitigation"]["offers"] == []
    assert res["p1"]["r1"].lam["sys"] == pytest.approx(40.0, abs=1e-6)
    assert res["p2"]["r2"].lam["sys"] == pytest.approx(40.0, abs=1e-6)


def test_a_mitigated_three_part_offer_keeps_the_pass_commitment():
    """The hook on a carry pass. Pass 1 needs A at load 200 (C, B and D make 180). Pass 2, load 170, keeps it on: C 100,
    B 50, A 20 at $150. At reference A is mitigated, LMP $40. Only the carried status keeps A on in the re-solve: free,
    its $10,000 start-up would make D's 20 MW at $200 cheaper."""
    res = PassGraph(two_pass_market("p2", "forecast_avg"), "da", tables={"t": None}, mitigations={"amp": hook}).solve(
        supply(ThreePart(10000.0, 0.0, 10.0), peaker=True),
        {"bids": Demand(fixed={"n": 200.0}), "forecast_avg": Demand(fixed={"n": 170.0})})
    assert res.ok and res["p1"].commitments["A"] == 1
    assert res["p2"].unmitigated["r2"].lam["sys"] == pytest.approx(150.0, abs=1e-6)
    assert res["p2"]["r2"].lam["sys"] == pytest.approx(40.0, abs=1e-6)
    assert res["p2"].commitments["A"] == 1 and res["p2"]["r2"].dispatch["D"] == pytest.approx(0.0, abs=1e-6)


# ---- Chain._prepare with passes and run chains ----------------------------------------------------------------------
def line_problem() -> Problem:
    p = Problem(hours=1.0)
    p.add_area("A")
    p.add_node(Node("n1", "A"))
    p.add_node(Node("n2", "A", load=70.0))
    p.add_offer(Offer("g1", "n1", Curve.blocks([(200.0, 10.0)])))
    p.add_offer(Offer("g2", "n2", Curve.blocks([(5.0, 50.0)])))
    p.add_row(Row("line", {"n2": -1.0}, 50.0))
    return p


def price_problem() -> Problem:
    p = supply()
    p.nodes["n"] = Node("n", "sys", load=170.0)
    return p


def lines(runs, areas) -> Market:
    return Market("toy", "toy", "UTC", areas=areas, locations=(), runs=runs,
                  da_passes=(Pass("p", "bids", "free", None, tuple(r.id for r in runs), None, True),))


def relaxed_case():
    """A CAISO-shaped pair: the scheduling run relaxes the line by 15 MW at its $5,000 penalty (g1 65, g2 5). The pricing
    run prices the relaxed line at its $30 parameter (BPM-MO §6.6.5.4, "the relevant penalty prices are applied"),
    below g2's $40 over g1, so it takes 20 MW of slack and g2 none: LMP at n2 = 10 + 30 = $40. (Held to 15 + 1 MW of
    slack, g2 would stay marginal and n2 price at g2's $50.)"""
    runs = (Run("sched", "dispatch", (), "s", "free", None, frozenset()),
            Run("price", "pricing", ("rel",), "p", "fixed", "sched", frozenset({"lmp"})))
    tables = {"s": PenaltyTable("s", (PenaltyRule("*", "*", "sc"),)), "p": PenaltyTable("p", (PenaltyRule("*", "*", "pc"),))}
    opts = SolveOptions(classes=[PenaltyClass("sc", ((0, 5000.0),), "margin_mw"), PenaltyClass("pc", ((0, 30.0),), "margin_mw")])
    bus = Reference("bus", bus="n1")
    return line_problem(), runs, {"rel": Relaxation("bounded_slack", delta=1.0)}, tables, opts, ("A", bus), "n2", 40.0


def mitigated_case():
    """Both runs clear the rewritten problem: the step is a `Chain` transform, applied to each run's copy of the base."""
    runs = (Run("sched", "dispatch", ("mitigate",), "t", "free", None, frozenset()),
            Run("price", "pricing", ("mitigate",), "t", "fixed", "sched", frozenset({"lmp"})))
    return price_problem(), runs, {"mitigate": step()}, {"t": None}, SolveOptions(), ("sys", BUS), "n", 40.0


@pytest.mark.parametrize("case", [relaxed_case, mitigated_case], ids=["relaxation", "mitigation_transform"])
def test_a_chain_gives_one_answer_by_every_route(case):
    """`Chain.solve`, the same chain as a pass of a `PassGraph`, and `solve_chain` over one interval all go through
    `Chain._prepare`; the transforms and penalty tables it applies must give one result."""
    problem, runs, transforms, tables, options, (area, ref), node, want = case()
    chain = Chain(list(runs), transforms=transforms, tables=tables, options=options)
    direct = chain.solve(problem)

    market = lines(runs, (Area(area, "east", ref, ref, "LBMP"),))
    graph = PassGraph(market, "da", transforms=transforms, tables=tables, options=options).solve(problem, {"bids": Demand()})
    ahead = solve_chain(chain, Lookahead([problem]))

    assert direct.ok and graph.ok and ahead.ok
    a, b, c = direct.prices()[node], graph.prices()[node], ahead.binding.prices()[node]
    assert a["lmp"] == pytest.approx(want, abs=1e-6)
    for k in a:
        assert b[k] == pytest.approx(a[k], abs=1e-6) and c[k] == pytest.approx(a[k], abs=1e-6), k
    for oid, mw in direct.quantities.dispatch.items():
        assert graph.quantities.dispatch[oid] == pytest.approx(mw, abs=1e-6)
        assert ahead.binding.quantities.dispatch[oid] == pytest.approx(mw, abs=1e-6)
    assert direct["price"].info["run"] == ahead["price"].info["run"] == "price"
    assert direct["price"].info["priced_on_source"] and ahead["price"].info["priced_on_source"]


def test_a_mitigation_transform_writes_the_same_notes_by_every_route():
    problem, runs, transforms, tables, options, _, _, _ = mitigated_case()
    chain = Chain(list(runs), transforms=transforms, tables=tables, options=options)
    direct = chain.solve(problem).notes["sched"]["mitigation"]
    ahead = solve_chain(chain, Lookahead([problem])).notes["sched"][0]["mitigation"]
    assert direct["offers_changed"] == ahead["offers_changed"] == ["A"] and direct["tests"] == ahead["tests"]
    assert chain.solve(problem).notes["sched"]["mitigation"] == direct
