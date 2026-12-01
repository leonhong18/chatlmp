"""The DAM three-pass orchestrator, pre-dispatch and the real-time look-ahead (features F5, F8, F9).

Sources: MR Ch.7 App. 7.5 s.2.1 and s.9-21 (DAM: Pass 1 market commitment and mitigation, Pass 2 reliability
scheduling on the peak forecast, Pass 3 scheduling and pricing with Pass 2's commitments; each pass is a scheduling
MIP and a pricing LP with the binaries fixed, s.9.3.1); App. 7.5A s.2.1 (PD: hourly, one pass, look-ahead to the end
of the day, or of the next day for the 20:00-23:00 EST runs); App. 7.6 s.2.1 (RT: the dispatch interval plus ten
five-minute intervals). Rows `timeline.dam.*`, `timeline.pd.*`, `timeline.rt.*`.

The pass and run records themselves are in `market.py`. This module holds what a run needs at solve time.

**What-if only.** Replaying the DAM is impossible (offers are never published: `data_terms.offers_published`), so
`run_dam` and `graph` take assumed offers and demand. They wire the Market's passes onto the shared `PassGraph`: each
pass is a scheduling MIP and a pricing LP on the chain's own penalty tables and reserve demand curves (MM 4.3 App. A);
the pricing LP takes the scheduling MIP's inputs (its offers, mitigated or not, and fixed intertie schedules); Pass 2
keeps Pass 1's commitments as a floor on the peak forecast; Pass 3 is fixed at Pass 2's on the average forecast and
sets the prices, which the IESO clip and re-split then post-process (`rules.clipping` at delivery points, `clip_node`
at intertie zones), with the reserve prices clipped to [ORPrcFlr, MORP]. Pre-dispatch and real time run through
`graph(market, "rt", ...)`, which honours Pass 3's commitments (`Pass.carry_da`).

Honest limits of a what-if: the DAM and RT look-ahead is not modelled here (a `Problem` is one interval, multi-interval
coupling is M11), so `run_dam` is a sequence of single hours, with hour-to-hour NISL carried between them
(`run_dam_day`; hour 1 is free of it when the IESO disregards it there). Mitigation only runs when the caller gives
reference levels or a hook. The Pass 2 objective is the
total cost at the peak forecast, not IESO's "cost of additional commitments". Lamination eligibility is noted, not
applied (it needs offer laminations, F21).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date

from collections.abc import Callable, Mapping
from dataclasses import replace

from chatlmp_markets.clearing import (AreaPrices, Demand, GraphResult, PassGraph, Problem, RequirementCurves, Row,
                                      SolveOptions, intertie_split)

from . import interchange, penalties
from .caps import bounds
from .clipping import check_rules, clip
from .reserves import clip_price, demand_curve


@dataclass(frozen=True)
class Horizon:
    interval_min: int
    intervals: int  # the dispatch interval plus the look-ahead intervals

    @property
    def minutes(self) -> int:
        return self.interval_min * self.intervals


def rt_horizon(table, day: date) -> Horizon:
    """The RT multi-interval horizon: `timeline.rt.interval` minutes, the dispatch interval plus
    `timeline.rt.lookahead_intervals` more (55 minutes)."""
    return Horizon(int(table.value("timeline.rt.interval", day)),
                   1 + int(table.value("timeline.rt.lookahead_intervals", day)))


def dam_pass_demands(table, day: date) -> tuple[str, ...]:
    """The demand basis of each DAM pass, in pass order (`timeline.dam.passN.demand`)."""
    n = int(table.value("timeline.dam.passes", day))
    return tuple(str(table.value(f"timeline.dam.pass{i}.demand", day)) for i in range(1, n + 1))


def pd_lookahead_hours(table, day: date, run_hour_ending: int) -> int:
    """How many hours a pre-dispatch run looks ahead: the rest of the dispatch day, plus all of the next day for the
    20:00-23:00 EST runs (`timeline.pd.lookahead_early_runs`, `_late_runs`)."""
    late = run_hour_ending >= 21  # the run at 20:00 EST ends hour 21
    key = "timeline.pd.lookahead_late_runs" if late else "timeline.pd.lookahead_early_runs"
    rule = str(table.value(key, day))
    rest = 24 - run_hour_ending + 1
    if rule == "remaining_hours_of_current_day":
        return rest
    if rule == "remaining_hours_of_current_day_plus_next_day":
        return rest + 24
    raise ValueError(f"{key} on {day} reads {rule!r}; rules/passes.py implements the two current rules: update it")


def _note(name: str, text: str):
    def transform(problem, ctx):
        ctx.notes[name] = text
    return transform


def _replace_offers(offers: Mapping | None, name: str):
    def transform(problem, ctx):
        if not offers:
            ctx.notes[name] = "none given"
            return None
        for oid, offer in offers.items():
            was = problem.offers.get(oid)
            if was is None:
                continue
            if was.three_part is not None and offer.three_part is not None:
                offer = replace(offer, three_part=replace(offer.three_part, status=was.three_part.status))
            problem.replace_offer(offer)
    return transform


def _energy_penalties(table, day: date):
    def transform(problem, ctx):
        t = ctx.run.penalties
        return AreaPrices(cap=float(table.value(f"penalties.{t}.energy_under", day)),
                          floor=float(table.value(f"penalties.{t}.energy_over", day)), areas=("ONT",))(problem, ctx)
    return transform


def _fixed_schedules(schedules: Mapping[str, float] | None):
    def transform(problem, ctx):
        for link, mw in (schedules or {}).items():
            problem.add_row(Row(f"schedule:{link}", {}, mw, lower=mw, links={link: 1.0}, kind="aggregate", cls="schedule",
                                hard=True))
    return transform


def _reserve_curves(market, table, day: date):
    """Each run's own reserve demand curves (MM 4.3 App. A): the scheduling run's flat penalties (Table A-1), the
    pricing run's Table A-3 laminations scaled to the requirement. A problem requirement takes the curve of the
    Market requirement whose id it carries (`tot10s`, or `regmin10r:<region>` from `reserves.regional_requirements`),
    whatever curve the caller gave it; a requirement the Market does not name keeps its own."""
    by_id = {q.id: q for q in market.requirements}

    def transform(problem, ctx):
        curves = {}
        for rid, req in problem.reserves.requirements.items():
            q = by_id.get(rid.split(":", 1)[0])
            if q is None or q.curve is None:
                continue
            curves[rid] = demand_curve(q.curve, ctx.run.penalties, table, day, req.quantity)
        if not curves:
            return None
        ctx.notes["reserve_curves"] = {"table": ctx.run.penalties, "requirements": sorted(curves)}
        return RequirementCurves(curves)(problem, ctx)
    return transform


def transforms(table, day: date, *, market, reference: Mapping | None = None, mitigated: Mapping | None = None,
               schedules: Mapping[str, float] | None = None) -> dict:
    """The Market's run transforms (module docstring): `reference` and `mitigated` are assumed {offer id: Offer}
    replacing offers in Pass 1's reference-level and mitigated runs and Pass 3; `schedules` {link: MW} fixes RT's
    intertie flows at PD's. A pricing run takes its scheduling run's input transforms (`market.INPUT_TRANSFORMS`), so
    it prices the offers and flows that run cleared."""
    return {
        "energy_penalties": _energy_penalties(table, day),
        "reserve_curves": _reserve_curves(market, table, day),
        "lamination_eligibility": _note("lamination_eligibility", "not applied: needs offer laminations (F21)"),
        "reference_levels": _replace_offers(reference, "reference_levels"),
        "mitigated_offers": _replace_offers(mitigated, "mitigated_offers"),
        "reliability_commitment": _note("reliability_commitment", "Pass 2 is the total cost on the peak forecast, with "
                                        "Pass 1's commitments as a floor"),
        "schedule_interties": _note("schedule_interties", "interties are endogenous in the what-if"),
        "fixed_intertie_schedules": _fixed_schedules(schedules),
        "pd_icp": _note("pd_icp", "the RT intertie price carries PD's ICP after the solve (rt_intertie_lmp)"),
    }


def _no_mitigation(_ctx):
    return None


def graph(market, process: str, table, day: date, *, reference: Mapping | None = None, mitigated: Mapping | None = None,
          schedules: Mapping[str, float] | None = None, mitigations: Mapping | None = None,
          options: SolveOptions | None = None) -> PassGraph:
    """The shared `PassGraph` of one process (`da` or `rt`) on the IESO market as resolved on `day`."""
    hooks = {"ieso.mitigation.dam": _no_mitigation, "ieso.mitigation.pd": _no_mitigation, **dict(mitigations or {})}
    return PassGraph(market, process, tables=penalties.tables(), mitigations=hooks,
                     transforms=transforms(table, day, market=market, reference=reference, mitigated=mitigated,
                                           schedules=schedules),
                     options=options or SolveOptions(classes=market.penalty_classes))


@dataclass(frozen=True)
class DamResult:
    """A what-if three-pass DAM: the passes (`graph`), the price-setting pass's prices after IESO's clip and re-split
    (`prices`, {node: {"energy", "loss", "congestion", ..., "lmp"}}, keeping the unclipped ones in `raw`; an intertie
    zone's node also carries "ext_congestion" and "nisl"), and its operating reserve prices {node: {product: C$/MW}}
    clipped to [ORPrcFlr, MORP] (`reserve_prices`, the unclipped ones in `raw_reserve_prices`; empty when the problem
    has no reserve products)."""

    graph: GraphResult
    prices: dict
    raw: dict
    assumed: bool = True  # every input is assumed: offers are never public
    reserve_prices: dict = field(default_factory=dict)
    raw_reserve_prices: dict = field(default_factory=dict)


INTERTIE = ("ext_congestion", "nisl")  # the components of an intertie price's ICP (App. 7.5 s.23.3.2.1.7-23.3.2.1.8)
_INTERNAL = ("energy", "loss", "congestion")


def clip_node(comp: Mapping[str, float], floor: float, cap: float, *, nisl_pen: float | None = None) -> dict[str, float]:
    """IESO's clip and re-split of one node's assembled prices. A delivery point (no ICP components) follows
    `rules.clipping.clip` (App. 7.5 s.23.3.1.3-23.3.1.6). An intertie zone's price (with "ext_congestion" and "nisl")
    follows s.23.3.2.3-23.3.2.7 (`_clip_intertie`), which bounds the NISL part by `nisl_pen` (NISLPen,
    `penalties.pric.nisl`). Components outside the identity are kept and the LMP and any "total" move with it."""
    tie = any(k in comp for k in INTERTIE)
    if tie:
        if nisl_pen is None:
            raise ValueError("an intertie price's clip bounds its NISL part by NISLPen (App. 7.5 s.23.3.2.6): pass "
                             "nisl_pen= (penalties.pric.nisl)")
        out = _clip_intertie(comp, floor, cap, float(nisl_pen))
    else:
        pref, loss, cong = (float(comp.get(k, 0.0)) for k in _INTERNAL)
        c = clip(pref, loss, cong, loss / pref if pref else 0.0, floor, cap)
        out = {"energy": c.pref, "loss": c.loss, "congestion": c.congestion, "lmp": c.lmp}
    parts = _INTERNAL + (INTERTIE if tie else ())
    rest = float(comp["lmp"]) - sum(float(comp.get(k, 0.0)) for k in parts)  # components outside the identity
    out["lmp"] += rest
    if "total" in comp:
        out["total"] = out["lmp"] + float(comp["total"]) - float(comp["lmp"])
    return {**comp, **out}


def _clip_intertie(comp: Mapping[str, float], floor: float, cap: float, nisl_pen: float) -> dict[str, float]:
    """App. 7.5 s.23.3.2.3-23.3.2.7 on an intertie zone's initial prices: ExtLMP = IntLMP + ICP, IntLMP = PRef + PLoss
    + PIntCong, ICP = PExtCong + PNISL.

    1. Only when InitExtLMP is outside [floor, cap] (s.23.3.2.3): the border price and its components are clipped and
       re-split as at a delivery point (s.23.3.1.3-23.3.1.6, InitLMP = InitIntLMP), and ExtLMP is clipped
       (s.23.3.2.4). Otherwise both keep their initial values.
    2. If ExtLMP = IntLMP, PExtCong = PNISL = 0 (s.23.3.2.5). Otherwise (s.23.3.2.6) PNISL = (ExtLMP - IntLMP) x
       InitPNISL / (InitPNISL + InitPExtCong), bounded to [-NISLPen, NISLPen], and PExtCong takes the rest."""
    pref, loss, cong, ext, nisl = (float(comp.get(k, 0.0)) for k in _INTERNAL + INTERTIE)
    init_int = pref + loss + cong
    init_icp = ext + nisl
    init_ext = init_int + init_icp
    if floor <= init_ext <= cap:
        pref1, loss1, cong1, int_lmp, ext_lmp = pref, loss, cong, init_int, init_ext
    else:
        c = clip(pref, loss, cong, loss / pref if pref else 0.0, floor, cap)
        pref1, loss1, cong1, int_lmp = c.pref, c.loss, c.congestion, c.lmp
        ext_lmp = min(max(init_ext, floor), cap)
    gap = ext_lmp - int_lmp
    if math.isclose(gap, 0.0, abs_tol=1e-9) or init_icp == 0.0:  # s.23.3.2.5 (no ICP to split: the two are equal)
        ext1 = nisl1 = 0.0
    else:
        nisl1 = min(max(gap * nisl / init_icp, -nisl_pen), nisl_pen)
        ext1 = gap - nisl1
    return {"energy": pref1, "loss": loss1, "congestion": cong1, "ext_congestion": ext1, "nisl": nisl1,
            "lmp": int_lmp + ext1 + nisl1}


def intertie_prices(res: GraphResult, raw: Mapping[str, Mapping[str, float]], links) -> dict[str, dict[str, float]]:
    """The initial price of each intertie zone's node in the price-setting run, split IESO's way (App. 7.5 s.23.3.2.2):
    the border node's PRef, PLoss and PIntCong, the NISL rows' price (`intertie_split`), and PExtCong, the rest of the
    zone's price (the link's shadow price while the flow is off zero). Only the Market's radial interties count (`links`,
    their ids), as `interchange.add_interties` puts them on the problem: attached at one internal node, ending in the
    zone's area; any other link the caller adds is left alone. Day-ahead only: real time prices an intertie from
    pre-dispatch's ICP (`rt_intertie_lmp`)."""
    chain = res.result
    sol = chain.solutions[chain.publisher("energy")]
    p = sol.problem
    out: dict[str, dict[str, float]] = {}
    for lid, link in p.links.items():
        if lid not in links or link.at_a is None or link.at_b is not None:
            continue
        border = {k: float(raw[link.at_a].get(k, 0.0)) for k in _INTERNAL}
        nisl = float(intertie_split(sol, lid)["nisl"])
        for n, node in p.nodes.items():
            if node.area != link.b or n not in raw:
                continue
            lmp = float(raw[n]["lmp"])
            out[n] = {**border, "ext_congestion": lmp - sum(border.values()) - nisl, "nisl": nisl, "lmp": lmp,
                      "total": lmp}
    return out


def clipped_prices(res: GraphResult, table, day: date, *, market) -> tuple[dict, dict]:
    """(clipped, raw) prices of the price-setting pass, with the bounds and rule wording in force on `day`; the
    `market`'s intertie zones carry IESO's split (`intertie_prices`) and its clip."""
    check_rules(table, day)
    b = bounds(table, day)
    pen = float(table.value("penalties.pric.nisl", day))
    raw = res.prices()
    raw.update(intertie_prices(res, raw, {x.id for x in market.links}))
    return {n: clip_node(c, b.floor, b.cap, nisl_pen=pen) for n, c in raw.items()}, raw


def clipped_reserve_prices(res: GraphResult, table, day: date, *, market) -> tuple[dict, dict]:
    """(clipped, raw) operating reserve prices {node: {product: C$/MW}} of the price-setting pass at its delivery
    points: each product's price at the bus (the cascaded requirement duals, App. 7.5 s.23.4.1.2;
    `reserves.reserve_prices`) clipped to [ORPrcFlr, MORP] in force on `day` (s.23.4.1.3-23.4.1.4; `caps.orp_floor`,
    `caps.morp`). Nodes in the `market`'s intertie zones are left out: intertie reserve prices (s.23.4.2) are not
    modelled."""
    chain = res.result
    p = chain.quantities.problem
    products = [x for x in p.reserves.products]
    if not products:
        return {}, {}
    zones = {x.b for x in market.links}
    b = bounds(table, day)
    raw = {n: {k: float(chain.mcp(k, n)) for k in products} for n, node in p.nodes.items() if node.area not in zones}
    return {n: {k: clip_price(v, b.orp_floor, b.morp) for k, v in row.items()} for n, row in raw.items()}, raw


def run_dam(market, table, day: date, problem: Problem, *, forecast_avg: Demand, forecast_peak: Demand,
            reference: Mapping | None = None, mitigated: Mapping | None = None, mitigations: Mapping | None = None,
            options: SolveOptions | None = None) -> DamResult:
    """One hour of the three-pass DAM on assumed offers, for a what-if study only (module docstring)."""
    g = graph(market, "da", table, day, reference=reference, mitigated=mitigated, mitigations=mitigations, options=options)
    res = g.solve(problem, {"forecast_avg": forecast_avg, "forecast_peak": forecast_peak})
    if not res[res.setter].ok:
        raise ValueError(f"the what-if DAM did not solve: {res[res.setter].status}")
    prices, raw = clipped_prices(res, table, day, market=market)
    reserve, raw_reserve = clipped_reserve_prices(res, table, day, market=market)
    return DamResult(res, prices, raw, reserve_prices=reserve, raw_reserve_prices=raw_reserve)


def run_dam_day(market, table, day: date, hour: Callable[[int, Mapping | None], tuple], *,
                prior: Mapping[str, float] | None = None, **kw) -> dict[int, DamResult]:
    """Hours 1 to 24 of a what-if DAM. `hour(he, prior)` returns (problem, forecast_avg, forecast_peak) for hour-ending
    `he`, its NISL row built on `prior` link flows: the flows of the hour before, which for each later hour are the
    flows of the hour before's Pass 3.

    Hour 1 (MR Ch.7 s.4.2.1, `interchange.nisl_applies`): when the IESO disregards the NISL there
    (`interchange.nisl_hour1_exempt`), `hour` gets None and must build no NISL row (`add_interties(...,
    nisl_row=False)`); a problem that holds one is refused. When the NISL binds hour 1, its prior is `prior`, the link
    flows of the hour before the day, which must then be given."""
    nisl_rows = {g.id for g in market.injection_rows if g.kind == "nisl"}
    out: dict[int, DamResult] = {}
    for he in range(1, 25):
        applies = interchange.nisl_applies(table, day, he)
        if he == 1 and applies and prior is None:
            raise ValueError(f"the NISL binds hour 1 on {day} (interchange.nisl_hour1_exempt is false): give the link "
                             "flows of the hour before the day as prior=")
        problem, avg, peak = hour(he, prior if applies else None)
        held = [r for rid, r in problem.rows.items() if rid in nisl_rows]
        if not applies and held:
            raise ValueError(f"hour {he} on {day}: the IESO disregards the NISL here (interchange.nisl_hour1_exempt, "
                             "MR Ch.7 s.4.2.1), but the problem holds a NISL row; build it with nisl_row=False")
        unpriored = interchange.missing_prior(held, prior)
        if unpriored:
            raise ValueError(f"hour {he} on {day}: the NISL row covers {unpriored}, which the hour before's flows "
                             "(prior=) do not give; each would be read as 0 MW")
        out[he] = run_dam(market, table, day, problem, forecast_avg=avg, forecast_peak=peak, **kw)
        prior = dict(out[he].graph.quantities.flows)
    return out


def rt_intertie_lmp(internal: float, pd_icp: float) -> float:
    """An RT intertie price: the RT internal border price plus pre-dispatch's intertie congestion price (App. 7.6
    s.11.3.2.3)."""
    return internal + pd_icp
