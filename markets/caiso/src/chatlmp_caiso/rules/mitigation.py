"""Local market power mitigation: the dynamic competitive path assessment (DCPA) and default energy bids.

**Sources.** Tariff 39.7.2.2 (DCPA: a constraint is non-competitive when the counter-flow supply of suppliers that
are not potentially pivotal is less than the counter-flow demand; the potentially pivotal are the
`mitigation.dcpa.pivotal_portfolios` net-seller portfolios controlling the most counter-flow supply), 39.7.3 (default
competitive paths when the DCPA cannot run), 39.7.1 (default energy bid options), 31.2.3.1 (mitigated bid), 33.39
(EDAM uses the same procedures), BPM-MO 2.3.1.1 and 7.4 (the MPM pass; real-time advisory intervals). Keys:
`mitigation.*`, `bid.energy.hard_cap`.

**What the shared engine must provide:** a mitigation pass ahead of the market run (the Market's `ifm_mpm`
and `ruc_mpm` passes and the `dcpa` step of the HASP, FMM and RTD passes) that runs the market, tests each binding constraint, and
substitutes the mitigated bids of resources effective on non-competitive ones, in the base and the
`mitigation.dcpa.scenarios_ifm` scenarios.

**Implemented here:** the DCPA test on given counter-flow supply and demand, and the variable-cost and LMP options of
the default energy bid. The mitigated bid needs the Competitive LMP Parameter, which is not in the tables (H8).
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date

from . import NeedsEngine, reader


REAL_TIME = ("hasp", "fmm", "rtd")


def dcpa_competitive(counterflow_supply: Mapping[str, float], counterflow_demand: float, day: date, *,
                     process: str, pivotal_minimum: Mapping[str, float] | None = None) -> bool:
    """Whether a constraint is competitive in a process ("da", "ruc", or a real-time "hasp", "fmm", "rtd"). The
    potentially pivotal are the largest `mitigation.dcpa.pivotal_portfolios` portfolios by counter-flow supply (the
    caller passes net-seller portfolios); the rest are the fringe.
    - Day-ahead (Tariff 39.7.2.2(a)): competitive when the fringe's counter-flow supply meets the demand.
    - Real time (39.7.2.2(b)): when the fringe's supply plus the pivotal suppliers' minimum available counter-flow
      (`pivotal_minimum`, by portfolio: the lowest output they could reach this interval, (b)(ii)) meets it."""
    n = int(reader(day).number("mitigation.dcpa.pivotal_portfolios"))
    ranked = sorted(counterflow_supply.items(), key=lambda kv: max(kv[1], 0.0), reverse=True)
    fringe = sum(max(v, 0.0) for _, v in ranked[n:])
    if process not in REAL_TIME:
        return fringe >= counterflow_demand
    if pivotal_minimum is None:
        raise ValueError(f"the real-time DCPA ({process}) needs the pivotal suppliers' minimum available counter-flow")
    pivotal = sum(max(pivotal_minimum.get(k, 0.0), 0.0) for k, _ in ranked[:n])
    return fringe + pivotal >= counterflow_demand


def deb_variable_cost(variable_cost: float, day: date) -> float:
    """The Variable Cost Option default energy bid: variable cost × the DEB multiplier, never above the hard cap."""
    r = reader(day)
    r.key("mitigation.deb.cap")
    return min(variable_cost * r.number("mitigation.deb.multiplier"), r.number("bid.energy.hard_cap"))


def deb_lmp_option(lmps: Sequence[float], day: date, weights: Sequence[float] | None = None) -> float:
    """The LMP Option default energy bid: the (weighted) average of the lowest `mitigation.deb.lmp_option.quantile`
    of the unit's LMPs in the periods it was dispatched over the preceding `lookback_days` (the caller selects
    them). Unweighted when no weights are given; never above the hard cap."""
    r = reader(day)
    r.key("mitigation.deb.lmp_option.lookback_days")
    if not lmps:
        raise ValueError("deb_lmp_option needs at least one dispatched-period LMP")
    w = list(weights) if weights is not None else [1.0] * len(lmps)
    if len(w) != len(lmps):
        raise ValueError("weights and lmps differ in length")
    pairs = sorted(zip(lmps, w))
    keep = max(1, round(len(pairs) * r.number("mitigation.deb.lmp_option.quantile")))
    low = pairs[:keep]
    total = sum(x for _, x in low)
    avg = sum(p * x for p, x in low) / total if total else sum(p for p, _ in low) / len(low)
    return min(avg, r.number("bid.energy.hard_cap"))


def mitigated_bid(bid: float, default_energy_bid: float, competitive_lmp: float, day: date) -> float:
    """A bid above the Competitive LMP plus the Competitive LMP Parameter is mitigated to the higher of the default
    energy bid and that sum (`mitigation.mitigated_bid_formula`).

    Needs: the Competitive LMP Parameter, not yet read into the tables (open item H8)."""
    raise NeedsEngine("mitigation.mitigated_bid", "a parameter (the Competitive LMP Parameter, H8)",
                      "the numeric parameter is defined in Appendix A and was not read")
