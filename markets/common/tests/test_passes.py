"""The pass graph's gate: a NYISO-shaped pass toy with commitment carry-over from a forecast pass into the pricing
pass (clearing/passes.py), checked against a brute-force enumeration of each pass's commitments.

The brute force uses no LP. For a pass it enumerates every on/off choice of the units the pass may decide, keeps those
that can serve the load, dispatches each at its minimums and then in merit order, and takes the cheapest. The price
is the marginal cost of one more MW with the commitments fixed (the MIP dual convention: the integers fixed at the
solution, the LP's duals).

The toy, with the numbers in the docstring of `nyiso_toy`, follows NYISO's Pass 1, 2, 4 and 5 (MST 17.1.3): Pass 2
commits for the forecast and Pass 5, on bids, keeps the longer-start unit, so the settled price is lower than Pass 1's.
"""
from __future__ import annotations

import itertools

import pytest

from chatlmp_markets.clearing import (AreaSpec, Bid, Carry, Curve, Demand, Mitigated, Node, Offer, PassGraph, Problem,
                                      RunError, ThreePart)
from chatlmp_markets.model import Area, Location, Market, Pass, Reference, Run

BUS = Reference("bus", bus="n")
# id: (min MW, max MW, $/MWh, start-up $, no-load $/h)
UNITS = {"base": (0, 120, 20.0, 0.0, 0.0), "slow": (40, 60, 30.0, 500.0, 200.0),
         "quick": (20, 50, 40.0, 0.0, 0.0), "gt": (10, 30, 60.0, 0.0, 0.0)}
BID_LOAD, FORECAST = 150.0, 235.0


def brute(load: float, status: dict[str, str]) -> tuple[dict[str, int], float]:
    """The cheapest commitment and its marginal price. `status[unit]`: "free", "on" or "off"."""

    def dispatch(on, mw):
        lo = sum(UNITS[u][0] for u in on)
        if mw < lo - 1e-9 or mw > sum(UNITS[u][1] for u in on) + 1e-9:
            return None
        cost = sum(UNITS[u][0] * UNITS[u][2] + UNITS[u][3] + UNITS[u][4] for u in on)
        left = mw - lo
        for u in sorted(on, key=lambda u: UNITS[u][2]):
            take = min(left, UNITS[u][1] - UNITS[u][0])
            cost += take * UNITS[u][2]
            left -= take
        return cost

    names = sorted(UNITS)
    best, best_on = float("inf"), None
    for bits in itertools.product((0, 1), repeat=len(names)):
        on = [n for n, b in zip(names, bits) if b]
        if any((status[n] == "on" and not b) or (status[n] == "off" and b) for n, b in zip(names, bits)):
            continue
        c = dispatch(on, load)
        if c is not None and c < best - 1e-9:
            best, best_on = c, on
    assert best_on is not None
    price = (dispatch(best_on, load + 0.01) - best) / 0.01
    return {n: int(n in best_on) for n in names}, price


def problem() -> Problem:
    p = Problem()
    p.add_area(AreaSpec("NYCA"))
    p.add_node(Node("n", "NYCA"))
    for u, (lo, hi, price, start, nl) in UNITS.items():
        p.add_offer(Offer(u, "n", Curve.blocks([(hi, price)]), three_part=ThreePart(start, nl, lo)))
    return p


def nyiso_market(**pass5) -> Market:
    """NYISO's passes: 1 (bids, mitigation), 2 (forecast, free: adds commitment), 4 and 5 (fixed), 5 sets prices."""
    def run(id, integers, publishes=()):
        return Run(id, "dispatch", (), "t", integers, None, frozenset(publishes))

    return Market(
        "toy", "toy", "UTC", areas=(Area("NYCA", "east", BUS, BUS, "LBMP"),), locations=(Location("n", "node", "NYCA"),),
        runs=(run("r1", "free"), run("r2", "free"), run("r4", "fixed"), run("r5", "fixed", {"lmp"})),
        da_passes=(Pass("p1", "bids", "free", None, ("r1",), pass5.pop("mitigation", None), False),
                   Pass("p2", "forecast_avg", "carry", "p1", ("r2",), None, False),
                   Pass("p4", "forecast_avg", "carry", "p2", ("r4",), None, False),
                   Pass("p5", "bids", "carry", "p2", ("r5",), None, True)))


def demand():
    return {"bids": Demand(fixed={"n": BID_LOAD}), "forecast_avg": Demand(fixed={"n": FORECAST})}


def graph(**kw) -> PassGraph:
    mitigation = kw.pop("mitigation", None)
    return PassGraph(nyiso_market(mitigation=mitigation), "da", tables={"t": None},
                     carry={"p5": Carry(exclude=frozenset({"gt"}), others="p1")}, **kw)


# ---- the gate -------------------------------------------------------------------------------------------------------
def test_nyiso_pass_toy_carries_the_forecast_commitment_into_the_pricing_pass():
    res = graph().solve(problem(), demand())
    assert res.ok and res.order == ("p1", "p2", "p4", "p5") and res.setter == "p5"

    # Pass 1 clears bids alone: the longer-start unit is not worth its start-up
    want1, price1 = brute(BID_LOAD, dict.fromkeys(UNITS, "free"))
    assert res["p1"].commitments == want1 == {"base": 1, "gt": 0, "quick": 1, "slow": 0}
    assert res["p1"]["r1"].lam["NYCA"] == pytest.approx(price1) == 40.0

    # Pass 2 keeps Pass 1's units and adds what the forecast needs
    after1 = {u: "on" if want1[u] else "free" for u in UNITS}
    want2, price2 = brute(FORECAST, after1)
    assert res["p2"].commitments == want2 == {"base": 1, "gt": 1, "quick": 1, "slow": 1}
    assert res["p2"]["r2"].lam["NYCA"] == pytest.approx(price2) == 40.0
    assert res["p2"].notes["carried"]["mode"] == "floor"

    # Pass 4 redispatches the forecast on Pass 2's commitments
    assert res["p4"].commitments == want2

    # Pass 5 clears bids: the longer-start unit carries, Pass 2's fixed-block unit goes back to Pass 1's "off"
    fixed5 = {u: "on" if want2[u] else "off" for u in UNITS}
    fixed5["gt"] = "on" if want1["gt"] else "off"
    want5, price5 = brute(BID_LOAD, fixed5)
    assert res["p5"].commitments == want5 == {"base": 1, "gt": 0, "quick": 1, "slow": 1}
    assert res.quantities.dispatch["slow"] == pytest.approx(40.0)
    assert res.prices()["n"]["lmp"] == pytest.approx(price5) == 20.0  # the carried unit lowers the settled price
    assert res["p5"].notes["carried"]["mode"] == "fix" and res["p5"].notes["carried"]["excluded"] == ["gt"]


def test_without_the_carry_the_pricing_pass_keeps_pass_1s_price():
    """The counterfactual: Pass 5 on Pass 1's commitments settles at Pass 1's price, so the carry is what moved it."""
    m = nyiso_market()
    only1 = PassGraph(m, "da", tables={"t": None}, carry={"p5": Carry(exclude=frozenset(UNITS), others="p1")})
    res = only1.solve(problem(), demand())
    assert res["p5"].commitments == res["p1"].commitments
    assert res.prices()["n"]["lmp"] == pytest.approx(40.0)


def test_backcast_mode_runs_only_the_price_setting_pass_on_given_commitments():
    full = graph().solve(problem(), demand())
    back = graph().backcast(problem(), demand(), full["p5"].commitments, provenance="inferred")
    assert back.order == ("p5",) and back.mode == "backcast"
    assert back["p5"].notes["carried"] == {"mode": "backcast", "provenance": "inferred"}
    assert back.prices()["n"]["lmp"] == pytest.approx(full.prices()["n"]["lmp"])
    assert back.quantities.dispatch == pytest.approx(full.quantities.dispatch)


def test_backcast_mode_refuses_a_free_unit_with_no_commitment_and_an_unknown_offer():
    g = graph()
    with pytest.raises(RunError, match=r"no commitment: \['slow'\]"):
        g.backcast(problem(), demand(), {"base": 1, "gt": 0, "quick": 1})
    with pytest.raises(RunError, match="not in the problem: \\['ghost'\\]"):
        g.backcast(problem(), demand(), {"base": 1, "gt": 0, "quick": 1, "slow": 1, "ghost": 1})


def test_backcast_keeps_a_problems_own_status_and_notes_a_disagreement():
    p = problem()
    p.offers["gt"] = Offer("gt", "n", Curve.blocks([(30, 60.0)]), three_part=ThreePart(0.0, 0.0, 10, status="off"))
    back = graph().backcast(p, demand(), {"base": 1, "gt": 1, "quick": 1, "slow": 1})
    assert back["p5"].commitments["gt"] == 0 and back["p5"].notes["commitment_conflicts"] == ["gt"]


# ---- carry-over rules -----------------------------------------------------------------------------------------------
def test_a_self_commitment_and_an_outage_stand_whatever_is_carried():
    p = problem()
    o = p.offers["slow"]
    p.offers["slow"] = Offer("slow", "n", o.curve, three_part=ThreePart(500.0, 200.0, 40, status="off"))
    res = graph().solve(p, {**demand(), "forecast_avg": Demand(fixed={"n": 195.0})})  # the rest can still meet it
    assert res["p2"].commitments["slow"] == 0
    assert "slow" not in res["p2"].notes["carried"]["on"]


def test_carry_modes_can_be_stated_and_an_inherited_mode_follows_the_first_run():
    g = PassGraph(nyiso_market(), "da", tables={"t": None}, carry={"p2": Carry("fix"), "p5": Carry("floor")})
    # Pass 2 as "fix" keeps exactly Pass 1's commitments, so the forecast cannot be met
    res = g.solve(problem(), demand())
    assert res["p2"].notes["carried"]["mode"] == "fix"
    assert not res["p2"].ok and res["p4"].status.startswith("not run")


def test_a_failed_pass_stops_what_reads_from_it_and_prices_say_so():
    res = PassGraph(nyiso_market(), "da", tables={"t": None}).solve(
        problem(), {"bids": Demand(fixed={"n": 500.0}), "forecast_avg": Demand(fixed={"n": FORECAST})})
    assert not res.ok and res["p1"].result is not None and res["p2"].result is None
    assert res["p5"].status.startswith("not run")
    with pytest.raises(RunError, match="ended"):
        res.prices()


def test_others_can_take_a_unit_off_or_leave_it_free():
    # Excluding the fixed-block unit and turning it off: it is off even in Pass 5's own forecast
    off = PassGraph(nyiso_market(), "da", tables={"t": None},
                    carry={"p5": Carry(exclude=frozenset({"gt"}), others="off")}).solve(problem(), demand())
    assert off["p5"].commitments["gt"] == 0
    # Excluding it and leaving it free: a pass on fixed integers has no way to commit it, and the chain says so
    free = PassGraph(nyiso_market(), "da", tables={"t": None}, carry={"p5": Carry(exclude=frozenset({"gt"}))})
    with pytest.raises(RunError, match="free"):
        free.solve(problem(), demand())


# ---- across chains -------------------------------------------------------------------------------------------------
def rt_market(rt: Pass, extra_da=()) -> Market:
    runs = (Run("da", "dispatch", (), "t", "free", None, frozenset({"lmp"})),
            Run("rac", "dispatch", (), "t", "free", None, frozenset()),
            Run("rt", "dispatch", (), "t", "free", None, frozenset({"lmp"})))
    return Market(
        "toy", "toy", "UTC", areas=(Area("NYCA", "east", BUS, BUS, "LBMP"),), locations=(Location("n", "node", "NYCA"),),
        runs=runs,
        da_passes=(Pass("da", "bids", "free", None, ("da",), None, True), *extra_da),
        rt_chain=(rt,))


def da_rt_problem() -> Problem:
    p = Problem()
    p.add_area(AreaSpec("NYCA"))
    p.add_node(Node("n", "NYCA"))
    p.add_offer(Offer("cheap", "n", Curve.blocks([(100, 10.0)]), three_part=ThreePart(0.0, 0.0, 0)))
    p.add_offer(Offer("slow", "n", Curve.blocks([(100, 15.0)]), three_part=ThreePart(0.0, 0.0, 30)))
    return p


def test_a_real_time_pass_honours_what_a_day_ahead_pass_committed():
    """DA's large load commits the slow unit; a real-time pass, free to commit, must still keep it on at its minimum."""
    m = rt_market(Pass("rt", "forecast_avg", "free", None, ("rt",), None, True, carry_da=("da",)))
    tables = {"tables": {"t": None}}
    da = PassGraph(m, "da", **tables).solve(da_rt_problem(), {"bids": Demand(fixed={"n": 150.0})})
    assert da["da"].commitments == {"cheap": 1, "slow": 1}
    rt = PassGraph(m, "rt", **tables).solve(da_rt_problem(), {"forecast_avg": Demand(fixed={"n": 50.0})}, prior=da)
    assert rt["rt"].commitments["slow"] == 1 and rt["rt"].notes["carried"]["da"]["on"] == ["cheap", "slow"]
    assert rt.quantities.dispatch["slow"] == pytest.approx(30.0)
    # Without the day-ahead pass, the same real-time pass would not start it
    alone = PassGraph(rt_market(Pass("rt", "forecast_avg", "free", None, ("rt",), None, True)), "rt", **tables)
    assert alone.solve(da_rt_problem(), {"forecast_avg": Demand(fixed={"n": 50.0})})["rt"].commitments["slow"] == 0


def test_a_real_time_pass_carries_from_two_day_ahead_passes():
    """MISO's LAC honours DA and RAC: on in either is on."""
    rac = Pass("rac", "forecast_avg", "free", None, ("rac",), None, False)
    m = rt_market(Pass("rt", "forecast_avg", "free", None, ("rt",), None, True, carry_da=("da", "rac")), (rac,))
    prior = {"da": {"cheap": 1, "slow": 0}, "rac": {"cheap": 0, "slow": 1}}
    rt = PassGraph(m, "rt", tables={"t": None}).solve(da_rt_problem(), {"forecast_avg": Demand(fixed={"n": 50.0})},
                                                      prior=prior)
    assert rt["rt"].commitments == {"cheap": 1, "slow": 1}


def test_a_real_time_pass_that_cannot_find_its_day_ahead_pass_is_refused():
    m = rt_market(Pass("rt", "forecast_avg", "free", None, ("rt",), None, True, carry_da=("da",)))
    with pytest.raises(RunError, match="neither solved before it nor given"):
        PassGraph(m, "rt", tables={"t": None}).solve(da_rt_problem(), {"forecast_avg": Demand(fixed={"n": 50.0})})


# ---- the mitigation hook --------------------------------------------------------------------------------------------
def test_a_mitigation_hook_replaces_offers_for_this_pass_and_the_ones_after():
    seen = {}

    def amp(ctx):
        seen["pass"], seen["lam"] = ctx.pass_.id, ctx.result["r1"].lam["NYCA"]
        o = ctx.problem.offers["quick"]
        return Mitigated({"quick": Offer("quick", "n", Curve.blocks([(50, 25.0)]), three_part=o.three_part)},
                         notes={"test": "conduct and impact"})

    g = graph(mitigation="amp", mitigations={"amp": amp})
    res = g.solve(problem(), demand())
    assert seen == {"pass": "p1", "lam": 40.0}
    assert res["p1"].unmitigated["r1"].lam["NYCA"] == pytest.approx(40.0)
    assert res["p1"]["r1"].lam["NYCA"] == pytest.approx(25.0)  # re-solved on the mitigated offer
    assert res["p1"].notes["mitigation"]["test"] == "conduct and impact"
    assert res["p5"]["r5"].dispatch["quick"] == pytest.approx(20.0)
    # A later pass clears on the mitigated offer: at $25 it fills ahead of the $30 unit in Pass 2's forecast dispatch
    assert res["p2"]["r2"].dispatch["quick"] == pytest.approx(50.0)
    # Back-cast mode runs no mitigation
    seen.clear()
    back = g.backcast(problem(), demand(), {"base": 1, "gt": 0, "quick": 1, "slow": 1})
    assert seen == {} and back["p5"].notes["mitigation"] == "not run"


def test_a_mitigation_that_does_nothing_leaves_the_pass_alone():
    res = graph(mitigation="amp", mitigations={"amp": lambda ctx: None}).solve(problem(), demand())
    assert res["p1"].unmitigated is None and "mitigation" not in res["p1"].notes


def test_a_mitigation_can_carry_without_re_solving_and_its_id_must_match():
    def amp(ctx):
        o = ctx.problem.offers["quick"]
        return Mitigated({"quick": Offer("quick", "n", Curve.blocks([(50, 25.0)]), three_part=o.three_part)},
                         resolve=False)

    res = graph(mitigation="amp", mitigations={"amp": amp}).solve(problem(), demand())
    assert res["p1"].unmitigated is None and res["p1"]["r1"].lam["NYCA"] == pytest.approx(40.0)
    bad = graph(mitigation="amp", mitigations={"amp": lambda ctx: Mitigated(
        {"quick": Offer("slow", "n", Curve.blocks([(50, 25.0)]))})})
    with pytest.raises(RunError, match="under the id"):
        bad.solve(problem(), demand())


# ---- demand and prepare -----------------------------------------------------------------------------------------------
def test_each_pass_clears_its_own_demand_source():
    bid = Bid("load", "n", Curve.blocks([(150, 1000.0)], side="bid"))
    virtual = Offer("virtual", "n", Curve.blocks([(10, 1.0)]))
    d = {"bids": Demand(bids=(bid,), offers=(virtual,)), "forecast_avg": Demand(fixed={"n": 235.0})}
    res = graph().solve(problem(), d)
    assert res["p1"]["r1"].bids["load"] == pytest.approx(150.0) and res["p1"]["r1"].dispatch["virtual"] == 10.0
    assert "virtual" not in res["p2"]["r2"].dispatch
    # the base problem is not touched
    p = problem()
    graph().solve(p, d)
    assert "virtual" not in p.offers and not p.bids and not p.fixed


def test_prepare_adjusts_one_pass():
    seen = []

    def lift(q, ctx):
        seen.append(ctx.pass_.id)
        q.add_fixed("extra", "n", -5.0)

    res = PassGraph(nyiso_market(), "da", tables={"t": None}, carry={"p5": Carry(exclude=frozenset({"gt"}), others="p1")},
                    prepare={"p2": lift}).solve(problem(), demand())
    assert seen == ["p2"]
    assert res["p2"]["r2"].dispatch["quick"] == pytest.approx(50.0)


# ---- refusals -------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("kw, match", [
    ({"carry": {"p9": Carry()}}, "not a pass"),
    ({"carry": {"p1": Carry()}}, "whose commitment is 'free'"),
    ({"prepare": {"p9": lambda q, c: q}}, "not a pass"),
])
def test_the_graph_refuses_names_it_cannot_use(kw, match):
    with pytest.raises(RunError, match=match):
        PassGraph(nyiso_market(), "da", tables={"t": None}, **kw)


def test_the_graph_refuses_a_missing_mitigation_process_demand_or_cycle():
    with pytest.raises(RunError, match="is not among the graph's mitigations"):
        PassGraph(nyiso_market(mitigation="amp"), "da", tables={"t": None})
    with pytest.raises(RunError, match="has no process"):
        PassGraph(nyiso_market(), "rt", tables={"t": None})
    with pytest.raises(RunError, match="pass 'p1'"):  # a run of the pass names a table the graph was not given
        PassGraph(nyiso_market(), "da", tables={})
    with pytest.raises(RunError, match="was not given"):
        graph().solve(problem(), {"bids": demand()["bids"]})
    with pytest.raises(RunError, match="in a cycle"):
        PassGraph(nyiso_market(), "da", tables={"t": None},
                  carry={"p2": Carry(exclude=frozenset({"gt"}), others="p5")})
    with pytest.raises(RunError, match="only="):
        graph().solve(problem(), demand(), only={"p9"})


def test_only_solves_the_passes_asked_and_reads_the_rest_from_prior():
    full = graph().solve(problem(), demand())
    res = graph().solve(problem(), demand(), only={"p5"}, prior=full)
    assert res.order == ("p5",) and res.prices()["n"]["lmp"] == pytest.approx(full.prices()["n"]["lmp"])
    with pytest.raises(RunError, match="was not solved here"):
        graph().solve(problem(), demand(), only={"p1"}).prices()
