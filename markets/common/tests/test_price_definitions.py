"""Regression tests of the price definitions and the op refusals: wrong signs, wrong reference handling, and numbers
produced where a refusal or a failed check belongs."""
from __future__ import annotations

import json
import math
import subprocess
import sys
from dataclasses import replace

import pytest

import conftest as C
import masked_world as W
import schemas
from chatlmp_markets.backcast import check_e0, e0_spec, ieso_clip_resplit
from chatlmp_markets.backcast.e2 import E2Hour, copper_plate
from chatlmp_markets.backcast.masked import MaskedDay, MaskedOffer, SupplyMap
from chatlmp_markets.clearing import (AreaSpec, Chain, ConductImpact, Curve, LinkSpec, Lookahead, Node, Offer, Problem,
                                      Ramp, Row, SolveOptions, State, Threshold)
from chatlmp_markets.clearing.mitigation import MitigationError
from chatlmp_markets.clearing.prices import PriceError, clip_resplit, intertie_split
from chatlmp_markets.clearing.reserves import ReserveRequirement
from chatlmp_markets.clearing.runs import Adder, RunError
from chatlmp_markets.losses import LossError, LossFactors, from_components, rereference
from chatlmp_markets.model import PenaltyClass, Product, Run
from chatlmp_markets.model._frozen import FrozenMap
from test_e2_rung import _hour

NAN = float("nan")


def one_node(load=100.0):
    p = Problem(hours=1.0)
    p.add_area(AreaSpec("A"))
    p.add_node(Node("n", "A", load=load))
    p.add_offer(Offer("g", "n", Curve.blocks([(200.0, 30.0)])))
    return p


@pytest.mark.parametrize("build", [
    lambda: AreaSpec("A", offset=NAN), lambda: AreaSpec("A", price_cap=NAN), lambda: AreaSpec("A", price_floor=NAN),
    lambda: Node("n", "A", load=NAN), lambda: Offer("g", "n", Curve.blocks([(1.0, 1.0)]), max_mw=NAN),
    lambda: LinkSpec("l", "ac_transfer", "A", "B", limit_ab=NAN, limit_ba=1.0), lambda: LinkSpec("l", "ac_transfer", "A", "B", limit_ab=1.0, limit_ba=NAN),
    lambda: Row("r", {"n": NAN}, 5.0), lambda: Row("r", {"n": 1.0}, 5.0, f0=NAN),
    lambda: one_node().add_fixed("x", "n", NAN)],
    ids=["offset", "cap", "floor", "load", "max_mw", "limit_ab", "limit_ba", "coefficient", "f0", "fixed"])
def test_a_nan_is_refused_where_it_is_written(build):
    with pytest.raises(ValueError):
        build()


def test_e2_refuses_an_area_with_no_demand():
    stack = MaskedDay(W.DAY, (1,), (MaskedOffer("A", 1, Curve(((200.0, 50.0),), "block")),))
    base = _hour((), (), areas=("N",))
    hour = E2Hour(base.hour, base.interval_end, base.areas, {}, products=base.products)
    with pytest.raises(ValueError, match="no demand"):
        copper_plate(hour, stack, SupplyMap.of(("N",), None, stack), {("A", 0): True})


def test_an_unmodelled_product_is_missing_not_zero():
    from chatlmp_markets.backcast.e2 import E2Model

    nonspin = Product("nonspin", "up", 10, True, True)
    case = W.masked_case(hours=(2,))
    source = W.MaskedSource(case)
    real = source.hour
    def hour(day, h):
        base = real(day, h)
        return replace(base, products=(*base.products, nonspin),
                       requirements=(*base.requirements, ReserveRequirement("ns", frozenset({"nonspin"}), "min", 100.0)),
                       published_mcp={"nonspin@N": 7.5})

    source.hour = hour
    model = E2Model(source, mcp_keys=("nonspin@N",))
    row = model.run_hours(model.default_variant, model.days()[0], [2])[0]
    assert row["solve_status"] == "Optimal" and math.isnan(row["mcp:nonspin@N"])


def test_a_replay_refuses_a_mitigation_transform():
    step = ConductImpact({"f": Threshold(pct=3.0, adder=100.0)}, {"f": Threshold(pct=2.0, adder=100.0)}, groups={"g": "f"},
                         references={"g": 10.0}, scope="own_node")
    chain = Chain([Run("r", "dispatch", ("m",), "t", "free", None, {"lmp"})], transforms={"m": step}, tables={"t": None})
    assert chain.solve(one_node()).ok
    with pytest.raises(MitigationError, match="replays read published prices|published prices"):
        chain.solve(one_node(), replay=True)


def test_a_component_nobody_publishes_is_not_dropped_from_the_lmp():
    p = Problem(hours=1.0)
    p.add_area(AreaSpec("A"))
    p.add_node(Node("g", "A"))
    p.add_node(Node("l", "A", load=100.0))
    p.add_offer(Offer("cheap", "g", Curve.blocks([(200.0, 20.0)])))
    p.add_offer(Offer("dear", "l", Curve.blocks([(200.0, 60.0)])))
    p.add_row(Row("ghg", {"g": 1.0}, 50.0, kind="aggregate", component="ghg"))
    chain = Chain([Run("r", "dispatch", (), "t", "free", None, {"energy", "loss", "congestion"})], tables={"t": None})
    with pytest.raises(RunError, match="ghg"):
        chain.solve(p).prices()


def test_an_adder_published_under_two_ids_adds_once():
    # 90 MW of load, inside the $10 block (it was 100, exactly filling the block: an exact tie, which the engine prices at
    # the incremental $50, so the run's price no longer stood at the $10 this test's adder is measured from)
    def world():
        p = Problem(hours=1.0)
        p.add_area(AreaSpec("A"))
        p.add_node(Node("n", "A", load=90.0))
        p.add_offer(Offer("g", "n", Curve.blocks([(100.0, 10.0)])))
        p.add_offer(Offer("h", "n", Curve.blocks([(100.0, 50.0)])))
        return p

    from chatlmp_markets.clearing.runs import SetLimits

    runs = [Run("r", "dispatch", (), "t", "free", None, {"lmp"}), Run("a", "adder", ("up",), "t", "fixed", "r", {"x", "y"})]
    res = Chain(runs, transforms={"up": SetLimits({"g": (None, 50.0)})}, tables={"t": None},
                adders={"a": Adder(basis="lmp")}).solve(world())
    pr = res.prices()["n"]
    assert pr["x"] == pr["y"] == pytest.approx(40.0) and pr["total"] == pytest.approx(pr["lmp"] + 40.0)


def test_the_icp_split_refuses_a_lossy_intertie():
    p = Problem(hours=1.0)
    p.add_area(AreaSpec("I"))
    p.add_area(AreaSpec("Z"))
    p.add_node(Node("i", "I", load=10.0))
    p.add_node(Node("z", "Z"))
    p.add_offer(Offer("g", "z", Curve.blocks([(50.0, 20.0)])))
    p.add_link(LinkSpec("l", "radial_intertie", "I", "Z", limit_ab=50.0, limit_ba=50.0, loss_rate=0.05, at_a="i"))
    with pytest.raises(PriceError, match="lossless"):
        intertie_split(p.solve(), "l")


@pytest.mark.parametrize("e,l,c,cap", [(2500.0, -100.0, 0.0, 2000.0), (2500.0, -100.0, 50.0, 2000.0), (2500.0, 100.0, -50.0, 2000.0),
                                       (1500.0, 30.0, 20.0, 2000.0)])
def test_the_two_clip_routines_agree(e, l, c, cap):
    one = clip_resplit({"energy": e, "loss": l, "congestion": c, "lmp": e + l + c}, -100.0, cap)
    (lmp,), (pref,), (loss,), (cong,) = ieso_clip_resplit([e], [l], [c], -100.0, cap)
    assert (one["lmp"], one["energy"], one["loss"], one["congestion"]) == pytest.approx((lmp, pref, loss, cong))
    assert one["energy"] + one["loss"] + one["congestion"] == pytest.approx(one["lmp"])


def test_a_factor_that_could_not_be_read_is_unknown_not_lossless():
    lf = from_components({"a": 1.0, "b": 0.5}, {"a": 0.0, "b": 0.01})
    assert set(lf.missing) == {"a", "b"}  # a zero price, and a ratio of −50
    with pytest.raises(LossError):
        lf.at("a")
    assert LossFactors(FrozenMap({"x": 0.1}))["never_mentioned"] == 0.0  # the documented default still applies


def test_rereference_moves_the_default_too():
    lf = LossFactors(FrozenMap({"a": 0.04}))
    moved = rereference(lf, {"a": 1.0})
    assert moved["a"] == pytest.approx(0.0) and moved["c"] == pytest.approx(1.0 - 1.0 / 0.96)


def test_a_collective_row_reports_its_own_overload():
    pc = PenaltyClass("tsc", ((0, 300.0),), "margin_mw", collective=True)
    p = Problem(hours=1.0)
    p.add_area(AreaSpec("A"))
    p.add_node(Node("g", "A"))
    p.add_node(Node("l", "A", load=100.0))
    p.add_offer(Offer("u", "g", Curve.blocks([(200.0, 10.0)])))
    p.add_row(Row("c1", {"g": 1.0}, 0.0, cls="tsc", facility="F", penalty="tsc"))
    p.add_row(Row("c2", {"g": 0.2}, 50.0, cls="tsc", facility="F", penalty="tsc"))
    s = p.solve(SolveOptions(classes=[pc]))
    assert s.violation["c1"] == pytest.approx(100.0) and s.violation["c2"] == pytest.approx(0.0)
    assert s.penalty_priced[("constraint", "c1")] and not s.penalty_priced[("constraint", "c2")]


def test_a_link_between_a_short_area_and_another_is_flagged():
    p = Problem(hours=1.0)
    p.add_area(AreaSpec("A", price_cap=3000.0))
    p.add_area(AreaSpec("B"))
    p.add_node(Node("a", "A", load=100.0))
    p.add_node(Node("b", "B"))
    p.add_offer(Offer("g", "b", Curve.blocks([(200.0, 20.0)])))
    p.add_link(LinkSpec("l", "ac_transfer", "A", "B", limit_ab=10.0, limit_ba=10.0))
    s = p.solve()
    assert s.penalty_priced[("balance", "A")] and s.penalty_priced[("link", "l")]


def test_a_partial_initial_state_is_refused():
    p = Problem(hours=1.0)
    p.add_area(AreaSpec("A"))
    p.add_node(Node("n", "A", load=50.0))
    p.add_offer(Offer("g", "n", Curve.blocks([(100.0, 10.0)])))
    p.add_offer(Offer("h", "n", Curve.blocks([(100.0, 20.0)])))
    with pytest.raises(ValueError, match="no dispatch for 'h'"):
        Lookahead([p], ramps=[Ramp("g", up=1.0), Ramp("h", up=1.0)], initial=State(dispatch={"g": 5.0})).solve()


# ---- E0 and E1 --------------------------------------------------------------------------------------------------------
def e0_of(case, frame=None, **kw):
    return check_e0(case.market, e0_spec(case.market, case.source), case.frame if frame is None else frame, **kw)


def test_the_unconstrained_check_reads_congestion_when_energy_is_implied():
    case = schemas.nyiso()
    spec = replace(e0_spec(case.market, case.source), location="PTID Name")
    assert spec.implied == "energy"
    frame = case.frame[case.frame["PTID Name"] != "ZONE_J"].copy()
    free = [case.world.intervals[0]]  # stated to be unconstrained: clean congestion there is the only thing that may pass
    col = next(c.column(case.source) for c in case.market.components if c.id == "congestion")
    frame.loc[frame["interval_end"] == free[0], col] = 0.0
    assert not [r for r in check_e0(case.market, spec, frame, unconstrained=free).reasons if r.startswith("unconstrained")]
    frame.loc[frame["interval_end"] == free[0], col] = 37.0
    assert any(r.startswith("unconstrained") and "congestion" in r
               for r in check_e0(case.market, spec, frame, unconstrained=free).reasons)


def test_e0_fails_when_most_rows_cannot_be_scored():
    case = schemas.pjm()
    f = case.frame.copy()
    col = next(c.column(case.source) for c in case.market.components if c.id == "congestion")
    f.loc[f.index[16:], col] = float("nan")
    rep = e0_of(case, f)
    assert not rep.ok and any("could not be scored" in r for r in rep.reasons)


def test_e0_fails_on_a_location_interval_posted_twice():
    import pandas as pd

    case = schemas.pjm()
    rep = e0_of(case, pd.concat([case.frame, case.frame.iloc[:1]], ignore_index=True))
    assert not rep.ok and any("duplicates" in r for r in rep.reasons)


# ---- what the ops do with it -------------------------------------------------------------------------------------------
PROBE = r"""
import json
import numpy as np, pandas as pd
from chatlmp.agent.errors import AgentError
from chatlmp.agent.ops import run_op
import markets_world as W
D = "2026-01-05"
def call(name, **i):
    try:
        return run_op(name, {"market": "fx_full", **i})
    except AgentError as e:
        return {"error": e.code, "message": e.message}
out = {}
real_c, real_p = W.FullData.constraints, W.FullData.prices
def negated(self, day):
    c = real_c(self, day).copy(); c["shadow_price"] *= -1; return c
W.FullData.constraints = negated
out["negated_bc"] = call("markets.backcast", rung="E1")
out["negated_sf"] = call("markets.sf", day=D)
W.FullData.constraints = lambda self, day: real_c(self, day).iloc[0:0]
out["empty_sf"] = call("markets.sf", day=D)
W.FullData.constraints = lambda self, day: pd.concat([real_c(self, day), real_c(self, day).iloc[:1]], ignore_index=True)
out["dup_cons"] = call("markets.constraints", day=D)
def nan_cons(self, day):
    c = real_c(self, day).copy(); c.loc[c.index[0], "shadow_price"] = float("nan"); return c
W.FullData.constraints = nan_cons
out["nan_cons"] = call("markets.constraints", day=D)
W.FullData.constraints = real_c
def spread(self, day, source=None):
    f = real_p(self, day, source).copy()
    col = "system_energy_price"
    if col not in f: col = [c for c in f.columns if "energy" in c.lower()][0]
    f[col] = f[col] + np.where(f.groupby("interval_end").cumcount() == 0, 5.0, 0.0)
    return f
W.FullData.prices = spread
out["spread_bc"] = call("markets.backcast", rung="E0")
out["spread_sf"] = call("markets.sf", day=D)
out["spread_losses"] = call("markets.losses", day=D)
W.FullData.prices = real_p
out["clean_bc"] = call("markets.backcast", rung="E0")
out["clean_losses"] = call("markets.losses", day=D)
out["clean_cons"] = call("markets.constraints", day=D)
out["nothing_scored"] = call("markets.backcast", rung="E2", stored=True)
out["bad_source"] = call("markets.backcast", rung="E0", source="nope")
print(json.dumps(out, default=str))
"""


@pytest.fixture(scope="module")
def ops(tmp_path_factory) -> dict:
    env = C.sandbox_env(CHATLMP_PLUGINS="chatlmp_markets.plugin,fx_mkt_full,fx_mkt_bare",
                        FX_MARKETS_ROOT=str(tmp_path_factory.mktemp("fx-prices")))
    p = subprocess.run([sys.executable, "-c", PROBE], capture_output=True, text=True, env=env, timeout=300, stdin=subprocess.DEVNULL)
    assert p.returncode == 0, p.stderr[-3000:]
    return json.loads(p.stdout.strip().splitlines()[-1])


def test_the_backcast_reports_each_days_failed_checks(ops):
    assert ops["negated_sf"]["ok"] is False
    assert ops["negated_bc"]["ok"] is False and any("shadow" in r for r in ops["negated_bc"]["reasons"])
    assert ops["spread_bc"]["ok"] is False and any("energy" in r for r in ops["spread_bc"]["reasons"])
    assert ops["clean_bc"]["ok"] is True and ops["clean_bc"]["reasons"] == []


def test_sf_and_losses_say_when_e0_rejected_their_prices(ops):
    assert ops["spread_sf"]["ok"] is False and any("E0 failed" in r for r in ops["spread_sf"]["reasons"])
    assert ops["spread_losses"]["ok"] is False and ops["spread_losses"]["reasons"]
    assert ops["clean_losses"]["ok"] is True


def test_no_binding_constraints_with_congestion_in_the_prices_is_a_failure(ops):
    assert ops["empty_sf"]["ok"] is False and any("incomplete" in r for r in ops["empty_sf"]["reasons"])


@pytest.mark.parametrize("case", ["dup_cons", "nan_cons"])
def test_a_constraint_table_that_cannot_be_read_is_refused(ops, case):
    assert ops[case]["error"] == "unavailable"


def test_nothing_scored_is_not_ok(ops):
    assert ops["nothing_scored"]["ok"] is False and "nothing scored in the window" in ops["nothing_scored"]["reasons"]


def test_the_penalty_flag_says_what_it_is_based_on(ops):
    assert ops["clean_cons"]["penalty_flag_basis"] == "price_match" and ops["clean_cons"]["notes"]


def test_the_losses_output_names_the_real_time_reference(ops):
    assert all("real_time" in r for r in ops["clean_losses"]["references"])


def test_the_backcast_takes_a_source_and_refuses_an_unknown_one(ops):
    assert ops["bad_source"]["error"] == "invalid_input" and "no price source" in ops["bad_source"]["message"]



def test_a_requirement_at_an_unfilled_beyond_steps_price_is_flagged():
    """The requirement exactly met and the beyond step unbought (the next offer is dearer than the step): where the dual
    lands on the step's price, the step set it, and the flag says so."""
    from reserve_toys import Toy

    from chatlmp_markets.clearing import DemandCurve

    t = Toy().node("n", load=100).product("SR")
    t.unit("a", "n", 500, 20, reserves={"SR": (150, 2.0)})
    t.unit("b", "n", 500, 30, reserves={"SR": (400, 350.0)})
    t.req("sr", {"SR"}, 150, curve=DemandCurve(((float("inf"), 850.0),), ((190, 300.0),)))
    s = t.solve()
    assert s.procured["sr"] == pytest.approx(150.0)
    assert s.sigma["sr"] == pytest.approx(300.0) and s.penalty_priced[("requirement", "sr")]
