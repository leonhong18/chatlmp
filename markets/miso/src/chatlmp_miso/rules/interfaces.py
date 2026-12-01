"""External interfaces: the external-generator interface rule, Manitoba's capacity weights, proxy BAs, and the PJM
common interface (BPM-002 r26 section 5.1.5, eq. 5-16; Potomac Economics 2025 State of the Market report).

The BPM default: an External Interface's price is the simple average of the LMPs at the external BA's non-nuclear
generator EPNodes in MISO's network model. Manitoba Hydro's interface is weighted by capacity, the External
Asynchronous Resource node included. A BA MISO does not model borrows an electrically close BA's price. At PJM, MISO
instead prices a common interface of ten generator locations near the seam (five in each RTO), each weighted equally
(the 0.1 weights are an assumption, low confidence).

Implemented: the rule that prices an interface of a given kind (`rule_for`), the interface price from member prices
(`interface_price`), and the PJM common-interface weights (`pjm_common_weights`), checked to sum to one. Which
Interface CPNode is which kind is not in this package: it comes with the node registry a person supplies.

The shared engine must provide (not here): external buses in the reconstructed network, so the member prices exist;
and the node registry must supply the members (`registry:interface_generators`, `registry:mheb_capacity_weights`,
`registry:pjm_common_interface`). MISO's own PJM common-interface definition is an open item; never request the network
model behind any of these.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date
from typing import Literal

from ..tables import value

KEYS = ("interface.price_rule", "interface.mheb_rule", "interface.non_modeled_ba_rule", "interface.pjm.definition",
        "interface.pjm.common_interface_weight_each")
Kind = Literal["external", "mheb", "pjm_common"]


def rule_for(kind: Kind, day: date) -> str:
    """The pricing rule of an Interface CPNode of `kind` on `day`, as the tables name it: `pjm_common` (MISO's price
    at PJM), `mheb` (Manitoba Hydro, capacity-weighted) or `external` (every other external BA)."""
    if kind == "pjm_common":
        return value("interface.pjm.definition", day)
    if kind == "mheb":
        return value("interface.mheb_rule", day)
    if kind == "external":
        return value("interface.price_rule", day)
    raise ValueError(f"no interface kind {kind!r} (external, mheb or pjm_common)")


def pjm_common_weights(day: date) -> tuple[float, ...]:
    """The PJM common interface's member weights (equal; they must sum to one)."""
    w = float(value("interface.pjm.common_interface_weight_each", day))
    n = round(1.0 / w)
    if abs(n * w - 1.0) > 1e-9:
        raise ValueError(f"interface.pjm.common_interface_weight_each {w} does not divide one")
    return (w,) * n


def interface_price(member_prices: Sequence[float], weights: Sequence[float] | None = None) -> float:
    """An interface price from its members: the simple average, or the given weights (MHEB's capacities, the PJM
    common interface's equal weights)."""
    if not member_prices:
        raise ValueError("an interface needs at least one member price")
    if weights is None:
        return sum(member_prices) / len(member_prices)
    if len(weights) != len(member_prices) or sum(weights) <= 0:
        raise ValueError("weights must match the members and sum to a positive number")
    return sum(p * w for p, w in zip(member_prices, weights)) / sum(weights)


def capacity_weights(capacity_mw: Mapping[str, float]) -> dict[str, float]:
    """MHEB's weights from member capacities."""
    total = sum(capacity_mw.values())
    if total <= 0:
        raise ValueError("capacity weights need positive total capacity")
    return {k: v / total for k, v in capacity_mw.items()}
