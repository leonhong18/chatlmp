"""Inputs the clearing core once cleared wrongly instead of refusing: pre-cut offer segments (out of order, or not
finite), bid quantities, a reserve minimum over no node. Each test failed on the code before the fix."""
from __future__ import annotations

import math

import pytest

from chatlmp_markets.clearing import Bid, Curve, Node, Offer, Problem
from chatlmp_markets.clearing.curves import CurveError, Segment
from chatlmp_markets.clearing.problem import ClearingError
from chatlmp_markets.clearing.reserves import (DemandCurve, ReserveError, ReserveOffer, ReserveRequirement,
                                               requirements_from_market)
from chatlmp_markets.model.records import Product


def block(w: float, p: float, side: str = "offer") -> Curve:
    return Curve(((0.0, p), (float(w), p)), "block", side)


# ---- pieces and bids are checked -------------------------------------------------------------------------------------
def test_pre_cut_segments_whose_prices_fall_are_refused():
    """Segments 50 MW at $40 then 50 MW at $20 with 30 MW of load: an LP fills the $20 piece first (base: λ = 20, the
    first 30 MW of the offer being priced at $40)."""
    p = Problem()
    p.add_area("A")
    p.add_node(Node("n", "A", load=30.0))
    with pytest.raises(CurveError, match="falls"):
        p.add_offer(Offer("g", "n", segments=(Segment(50.0, 40.0), Segment(50.0, 20.0))))
    p.add_offer(Offer("ok", "n", segments=(Segment(50.0, 20.0), Segment(50.0, 40.0))))
    assert p.solve().lam["A"] == pytest.approx(20.0)


@pytest.mark.parametrize("seg", [lambda: Segment(100.0, math.nan), lambda: Segment(math.inf, 20.0),
                                 lambda: Segment(-5.0, 20.0), lambda: Segment(10.0, 20.0, math.nan),
                                 lambda: Segment(10.0, 20.0, 0.0, "maybe")])
def test_a_segment_that_is_not_a_finite_piece_is_refused(seg):
    """Segment(100, NaN) solved as Optimal with λ = −0 (base)."""
    with pytest.raises(CurveError):
        seg()


@pytest.mark.parametrize("kw,what", [({"min_mw": math.nan}, "min_mw"), ({"max_mw": math.inf}, "max_mw"),
                                     ({"max_mw": 10.0, "min_mw": 30.0}, "below")])
def test_bid_quantities_are_checked_as_an_offers_are(kw, what):
    """A NaN bid minimum ended Unbounded; a maximum of 10 below a minimum of 30 cleared 30 MW (base)."""
    with pytest.raises(ClearingError, match=what):
        Bid("b", "n", block(50, 100.0, "bid"), **kw)


# ---- a requirement over no node ------------------------------------------------------------------------------------
def test_a_minimum_over_no_node_is_refused():
    """A 30 MW zonal minimum whose location resolves to no node can only clear short: it produced a 30 MW shortage
    priced at its $300 curve, with nothing able to meet it (base)."""
    p = Problem()
    p.add_area("A")
    p.add_node(Node("n", "A", load=50.0))
    p.add_offer(Offer("g", "n", Curve.blocks([(200, 20.0)])))
    p.add_product(Product("spin", "up", 10, True, False))
    p.add_reserve_offer(ReserveOffer("g", "spin", 100.0, 1.0))
    with pytest.raises(ReserveError, match="no node"):
        p.add_requirement(ReserveRequirement("zonal", frozenset({"spin"}), "min", 30.0, DemandCurve(((30.0, 300.0),)),
                                             nodes=frozenset(), location="unresolved"))
    # a maximum, or a minimum of 0, over no node binds nothing and stays accepted
    p.add_requirement(ReserveRequirement("cap", frozenset({"spin"}), "max", 30.0, nodes=frozenset()))
    p.add_requirement(ReserveRequirement("zero", frozenset({"spin"}), "min", 0.0, nodes=frozenset()))
    assert p.solve().ok


def test_a_market_requirement_over_an_empty_set_is_refused_naming_the_set():
    """The path a market package takes: `requirements_from_market` builds the record (an empty set is data, which it
    keeps), and the problem refuses it where it would clear, naming the location set."""
    from types import SimpleNamespace as NS

    class T:
        def at_interval(self, key, interval_end, base):
            return NS(value=30.0)

    market = NS(requirements=[NS(id="zonal", kind="zonal", locations="Z", quantity="q", products=frozenset({"spin"}),
                                 sense="min", curve=None)], location_sets=[])
    reqs, _ = requirements_from_market(market, T(), None, "b", {"Z": frozenset()})
    p = Problem()
    p.add_area("A")
    p.add_node(Node("n", "A"))
    p.add_product(Product("spin", "up", 10, True, False))
    with pytest.raises(ReserveError, match="'Z'.*no node"):
        p.add_requirement(reqs[0])
