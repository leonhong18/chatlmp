"""Runs and run chains (clearing/runs.py): CAISO's two-run design (a relaxed interval priced at the pricing
parameter, not the scheduling penalty), the soft and hard cap regimes, IESO's fixed-binary convention, PJM's
dispatch and pricing penalties, the relaxation strategies as run transforms (SPP, MISO, CAISO), ERCOT's adder run,
and the chain's own rules. Synthetic toys only."""
from __future__ import annotations

import math
from datetime import date, datetime, timezone

import pytest

from chatlmp_markets.clearing import (AreaSpec, Bid, Curve, Node, Offer, PenaltyRule, PenaltyTable, Problem,
                                      Relaxation, Row, SolveOptions, ThreePart)
from chatlmp_markets.clearing.fast_start import Amortization, Eligibility, FastStartPricing, FastStartUnit
from chatlmp_markets.clearing.runs import (AddDemand, Adder, AreaPrices, CapRegime, Chain, ReleaseUnits, RunError,
                                           SetLimits)
from chatlmp_markets.model import PenaltyClass, Run

from fixtures.samples import nyiso_like


def table(id: str, cls: str) -> PenaltyTable:
    return PenaltyTable(id, (PenaltyRule("*", "*", cls),))


def flat(id: str, price: float) -> PenaltyClass:
    return PenaltyClass(id, ((0, price),), "margin_mw")


# CAISO's IFM transmission pair (BPM-MO V107, "Market Parameter Values"): scheduling $5,000, pricing $1,000 under the
# soft cap ($10,000 and $2,000 under the hard cap); the energy balance $4,900 / $1,000 ($9,800 / $2,000).
CLASSES = [flat("sched_5000", 5000.0), flat("sched_10000", 10000.0), flat("price_1000", 1000.0),
           flat("price_2000", 2000.0)]
TABLES = {"sched": table("sched", "sched_5000"), "sched_hard": table("sched_hard", "sched_10000"),
          "price": table("price", "price_1000"), "price_hard": table("price_hard", "price_2000")}


def line_problem(g2_max: float = 20.0, g2_price: float = 50.0, sf: float = 1.0, imp_price: float | None = None):
    """n1: 200 MW at $10; n2: 100 MW of load and g2. The line n1 → n2 carries sf × n2's net withdrawal, limit 50 MW:
    with g2 at 20 MW it is 30 MW short of feasible, so a run must relax it."""
    p = Problem()
    p.add_area("ISO")
    p.add_node(Node("n1", "ISO"))
    p.add_node(Node("n2", "ISO", load=100.0))
    p.add_offer(Offer("g1", "n1", Curve.blocks([(200, 10.0)])))
    p.add_offer(Offer("g2", "n2", Curve.blocks([(g2_max, g2_price)])))
    if imp_price is not None:
        p.add_offer(Offer("imp", "n1", Curve.blocks([(10, imp_price)])))
    p.add_row(Row("line", {"n2": -sf}, 50.0))
    return p


def caiso_chain(pricing_transforms=("retain",), regime=None, **kw) -> Chain:
    runs = [Run("scheduling", "dispatch", (), "regime_s" if regime else "sched", "free", None, set()),
            Run("pricing", "pricing", pricing_transforms, "regime_p" if regime else "price", "fixed", "scheduling",
                {"lmp"})]
    tables = dict(TABLES)
    if regime:
        tables["regime_s"] = CapRegime("sched", "sched_hard", **regime)
        tables["regime_p"] = CapRegime("price", "price_hard", **regime)
    return Chain(runs, transforms={"retain": Relaxation("bounded_slack", delta=1.0, also={"balance"}),
                                   "caps_sched": AreaPrices(cap=4900.0), "caps_price": AreaPrices(cap=1000.0)},
                 tables=tables, options=SolveOptions(classes=CLASSES), **kw)


# ---- CAISO -------------------------------------------------------------------------------------------------------
def test_caiso_relaxed_interval_priced_at_the_pricing_parameter():
    """BPM-MO §6.6.5.4: the scheduling run relaxes the line at its $5,000 penalty; the pricing run keeps that
    relaxation as slack bounded a little beyond it, priced at the $1,000 pricing parameter. A one-run LP with the
    scheduling penalty would price n2 at $5,010; the published price is $1,010."""
    res = caiso_chain().solve(line_problem())
    assert res.ok
    sched, prc = res["scheduling"], res["pricing"]
    assert sched.violation["line"] == pytest.approx(30.0)
    assert sched.mu["line"] == pytest.approx(5000.0) and sched.lmp("n2") == pytest.approx(5010.0)
    assert prc.violation["line"] == pytest.approx(30.0)          # the relaxation kept, not widened
    assert prc.mu["line"] == pytest.approx(1000.0)
    assert prc.relaxed == {"line": "bounded_slack"}
    assert prc.penalty_priced[("constraint", "line")]
    prices = res.prices()
    assert prices["n2"]["lmp"] == pytest.approx(1010.0) and prices["n2"]["congestion"] == pytest.approx(1000.0)
    assert prices["n1"]["lmp"] == pytest.approx(10.0)
    assert res.quantities is sched and res.quantities.dispatch == pytest.approx({"g1": 80.0, "g2": 20.0})


def test_caiso_energy_balance_relaxation_priced_at_the_pricing_parameter():
    """The energy balance: short in the scheduling run at its $4,900 penalty, priced at $1,000 in the pricing run,
    the shortage held at the scheduling run's MW."""
    p = Problem()
    p.add_area(AreaSpec("ISO"))
    p.add_node(Node("n", "ISO", load=100.0))
    p.add_offer(Offer("g1", "n", Curve.blocks([(50, 20.0)])))
    p.add_offer(Offer("g2", "n", Curve.blocks([(30, 900.0)])))
    runs = [Run("scheduling", "dispatch", ("caps_sched",), "sched", "free", None, set()),
            Run("pricing", "pricing", ("caps_price", "retain"), "price", "fixed", "scheduling", {"lmp"})]
    ch = caiso_chain()
    res = Chain(runs, transforms=ch.transforms, tables=ch.tables, options=ch.options).solve(p)
    assert res["scheduling"].shortage["ISO"] == pytest.approx(20.0)
    assert res["scheduling"].lam["ISO"] == pytest.approx(4900.0)
    assert res["pricing"].shortage["ISO"] == pytest.approx(20.0)
    assert res.prices()["n"]["lmp"] == pytest.approx(1000.0)
    assert res["pricing"].info["bounded"] == {("balance", "ISO"): "bounded_slack"}
    assert res["pricing"].penalty_priced[("balance", "ISO")]


def test_caiso_slack_retention_holds_the_scheduling_quantities():
    """Where relaxing the line at the pricing parameter is cheaper than the redispatch the scheduling run chose, an
    unbounded pricing run would relax further and move the quantities; the bounded slack keeps them within `delta`.
    The relaxed line is still priced at the $1,000 parameter (BPM-MO §6.6.5.4, V107 p. 299: "In the event uneconomic
    adjustments are made or constraints are relaxed, the relevant penalty prices are applied"): its range binds, so
    its dual is read with the range lifted (`info["bounded_at_parameter"]`).

    This test once asserted the line priced at the $1,780 redispatch the bound
    holds back, ($900 − $10)/0.5, which was a defect (a relaxed row priced near the scheduling penalty,
    not at the pricing parameter). Its quantity assertions are unchanged."""
    p = line_problem(g2_max=40.0, g2_price=900.0)
    p.rows["line"] = Row("line", {"n2": -0.5}, 25.0)         # 0.5 × (100 − g2) ≤ 25: with g2 at 40, 5 MW over
    kept = caiso_chain().solve(p)
    free = caiso_chain(()).solve(p)
    assert kept["scheduling"].violation["line"] == pytest.approx(5.0)
    assert kept["pricing"].violation["line"] == pytest.approx(6.0)        # 5 + delta
    assert kept["pricing"].dispatch["g2"] == pytest.approx(38.0)
    assert kept["pricing"].mu["line"] == pytest.approx(1000.0)            # the parameter, not the $1,780 redispatch
    assert kept["pricing"].info["bounded_at_parameter"] == [("constraint", "line")]
    assert kept["pricing"].penalty_priced[("constraint", "line")]
    assert free["pricing"].dispatch["g2"] == pytest.approx(0.0)          # relaxed at $1,000 instead of $1,780
    assert free["pricing"].mu["line"] == pytest.approx(1000.0)


def test_caiso_soft_and_hard_cap_regime():
    """T §27.4.3.2–3: the parameters scale to $2,000 when a bid above $1,000 (here an import, the `offers` that switch
    the regime) is in the market; otherwise to $1,000."""
    regime = dict(offers={"imp"})
    soft = caiso_chain(regime=regime).solve(line_problem())
    assert soft.notes["scheduling"]["regime"] == soft.notes["pricing"]["regime"] == "soft"
    assert soft.prices()["n2"]["lmp"] == pytest.approx(1010.0)
    hard = caiso_chain(regime=regime).solve(line_problem(imp_price=1200.0))   # submitted, not needed
    assert hard.notes["scheduling"]["regime"] == hard.notes["pricing"]["regime"] == "hard"
    assert hard["scheduling"].mu["line"] == pytest.approx(10000.0)
    assert hard["pricing"].mu["line"] == pytest.approx(2000.0)
    assert hard.prices()["n2"]["lmp"] == pytest.approx(2010.0)
    # basis="accepted": the pricing run reads what the scheduling run dispatched
    acc = dict(offers={"imp"}, basis="accepted")
    r = caiso_chain(regime=acc).solve(line_problem(imp_price=1200.0))
    assert r.notes["scheduling"]["regime"] == "hard" and r.notes["pricing"]["regime"] == "soft"
    p = line_problem(imp_price=1200.0)
    p.offers["g1"] = Offer("g1", "n1", Curve.blocks([(70, 10.0)]))        # 80 MW at n1 needs the import
    r = caiso_chain(regime=acc).solve(p)
    assert r["scheduling"].dispatch["imp"] == pytest.approx(10.0)
    assert r.notes["pricing"]["regime"] == "hard"
    # the regime also sets the energy pricing parameter of every area
    caps = caiso_chain(regime=dict(offers={"imp"}, area_caps=(1000.0, 2000.0))).solve(p)
    assert caps["pricing"].problem.areas["ISO"].price_cap == 2000.0


def test_cap_regime_reads_the_submitted_bids_not_a_runs_transforms():
    """A pricing run's own transforms (here one raising g2 to $1,500) do not switch the regime."""
    def dear(problem, ctx):
        problem.replace_offer(Offer("g2", "n2", Curve.blocks([(20, 1500.0)])))
        return problem

    ch = caiso_chain(regime=dict(offers={"g2"}))
    runs = [Run("scheduling", "dispatch", (), "regime_s", "free", None, set()),
            Run("pricing", "pricing", ("dear", "retain"), "regime_p", "fixed", "scheduling", {"lmp"})]
    res = Chain(runs, transforms={**ch.transforms, "dear": dear}, tables=ch.tables, options=ch.options).solve(
        line_problem())
    assert res.notes["pricing"]["regime"] == "soft"


# ---- IESO ---------------------------------------------------------------------------------------------------------
def ieso_problem() -> Problem:
    p = Problem()
    p.add_area("ON")
    p.add_node(Node("n", "ON", load=160.0))
    p.add_offer(Offer("hydro", "n", Curve.blocks([(100, 20.0)])))
    p.add_offer(Offer("ngs", "n", Curve.blocks([(100, 30.0)]),
                      three_part=ThreePart(startup=5000.0, no_load=1000.0, min_mw=50.0)))
    return p


def test_ieso_fixed_binary_convention():
    """App. 7.5 §9.3.1: the pricing algorithm uses the scheduling MIP's variables with the commitment binaries fixed
    and start indicators removed, so it is an LP and prices are its duals. The committed unit's start-up and no-load
    do not enter the price: $30 (its incremental offer), not the $90 its LP relaxation would give."""
    runs = [Run("scheduling", "dispatch", (), "sched", "free", None, set()),
            Run("pricing", "pricing", (), "price", "fixed", "scheduling", {"lmp"})]
    ch = Chain(runs, tables={"sched": None, "price": None})
    res = ch.solve(ieso_problem())
    assert res["scheduling"].info["mip_objective"] is not None            # the scheduling run was a MIP
    assert res["scheduling"].commitment == {"ngs": 1}
    assert res.prices()["n"]["lmp"] == pytest.approx(30.0)
    assert res["pricing"].dispatch == pytest.approx(res["scheduling"].dispatch)
    assert not any("MIP" in p for p in res["pricing"].info["passes"])     # the pricing run is an LP
    # the scheduling run's own duals follow the same convention (the MIP dual convention: integers fixed, then the LP)
    assert res["scheduling"].lam["ON"] == pytest.approx(30.0)
    # relaxing the binaries instead (an LP relaxation) amortizes the commitment costs into the price
    relaxed = Chain([Run("lp", "dispatch", (), "sched", "relaxed", None, {"lmp"})], tables={"sched": None})
    r = relaxed.solve(ieso_problem())
    assert r.prices()["n"]["lmp"] == pytest.approx(30.0 + (5000.0 + 1000.0) / 100.0)


def test_ieso_pricing_run_has_its_own_penalty_curves():
    """Each pass's pricing algorithm has its own penalty curves: the scheduling run's $5,000 and the pricing run's
    $1,000 give different shadow prices on the same violation."""
    runs = [Run("scheduling", "dispatch", (), "sched", "free", None, set()),
            Run("pricing", "pricing", (), "price", "fixed", "scheduling", {"lmp"})]
    res = Chain(runs, tables=TABLES, options=SolveOptions(classes=CLASSES)).solve(line_problem())
    assert res["scheduling"].mu["line"] == pytest.approx(5000.0)
    assert res["pricing"].mu["line"] == pytest.approx(1000.0)


# ---- PJM: dispatch and pricing penalties ---------------------------------------------------------------------------
def test_pjm_dispatch_and_pricing_penalty_factors():
    """OA Sch.1 §5.6: $30,000 in the DA dispatch run, $2,000 in the DA pricing run; the constraint's marginal value
    is the pricing run's factor."""
    classes = [flat("da_dispatch", 30000.0), flat("da_pricing", 2000.0)]
    runs = [Run("dispatch", "dispatch", (), "d", "free", None, set()),
            Run("pricing", "pricing", (), "p", "relaxed", "dispatch", {"lmp"})]
    ch = Chain(runs, tables={"d": table("d", "da_dispatch"), "p": table("p", "da_pricing")},
               options=SolveOptions(classes=classes))
    res = ch.solve(line_problem())
    assert res["dispatch"].mu["line"] == pytest.approx(30000.0)
    assert res.prices()["n2"]["lmp"] == pytest.approx(2010.0)


# ---- relaxation strategies as run transforms -----------------------------------------------------------------------
VRL = flat("vrl", 1500.0)


def relax_chain(strategy: Relaxation) -> Chain:
    runs = [Run("dispatch", "dispatch", (), "t", "free", None, set()),
            Run("pricing", "pricing", ("relax",), "t", "fixed", "dispatch", {"lmp"})]
    return Chain(runs, transforms={"relax": strategy}, tables={"t": table("t", "vrl")},
                 options=SolveOptions(classes=[VRL]))


def test_spp_raise_to_flow_in_the_pricing_run():
    """The violated limit is raised to the dispatch run's flow; the row binds there at its $1,500 VRL."""
    res = relax_chain(Relaxation("raise_to_flow")).solve(line_problem())
    assert res["pricing"].relaxed == {"line": "raise_to_flow"}
    assert res["pricing"].mu["line"] == pytest.approx(1500.0)
    assert res.prices()["n2"]["lmp"] == pytest.approx(1510.0)
    assert res["pricing"].penalty_priced[("constraint", "line")]


def test_miso_over_relax_and_re_solve():
    """The violated limit is relaxed by the violation plus about 1% and re-solved, so the price comes from the supply
    the re-solve dispatches and not from the penalty: the re-solve uses the extra 1% (0.8 MW), g2 ($50) is marginal at
    n2, and the row is priced at the redispatch cost, $50 − $10, not at its $1,500 VRL."""
    res = relax_chain(Relaxation("over_relax", over=0.01)).solve(line_problem())
    assert res["pricing"].relaxed == {"line": "over_relax"}
    assert res["pricing"].row_flow["line"] == pytest.approx(80.8)
    assert res["pricing"].mu["line"] == pytest.approx(40.0)
    assert res.prices()["n2"]["lmp"] == pytest.approx(50.0)
    assert not res["pricing"].penalty_priced[("constraint", "line")]


# ---- ERCOT: the adder run ------------------------------------------------------------------------------------------
def ercot_problem() -> Problem:
    p = Problem(hours=5 / 60)
    p.add_area("ERCOT")
    p.add_node(Node("hb", "ERCOT", load=120.0))
    p.add_offer(Offer("g1", "hb", Curve.blocks([(100, 20.0)])))
    # a RUC-committed unit held at its 40 MW low sustained limit
    p.add_offer(Offer("ruc", "hb", Curve.blocks([(100, 25.0)]), min_mw=40.0))
    return p


def ercot_chain(**adder) -> Chain:
    runs = [Run("sced", "dispatch", (), "t", "free", None, {"lmp"}),
            Run("rtrdpa", "adder", ("undo", "lr"), "t", "fixed", "sced", {"rtrdpa"})]
    lr = Bid("lr_back", "hb", Curve(((0, 700.0), (10, 300.0)), side="bid"))  # the $300 → $700 curve, 10 MW
    return Chain(runs, transforms={"undo": ReleaseUnits(("ruc",)), "lr": AddDemand(bids=(lr,))},
                 tables={"t": None}, adders={"rtrdpa": Adder(**adder)} if adder else None)


def test_ercot_reliability_deployment_adder():
    """NP §6.5.7.3.1: the adder run undoes the deployments (the RUC unit's LSL to 0, deployed Load Resource MW put
    back with a $300 → $700 bid) and RTRDPA = max(0, λ_adder − λ_SCED), added to every settlement point price."""
    res = ercot_chain().solve(ercot_problem())
    assert res["sced"].lam["ERCOT"] == pytest.approx(20.0)          # the RUC MW depress the price
    assert res["rtrdpa"].lam["ERCOT"] == pytest.approx(25.0)
    pr = res.prices()["hb"]
    assert pr["lmp"] == pytest.approx(20.0) and pr["rtrdpa"] == pytest.approx(5.0) and pr["total"] == pytest.approx(25.0)
    assert res.quantities is res["sced"]
    assert res.adder("rtrdpa") == {"hb": pytest.approx(5.0)}
    assert res.notes["rtrdpa"]["released"] == ["ruc"]
    out = res.price_output(market="ercot_like", interval_end=datetime(2026, 11, 8, 6, 5, tzinfo=timezone.utc),
                           stamp="test", params_as_of=date(2026, 11, 8))
    assert out.run == "sced" and out.prices["hb"]["total"] == pytest.approx(25.0)
    assert all(isinstance(d.penalty_priced, bool) for d in out.duals)


def test_adder_is_floored():
    """An adder run that prices lower adds nothing (the max(0, ·) of NP §6.5.7.3.1)."""
    p = ercot_problem()
    runs = [Run("sced", "dispatch", (), "t", "free", None, {"lmp"}),
            Run("adder", "adder", ("wide",), "t", "fixed", "sced", {"rtrdpa"})]
    res = Chain(runs, transforms={"wide": SetLimits({"g1": (None, 150.0)})}, tables={"t": None}).solve(p)
    assert res["adder"].lam["ERCOT"] == pytest.approx(20.0)
    assert res.prices()["hb"]["rtrdpa"] == 0.0
    res = Chain(runs, transforms={"wide": SetLimits({"ruc": (0.0, None), "g1": (None, 60.0)})}, tables={"t": None},
                adders={"adder": Adder(basis="lmp", floor=-math.inf)}).solve(p)
    assert res.prices()["hb"]["rtrdpa"] == pytest.approx(5.0)


# ---- the chain's rules ---------------------------------------------------------------------------------------------
def test_chain_orders_by_from_run_and_takes_quantities_from_the_dispatch_run():
    runs = [Run("pricing", "pricing", (), "t", "fixed", "dispatch", {"lmp"}),
            Run("dispatch", "dispatch", (), "t", "free", None, set())]
    ch = Chain(runs, tables={"t": None})
    assert ch.order == ["dispatch", "pricing"]
    assert ch.quantity_run == "dispatch" and ch.price_run() == "pricing"


def test_components_come_from_their_publishing_runs():
    """MW from one run, prices from another, component by component: energy from the dispatch run, congestion from
    the pricing run (a CAISO-shaped toy)."""
    runs = [Run("scheduling", "dispatch", (), "sched", "free", None, {"energy"}),
            Run("pricing", "pricing", ("retain",), "price", "fixed", "scheduling", {"congestion", "loss"})]
    ch = caiso_chain()
    res = Chain(runs, transforms=ch.transforms, tables=ch.tables, options=ch.options).solve(line_problem())
    pr = res.prices()["n2"]
    assert res.publisher("energy") == "scheduling" and res.publisher("congestion") == "pricing"
    assert pr["energy"] == pytest.approx(10.0) and pr["congestion"] == pytest.approx(1000.0)
    assert pr["lmp"] == pytest.approx(1010.0)


def test_chain_refusals():
    d = Run("d", "dispatch", (), "t", "free", None, {"lmp"})
    with pytest.raises(RunError, match="not among the chain's tables"):
        Chain([d])
    with pytest.raises(RunError, match="transform 'x'"):
        Chain([Run("d", "dispatch", ("x",), "t", "free", None, set())], tables={"t": None})
    with pytest.raises(RunError, match="cycle"):
        Chain([Run("a", "dispatch", (), "t", "free", "b", set()), Run("b", "dispatch", (), "t", "free", "a", set())],
              tables={"t": None})
    with pytest.raises(RunError, match="not in the chain"):
        Chain([Run("p", "pricing", (), "t", "fixed", "d", set())], tables={"t": None})
    with pytest.raises(RunError, match="published by"):
        Chain([d, Run("p", "pricing", (), "t", "fixed", "d", {"energy"}),
               Run("q", "pricing", (), "t", "fixed", "d", {"energy"})], tables={"t": None})
    with pytest.raises(RunError, match="more than one relaxation"):
        Chain([Run("d", "dispatch", ("a", "b"), "t", "free", None, set())], tables={"t": None},
              transforms={"a": Relaxation("over_relax"), "b": Relaxation("raise_to_flow")})
    with pytest.raises(RunError, match="no dispatch run"):
        Chain([Run("x", "adder", (), "t", "fixed", None, set())], tables={"t": None})
    with pytest.raises(RunError, match="free"):
        Chain([Run("d", "dispatch", (), "t", "fixed", None, set())], tables={"t": None}).solve(ieso_problem())


def test_failed_source_skips_the_runs_that_take_from_it():
    p = Problem()
    p.add_area("A")
    p.add_node(Node("n", "A", load=500.0))
    p.add_offer(Offer("g", "n", Curve.blocks([(100, 10.0)])))     # infeasible: no shortage price
    runs = [Run("d", "dispatch", (), "t", "free", None, set()), Run("p", "pricing", (), "t", "fixed", "d", {"lmp"})]
    res = Chain(runs, tables={"t": None}).solve(p)
    assert not res.ok and res["p"].status.startswith("not run")
    with pytest.raises(RunError, match="did not solve"):
        res.prices()


def test_chain_for_a_market_pass():
    """A market's pass names its runs (nyiso_like's Pass 5: dispatch, then pricing with a fast-start transform)."""
    m = nyiso_like()
    fs = FastStartPricing((FastStartUnit("ngs", 10, 60),), Eligibility(60, 60), "composite", Amortization("hour"))
    ch = Chain.for_pass(m, "p5", transforms={"fast_start_relax": fs},
                        tables={"pen.dispatch": None, "pen.pricing": None})
    assert ch.order == ["dispatch", "pricing"]
    res = ch.solve(ieso_problem())
    # a composite of $30 + ($5,000 + $1,000)/100 MW at u = 0.6 sets the price; energy, loss and congestion come from
    # the pricing run, which publishes them explicitly
    assert res.publisher("energy") == "pricing"
    assert res.prices()["n"]["lmp"] == pytest.approx(90.0)
    with pytest.raises(RunError, match="no pass"):
        Chain.for_pass(m, "p9", tables={})


def test_the_base_problem_is_not_changed():
    p = ieso_problem()
    before = dict(p.offers)
    fs = FastStartPricing((FastStartUnit("ngs", 10, 60),), Eligibility(60, 60), "composite", Amortization("hour"))
    Chain([Run("d", "dispatch", (), "t", "free", None, set()),
           Run("p", "pricing", ("fs",), "t", "relaxed", "d", {"lmp"})],
          transforms={"fs": fs}, tables={"t": None}).solve(p)
    assert p.offers == before and p.offers["ngs"].three_part.status == "free"
