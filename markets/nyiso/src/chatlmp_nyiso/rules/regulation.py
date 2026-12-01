"""NYISO's regulation service: the demand curve and the movement multiplier.

Source: MST Rate Schedule 3 §15.3.7 (regulation demand curve: $775 up to 80 MW short of the target, $525 from 80 to
25 MW short, $25 for the last 25 MW); §15.3 and M-2 (real time prices regulation capacity and regulation movement
separately; the capacity price nets the marginal movement bid times the Regulation Movement Multiplier, dated in
`settlement.regulation_movement_multiplier`). Tables: `regdc.*`, `settlement.regulation*`.

**In the `Market`.** Regulation capacity is one symmetric product (a resource's regulation MW must be available both
up and down; interface v2's `Product.direction = "symmetric"`), online-only, with no response window of its own. Its
one requirement (`regulation.nyca`) takes the hourly regulation target from the published series
`series:regulation.target_mw` (a series the data layer supplies) and the demand curve `builder:nyiso.curve.regulation`.

Implemented: `product`, `requirement`, `curve` (the dated shortfall staircase) and `movement_multiplier`.
"""
from __future__ import annotations

from datetime import date

from chatlmp_markets import Product, Requirement

from . import Builder
from .reserve_curves import ShortfallCurve

PRODUCT_ID = "regulation"
CURVE_ID = "nyiso.curve.regulation"
TARGET_SERIES = "series:regulation.target_mw"
READS = ("regdc.bp1_mw", "regdc.bp2_mw", "regdc.step1.price_usd_mw", "regdc.step2.price_usd_mw",
         "regdc.step3.price_usd_mw")


def product() -> Product:
    """The regulation capacity product: symmetric, online-only, no response window of its own."""
    return Product(PRODUCT_ID, "symmetric", None, online=True, offline=False)


def requirement(r) -> Requirement:
    """The NYCA regulation requirement, with the published hourly target and the regulation demand curve."""
    for k in READS:
        r.note(k)
    return Requirement(f"{PRODUCT_ID}.nyca", frozenset({PRODUCT_ID}), "NYCA", "min", TARGET_SERIES,
                       f"builder:{CURVE_ID}")


def curve(table, day: date) -> ShortfallCurve:
    bp1, bp2 = float(table.value("regdc.bp1_mw", day)), float(table.value("regdc.bp2_mw", day))
    p = [float(table.value(f"regdc.step{i}.price_usd_mw", day)) for i in (1, 2, 3)]
    # step 3 covers the last bp2 MW below target, step 2 from bp2 to bp1 short, step 1 beyond bp1
    return ShortfallCurve(CURVE_ID, day, ((bp2, p[2]), (bp1 - bp2, p[1]), (None, p[0])))


def movement_multiplier(table, day: date) -> float:
    return float(table.value("settlement.regulation_movement_multiplier", day))


BUILDERS = (Builder(CURVE_ID, curve, READS, doc="the regulation demand curve"),)
