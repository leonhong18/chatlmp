"""SPP's fast-start pricing: composite offers and the minimum relaxed to zero, in the pricing solution only.

Sources: IMP Rev 121 §3.1.1 (dispatch and pricing solutions; the composite offer and its worked example: start-up
$100, no-load $50, Max Economic 10 MW, offer $15, minimum run 26 min gives $30 in DA and $45 in the RTBM), Tariff
Attachment AE §3.3.1 (what differs in the pricing solution), AE §6.2.5 (load-shed and emergency-import offset, RR628,
from 2025-04-15); FERC EL18-35 and ER20-644 through the MMU (implemented 2022-05-18).

The pricing run re-solves the dispatch run's problem with transformed offers, integers fixed at the dispatch solution,
MW from the dispatch run and prices from the pricing run. `chatlmp_spp.clearing` puts the transform on the shared
`FastStartPricing`; this module keeps eligibility, the composite-offer arithmetic and the run's transform list.

The load-shed offset needs a published load-shed series and the engine's scarcity rows; it stays a stub here, and
`clearing.load_shed_offset` refuses a run in which load was shed.
"""
from __future__ import annotations

import math
from collections.abc import Sequence

from ..tables import Reader
from . import NotYetSupported

FAST_START = "spp.fast_start.pricing"  # composite offers and the minimum relaxed to 0 MW (clearing.fast_start_pricing)
LOAD_SHED_OFFSET = "spp.pricing.load_shed_offset"


def eligible(r: Reader, startup_min: float, min_run_min: float, committed_by: str) -> bool:
    """A Fast-Start Resource the pricing solution transforms: quick enough, and committed by SPP (`fast_start.scope`)."""
    if r.text("fast_start.scope") != "spp_committed_only":
        raise ValueError(f"spp tables on {r.day}: fast_start.scope is {r.value('fast_start.scope')!r}")
    return (committed_by == "spp" and startup_min <= r.number("fast_start.eligible.startup_max_min")
            and min_run_min <= r.number("fast_start.eligible.min_run_max_min"))


def composite_offer(prices: Sequence[float], *, startup: float, noload: float, max_econ: float, min_run_min: float,
                    interval_min: float) -> tuple[float, ...]:
    """Each energy-offer breakpoint price plus start-up and no-load amortized over Max Economic × the minimum run
    time rounded up to whole intervals (`fast_start.composite_formula`)."""
    if max_econ <= 0 or interval_min <= 0:
        raise ValueError("max_econ and interval_min must be positive")
    n = math.ceil(min_run_min / interval_min)
    hours = n * interval_min / 60.0
    adder = startup / (max_econ * hours) + noload / (max_econ * hours)
    return tuple(p + adder for p in prices)


def interval_min(r: Reader, process: str) -> float:
    """The interval the minimum run time is rounded to: an hour in DA, five minutes in the RTBM."""
    return r.number("settlement.da_interval_min" if process == "da" else "settlement.rt_interval_min")


def pricing_transforms(r: Reader, process: str) -> tuple[str, ...]:
    """The transforms of SPP's pricing run of one process (`da` or `rt`) on a day (`fast_start.pricing_enabled`,
    `load_shed_offset_enabled`). Fast-start pricing is in both (IMP §3.1.1). The load-shed offset is real time only: AE
    §6.2.5 (under §6.2, the RTBM) and IMP §4.4.2.3.5 offset the Balancing Authority's load shed in "the pricing solution in
    the RTBM SCED", and AE §3.3.1(2)(d) points there."""
    if process not in ("da", "rt"):
        raise ValueError(f"pricing_transforms: process {process!r} is not da or rt")
    out = []
    if r.flag("fast_start.pricing_enabled"):
        if r.number("fast_start.minimum_limit_in_pricing") != 0:
            raise ValueError(f"spp tables on {r.day}: the pricing minimum is no longer zero")
        r.text("fast_start.composite_formula")
        out.append(FAST_START)
    if r.flag("fast_start.load_shed_offset_enabled") and process == "rt":
        out.append(LOAD_SHED_OFFSET)
    return tuple(out)


def load_shed_offset(*_, **__):
    """The pricing-solution offset for load shed and emergency imports (AE §6.2.5, RR628)."""
    raise NotYetSupported("fast_start.load_shed_offset",
                          "the engine's power-balance shortage rows in the pricing run (chatlmp-markets' clearing "
                          "core and runs)")


__all__ = ["FAST_START", "LOAD_SHED_OFFSET", "composite_offer", "eligible", "interval_min",
           "load_shed_offset", "pricing_transforms"]
