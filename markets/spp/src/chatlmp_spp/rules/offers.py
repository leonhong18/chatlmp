"""SPP's offer-curve semantics: up to ten price/quantity pairs, each curve all "slope" or all "block".

Sources: IMP Rev 121 §4.2.2.1(6) (ten monotone pairs; a per-offer slope or block flag; three-part offers with hot,
intermediate and cold start-up); the masked offer files (`Use_Bid_Slope`, columns `MW1..10`, `Price1..10`).

What the shared engine must provide (feature F21): offer segments built from a curve under its own shape rule, and,
for the masked back-cast (F12), supply that has no location, identity or area. This module turns one curve into the
price at a MW and into segments; reading the masked files is the data adapter's (`data/offers.py`).
"""
from __future__ import annotations

from collections.abc import Sequence

from ..tables import Reader


def check_curve(r: Reader, mw: Sequence[float], price: Sequence[float]) -> None:
    n = r.number("clearing.offer.max_pairs")
    if not mw or len(mw) != len(price) or len(mw) > n:
        raise ValueError(f"an SPP offer curve has 1 to {n:g} pairs of equal length")
    if any(b < a for a, b in zip(mw, mw[1:])) or any(b < a for a, b in zip(price, price[1:])):
        raise ValueError("an SPP offer curve is monotone in MW and price")


def price_at(r: Reader, mw: Sequence[float], price: Sequence[float], q: float, *, slope: bool) -> float:
    """The offer price of the MW at `q`. Block: each MW is priced at the upper point of its segment. Slope: linear
    between points (the first point's price below the first MW)."""
    check_curve(r, mw, price)
    if q <= mw[0]:
        return price[0]
    for (m0, p0), (m1, p1) in zip(zip(mw, price), zip(mw[1:], price[1:])):
        if q <= m1:
            if not slope:
                return p1
            return p0 + (p1 - p0) * (q - m0) / (m1 - m0) if m1 > m0 else p1
    raise ValueError(f"{q} MW is beyond the curve's last point ({mw[-1]} MW)")


__all__ = ["check_curve", "price_at"]
