"""Imbalance reserves (IRU, IRD) and reliability capacity (RCU, RCD), with scenario rows.

**Sources.** Tariff 31.3.1.6 (IR procurement: per-EDAM-BAA requirements, procurement curve capped at
`ir.procurement_curve.upper_bound`), 31.3.1.6.3 and BPM-MO 6.6.8 (deliverability: two deployment-scenario copies of
the network, IR awards × `ir.deployment_factor`), 31.3.1.5.4 (IR bids limited to 30-minute ramp), 31.5 (RUC procures
RCU and RCD against the CAISO Forecast of BAA Demand), App. A (RCU and RCD definitions), App. C B and C (price parts:
`component.ir.price_parts`, `component.rc.price_parts`). Keys: `ir.*`, `rc.*`, `reserves.ir.*`, `reserves.rc.*`,
`losses.ir.mcl_component`, `losses.rc.mcl_component` (each requirement point's id comes from the published file).

**What the shared engine must provide:** scenario rows, `SF_k·(inj + δ_s·r_up) ≤ Lim_k`, one network copy per
deployment direction with its own per-BAA balance whose dual is the marginal IR cost; requirement rows
per EDAM BAA with the IR procurement curve; and RUC as a second SCUC (the shared runs) whose RC requirement is
`rc_requirement`. The Market's `<iru|ird>.deployment` requirements (kind "scenario") name the factor key.

**Implemented here:** the deployment factor and curve cap on a day, and the RC requirement from a forecast and the
IFM's physical supply.
"""
from __future__ import annotations

from datetime import date

from . import NeedsEngine, reader


def deployment_factor(day: date) -> float:
    """The share of IR awards deployed in the deliverability scenarios (`ir.deployment_factor`)."""
    return reader(day).number("ir.deployment_factor")


def procurement_cap(day: date) -> float:
    """The upper bound of the IRU and IRD procurement curves ($/MWh)."""
    return reader(day).number("ir.procurement_curve.upper_bound")


def rc_requirement(net_load_forecast_mw: float, physical_supply_mw: float) -> tuple[float, float]:
    """(RCU, RCD) for one BAA-hour: RCU covers a positive difference between the net load forecast and the IFM's
    non-VER physical supply with an award, RCD a negative one (App. A, "Reliability Capacity Up/Down")."""
    gap = net_load_forecast_mw - physical_supply_mw
    return max(gap, 0.0), max(-gap, 0.0)


def price_parts(product: str, day: date) -> tuple[str, ...]:
    """The components of a locational IR or RC price (`component.ir.price_parts`, `component.rc.price_parts`)."""
    r = reader(day)
    group = "ir" if product in r.items("reserves.ir.products") else "rc"
    return r.items(f"component.{group}.price_parts")


def deployment_scenario_rows(day: date, network):
    """The IRU and IRD deployment-scenario copies of the network (linear extensions of the base-case constraints,
    App. C B.1), each with its own per-BAA balance.

    Needs: scenario rows in the clearing problem and the network's shift factors."""
    raise NeedsEngine("imbalance.deployment_scenario_rows", "F4 (scenario rows)",
                      "two network copies with per-BAA balances; enforced constraint types ir.deployment.enforced_constraints")


def procurement_curve(baa: str, day: date):
    """The per-BAA IR procurement (demand) curve. Its shape is a statistical construction published only through
    requirements and awards (`ir.procurement_curve.upper_bound` note); only the cap is a parameter.

    Needs: a reader of DAM_CAP_REQ_AWRD_GRP and the reserve framework's step-curve builder."""
    raise NeedsEngine("imbalance.procurement_curve", "F4 (step-curve builders) and an IR requirement reader",
                      "the curve shape is not published as a parameter")
