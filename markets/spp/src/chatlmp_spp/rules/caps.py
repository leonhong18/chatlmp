"""SPP's offer caps and floors.

Sources: IMP Rev 121 §8.2.5 and §8.2.2.3(12) (Safety-Net Energy Offer Cap $1,000; cost-verified offers up to
$2,000 in clearing; floors), §4.2.2.6 and §4.2.3.2 (virtual and interchange caps); Tariff Attachment AE §4.1.1.

What the shared engine must provide (feature F21): offer curves clamped to the caps and floors in force on the
operating day before they enter the problem. Nothing else: this module is complete on the frozen interfaces.
"""
from __future__ import annotations

from ..tables import Reader

# product -> (cap key, floor key)
OFFER_LIMITS: dict[str, tuple[str, str | None]] = {
    "energy": ("caps.energy_offer.safety_net", "caps.energy_offer.floor"),
    "energy_verified": ("caps.energy_offer.verified_clearing_max", "caps.energy_offer.floor"),
    "virtual": ("caps.virtual_offer", None),
    "interchange": ("caps.interchange_offer", None),
    "regup": ("caps.regup_offer", "caps.regup_floor"),
    "regdn": ("caps.regdn_offer", "caps.regdn_floor"),
    "spin": ("caps.contingency_offer", "caps.contingency_floor"),
    "supp": ("caps.contingency_offer", "caps.contingency_floor"),
    "uncertainty": ("caps.uncertainty_offer", "caps.uncertainty_floor"),
}


def limits(r: Reader, product: str) -> tuple[float, float | None]:
    """(cap, floor or None) of an offer for `product` on the day."""
    cap, floor = OFFER_LIMITS[product]
    return r.number(cap), (r.number(floor) if floor else None)


def clamp(r: Reader, product: str, price: float) -> float:
    cap, floor = limits(r, product)
    price = min(price, cap)
    return price if floor is None else max(price, floor)


__all__ = ["OFFER_LIMITS", "clamp", "limits"]
