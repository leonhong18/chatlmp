"""Ancillary services for the network dispatch: ERCOT's five products, who can carry them, and what is bought.

A case file carries no AS offers, so `ReserveModel.studio(...)` builds documented studio defaults:

- **Capability** per unit and product, as a share of Pmax by fuel (`CAPABILITY`): about the MW a unit of that type
  can ramp within the product's deployment time (Reg 5 min, RRS 10 min, ECRS 10 min, Non-Spin 30 min). Wind, solar,
  nuclear and DC ties carry none; storage carries its full rating.
- **Offers**: `a + b · marginal cost at the unit's minimum` per MW (`OFFER`), so that a unit's AS offer tracks its
  energy cost and the clearing is not degenerate between identical units.
- **Requirements**: `PLAN_2026`, a summary computed from ERCOT's posted Ancillary Service Plan (NP4-33): the median
  hourly quantity of each product over 2026, scaled by the case's load over 50 GW when the case is smaller than ERCOT.
  The core ships these five summary values as defaults and reads no ERCOT file. They are redistributed as an analysis
  of the raw data on ERCOT's public website under ERCOT's Terms of Use, item 5 (the package's NOTICE); ERCOT does not
  guarantee the accuracy of any such compilations, charts, or analyses.
- **Demand**: `fixed` buys the requirement (a shortfall is priced at the ASDC's top price); `asdc` buys against
  ERCOT's AS demand curves, rebuilt from the requirement by Nodal Protocols 4.4.12 (`asdc.rebuild`; its points were
  compared with ERCOT's posted demand curves, NP4-212, when it was written). Each 1 MW piece of a curve is a step at
  its midpoint price, so the LP keeps exact duals (the MCPCs).

The dispatch couples them to energy: `p + Σ up-AS ≤ Pmax` and `p − RegDown ≥ Pmin` per unit, `r ≤ capability`.
Reserves are not deliverability-tested across the network (ERCOT's DAM does not either, beyond AS zones).
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

PRODUCTS = ("REGUP", "REGDN", "RRS", "ECRS", "NSPIN")
UP = ("REGUP", "RRS", "ECRS", "NSPIN")

# Median hourly AS Plan quantity in 2026 (MW): a summary computed from ERCOT's posted Ancillary Service Plan (NP4-33),
# shipped as the default requirement; nothing else of the plan is in the core.
PLAN_2026 = {"REGUP": 442.5, "REGDN": 423.5, "RRS": 2702.0, "ECRS": 1624.0, "NSPIN": 3077.0}
REFERENCE_LOAD = 50_000.0  # MW: cases below this get the plan scaled by their load

# Share of Pmax a unit can carry per product (REGUP, REGDN, RRS, ECRS, NSPIN), by fuel.
CAPABILITY = {
    "gas": (0.05, 0.05, 0.10, 0.20, 0.40),
    "oil": (0.05, 0.05, 0.10, 0.20, 0.40),
    "coal": (0.02, 0.02, 0.05, 0.10, 0.20),
    "biomass": (0.02, 0.02, 0.05, 0.10, 0.20),
    "hydro": (0.20, 0.20, 0.50, 0.50, 1.00),
    "storage": (1.00, 1.00, 1.00, 1.00, 1.00),
    "other": (0.03, 0.03, 0.08, 0.15, 0.30),
    "unknown": (0.03, 0.03, 0.08, 0.15, 0.30),
}
# AS offer = a + b · (marginal energy cost at Pmin), $/MW per hour
OFFER = {"REGUP": (2.0, 0.10), "REGDN": (1.0, 0.05), "RRS": (1.5, 0.08), "ECRS": (1.0, 0.06), "NSPIN": (0.5, 0.04)}


@dataclass
class ReserveModel:
    """Everything the dispatch needs to co-optimise AS. Arrays are (ng, 5) in PRODUCTS order."""

    cap: np.ndarray  # MW a unit may carry per product
    offer: np.ndarray  # $/MW per product
    requirement: dict  # product -> MW
    demand: str  # "fixed" | "asdc"
    curves: dict  # product -> [(MW, $/MW)] demand steps (asdc); fixed: [(requirement, top price)]
    scale: float  # requirement scale applied to the 2026 plan (1 for ERCOT-sized cases)

    @classmethod
    def studio(cls, fuels: list[str], pmax: np.ndarray, c1: np.ndarray, c2: np.ndarray, lo: np.ndarray,
               load_mw: float, demand: str = "fixed", requirement: dict | None = None) -> "ReserveModel":
        ng = len(pmax)
        cap = np.zeros((ng, len(PRODUCTS)))
        for g in range(ng):
            share = CAPABILITY.get(fuels[g] if g < len(fuels) else "unknown")
            if share is not None:
                cap[g] = np.asarray(share) * max(float(pmax[g]), 0.0)
        mc = c1 + 2.0 * c2 * lo
        offer = np.stack([OFFER[p][0] + OFFER[p][1] * np.maximum(mc, 0.0) for p in PRODUCTS], axis=1)
        scale = min(1.0, load_mw / REFERENCE_LOAD)
        req = {p: PLAN_2026[p] * scale for p in PRODUCTS}
        if requirement:
            req |= {p.upper(): float(v) for p, v in requirement.items() if p.upper() in PRODUCTS}
        return cls(cap, offer, req, demand, demand_steps(req, demand, scale), scale)


def demand_steps(req: dict, demand: str, scale: float = 1.0) -> dict:
    """Demand per product as (MW, $/MW) steps, highest price first."""
    from .asdc import AORDC, MAX_PRICE_ADDER, rebuild

    voll = 5000.0
    if demand == "fixed":
        return {p: [(float(req[p]), voll + MAX_PRICE_ADDER.get(p, 0.0))] for p in PRODUCTS if req[p] > 0}
    if demand != "asdc":
        raise ValueError(f"unknown AS demand {demand!r} (fixed | asdc)")
    assert voll in AORDC
    s = scale if scale > 0 else 1.0
    pts = rebuild({p: req[p] / s for p in PRODUCTS}, voll)
    out = {}
    for p, (Q, P) in pts.items():
        steps = []
        for k in range(len(Q) - 1):
            w = (Q[k + 1] - Q[k]) * s
            if w > 1e-9:
                steps.append((float(w), float(0.5 * (P[k] + P[k + 1]))))
        out[p] = steps
    return out


__all__ = ["PRODUCTS", "UP", "ReserveModel", "demand_steps", "PLAN_2026", "CAPABILITY", "OFFER"]
