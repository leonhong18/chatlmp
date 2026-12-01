"""SPP's settlement intervals and aggregate prices.

Sources: IMP Rev 121 §3.1 (DA hourly, RTBM five-minute settlement), §4.5.4 (hub, load and interface prices are
weighted averages of pnode prices, every component averaged the same way), §7.2 (price corrections); Tariff
Attachment AE §8.6.1 (RT energy = RT LMP × (meter - DA cleared - bilateral) / 12), §8.3.4(5) (RTBM failure fallback).

What the shared engine must provide (features F10, F16): aggregate locations recomputed from their members' prices
with the registry weights (the E0 hub check), and the timeline's five-minute and hourly intervals (already in
`chatlmp_markets.timeline`). Implemented: the interval lengths, the MW-to-MWh divisor and the weighted aggregate.
"""
from __future__ import annotations

from collections.abc import Mapping

from ..tables import Reader


def interval_seconds(r: Reader, process: str) -> int:
    key = "settlement.da_interval_min" if process == "da" else "settlement.rt_interval_min"
    return int(r.number(key) * 60)


def rt_mwh(r: Reader, mw: float) -> float:
    """MWh of one RTBM interval at `mw`."""
    return mw / r.number("settlement.rt_energy_divisor")


def aggregate(weights: Mapping[str, float], prices: Mapping[str, Mapping[str, float]]) -> dict[str, float]:
    """An aggregate's price and components: each one the weighted average over the members present (IMP §4.5.4).
    A member with no price this interval is left out and the weights renormalize (the energization residual)."""
    present = [(p, w) for p, w in weights.items() if p in prices]
    total = sum(w for _, w in present)
    if not present or total == 0:
        raise ValueError("no member of the aggregate has a price")
    comps = set.intersection(*(set(prices[p]) for p, _ in present))
    return {c: sum(w * prices[p][c] for p, w in present) / total for c in sorted(comps)}


__all__ = ["aggregate", "interval_seconds", "rt_mwh"]
