"""SPP's scarcity demand curves: the builders for forward runs and the parser of the posted curves.

Sources: IMP Rev 121 §4.1.5-4.1.5.3 (administrative step curves per BAA and Reserve Zone, in the dispatch and pricing
solutions, DA and RTBM; BAA and zone curves add), §4.1.5(1)(d)-(f) (ramp and Uncertainty Reserve floors), §4.1.5.2
(contingency factors), §4.1.5.3 (Regulation Base Demand Price); AE §8.3.4.2; AE Addendum 1 (the Reg-Up + Spin
VRL).

What the shared engine must provide (feature F4): requirement rows whose shortage variable is priced by a step
curve (`Requirement.curve` names a builder in `BUILDERS`), at BAA and zone level independently. The shared reserve framework calls a builder
with the day's reader and the monthly inputs, and turns the steps into shortage segments.

Implemented: every builder, from the tables. The monthly inputs (the Regulation Base Demand Price per BAA and the
ramp maximum scarcity price) are published on the portal's scarcity-curve pages, so a back-cast reads them and a
forward run passes them in. Not implemented: `parse_posted_curve`, which waits for the portal adapter and its
synthetic fixtures.
"""
from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass

from ..tables import Reader
from . import NotYetSupported


@dataclass(frozen=True)
class StepCurve:
    """A shortage price curve: `steps` are (shortage up to, $/MW), the last one up to infinity. `basis` says what
    the shortage is measured in: "share" (of the RSG requirement above BAACRM), "pct" (of the requirement) or "mw"."""

    id: str
    steps: tuple[tuple[float, float], ...]
    basis: str

    def price(self, shortage: float) -> float:
        for upto, p in self.steps:
            if shortage <= upto:
                return p
        return self.steps[-1][1]


def _steps(edges: tuple[float, ...], prices: list[float]) -> tuple[tuple[float, float], ...]:
    if len(prices) != len(edges) + 1:
        raise ValueError(f"a step curve needs one more price than breakpoints: {len(edges)} edges, {len(prices)} "
                         "prices")
    return tuple(zip((*edges, math.inf), prices))


def contingency(r: Reader, **_) -> StepCurve:
    """Contingency Reserve (Operating Reserve family): factor × (safety-net energy cap + contingency offer cap)."""
    base = r.number("curve.contingency.base_price")
    parts = r.number("caps.energy_offer.safety_net") + r.number("caps.contingency_offer")
    if base != parts:
        raise ValueError(f"spp tables on {r.day}: curve.contingency.base_price {base} is not the safety-net cap plus "
                         f"the contingency offer cap ({parts})")
    factors = r.numbers("curve.contingency.factors")
    return StepCurve("spp.curve.contingency", _steps(r.numbers("curve.contingency.breakpoints_share"),
                                                     [f * base for f in factors]), "share")


def _reg(r: Reader, cid: str, base_price: float) -> StepCurve:
    cap = r.number("curve.reg.price_cap")
    parts = r.number("caps.regup_offer") + r.number("caps.contingency_offer")
    if cap != parts:
        raise ValueError(f"spp tables on {r.day}: curve.reg.price_cap {cap} is not the regulation offer cap plus the "
                         f"contingency offer cap ({parts})")
    r.text("curve.reg.capacity_scarcity_price_rule")  # max(marginal cost, factor × base): the engine's, under scarcity
    prices = [cap if f == "max" else min(float(f) * base_price, cap) for f in r.items("curve.reg.factors")]
    return StepCurve(cid, _steps(r.numbers("curve.reg.breakpoints_pct"), prices), "pct")


def reg_up(r: Reader, *, reg_base_price: float, **_) -> StepCurve:
    """Regulation-Up: factor (1 to 5, then the cap) × the monthly Regulation Base Demand Price, capped."""
    return _reg(r, "spp.curve.reg_up", reg_base_price)


def reg_dn(r: Reader, *, reg_base_price: float, **_) -> StepCurve:
    return _reg(r, "spp.curve.reg_dn", reg_base_price)


def nearest_dollar(x: float) -> float:
    """IMP §4.1.5(1)(d)(iii), (e)(iii) and (f)(ii): a ramp or Uncertainty Reserve curve level is "to the nearest dollar".
    The text does not say how a half dollar rounds; it rounds up here (half away from zero for a negative price)."""
    return float(math.copysign(math.floor(abs(x) + 0.5), x))


def _ramp(r: Reader, cid: str, max_price: float, floor_key: str) -> StepCurve:
    floor = r.number(floor_key)
    prices = [max(nearest_dollar(s * max_price), floor) for s in r.numbers("curve.ramp.step_share")]
    return StepCurve(cid, _steps(r.numbers("curve.ramp.step_pct"), prices), "pct")


def ramp_up(r: Reader, *, ramp_max_price: float, **_) -> StepCurve:
    """Ramp Capability Up: six steps of the monthly maximum scarcity price, each to the nearest dollar, floored."""
    return _ramp(r, "spp.curve.ramp_up", ramp_max_price, "curve.ramp.min_price_up")


def ramp_dn(r: Reader, *, ramp_max_price: float, **_) -> StepCurve:
    return _ramp(r, "spp.curve.ramp_dn", ramp_max_price, "curve.ramp.min_price_dn")


def uncertainty(r: Reader, *, reg_base_price: float, **_) -> StepCurve:
    """Uncertainty Reserve: five steps × the Regulation Base Demand Price, each to the nearest dollar, floored."""
    floor = r.number("curve.uncertainty.min_price")
    prices = [max(nearest_dollar(f * reg_base_price), floor) for f in r.numbers("curve.uncertainty.step_factor")]
    return StepCurve("spp.curve.uncertainty", _steps(r.numbers("curve.uncertainty.step_pct"), prices), "pct")


def regup_spin(r: Reader, **_) -> StepCurve:
    """The Regulation-Up + Spinning family is priced at its VRL (AE Addendum 1), one flat step."""
    return StepCurve("spp.curve.regup_spin", ((math.inf, r.number("penalty.vrl.regup_spin")),), "mw")


BUILDERS: dict[str, Callable[..., StepCurve]] = {
    "spp.curve.contingency": contingency,
    "spp.curve.regup_spin": regup_spin,
    "spp.curve.reg_up": reg_up,
    "spp.curve.reg_dn": reg_dn,
    "spp.curve.ramp_up": ramp_up,
    "spp.curve.ramp_dn": ramp_dn,
    "spp.curve.uncertainty": uncertainty,
}


def parse_posted_curve(path):
    """Read one posted scarcity-curve file (portal pages `or`, `regup`, `regdn`, `ramp`, `uncup`)."""
    raise NotYetSupported("demand_curves.parse_posted_curve",
                          "the portal adapter and synthetic fixtures in the exact file format")


__all__ = ["BUILDERS", "StepCurve", "contingency", "nearest_dollar", "parse_posted_curve", "ramp_dn", "ramp_up", "reg_dn",
           "reg_up", "regup_spin", "uncertainty"]
