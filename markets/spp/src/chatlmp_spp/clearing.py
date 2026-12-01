"""SPP's runs and passes on the shared clearing core: the transforms, penalty table and mitigation
hook that `market.runs` and `market.passes` name, and the `Chain` and `PassGraph` built from them.

    from chatlmp_spp import clearing, market
    m = market.on(day)
    chain = clearing.chain(m, "da_market", day)              # one pass's runs
    graph = clearing.graph(m, "da", day)                     # a whole process
    result = chain.solve(problem); result.prices()

- **Fast-start pricing** (`rules.fast_start`, IMP §3.1.1): `FastStartPricing(method="composite", relax="min_to_zero")`
  with the market's eligibility, amortizing over the minimum run time rounded up to whole intervals (an hour in DA, five
  minutes in RTBM), the composite clipped at the energy offer cap (`CappedFastStart`: the $1,000 safety net, or the
  $2,000 verified limit for an offer above it). A unit is transformed only when the caller lists it in `units`: SPP
  publishes no unit parameters.
- **Relaxation** (`rules.vrl`, IMP §4.1.4.1): `Relaxation("raise_to_flow")`, raising a violated row's limit to its solved
  flow, the row then binding at its VRL.
- **Penalty table** (`rules.vrl.PENALTY_TABLE`): an M2M row at MISO's shadow price, any other at the operating VRL.
- **RUC** (IMP §4.3.2): the commitment-cost objective replaces every energy offer's cost above the minimum by zero.
- **The advisory look-ahead** runs on the RT commitment; it changes nothing (multi-interval coupling is the shared look-ahead's, `chatlmp_markets.clearing.lookahead`).
- **The load-shed offset** (AE §6.2.5, IMP §4.4.2.3.5) is in the RTBM's pricing run only, and needs a shortage in the
  source run; it is refused when one occurred, otherwise it has nothing to do. A day-ahead shortage is priced as solved.
- **Mitigation** in the pricing solution (IMP §8.2.2): the conduct and impact tests need cost-based offers SPP does not
  publish, so the hook records that nothing was tested and leaves the offers alone.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date

from chatlmp_markets import Market
from chatlmp_markets.clearing import (Amortization, Chain, Curve, Eligibility, FastStartPricing, FastStartUnit, Offer,
                                      PassGraph, PenaltyRule, PenaltyTable, Problem, Relaxation, SolveOptions)
from chatlmp_markets.clearing.runs import RunContext

from .rules import NotYetSupported
from .rules import fast_start as _fast_start
from .rules import mitigation as _mitigation
from .rules import vrl as _vrl
from .tables import Reader

PROCESSES = ("da", "rt")


def eligibility(r: Reader) -> Eligibility:
    """SPP's fast-start rule (IMP §3.1.1): start-up and minimum run time, committed by SPP, notification not counted."""
    if r.text("fast_start.scope") != "spp_committed_only":
        raise ValueError(f"spp tables on {r.day}: fast_start.scope is {r.value('fast_start.scope')!r}")
    return Eligibility(r.number("fast_start.eligible.startup_max_min"), r.number("fast_start.eligible.min_run_max_min"),
                       with_notification=False, market_committed_only=True)


def amortization(r: Reader, process: str) -> Amortization:
    return Amortization("interval", interval_min=_fast_start.interval_min(r, process), no_load="per_mw_run",
                        no_load_after_run=False)


@dataclass(frozen=True)
class CappedFastStart:
    """SPP's fast-start transform with the composite offer cap (IMP §3.1.1: "FSRs composite Energy Offer Curve will be
    subject to the Energy offer cap described under Section 8.2.5"; AE §3.3.1 the same). The cap is the Safety-Net
    Energy Offer Cap (§8.2.5(1), `caps.energy_offer.safety_net`), except for a unit whose offer is above it: such an
    offer is a verified one (§8.2.2.3(12); an unverified one is defaulted to the safety net before it clears), limited
    for LMP calculation to `caps.energy_offer.verified_clearing_max`. The text names no component to drop first (PJM's
    rule), so the composite is clipped at the cap (`cap_drop=()`)."""

    base: FastStartPricing
    safety_net: float
    verified_max: float

    @property
    def units(self) -> tuple[FastStartUnit, ...]:
        return self.base.units

    def __call__(self, problem: Problem, ctx: RunContext) -> Problem:
        def top(u: FastStartUnit) -> float:
            o = problem.offers.get(u.offer)
            return max((s.end_price for s in o.pieces()), default=0.0) if o is not None else 0.0

        verified = tuple(u for u in self.base.units if top(u) > self.safety_net + 1e-9)
        normal = tuple(u for u in self.base.units if u not in verified)
        for units, cap in ((normal, self.safety_net), (verified, self.verified_max)):
            if units:
                problem = replace(self.base, units=units, cap=cap, cap_drop=())(problem, ctx)
        return problem


def fast_start_pricing(r: Reader, process: str, units: tuple[FastStartUnit, ...] = ()) -> CappedFastStart:
    base = FastStartPricing(tuple(units), eligibility(r), "composite", amortization(r, process), relax="min_to_zero")
    return CappedFastStart(base, r.number("caps.energy_offer.safety_net"),
                           r.number("caps.energy_offer.verified_clearing_max"))


def ruc_commitment_cost_objective(problem: Problem, ctx: RunContext) -> Problem:
    """RUC minimizes commitment cost only (IMP §4.3.2.2): start-up, no-load and the cost of minimum output. Energy above
    the minimum is free, and no reserve offer counts."""
    for oid, o in list(problem.offers.items()):
        lo, hi = o.lo, o.hi
        min_cost = o.min_cost if o.min_cost is not None else (o.curve.cost(0.0, lo) if o.curve is not None and lo > 0
                                                              else 0.0)
        flat = Curve(((hi, 0.0),), "block") if hi > lo else Curve(((lo, 0.0),), "block")
        problem.offers[oid] = Offer(o.id, o.node, curve=flat, max_mw=hi, min_mw=o.min_mw, three_part=o.three_part,
                                    min_cost=min_cost)
    return problem


def advisory_lookahead(problem: Problem, ctx: RunContext) -> Problem:
    """The look-ahead SCED positions dispatch for later intervals; one interval here, so it changes nothing."""
    ctx.notes["lookahead"] = "advisory: one interval, no multi-interval coupling"
    return problem


def load_shed_offset(problem: Problem, ctx: RunContext) -> Problem:
    """AE §6.2.5: the pricing-solution offset for load shed. Refused when the source run shed load."""
    shed = {a: mw for a, mw in (ctx.source.shortage.items() if ctx.source is not None else ()) if mw > 1e-6}
    if shed:
        raise NotYetSupported("clearing.load_shed_offset", f"load was shed in {sorted(shed)}: the offset waits for a "
                              "published load-shed series and the engine's shortage rows")
    ctx.notes["load_shed_offset"] = "no load shed in the source run"
    return problem


def transforms(r: Reader, process: str, units: tuple[FastStartUnit, ...] = ()) -> dict[str, object]:
    return {_fast_start.FAST_START: fast_start_pricing(r, process, units),
            _fast_start.LOAD_SHED_OFFSET: load_shed_offset,
            _vrl.RAISE_TO_FLOW: Relaxation("raise_to_flow"),
            "spp.ruc.commitment_cost_objective": ruc_commitment_cost_objective,
            "spp.rt.advisory_lookahead": advisory_lookahead}


def penalty_tables() -> dict[str, PenaltyTable]:
    """The one table every run uses (`penalty.vrl.applies_in_runs`): an M2M row at MISO's price, any other at the VRL."""
    return {_vrl.PENALTY_TABLE: PenaltyTable(_vrl.PENALTY_TABLE, (PenaltyRule("m2m", "*", "operating_m2m"),
                                                                  PenaltyRule("*", "*", "operating")))}


def options(market: Market, external: dict[str, float] | None = None) -> SolveOptions:
    """Solve options on a market whose dated numbers are filled (`market.on`). `external`: MISO's shadow price on the
    interval's M2M rows, each flowgate's own under `chatlmp_markets.clearing.external_key(rules.vrl.M2M_SERIES, <row
    id>)`, or one for every row under `M2M_SERIES`; a row with neither is refused by name (`ConstraintError`)."""
    return SolveOptions(classes=market.penalty_classes, external=external or {})


def mitigation_hook(ctx):
    """Conduct and impact need the cost-based offers SPP keeps private, so nothing is tested; offers stand."""
    ctx.notes["mitigation"] = "not tested: cost-based offers are not public"
    return None


def chain(market: Market, pass_id: str, day: date, *, units: tuple[FastStartUnit, ...] = (),
          external: dict[str, float] | None = None) -> Chain:
    """The `Chain` of one pass (the price-setting `da_market` or `rtbm`, or a RUC pass)."""
    process = next(p for p, ps in market.processes().items() if any(x.id == pass_id for x in ps))
    return Chain.for_pass(market, pass_id, transforms=transforms(Reader(day), process, units), tables=penalty_tables(),
                          options=options(market, external))


def graph(market: Market, process: str, day: date, *, units: tuple[FastStartUnit, ...] = (),
          external: dict[str, float] | None = None) -> PassGraph:
    """The `PassGraph` of `da` or `rt`, each pass a `Chain` of the market's runs."""
    return PassGraph(market, process, transforms=transforms(Reader(day), process, units), tables=penalty_tables(),
                     options=options(market, external), mitigations={_mitigation.STEP: mitigation_hook})


__all__ = ["CappedFastStart", "PROCESSES", "advisory_lookahead", "amortization", "chain", "eligibility", "fast_start_pricing", "graph",
           "load_shed_offset", "mitigation_hook", "options", "penalty_tables", "ruc_commitment_cost_objective",
           "transforms"]
