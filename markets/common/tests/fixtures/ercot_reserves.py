"""ERCOT's reserves in the reserve framework's terms, for the M2 parity gate.

The core's `engine/reserves.py` (`ReserveModel`, built by `engine/scopf.build_inputs`) co-optimises ERCOT's five
products against one balance row each (Σ awards − Σ demand steps = 0, dual = the MCPC), with `p + Σ up ≤ Pmax`,
`p − RegDown ≥ Pmin` and `award ≤ capability`. ERCOT is the degenerate case of the framework: one product per
requirement, one system location, and the product's demand curve (`DemandCurve.from_demand` on the core's own
steps, split at the requirement). `add_ercot_reserves` writes the core's model into a `clearing.Problem` built by
`ieee118.to_problem`, entry for entry.
"""
from __future__ import annotations

from chatlmp_markets.clearing import DemandCurve, ReserveOffer, single_product
from chatlmp_markets.model import Product

# direction, response minutes, online, offline (ERCOT's Non-Spin may be offline; the core's model has no offline
# resources, so the flag only widens what could be offered)
PRODUCTS = {
    "REGUP": ("up", 5.0, True, False),
    "REGDN": ("down", 5.0, True, False),
    "RRS": ("up", 10.0, True, False),
    "ECRS": ("up", 10.0, True, False),
    "NSPIN": ("up", 30.0, True, True),
}


def products() -> list[Product]:
    return [Product(k, d, t, on, off) for k, (d, t, on, off) in PRODUCTS.items()]


def core_inputs(case, topo, reserves: str, as_requirement=None):
    """The core's dispatch inputs (units, curves, `ReserveModel`) for the case's own load."""
    from chatlmp.engine.scopf import build_inputs
    from chatlmp.model.case import PD

    return build_inputs(case, topo, case.bus[:, PD].copy(), case.gencost, None, None, 4, reserves, as_requirement)


def add_ercot_reserves(p, inp) -> None:
    """The core's `ReserveModel` (`inp.reserves`, units in `inp.gens` order) added to problem `p`."""
    from chatlmp.engine.reserves import PRODUCTS as CORE

    assert tuple(CORE) == tuple(PRODUCTS), "the core's product list changed"
    r = inp.reserves
    for prod in products():
        p.add_product(prod)
    for k, g in enumerate(inp.gens):
        for qi, q in enumerate(CORE):
            if r.cap[k, qi] > 1e-9:
                p.add_reserve_offer(ReserveOffer(f"g{g}", q, float(r.cap[k, qi]), float(r.offer[k, qi])))
    curves = {q: DemandCurve.from_demand(r.curves.get(q, []), r.requirement[q]) for q in CORE}
    for req in single_product(CORE, r.requirement, curves=curves, location="ERCOT"):
        p.add_requirement(req)
