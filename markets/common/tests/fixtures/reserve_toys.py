"""Small reserve cases for the M2 gates: a builder for one-area problems with block offers, and the finite-difference
check of a reserve price (the objective saved by one free MW of a product at a node).

Every toy uses single-price blocks, so the LP is exact and a 1 MW probe stays inside one basis: the change in the
objective is the price, to solver precision. The structures follow each market's published shape (product sets and
location sets), with small made-up quantities and prices.
"""
from __future__ import annotations

import math

from chatlmp_markets.clearing import (AreaSpec, Curve, DemandCurve, Node, Offer, Problem, ReserveOffer,
                                      ReserveRequirement, SolveOptions, ThreePart)
from chatlmp_markets.model import Product

PROBE_PRICE = 1e6  # $/MWh: the probe's energy block is never dispatched
PROBE_PAY = 1e4    # $/MW: the probe's reserve is paid to be taken, so it is awarded even where the price is negative


class Toy:
    """A one-area (or several-area) problem built step by step; `build()` returns a fresh `Problem` each time, so
    a probe can be added to a copy."""

    def __init__(self, area: str = "A"):
        self.area = area
        self.areas = [area]
        self.nodes: list[tuple[str, str, float]] = []
        self.units: list[dict] = []
        self.products: list[Product] = []
        self.reqs: list[ReserveRequirement] = []
        self.extra: list = []  # callables p -> None, run after everything else

    def node(self, id: str, load: float = 0.0, area: str | None = None) -> Toy:
        self.nodes.append((id, area or self.area, load))
        return self

    def product(self, id, direction="up", minutes=10.0, online=True, offline=False, **kw) -> Toy:
        self.products.append(Product(id, direction, minutes, online, offline, **kw))
        return self

    def unit(self, id: str, node: str, mw: float, price: float, *, status: str | None = None, min_mw: float = 0.0,
             reserves: dict | None = None) -> Toy:
        """`reserves`: product -> (online MW, $/MW) or (online MW, $/MW, offline MW)."""
        self.units.append(dict(id=id, node=node, mw=mw, price=price, status=status, min_mw=min_mw,
                               reserves=reserves or {}))
        return self

    def req(self, id, products, quantity, price=None, *, nodes=None, sense="min", curve=None, **kw) -> Toy:
        if curve is None and price is not None:
            curve = DemandCurve(((math.inf, price),))
        self.reqs.append(ReserveRequirement(id, frozenset(products), sense, quantity, curve,
                                            nodes=None if nodes is None else frozenset(nodes), **kw))
        return self

    def build(self) -> Problem:
        p = Problem()
        for a in self.areas:
            p.add_area(AreaSpec(a))
        for n, a, load in self.nodes:
            p.add_node(Node(n, a, load=load))
        for pr in self.products:
            p.add_product(pr)
        for u in self.units:
            tp = None if u["status"] is None else ThreePart(min_mw=u["min_mw"], status=u["status"])
            p.add_offer(Offer(u["id"], u["node"], Curve.blocks([(u["mw"] - u["min_mw"], u["price"])],
                                                                start=u["min_mw"]) if tp is not None else
                              Curve.blocks([(u["mw"], u["price"])]), three_part=tp))
            for pid, v in u["reserves"].items():
                p.add_reserve_offer(ReserveOffer(u["id"], pid, v[0], v[1], offline_mw=v[2] if len(v) > 2 else 0.0))
        for r in self.reqs:
            p.add_requirement(r)
        for f in self.extra:
            f(p)
        return p

    def solve(self, p: Problem | None = None, **kw):
        s = (p or self.build()).solve(SolveOptions(**kw))
        assert s.ok, s.status
        return s


def probe_value(toy: Toy, product: str, node: str, eps: float = 1.0, *, offline: bool = False) -> float:
    """The objective saved by `eps` MW of `product` at `node` (an up product) taken for free, per MW: the product's
    marginal value there, measured without reading any dual. The probe offers at −PROBE_PAY, so it is always
    awarded (a binding maximum gives a negative value, which an optional free MW would hide), and the pay is taken
    back out."""
    base = toy.solve().objective
    p = toy.build()
    if offline:
        p.add_offer(Offer("probe", node, Curve.blocks([(eps, PROBE_PRICE)], start=0.0),
                          three_part=ThreePart(status="off")))
        p.add_reserve_offer(ReserveOffer("probe", product, 0.0, -PROBE_PAY, offline_mw=eps))
    else:
        p.add_offer(Offer("probe", node, Curve.blocks([(eps, PROBE_PRICE)])))
        p.add_reserve_offer(ReserveOffer("probe", product, eps, -PROBE_PAY))
    s = toy.solve(p)
    assert s.dispatch["probe"] < 1e-9, "the probe's energy was dispatched"
    assert abs(s.reserve[("probe", product)] - eps) < 1e-9, "the probe's reserve was not all taken"
    return (base - s.objective) / eps - PROBE_PAY
