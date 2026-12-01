"""CAISO's runs and passes on the shared clearing core: `Market.runs` names penalty
tables and transforms, and this module gives them their meaning on `clearing.Chain` and `clearing.PassGraph`.

**The tables.** `ifm`, `rtm` and `ruc`, each `.scheduling` and `.pricing`, from `rules.penalties`. Under the soft or
hard energy bid cap regime (the `.soft` and `.hard` tables); `ruc` has one set. **Which regime** (Tariff 27.4.3.3):
- **IFM: one regime for the trading day**, hard for all its hours when any hour has an energy bid above the soft cap
  accepted in bid validation (30.7.12) or a Maximum Import Bid Price above it (`day_regime`, through
  `penalties.regime`). The caller decides it from the whole day and passes `regime=` to `chain` or `graph`.
- **RTM**: hard for every run of a trading day whose IFM was hard (`regime="hard"`); otherwise, `regime="soft"`
  included, per run, for all its intervals when the condition holds in any (27.4.3.3(b)): `clearing.CapRegime` on the
  run's problem.
- With no `regime=`, every IFM and RTM run decides from its own problem (`CapRegime`, `basis="accepted"`): right for one
  RTM run, not for an IFM day of several hours.

**The transforms** (`Run.transforms`):
- `scheduling_parameters`: the scheduling run's energy balance and AS shortage prices, by regime.
- `slack_around_scheduling_solution`: the pricing run keeps the scheduling run's relaxations as bounded slack (a `clearing.Relaxation`, BPM-MO
  6.6.5.4). The range is not numeric in the BPM (`regime.pricing_run.slack_range`, a text row); `delta` is the engine's
  default 1 MW.
- `pricing_parameters`: the pricing run's energy shortage price and scarcity curves, by regime.
- `per_baa_balance`: nothing: `Problem` already has one balance per area.
- `no_intra_baa_transmission`: the EDAM RSE drops network rows.
- `dcpa_scenarios`, `short_start_commitment`: raise `NeedsEngine`; MPM and STUC wait for mitigation and multi-interval look-ahead, and a back-cast of
  the price-setting pass never runs them.

**Energy balance** (`energy_prices`): IFM and RTM scheduling at `penalty.<market>.energy_balance.scheduling`, pricing at
`penalties.energy_shortage_price`; RUC at its own under- and over-procurement rows in both runs (the shortage price and,
negated, the surplus price).

**Reserve requirements** are priced by the curve their Market requirement names (`Requirement.curve`): the scheduling
run at that curve's penalty constraint (`SCHEDULING_CONSTRAINT`), the pricing run at the scarcity curve. A requirement
whose curve is None, or not a scarcity curve (`ir.procurement_curve`, `frp.surplus_curve`), stays hard.

**Dates.** Every lookup is dated: a penalty, a curve or a table row with no value on the day raises `MissingParam`
naming the key (AGENTS.md: a lookup earlier than a key's first row fails loudly). Most IFM, RUC and RTM penalty rows
start 2026-09-29 (BPM-MO V107), so an earlier day does not clear here.

**Not read:** the energy shortage price in the hard regime is the hard cap when the BAA's infeasibility is not known;
the threshold rule needs per-BAA relaxation thresholds the tables hold for only 12 BAAs (H13).
"""
from __future__ import annotations

import math
from collections.abc import Iterable
from datetime import date

from chatlmp_markets.clearing import (AreaPrices, CapRegime, Chain, DemandCurve, PassGraph, PenaltyRule, PenaltyTable,
                                      RequirementCurves, Relaxation, SolveOptions)
from chatlmp_markets.model.dated import resolve

from ..rules import NeedsEngine, penalties, reader, reserves
from ..tables import table

MARKETS = ("ifm", "ruc", "rtm")
# the penalty constraint of each AS curve's scheduling run (BPM-MO V107, Market Parameter Values)
SCHEDULING_CONSTRAINT = {"scarcity.reg_up": "as_min_reg", "scarcity.reg_down": "as_min_reg",
                         "scarcity.spin": "as_min_spin", "scarcity.non_spin": "as_min_non_spin",
                         "scarcity.upward_sum": "as_max_upward"}


def _penalty_table(table_id: str, which: penalties.Regime | None, day: date) -> PenaltyTable:
    constraints = penalties.table(table_id, which or "soft", day)
    name = table_id if which is None else f"{table_id}.{which}"
    return PenaltyTable(name, tuple(PenaltyRule(c, "*", penalties.class_id(table_id, c, which or "soft"))
                                    for c in sorted(constraints)))


def day_regime(day: date, offers: Iterable, max_import_bid_price: float | None = None) -> penalties.Regime:
    """The IFM's regime for a trading day (Tariff 27.4.3.3(a)): hard when any energy bid of the day (the curves of
    `offers`, every hour's) is priced above the soft cap, or the Maximum Import Bid Price of any IFM hour is.

    "Accepted ... pursuant to Section 30.7.12" is bid validation (Section 30 as of 2026-05-01, 30.7.12 "Validation of
    Bids in Excess of Soft Energy Bid Cap"), so the bids decide, not their awards."""
    top = max((float(p) for c in offers for _, p in c.points), default=None)
    return penalties.regime(day, top, max_import_bid_price)


def _fixed(market: str, regime: penalties.Regime | None) -> bool:
    """Whether the trading day's regime fixes a market's runs: the IFM's either way; the RTM's only when the IFM was
    hard, since a soft IFM day leaves each RTM run to its own trigger (Tariff 27.4.3.3(b)); RUC has one set."""
    return market == "ifm" and regime is not None or market == "rtm" and regime == "hard"


def tables(day: date, regime: penalties.Regime | None = None) -> dict:
    """The penalty tables of a day, by the ids the Market's runs name: with `regime`, the IFM's and RTM's are that
    regime's; without, each run decides from its problem (module docstring)."""
    r = reader(day)
    trigger = r.number("regime.hard_cap.trigger.cost_verified_bid_above")
    out: dict = {"edam_rse": None}  # the RSE's penalties are not in the tables (gap G3 in params/KEYS.md)
    for market in MARKETS:
        for run in ("scheduling", "pricing"):
            tid = f"{market}.{run}"
            if market == "ruc":
                out[tid] = _penalty_table(tid, None, day)
                continue
            out[f"{tid}.soft"], out[f"{tid}.hard"] = _penalty_table(tid, "soft", day), _penalty_table(tid, "hard", day)
            out[tid] = (out[f"{tid}.{regime}"] if _fixed(market, regime)
                        else CapRegime(f"{tid}.soft", f"{tid}.hard", threshold=trigger, basis="accepted"))
    return out


def energy_prices(day: date, market: str, run: str, which: penalties.Regime) -> tuple[float, float | None]:
    """A run's energy balance: (shortage price, surplus price or None to keep the area's). IFM and RTM scheduling at
    the energy-balance penalty, pricing at the energy shortage price; RUC at its under- and over-procurement rows
    (BPM-MO V107, RUC table), the surplus price negated. A day before a key's first row raises `MissingParam`."""
    if market == "ruc":
        return (penalties.penalty("ruc", "energy_balance_under_procurement", run, which, day),
                -penalties.penalty("ruc", "energy_balance_over_procurement", run, which, day))
    if run == "scheduling":
        return penalties.penalty(market, "energy_balance", "scheduling", which, day), None
    return penalties.energy_shortage_price(day, which, market=market), None


def _as_curve(curve_id: str | None, day: date, which: penalties.Regime, market: str, run: str) -> DemandCurve | None:
    """A requirement's shortage curve from its Market curve id: one step at the scheduling penalty, or the scarcity
    curve for pricing; None (hard) when the curve id names no curve built here."""
    if curve_id is None or not curve_id.startswith("scarcity."):
        return None
    if run == "scheduling":
        c = SCHEDULING_CONSTRAINT.get(curve_id)
        if c is None:
            raise KeyError(f"no scheduling penalty is known for the curve {curve_id!r} (clearing.SCHEDULING_CONSTRAINT)")
        return DemandCurve(((math.inf, penalties.penalty(market, c, "scheduling", which, day)),))
    return demand_curve(reserves.scarcity_curve(curve_id, day, which))


def demand_curve(steps) -> DemandCurve:
    """The shared step curve of a CAISO scarcity curve: `(upper shortage MW or None, $/MW)` steps as widths."""
    viol, last = [], 0.0
    for upper, price in steps:
        width = math.inf if upper is None else float(upper) - last
        last = last if upper is None else float(upper)
        viol.append((width, float(price)))
    return DemandCurve(tuple(viol))


def _regime(table_id: str, tabs: dict, problem, source) -> penalties.Regime:
    cap = tabs.get(table_id)
    return "hard" if isinstance(cap, CapRegime) and cap.is_hard(problem, source) else "soft"


def transforms(day: date, tabs: dict | None = None, *, market=None, regime: penalties.Regime | None = None) -> dict:
    """The transforms of a day, by the names the Market's runs use (module docstring). `market` gives each reserve
    requirement its curve (a problem with requirements needs it); `regime` fixes the IFM's and RTM's."""
    tabs = tabs if tabs is not None else tables(day, regime)
    curve_of = {q.id: q.curve for q in market.requirements} if market is not None else None

    def set_prices(problem, ctx, run_kind: str):
        mkt = ctx.run.penalties.split(".")[0]
        which = regime if _fixed(mkt, regime) else _regime(ctx.run.penalties, tabs, ctx.base, ctx.source)
        ctx.notes[f"{run_kind}_regime"] = which
        cap, floor = energy_prices(day, mkt, run_kind, which)
        problem = AreaPrices(cap=float(cap), floor=None if floor is None else float(floor))(problem, ctx) or problem
        curves = {}
        for rid in problem.reserves.requirements:
            if curve_of is None or rid not in curve_of:
                raise KeyError(f"requirement {rid!r} is not one of the Market's requirements, so its shortage price "
                               f"is not known (pass the Market to clearing.transforms)")
            c = _as_curve(curve_of[rid], day, which, mkt, run_kind)
            if c is not None:
                curves[rid] = c
        if curves:
            problem = RequirementCurves(curves)(problem, ctx) or problem
        return problem

    def no_rows(problem, ctx):
        problem.rows = {k: v for k, v in problem.rows.items() if v.kind != "constraint"}
        return problem

    def waits(rule: str, feature: str):
        def fail(problem, ctx):
            raise NeedsEngine(rule, feature, "a back-cast of the price-setting pass does not run this")
        return fail

    return {
        "scheduling_parameters": lambda p, c: set_prices(p, c, "scheduling"),
        "slack_around_scheduling_solution": Relaxation("bounded_slack", also=frozenset({"balance", "requirement"})),
        "pricing_parameters": lambda p, c: set_prices(p, c, "pricing"),
        "per_baa_balance": lambda p, c: p,
        "no_intra_baa_transmission": no_rows,
        "dcpa_scenarios": waits("clearing.dcpa_scenarios", "F15 (mitigation what-if)"),
        "short_start_commitment": waits("clearing.short_start_commitment", "F9 (multi-interval look-ahead)"),
    }


def options(market, day: date) -> SolveOptions:
    return SolveOptions(classes=resolve(market, table(), day).penalty_classes)


def chain(market, pass_id: str, day: date, regime: penalties.Regime | None = None) -> Chain:
    """One pass as a `clearing.Chain` of its runs on `day` (`market`: as in force that day; `regime`: the trading
    day's, module docstring)."""
    tabs = tables(day, regime)
    return Chain.for_pass(market, pass_id, transforms=transforms(day, tabs, market=market, regime=regime), tables=tabs,
                          options=options(market, day))


def _no_mitigation(ctx):
    raise NeedsEngine("clearing.dcpa", "F15 (mitigation what-if)", "the DCPA test is not implemented here")


def graph(market, process: str, day: date, regime: penalties.Regime | None = None) -> PassGraph:
    """A market process as a `clearing.PassGraph` on `day` (`regime`: the trading day's, module docstring)."""
    tabs = tables(day, regime)
    return PassGraph(market, process, tables=tabs, transforms=transforms(day, tabs, market=market, regime=regime),
                     options=options(market, day), mitigations={"dcpa": _no_mitigation})


__all__ = ["SCHEDULING_CONSTRAINT", "chain", "day_regime", "demand_curve", "energy_prices", "graph", "options",
           "tables", "transforms"]
