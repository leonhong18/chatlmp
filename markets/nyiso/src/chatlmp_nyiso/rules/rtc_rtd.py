"""NYISO's real-time chain: RTC, RTD and RTD-CAM.

Source: M-12 §6.1 (RTC: every 15 minutes, ten points over 2 h 15 min, binding quick-start commitments 15 and 30
minutes ahead, external schedules; advisory prices except at proxy buses), M-12 §7.1 and MST 17.1.2.1.2 (RTD: every
5 minutes, one binding and four advisory steps over 50 to 60 minutes; first pass physical base points, second pass
prices with fast-start units flexible, third pass reserved), MST 17.1.2.1.3 and M-12 §7.2 (RTD-CAM: operator-invoked,
5- or 10-minute runs, irregular price intervals), MST 17.1.2.1.4 (RT-AMP alongside RTC). Tables: `timeline.rtc.*`,
`timeline.rtd.*`, `timeline.rtd_cam.*`.

**In the `Market`.** `rt_chain`: `rtc` (commitment, not price-setting) → `rtd` (sets real-time prices) in process
`rt`, and `rtd_cam` in its own process `rtd_cam` (its intervals are irregular and settle too). RTD's physical pass is
a dispatch run; its pricing pass (`timeline.rtd.pricing_pass`) is a pricing run on it. RTC honours day-ahead
commitments (`Pass.carry_da`: the units the price-setting day-ahead pass committed are on; RTC's exception for 10- and
30-minute gas turbines is applied by the caller, in the commitments it gives). Horizons are `Horizon` keys on the runs,
and clocks are `Market.clock`.

Implemented: the runs, passes, clocks and horizons. Engine needs: multi-interval dispatch with ramp coupling
(first step binding, the rest advisory), RTC's look-ahead commitment, and RTD-CAM's modes; settlement weights each
interval by its seconds (`timeline.rt.settlement_weight`; `chatlmp_markets.timeline.time_weighted`).
"""
from __future__ import annotations

from chatlmp_markets import Horizon, Pass, ProcessClock, Run

from . import EngineNeeded
from .dam_passes import PENALTIES, PRICES
from .fast_start_pricing import TRANSFORM

LOOK_AHEAD = "multi_interval"


def clock(r) -> tuple[ProcessClock, ...]:
    """The processes' clocks (`Market.clock`, minutes), read from the tables on a day by `model.dated.clock_on`."""
    for k in ("timeline.rtc.horizon_min", "timeline.rtc.horizon_points", "timeline.rtd.steps", "timeline.rtd.horizon_min",
              "timeline.rtd_cam.horizon_min", "timeline.rtd.interval_min", "timeline.rtc.interval_min"):
        r.v(k)
    return (ProcessClock("da", "timeline.dam.settlement_interval_min",
                         deadlines={"bid_close": "timeline.dam.bid_close_local",
                                    "bid_close_external": "timeline.dam.bid_close_external_local",
                                    "results": "timeline.dam.results_post_by_local"}),
            ProcessClock("rt", "timeline.rtd.interval_min", cadence="timeline.rtd.interval_min"),
            ProcessClock("rtd_cam", "timeline.rtd.interval_min"))


def build(r, reserve_products: tuple[str, ...], da_setter: str) -> tuple[tuple[Run, ...], tuple[Pass, ...]]:
    """(runs, passes) of the real-time chain; `da_setter` is the day-ahead pass whose commitments RTC honours."""
    if int(r.v("timeline.rtd.pricing_pass")) != 2:
        raise ValueError("timeline.rtd.pricing_pass is not 2: RTD's pass layout changed; update rtc_rtd")
    prices = frozenset((*PRICES, *reserve_products))
    runs = (
        Run("rtc", "dispatch", (LOOK_AHEAD,), PENALTIES, "free", None, frozenset(PRICES),  # advisory prices
            horizon=Horizon("timeline.rtc.horizon_min", "min")),
        Run("rtd_physical", "dispatch", (LOOK_AHEAD,), PENALTIES, "fixed", None, frozenset(),
            horizon=Horizon("timeline.rtd.horizon_min", "min")),
        Run("rtd_pricing", "pricing", (LOOK_AHEAD, TRANSFORM), PENALTIES, "relaxed", "rtd_physical", prices,
            horizon=Horizon("timeline.rtd.horizon_min", "min")),
        Run("rtd_cam_physical", "dispatch", ("rtd_cam",), PENALTIES, "fixed", None, frozenset(),
            horizon=Horizon("timeline.rtd_cam.horizon_min", "min")),
        Run("rtd_cam_pricing", "pricing", ("rtd_cam", TRANSFORM), PENALTIES, "relaxed", "rtd_cam_physical", prices,
            horizon=Horizon("timeline.rtd_cam.horizon_min", "min")),
    )
    passes = (
        Pass("rtc", "forecast_avg", "free", None, ("rtc",), "nyiso.amp.rt", False, process="rt", carry_da=(da_setter,)),
        Pass("rtd", "forecast_avg", "carry", "rtc", ("rtd_physical", "rtd_pricing"), None, True, process="rt"),
        Pass("rtd_cam", "forecast_avg", "carry", "rtc", ("rtd_cam_physical", "rtd_cam_pricing"), None, True,
             process="rtd_cam"),
    )
    return runs, passes


def replay(*_args, **_kwargs):
    raise EngineNeeded("rtc_rtd.replay", "multi-interval look-ahead dispatch")


BUILDERS = ()
