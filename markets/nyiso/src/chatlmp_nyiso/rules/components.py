"""NYISO's price components and the posted-sign adapter (rung E0).

Source: MST 17.1.1 (LBMP = λ_R + γL + γC) and 17.1.5 (zones).

    LBMP = reference-bus LBMP + posted losses - posted congestion
    posted "Marginal Cost Losses"     = +γL          (POSTED_LOSS_SIGN = 1)
    posted "Marginal Cost Congestion" = -γC          (POSTED_CONGESTION_SIGN = -1)
    posted "Constraint Cost($)"       = -μ_k         (POSTED_CONSTRAINT_COST_SIGN = -1)

**This package's reading of the posted files (unverified).** No document in `docs/sources.md` states the posted
columns' signs, the rounding of the posted prices or the files' clock, so these are this package's own choices, set
here and nowhere else: the three signs above, the identity tolerances (`IDENTITY_TOLERANCE`: $0.01 day ahead, $0.02 in
real time, from posted prices rounded to the cent and real-time intervals averaged from rounded parts) and the time base
(`market.DISPLAY_TZ`). Each is checked on the user's own files every run: E0's identity (LBMP = Σ sign × component,
within the tolerance) fails on a wrong loss or congestion sign or a tolerance too tight, E1's read-off fails on a wrong
constraint-cost sign (`tests/test_backcast.py` flips both), and E0's interval coverage fails on a wrong clock.

**Sources** are price products (file families), named after NYISO's folders: `damlbmp_zone` (P-2A), `damlbmp_gen`
(P-2B), `realtime_zone` (P-24A, RTD intervals incl. RTD-CAM) and `realtime_gen` (P-24B). The hourly time-weighted
real-time files (P-4A/P-4B, `rtlbmp_*`) share the columns but their signs are not verified yet, so they are not
listed.

**The energy component has no column of its own.** λ_R is the LBMP of the reference row (`NYISO_LBMP_REFERENCE`,
`losses.reference_bus.posted_name`) at the same time stamp. In the generator files it is a row of the same file, so the
component is derived (interface v2, `Component.derived` = `row:NYISO_LBMP_REFERENCE`; `derive_columns` adds the
column `ENERGY_COLUMN`). The zonal files do not carry the row, so `data.lbmp.e0_frame` still joins it from the
generator file of the same process (residual gap R1 of chatlmp-markets docs/interface-gaps.md: one frame per source).

Implemented here (the interfaces suffice): the component list, `price_schema(source)` for E0, and the sign
conversions to tariff quantities.
"""
from __future__ import annotations

from chatlmp_markets import Component, PriceSchema
from chatlmp_markets.model.components import schema

PRICE_COLUMN = "LBMP ($/MWHr)"
LOSS_COLUMN = "Marginal Cost Losses ($/MWHr)"
CONGESTION_COLUMN = "Marginal Cost Congestion ($/MWHr)"
CONSTRAINT_COST_COLUMN = "Constraint Cost($)"
# Added by the data adapter: the reference row's LBMP at the same time stamp (see the module docstring).
ENERGY_COLUMN = "Reference Bus LBMP ($/MWHr)"

# source key -> (product id in the research catalogue, process)
SOURCES = {
    "damlbmp_zone": ("P-2A", "da"),
    "damlbmp_gen": ("P-2B", "da"),
    "realtime_zone": ("P-24A", "rt"),
    "realtime_gen": ("P-24B", "rt"),
}

# The sources whose file carries the reference row; `Component.derived` reads it there (zonal files join it: R1).
DERIVED_SOURCES = ("damlbmp_gen", "realtime_gen")

KEYS = ("losses.reference_bus.posted_name",)

# This package's reading of the posted columns (module docstring): unverified, checked by E0 and E1 on the user's files.
POSTED_LOSS_SIGN = 1
POSTED_CONGESTION_SIGN = -1
POSTED_CONSTRAINT_COST_SIGN = -1
# E0's identity bar per process ($/MWh): posted prices are rounded to the cent (module docstring).
IDENTITY_TOLERANCE = {"da": 0.01, "rt": 0.02}


def components(r) -> tuple[Component, ...]:
    """The energy, loss and congestion components of every source, with this package's posted signs (`r`: a
    `tables.Reads`)."""
    loss, cong = POSTED_LOSS_SIGN, POSTED_CONGESTION_SIGN
    reference = r.v("losses.reference_bus.posted_name")
    names = list(SOURCES)
    return (
        Component("energy", {s: ENERGY_COLUMN for s in names}, {s: 1 for s in names},
                  derived={s: f"row:{reference}" for s in DERIVED_SOURCES}),
        Component("loss", {s: LOSS_COLUMN for s in names}, {s: loss for s in names}),
        Component("congestion", {s: CONGESTION_COLUMN for s in names}, {s: cong for s in names}),
    )


def price_schema(market, table, source: str, day) -> PriceSchema:
    """The E0 identity of `source`: LBMP = Σ sign × component, within this package's tolerance for its process
    (`IDENTITY_TOLERANCE`). `table` and `day` are kept for callers; the tolerance does not vary by day."""
    return schema(market.components, source, PRICE_COLUMN, rounding=0.01,
                  tolerance=IDENTITY_TOLERANCE[SOURCES[source][1]])


def tariff_congestion(posted: float, table=None, day=None) -> float:
    """γC from the posted congestion column (`POSTED_CONGESTION_SIGN`)."""
    return POSTED_CONGESTION_SIGN * posted


def shadow_price(posted_cost: float, table=None, day=None) -> float:
    """μ_k from the posted limiting-constraint cost (P-511A, P-33; `POSTED_CONSTRAINT_COST_SIGN`)."""
    return POSTED_CONSTRAINT_COST_SIGN * posted_cost
