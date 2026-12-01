"""Tariff Schedules 28, 28A, 28B and 28C as dated builders: the reserve demand curves and the constraint penalty
classes in force on an operating day.

Sources: Schedule 28 (operating reserve, Reg+Spin, regulating, ramp and STR demand curves; VOLL), 28A (transmission
constraint demand curves, TCDC), 28B (the Sub-Regional Power Balance Constraint, the RDT), 28C (post-reserve-deployment
constraints); BPM-002 r26 sections 5.2.1-5.2.2.6 and Attachment B 6.1.15. Every number comes from `params/` by key;
`KEYS` lists them.

What is implemented (the frozen interfaces support it): each `Requirement.curve` id of the MISO `Market` has a
builder in `CURVES` that returns the `Curve` in force on a day, and `keyed_penalty_classes(day)` gives the
`chatlmp_markets.PenaltyClass` records with dated band keys (interface v2; `penalty_classes(day)` reads their numbers). A builder raises `Unresolved` when the tables have no
value for that day; it never fills one in. Where the tables hold only part of a curve, the curve carries an `open`
note naming what is missing, and the clearing engine must flag every price it sets.

What the shared engine must provide (not here): the step demand-curve rows of the reserve framework, the
penalty-band slack variables and the penalty-priced flag on every dual, and the external-price penalty class for
market-to-market flowgates.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date
from typing import Callable, Literal

from chatlmp_markets import PenaltyClass

from ..tables import Unresolved, pairs, starts, value

KEYS = (
    # Schedule 28: operating reserve demand curve, VOLL
    "ordc.market_wide.curve", "ordc.cap", "ordc.floor_economic", "ordc.floor_below_mssc", "voll.system",
    "ordc.legacy.low_cutoff_fraction", "ordc.legacy.min_price_lolp_region", "ordc.legacy.step1100_floor_fraction",
    "ordc.legacy.step1100_price",
    # Schedule 28: regulating, Reg+Spin, ramp, STR
    "regulating.demand_curve.price_floor", "regulating.demand_curve.monthly_price",
    "regulating_spinning.demand_curve.lower_step_price", "regulating_spinning.demand_curve.upper_step_price",
    "regulating_spinning.demand_curve.step_break_fraction",
    "up_ramp.demand_curve.curve", "up_ramp.demand_curve.first_step_price", "up_ramp.demand_curve.max_price",
    "down_ramp.demand_curve.price",
    "str.demand_curve.example_3000mw", "str.demand_curve.market_wide_cap", "str.demand_curve.original_market_wide_price",
    # Schedule 28C: post-deployment constraints
    "ramp_deliverability.demand_curve.price", "str.post_deployment.original_price",
    # Schedule 28A: TCDC; 28B: RDT; RPE
    "tcdc.step2_start_fraction", "tcdc.tlr.step2_start_mw", "tcdc.tlr.gt_0_lt_10mw_over", "tcdc.tlr.ge_10mw_over",
    "tcdc.rdt.step1_price", "tcdc.rdt.step2_price", "tcdc.rdt.step2_start_fraction", "tcdc.rpe.price",
    "tcdc.applies_to_m2m",
)


@dataclass(frozen=True)
class Curve:
    """A demand curve in force on one day.

    `form="steps"`: each (x, price) is the price from x up to the next x (the last up to the requirement).
    `form="points"`: (x, price) breakpoints as the source tabulates them; how to join them is the engine's.
    `x` is in `x_unit`: a fraction of the requirement, or MW cleared. `keys` are the parameters read; `open` says
    what the tables do not hold, and a non-empty `open` means every price this curve sets must be flagged."""

    id: str
    x_unit: Literal["fraction_of_requirement", "MW_cleared"]
    form: Literal["steps", "points"]
    points: tuple[tuple[float, float], ...]
    keys: tuple[str, ...]
    open: tuple[str, ...] = ()

    @property
    def top(self) -> float:
        return max(p for _, p in self.points)


def _switch(key: str) -> date:
    """The first day a key has a row (a rule's start)."""
    return starts(key)[0]


# ---- Schedule 28 -------------------------------------------------------------------------------------------------
def ordc(day: date) -> Curve:
    """The market-wide Operating Reserve demand curve. From 2025-09-30 (ER25-579) the LOLP-based curve tabulated
    in `ordc.market_wide.curve`; before it, the legacy steps (and the LOLP region whose shape is not in the tables)."""
    if day >= _switch("ordc.market_wide.curve"):
        keys = ("ordc.market_wide.curve", "ordc.cap", "ordc.floor_economic")
        pts = pairs(value("ordc.market_wide.curve", day))
        cap, floor = value("ordc.cap", day), value("ordc.floor_economic", day)
        if max(p for _, p in pts) != cap or min(p for _, p in pts) != floor:
            raise Unresolved(f"ordc.market_wide.curve on {day} does not run from ordc.floor_economic {floor} to "
                             f"ordc.cap {cap}: the tables disagree")
        return Curve("ordc", "fraction_of_requirement", "points", pts, keys)
    keys = ("ordc.legacy.low_cutoff_fraction", "ordc.legacy.min_price_lolp_region",
            "ordc.legacy.step1100_floor_fraction", "ordc.legacy.step1100_price", "voll.system")
    low = value("ordc.legacy.low_cutoff_fraction", day)
    reg = regulating(day)
    steps = (
        (0.0, value("voll.system", day) - reg.points[0][1]),
        (low, value("ordc.legacy.min_price_lolp_region", day)),
        (value("ordc.legacy.step1100_floor_fraction", day), value("ordc.legacy.step1100_price", day)),
    )
    open_ = ("the LOLP-based region between ordc.legacy.low_cutoff_fraction and ordc.legacy.step1100_floor_fraction "
             "is shown at its minimum price; its shape is not in the tables",
             "the $1,100 step runs to the requirement: the $200 step BPM-002 r25 still lists was removed in December "
             "2021 (ER21-2797), and the step's top edge is inferred (Schedule 28 v44 is not saved)") + reg.open
    return Curve("ordc", "fraction_of_requirement", "steps", steps, keys + reg.keys, open_)


def regulating(day: date) -> Curve:
    """The Regulating Reserve demand curve: one step at max(price floor, Monthly Average Peaker Proxy Price)."""
    floor = value("regulating.demand_curve.price_floor", day)
    keys = ("regulating.demand_curve.price_floor", "regulating.demand_curve.monthly_price")
    try:
        monthly = value("regulating.demand_curve.monthly_price", day)
    except Unresolved:
        return Curve("regulating", "fraction_of_requirement", "steps", ((0.0, floor),), keys,
                     (f"the monthly peaker proxy price for {day:%Y-%m} is not in the tables: the price shown is the "
                      "floor, a lower bound",))
    return Curve("regulating", "fraction_of_requirement", "steps", ((0.0, max(floor, monthly)),), keys)


def regulating_spinning(day: date) -> Curve:
    """The Reg+Spin demand curve: the lower-step price below the break fraction, the upper-step price from it."""
    keys = ("regulating_spinning.demand_curve.lower_step_price", "regulating_spinning.demand_curve.step_break_fraction",
            "regulating_spinning.demand_curve.upper_step_price")
    return Curve("regulating_spinning", "fraction_of_requirement", "steps",
                 ((0.0, value(keys[0], day)), (value(keys[1], day), value(keys[2], day))), keys)


def up_ramp(day: date) -> Curve:
    """The Up Ramp Capability demand curve. The multi-step curve was read from a chart; BPM-002 5.2.2.4 names only
    its first step, so the curve carries that conflict as an open note."""
    keys = ("up_ramp.demand_curve.curve", "up_ramp.demand_curve.max_price", "up_ramp.demand_curve.first_step_price")
    pts = pairs(value(keys[0], day))
    if max(p for _, p in pts) != value(keys[1], day):
        raise Unresolved(f"up_ramp.demand_curve.curve on {day} does not top out at up_ramp.demand_curve.max_price")
    first = value(keys[2], day)
    return Curve("up_ramp", "fraction_of_requirement", "points", pts, keys,
                 (f"BPM-002 5.2.2.4 states one ${first}/MWh step; the multi-step curve is a chart reading "
                  "(see the row's note)",))


def down_ramp(day: date) -> Curve:
    """The Down Ramp Capability demand curve: one step at a price that disables the product (Att. B 6.1.15)."""
    return Curve("down_ramp", "fraction_of_requirement", "steps", ((0.0, value("down_ramp.demand_curve.price", day)),),
                 ("down_ramp.demand_curve.price",))


def str_market_wide(day: date) -> Curve:
    """The market-wide Short-Term Reserve demand curve. Until 2022-11-28 one step; from 2022-11-29 a multi-step
    curve of which the tables hold one example (for a 3,000 MW requirement) and the cap, not the scaling rule."""
    if day < _switch("str.demand_curve.market_wide_cap"):
        return Curve("str", "MW_cleared", "steps", ((0.0, value("str.demand_curve.original_market_wide_price", day)),),
                     ("str.demand_curve.original_market_wide_price",))
    keys = ("str.demand_curve.example_3000mw", "str.demand_curve.market_wide_cap")
    pts = pairs(value(keys[0], day))
    if max(p for _, p in pts) != value(keys[1], day):
        raise Unresolved(f"str.demand_curve.example_3000mw on {day} does not top out at the market-wide cap")
    return Curve("str", "MW_cleared", "points", pts, keys,
                 ("only an example curve for a 3,000 MW requirement is in the tables; how it scales with the "
                  "requirement is an open item",))


# ---- Schedule 28C ------------------------------------------------------------------------------------------------
def ramp_deliverability(day: date) -> Curve:
    """The violation price of the ramp post-deployment (deliverability) constraints."""
    return Curve("ramp_deliverability", "fraction_of_requirement", "steps",
                 ((0.0, value("ramp_deliverability.demand_curve.price", day)),),
                 ("ramp_deliverability.demand_curve.price",))


def str_post_deployment(day: date) -> Curve:
    """The sub-regional and local STR post-deployment constraint price. Only the launch value (to 2022-11-28) is in
    the tables; later days raise `Unresolved` (the current Schedule 28C steps are an open item)."""
    return Curve("str_post_deployment", "fraction_of_requirement", "steps",
                 ((0.0, value("str.post_deployment.original_price", day)),), ("str.post_deployment.original_price",))


CURVES: dict[str, Callable[[date], Curve]] = {
    "ordc": ordc,
    "regulating": regulating,
    "regulating_spinning": regulating_spinning,
    "up_ramp": up_ramp,
    "down_ramp": down_ramp,
    "str": str_market_wide,
    "ramp_deliverability": ramp_deliverability,
    "str_post_deployment": str_post_deployment,
}


def curve(curve_id: str, day: date) -> Curve:
    """The curve `curve_id` (a `Requirement.curve` of the MISO market) in force on `day`."""
    try:
        return CURVES[curve_id](day)
    except KeyError:
        raise KeyError(f"no MISO demand curve {curve_id!r}; known: {', '.join(CURVES)}") from None


# ---- Schedules 28A and 28B: penalty classes ----------------------------------------------------------------------
TCDC_GROUPS = {"group1": ("le_100kv", "100_161kv", "ge_161kv", "irol"), "group2": ("le_100kv", "100_161kv", "ge_161kv")}
PENALTY_TABLE = "miso_sched_28a_28b"  # the id every MISO run names in Run.penalties
M2M_EXTERNAL = "series:m2m_monitoring_rto_shadow_price"


def _pct_over(fraction_of_limit: float) -> float:
    return round((fraction_of_limit - 1.0) * 100.0, 9)


def keyed_penalty_classes(day: date) -> tuple[PenaltyClass, ...]:
    """The Schedule 28A/28B penalty classes as interface v2 `PenaltyClass` records: `band_keys` name each band's price
    (a dated parameter key), filled on a day by `chatlmp_markets.model.dated.resolve`. The band starts (% over the
    limit, MW over it for TLR constraints) are read on `day`. M2M flowgates price at the monitoring RTO's shadow
    price, not at Schedule 28A (`tcdc.applies_to_m2m`)."""
    step2 = _pct_over(value("tcdc.step2_start_fraction", day))
    out = []
    for group, classes in TCDC_GROUPS.items():
        for c in classes:
            out.append(PenaltyClass(f"tcdc_{group}_{c}", (), basis="pct", band_keys=(
                (0.0, f"tcdc.{group}.gt_100_lt_102pct.{c}"), (step2, f"tcdc.{group}.ge_102pct.{c}"))))
    out.append(PenaltyClass("tcdc_tlr", (), basis="margin_mw", band_keys=(
        (0.0, "tcdc.tlr.gt_0_lt_10mw_over"), (float(value("tcdc.tlr.step2_start_mw", day)), "tcdc.tlr.ge_10mw_over"))))
    out.append(PenaltyClass("rdt", (), basis="pct", band_keys=(
        (0.0, "tcdc.rdt.step1_price"), (_pct_over(value("tcdc.rdt.step2_start_fraction", day)), "tcdc.rdt.step2_price"))))
    out.append(PenaltyClass("rpe", (), basis="pct", band_keys=((0.0, "tcdc.rpe.price"),)))
    if value("tcdc.applies_to_m2m", day) is False:
        out.append(PenaltyClass("m2m", (), basis="pct", external=M2M_EXTERNAL))
    return tuple(out)


def penalty_classes(day: date) -> tuple[PenaltyClass, ...]:
    """The classes of `keyed_penalty_classes` with each band's price in force on `day` (as `dated.resolve` fills
    them): a table-free view for rules and tests."""
    return tuple(replace(p, bands=tuple((s, float(value(k, day))) for s, k in p.band_keys)) if p.band_keys else p
                 for p in keyed_penalty_classes(day))


def _tcdc_keys() -> tuple[str, ...]:
    return tuple(f"tcdc.{g}.{s}.{c}" for g, cs in TCDC_GROUPS.items() for c in cs
                 for s in ("gt_100_lt_102pct", "ge_102pct"))


KEYS = KEYS + _tcdc_keys()
