"""NYISO's day-ahead pass graph: Passes 1, 2, 4, 5 and 6, with Pass 5 setting the prices.

Source: MST 17.1.3 (2025-10-31 and 2026-09-16 versions): Pass 1 commits and dispatches to Bid Load, with automated
mitigation steps 1A/1B/1C; Pass 2 commits Fast-Start Resources, imports and non-fast-start units for forecast load in
excess of Bid Load; Pass 3 is reserved; Pass 4 dispatches to forecast load (operational, sets neither schedules nor
prices); Pass 5 dispatches the units committed for Bid Load (Passes 1 and 2, non-fast-start blocked on at minimum
generation; Pass 2's fixed-block units excluded) and sets the LBMPs and the reserve and regulation shadow prices;
Pass 6 dispatches all committed resources with Pass 1's fixed-block units at maximum and sets the final schedules of
Fast-Start Resources. M-11 v10.1 §4.3.1 lists Passes 1, 2, 4 and 5. Tables: `timeline.dam.passes`,
`timeline.dam.schedule_only_passes`, `timeline.dam.price_setting_pass`.

**In the `Market`.** One run per pass (`dam_p<n>`), each a dispatch run; Pass 5's run publishes the energy, loss and
congestion components and the reserve prices. Passes carry commitments: 2 from 1; 4, 5 and 6 from 2 (which holds
Pass 1's). The pass numbers come from the tables; what each pass does is the tariff text above (`SPEC`).

**The pass driver is the shared `clearing.PassGraph`** (`graph`): carry-over across passes, the exclusion of Pass 2's
fixed-block units from Passes 5 and 6 (`Carry(exclude=..., others="dam_pass1")`), every network row on the day's
standard shortage-cost class (`penalty_table`: the legacy curve before 2023-11-14) and, in back-cast mode
(`PassGraph.backcast`), running only the price-setting pass on inferred commitments. Passes 1, 2, 4 and 5 are the
published sequence; Pass 6 sets final fast-start schedules only (`solve(only=PRICE_PASSES)` leaves it out).
`Pass 1's constraint set limiting Pass 5` is a pass-specific network rule for E3; E2 is a copper plate.
"""
from __future__ import annotations

from chatlmp_markets import Pass, Run

from dataclasses import replace
from datetime import date

from chatlmp_markets.clearing import Carry, PassGraph, PenaltyRule, PenaltyTable, SolveOptions

from . import Builder
from .fast_start_pricing import TRANSFORM, flexible
from .mitigation import as_bid

PENALTIES = "nyiso.tsc"
PRICES = ("energy", "loss", "congestion")

# pass number -> (demand, carry_from pass number or None, integers, transforms, mitigation, what it does)
SPEC = {
    1: ("bids", None, "free", (TRANSFORM,), "nyiso.amp.dam", "commitment and dispatch to Bid Load, with AMP 1A/1B/1C"),
    2: ("forecast_avg", 1, "free", (TRANSFORM,), None, "commitment for forecast load in excess of Bid Load"),
    4: ("forecast_avg", 2, "fixed", (), None, "dispatch to forecast load (operational; no schedules or prices)"),
    5: ("bids", 2, "fixed", (TRANSFORM,), None, "dispatch to Bid Load: settlement LBMPs and reserve prices"),
    6: ("bids", 2, "fixed", (TRANSFORM, "fixed_block_at_max"), None, "final schedules of Fast-Start Resources"),
}


# The published passes (MST 17.1.3; M-11 §4.3.1). Pass 6 sets schedules only.
PRICE_PASSES = ("dam_pass1", "dam_pass2", "dam_pass4", "dam_pass5")
SETTER = "dam_pass5"
FINAL = "dam_pass6"  # the final fast-start and fixed-block schedules
FIXED_BLOCK = "fixed_block_at_max"


def _numbers(value) -> list[int]:
    if isinstance(value, int):
        return [value]
    return [int(x) for x in str(value).split(";") if x.strip()]


def pass_numbers(r) -> tuple[list[int], int]:
    """(every day-ahead pass number in order, the price-setting pass) from the tables."""
    nums = sorted(set(_numbers(r.v("timeline.dam.passes")) + _numbers(r.v("timeline.dam.schedule_only_passes"))))
    setter = int(r.v("timeline.dam.price_setting_pass"))
    unknown = [n for n in nums if n not in SPEC]
    if unknown or setter not in nums:
        raise ValueError(f"day-ahead passes {nums} (price-setting {setter}): no rule for {unknown or setter}")
    return nums, setter


def build(r, reserve_products: tuple[str, ...]) -> tuple[tuple[Run, ...], tuple[Pass, ...]]:
    nums, setter = pass_numbers(r)
    runs, passes = [], []
    for n in nums:
        demand, carry, integers, transforms, mitigation, _what = SPEC[n]
        publishes = frozenset((*PRICES, *reserve_products)) if n == setter else frozenset()
        runs.append(Run(f"dam_p{n}", "dispatch", transforms, PENALTIES, integers,
                        None, publishes))  # one run per pass: carry-over is Pass.carry_from
        passes.append(Pass(f"dam_pass{n}", demand, "carry" if carry else "free", f"dam_pass{carry}" if carry else None,
                           (f"dam_p{n}",), mitigation, n == setter))
    return tuple(runs), tuple(passes)


class FixedBlockAtMax:
    """Pass 6's transform: Pass 1's fixed-block units run at their maximum (MST 17.1.3). A unit that is off is left
    alone."""

    def __init__(self, units=()):
        self.units = tuple(sorted(units))

    def __call__(self, problem, ctx):
        done = []
        for oid in self.units:
            o = problem.offers.get(oid)
            if o is None or o.three_part is None or o.three_part.status == "off":
                continue
            problem.replace_offer(replace(o, three_part=replace(o.three_part, min_mw=o.hi)))
            done.append(oid)
        ctx.notes[FIXED_BLOCK] = done
        return problem


# the standard (non-zero, default-margin) Transmission Shortage Cost class by regime, newest first
STANDARD_CLASSES = ("tsc", "tsc_legacy")


def standard_class(market, day: date | None = None) -> str:
    """The standard Transmission Shortage Cost class in `market` (the market of one day, `market.on(day)`): the
    six-step `tsc` from 2023-11-14, the legacy two-step `tsc_legacy` before (MST 17.1.4)."""
    have = {c.id for c in market.penalty_classes}
    for cid in STANDARD_CLASSES:
        if cid in have:
            return cid
    on = f" on {day}" if day else ""
    raise ValueError(f"no Transmission Shortage Cost curve is in force in the market{on}: its penalty classes are "
                     f"{sorted(have) or 'none'}; the tables start the curve on 2017-06-20 (MST 17.1.4, FID1271)")


def penalty_table(market, day: date | None = None) -> PenaltyTable:
    """Every network row of a pass carries the standard Transmission Shortage Cost class of the market's day
    (`standard_class`); a facility with another CRM or an Identified Facility names its class on the `Row`."""
    return PenaltyTable(PENALTIES, (PenaltyRule("*", "*", standard_class(market, day)),))


def graph(market, table, day: date, *, fast_start=(), fixed_blocks: frozenset[str] = frozenset(),
          mitigation=as_bid, options: SolveOptions | None = None) -> PassGraph:
    """The day-ahead `PassGraph` on `day`: `market` is the market as resolved for that day (`market.on` then
    `model.dated.resolve`, so its penalty classes hold that day's bands). `fast_start` are the Fast-Start Resources'
    offer ids, `fixed_blocks` the Fixed Block Units' offer ids. MST 17.1.3: Fixed Block Units committed in Pass 2 are
    left out of Passes 5 and 6, so both take every fixed block's commitment from Pass 1 (`Carry(exclude=...,
    others="dam_pass1")`), and Pass 6 holds the ones Pass 1 committed at maximum (`FixedBlockAtMax` skips those that
    are off). Mitigation defaults to as-bid (`mitigation.as_bid`), because the reference levels are not public."""
    opts = options or SolveOptions(classes=market.penalty_classes)
    from_pass1 = Carry(exclude=frozenset(fixed_blocks), others="dam_pass1")
    carry = {p.id: from_pass1 for p in market.da_passes if p.id in (SETTER, FINAL)}
    return PassGraph(market, "da", transforms={TRANSFORM: flexible(fast_start, table, "da", day),
                                               FIXED_BLOCK: FixedBlockAtMax(fixed_blocks)},
                     tables={PENALTIES: penalty_table(market, day)}, options=opts,
                     mitigations={"nyiso.amp.dam": mitigation}, carry=carry)


def solve_day(market, table, day: date, problems, demand, **kw) -> dict:
    """One `PassGraph.solve` per hour of `problems` {hour: Problem} with `demand` {hour: {source: Demand}}, passes 1, 2,
    4 and 5 only (a `Problem` is one interval): {hour: GraphResult}."""
    g = graph(market, table, day, **kw)
    return {h: g.solve(p, demand[h], only=PRICE_PASSES) for h, p in problems.items()}


BUILDERS = (
    Builder("nyiso.dam.passes", graph, ("timeline.dam.passes", "timeline.dam.schedule_only_passes",
                                        "timeline.dam.price_setting_pass"),
            doc="the day-ahead pass graph"),
)
