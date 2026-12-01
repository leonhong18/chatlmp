"""Settlement: intervals, the hourly real-time LAP price and the virtual-bid legs (template module).

**Sources.** Tariff 11.3.1 and 11.3.2 (virtual bids settle at the DA LMP against the simple average of the four FMM
LMPs of the hour, plus a flexible-ramp movement charge), 11.5.1 and 11.5.2 (FMM and RTD energy settle at their own
LMPs), 11.5.2.2 (the hourly real-time LAP price: a weighted average of the four FMM and twelve RTD LAP prices,
component by component, bounded by the interval prices); 27.4.1 (hourly DAM). Keys: `settlement.*`.

**What the shared engine must provide:** the roll-ups (chatlmp_markets.timeline), and the deviation weights
of the hourly LAP price from the day-ahead schedules and the FMM and RTD forecasts (published series).

**Implemented here:** the virtual-bid real-time leg, the bounded hourly LAP blend given its weights, and the
components it covers. Whether MGHG enters the hourly LAP price is open (H7).
"""
from __future__ import annotations

from collections.abc import Sequence
from datetime import date

from . import NeedsEngine, reader


def fmm_per_hour(day: date) -> int:
    return int(60 // reader(day).number("settlement.fmm.interval_min"))


def virtual_rt_leg(fmm_lmps: Sequence[float], day: date) -> float:
    """The real-time price a virtual bid settles against: the simple average of the hour's FMM LMPs
    (`settlement.virtual.rt_leg`); the flexible-ramp movement charge is separate."""
    reader(day).key("settlement.virtual.rt_leg")
    n = fmm_per_hour(day)
    if len(fmm_lmps) != n:
        raise ValueError(f"an hour has {n} FMM intervals; got {len(fmm_lmps)}")
    return sum(fmm_lmps) / n


def hourly_lap_price(fmm: Sequence[float], rtd: Sequence[float], fmm_weights: Sequence[float],
                     rtd_weights: Sequence[float], day: date) -> float:
    """One component of the hourly real-time LAP price: the average of the hour's FMM and RTD LAP prices weighted by
    their deviations. When that falls outside the smallest and largest of the prices, or the deviations sum to zero,
    it is recomputed with gross-deviation weights (Tariff 11.5.2.2: "a weighted average price with the weightings
    based on gross deviations (absolute value of each deviation)"), which keeps it inside them."""
    r = reader(day)
    r.key("settlement.dlap.rt_hourly.weights")
    nf, nr = int(r.number("settlement.dlap.rt_hourly.fmm_intervals")), int(r.number("settlement.dlap.rt_hourly.rtd_intervals"))
    if (len(fmm), len(fmm_weights), len(rtd), len(rtd_weights)) != (nf, nf, nr, nr):
        raise ValueError(f"an hour has {nf} FMM and {nr} RTD intervals, each with a weight")
    prices, weights = [*fmm, *rtd], [*fmm_weights, *rtd_weights]

    def average(ws):
        total = sum(ws)
        return sum(p * w for p, w in zip(prices, ws)) / total if total else None

    price = average(weights)
    if price is None or not min(prices) <= price <= max(prices):
        price = average([abs(w) for w in weights])
    if price is None:
        raise ValueError("every deviation is zero: the hourly LAP price has no weights")
    return price


def hourly_lap_components(day: date) -> tuple[str, ...]:
    """The components the hourly real-time LAP price averages (MGHG's treatment is open, H7)."""
    return reader(day).items("settlement.dlap.rt_hourly.components")


def hourly_lap_weights(day: date, schedules, forecasts):
    """The deviation weights of the hourly real-time LAP price.

    Needs: the day-ahead schedules and FMM/RTD demand forecasts by LAP (data readers)."""
    raise NeedsEngine("settlement.hourly_lap_weights", "F16 and schedule and forecast readers",
                      "the weights come from published schedules and forecasts")
