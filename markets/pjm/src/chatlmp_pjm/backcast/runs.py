"""The market's runs and passes on the clearing core: `pass_graph(market, process, ...)` gives a
`chatlmp_markets.clearing.PassGraph` for `da` or `rt`, its run transforms, penalty tables and mitigation hooks named
as `market.py` names them.

    graph = pass_graph(on_day(day), "da", units=fast_start_units)
    res = graph.backcast(problem, {"bids": demand}, commitments, provenance="inferred")   # a day-ahead hour

**Penalty tables.** `da_dispatch` ($30,000) and `da_pricing` ($2,000) for internal and market-to-market rows alike
(OA Sch.1 §5.6.2), `rt` (internal $2,000, market-to-market the OA default), each from the day's `resolve`d classes
(`rules/penalties.py` maps table and class). `rac` has no cited factors, so its rows are hard. `market` must be
resolved: a class with no bands fails to clear, so use `market.on_day`. A network row must say its class (`internal`
or `m2m`, `penalties.CLASSES`): a row at the engine's default class `base`, or any other class, would match no table
and clear hard, so it is refused by name (`hard=True` or a `penalty` keeps a row deliberately).

**Transforms.** `fast_start_integer_relaxation` is the shared `FastStartPricing` on the day's eligible units: composite
offers amortized over one hour day ahead (M11 §5.2.7.2, `fast_start.da_min_run_hours`) and over the minimum run time,
in twelfths of an hour, in real time (M11 §2.7.1), only during the minimum run time (each unit's `elapsed_min`). The
$2,000 composite cap is PJM's (`_CompositeCap`): the adders are trimmed to what reaches $2,000 at economic maximum
(OA Sch.1 §2.4(e)(i), §2.4A(e)(i) day ahead; `rules.fast_start.cap_adders`), where the shared transform's own cap
would drop a whole component. The other transforms name steps with no public input (the AC SFT loop, look-ahead, the load-bias choice,
ramp state): they are `_Noted`, which clears unchanged and writes why in the run's notes, so a back-cast never reads
as having modelled them.

**Reserve price caps.** A product's price is the sum of the duals of the requirements it counts toward, capped per
product: synchronized at the sum of two penalty factors ($1,700), non-synchronized at 1.5 x the primary factor
($1,275), secondary at the 30-minute factor ($850) (OA Sch.1 §3.2.3A(d), §3.2.3A.001(c), §3.2.3A.01(d);
`reserve_price_cap.*`). The tariff bounds the clearing price itself ("less than or equal to"), so the published MCP is
the cap where the summed duals exceed it (the shared `PassGraph(mcp_caps=)`, interface v3; `mcp(..., capped=False)`
reads the sum). The shared cap applies after the solve, to the MCP only: where a product above its cap is held on a
unit whose energy and reserve fill its capacity, the uncapped price is in that node's LMP as well, and `solve` and
`backcast` raise `ReserveCapError` (a `RunError`, carrying the result) rather than publish that LMP. Below the caps a
clear is exact.

**TPS.** The three-pivotal-supplier hooks are no-ops on every pass, replay and what-if alike: historical replays use the
prices that cleared (M11; `rules/tps.py`), and the test and schedule swap are not wired into any run.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from datetime import date

from chatlmp_markets import Market
from chatlmp_markets.clearing import Amortization, Eligibility, FastStartPricing, FastStartUnit, PassGraph
from chatlmp_markets.clearing.constraints import PenaltyRule, PenaltyTable
from chatlmp_markets.clearing.fast_start import FastStartError
from chatlmp_markets.clearing.passes import GraphResult
from chatlmp_markets.clearing.problem import Problem, SolveOptions
from chatlmp_markets.clearing.runs import RunError
from chatlmp_markets.params import MissingParam

from ..rules import fast_start as fast_start_rule
from ..rules import penalties
from ..tables import as_reads

RESERVE_PRODUCTS = ("synchronized", "nonsynchronized", "secondary")  # the products `reserve_price_cap.*` caps
CAP_TOL = 1e-6

_NOT_MODELLED = {
    "security_constrained_commitment": "commitment comes from the back-cast; no RSC multi-hour MILP here",
    "ac_sft_contingency_loop": "no AC contingency analysis on a copper plate",
    "forecast_demand": "RAC's forecast demand is its pass's own demand",
    "min_additional_startup_noload": "RAC's objective is what the pass solves",
    "regulation_and_inflexible_reserve_commitment": "ASO's regulation and inflexible-reserve commitment is not published",
    "multi_interval_lookahead": "IT SCED's look-ahead (M11 multi-interval engine) is not modelled",
    "achievable_target_ramp": "RT SCED's ramp state (state-estimator MW) is not published",
    "load_bias_cases": "RT SCED's load-bias variants are not published",
}


@dataclass(frozen=True)
class _Noted:
    """A run step with no public input: the problem clears unchanged, and the run's notes say why."""

    name: str

    def __call__(self, problem, ctx):
        ctx.notes.setdefault("not_modelled", {})[self.name] = _NOT_MODELLED[self.name]
        return None


def penalty_tables(market: Market) -> dict[str, PenaltyTable | None]:
    """The chain's penalty tables by `Run.penalties` id. A run with no cited factors (`rac`) keeps its rows hard."""
    out: dict[str, PenaltyTable | None] = {}
    for name, classes in penalties.TABLES.items():
        out[name] = None if classes is None else PenaltyTable(name, tuple(PenaltyRule(cls, "*", cid)
                                                                          for cls, cid in classes.items()))
    return out


def fast_start(t, day: date, units: Iterable[FastStartUnit], process: str) -> FastStartPricing:
    """The shared fast-start transform for the units PJM's rules mark (`rules/fast_start.py`): composite offers,
    integer relaxation, the $2,000 composite cap. `pass_graph` runs it through `_CompositeCap`, PJM's form of the
    cap; the shared transform alone keeps the components and clips each price at the cap (`cap_drop=()`)."""
    r = as_reads(t)
    eligibility = Eligibility(60 * float(r.value("fast_start.eligible_notify_plus_startup_max", day)),
                              60 * float(r.value("fast_start.eligible_min_run_or_min_down_max", day)))
    if process == "da":
        amort = Amortization("hour", fixed_min=60 * float(r.value("fast_start.da_min_run_hours", day)))
    else:
        amort = Amortization("twelfth_hour", floor_min=float(r.value("clock.lpc_interval", day)))
    return FastStartPricing(tuple(units), eligibility, "composite", amort,
                            cap=float(r.value("offer.fast_start_composite_cap", day)), cap_drop=())


@dataclass(frozen=True)
class _CompositeCap:
    """PJM's composite offer cap around the shared transform (OA Sch.1 §2.4(e)(i) real time, §2.4A(e)(i) day ahead):
    before the composite is built, each unit's amortized no-load and then start-up are trimmed so that the composite at economic
    maximum is at most the cap (`rules.fast_start.cap_adders`), and the trimmed $/MWh go back into the unit as costs.
    The shared transform then adds those adders to every segment and clips at the cap only what the incremental
    itself puts above it (§2.4(d), §2.4A(d)). Only units the shared transform prices as online fast-start units
    are trimmed. What was trimmed is in the run's notes (`fast_start_cap`)."""

    inner: FastStartPricing

    def __call__(self, problem: Problem, ctx):
        fs = self.inner
        units, trimmed = [], {}
        for u in fs.units:
            o = problem.offers.get(u.offer)
            if o is None or fs.cap is None:
                units.append(u)  # the shared transform names a missing offer
                continue
            tp = o.three_part
            if not (fs.eligibility.online(u) and (tp is None or tp.status in ("on", "relaxed"))):
                units.append(u)  # not priced at a composite (offline units never enter in PJM, M11 §2.1)
                continue
            su = float(u.startup if u.startup is not None else (tp.startup if tp is not None else 0.0))
            nl = float(u.no_load if u.no_load is not None else (tp.no_load if tp is not None else 0.0))
            mx = float(u.emergency_max if fs.emergency and u.emergency_max is not None else
                       u.eco_max if u.eco_max is not None else o.hi)
            try:
                asu, anl = fs.amortization.adders(su, nl, mx, u.min_run_min, u.elapsed_min)
            except FastStartError:
                units.append(u)  # the shared transform raises it for an eligible unit
                continue
            asu2, anl2 = fast_start_rule.cap_adders(fs.cap, _price_at(o, mx), asu, anl)
            if (asu2, anl2) != (asu, anl):
                h = fs.amortization.run_hours(u.min_run_min)
                trimmed[u.offer] = {"startup": [asu, asu2], "no_load": [anl, anl2]}
                # $/MWh back to $ per start and $/h; a start-up the run time no longer carries is 0 either way
                u = replace(u, startup=asu2 * mx * h if asu else su, no_load=anl2 * mx)
            units.append(u)
        if trimmed:
            ctx.notes.setdefault("fast_start_cap", {}).update(trimmed)
        return replace(fs, units=tuple(units))(problem, ctx)


def _price_at(o, mw: float) -> float:
    """The offer's incremental price at `mw` (its economic maximum); past its last segment, the last price."""
    x, price = o.lo, 0.0
    for s in o.pieces():
        if mw <= x + s.width + 1e-9:
            return float(s.price_at(max(mw - x, 0.0)))
        x, price = x + s.width, s.end_price
    return float(price)


class ReserveCapError(RunError):
    """A clear whose reserve prices exceed PJM's per-product caps (module docstring); `result` is the graph's result."""

    def __init__(self, message: str, result: GraphResult):
        super().__init__(message)
        self.result = result


class PjmPassGraph(PassGraph):
    """The shared `PassGraph` with PJM's refusals and its reserve price caps (module docstring). A network row whose
    class no penalty table prices is refused. Each product's published MCP is capped (`mcp_caps`: the shared
    `ChainResult.mcp`, interface v3); a clear is refused only where the cap cannot be applied to the published prices: a
    product above its cap held on a unit whose energy and reserve fill its capacity (the excess is then in that node's
    LMP too, which a cap on the MCP alone leaves standing), or a problem with reserve requirements on a day with no cap
    row. `caps(product)` gives a cap in $/MWh; it is read only for a problem that has reserve requirements, so a day
    before the cap rows (2022-10-01) clears energy alone."""

    def __init__(self, market, process: str, *, caps: Callable[[str], float], mcp_caps=None, **kw):
        super().__init__(market, process, mcp_caps=mcp_caps, **kw)
        self.caps = caps

    def solve(self, problem: Problem, demand, **kw) -> GraphResult:
        _check_classes(problem)
        return self._capped(super().solve(problem, demand, **kw), problem)

    def backcast(self, problem: Problem, demand, commitments, **kw) -> GraphResult:
        _check_classes(problem)
        return self._capped(super().backcast(problem, demand, commitments, **kw), problem)

    def _capped(self, res: GraphResult, problem: Problem) -> GraphResult:
        p = res.passes.get(res.setter)
        if p is None or not p.ok or p.result is None or not problem.reserves.requirements:
            return res
        over: dict[str, list[str]] = {}
        for product in RESERVE_PRODUCTS:
            if product not in problem.reserves.products or p.result.publisher(product) is None:
                continue
            try:
                cap = self.caps(product)
            except MissingParam as e:
                raise ReserveCapError(f"pjm {self.process} pass {res.setter!r}: no reserve price cap to check the "
                                      f"published {product} price against ({e}); refused rather than published "
                                      "uncapped", res) from None
            for node in problem.nodes:
                v = p.result.mcp(product, node, capped=False)
                if v > cap + CAP_TOL:
                    over.setdefault(product, []).append(f"{product} at {node} {v:,.2f} > cap {cap:,.2f}")
        coupled = _coupled(p.result, problem, set(over))
        if coupled:
            said = "; ".join(x for xs in over.values() for x in xs)
            raise ReserveCapError(
                f"pjm {self.process} pass {res.setter!r}: the reserve price cap binds ({said}) on a unit whose energy "
                f"and reserve fill its capacity ({', '.join(coupled[:5])}), so the uncapped reserve price is in its "
                "node's LMP too. PJM caps each product's summed requirement prices (OA Sch.1 §3.2.3A(d), §3.2.3A.001(c), "
                "§3.2.3A.01(d)); the shared clearing core caps the published MCP after the solve but not the LMP built "
                "on the summed duals, so this clear would publish an LMP above PJM's rule. Refused: clear fewer "
                "requirements per product (the shared clearing core does not cap the LMP yet).", res)
        return res


def _coupled(result, problem: Problem, products: set[str]) -> list[str]:
    """The resources holding a product of `products` where the energy price may carry that product's (uncapped) price
    in the price-setting run: a unit whose dispatch and reserve awards fill its capacity (its maximum times its
    commitment level, which a relaxed fast-start unit holds below 1) while its award of the product is below what it
    offered, so the shared capacity, not the reserve offer, limits the award. A unit whose award sits at its own reserve
    offer is limited by that offer, and the LMP is set elsewhere. A resource that is not an energy offer (a load holding
    reserve) cannot be told apart here, so it counts as coupled: refused rather than published wrong."""
    if not products:
        return []
    rid = result.chain.price_run()
    sol = result.solutions[rid] if rid in result.solutions else result.quantities
    held: dict[str, float] = {}
    for (unit, _pid), mw in sol.reserve.items():
        held[unit] = held.get(unit, 0.0) + float(mw)
    out = []
    for (unit, pid), mw in sol.reserve.items():
        if pid not in products or mw <= CAP_TOL or unit in out:
            continue
        o = problem.offers.get(unit)
        if o is None:
            out.append(unit)
            continue
        level = float(sol.commitment_level.get(unit, sol.commitment.get(unit, 1)))
        full = float(sol.dispatch.get(unit, 0.0)) + held[unit] >= o.hi * level - 1e-6
        ro = problem.reserves.offers.get((unit, pid))
        at_own_offer = ro is not None and mw >= float(ro.mw) - 1e-6
        if full and not at_own_offer:
            out.append(unit)
    return out


def _check_classes(problem: Problem) -> None:
    bad = sorted((rid, r.cls) for rid, r in problem.rows.items()
                 if r.kind == "constraint" and not r.hard and r.penalty is None and r.cls not in penalties.CLASSES)
    if bad:
        rows = ", ".join(f"{rid!r} has class {cls!r}" for rid, cls in bad[:5])
        raise RunError(f"pjm: network row {rows}{', ...' if len(bad) > 5 else ''}: PJM's penalty tables price the "
                       f"classes {', '.join(sorted(penalties.CLASSES))} (OA Sch.1 §5.6.2), so such a row would clear "
                       "hard. Set Row.cls, or hard=True to keep it hard on purpose.")


def pass_graph(market: Market, process: str, day: date, *, table=None, units: Iterable[FastStartUnit] = (),
               time_limit: float = 300.0) -> PjmPassGraph:
    """The `PassGraph` of a process (module docstring). `market` is the resolved market on `day`; `table` the parameter
    table (a `Reads` or None for the package's)."""
    r = as_reads(table)
    units = tuple(units)
    mitigations = {p.mitigation: _no_mitigation for ps in market.processes().values() for p in ps if p.mitigation}
    transforms: dict[str, object] = {name: _Noted(name) for name in _NOT_MODELLED}
    transforms["fast_start_integer_relaxation"] = _CompositeCap(fast_start(r, day, units, process))
    def cap(p: str) -> float:
        return float(r.value(f"reserve_price_cap.{p}", day))

    mcp_caps = {}
    for p in RESERVE_PRODUCTS:
        try:
            mcp_caps[p] = cap(p)
        except MissingParam:
            pass  # no cap row on the day (before 2022-10-01): a problem with requirements is refused (`_capped`)
    return PjmPassGraph(market, process, caps=cap, mcp_caps=mcp_caps,
                        transforms=transforms, tables=penalty_tables(market),
                        options=SolveOptions(classes=market.penalty_classes, time_limit=time_limit),
                        mitigations=mitigations)


def _no_mitigation(ctx):
    ctx.notes["tps"] = ("not run: the three-pivotal-supplier test is not wired into any run, what-if or replay; "
                        "historical replays use the prices that cleared (rules/tps.py)")
    return None


__all__ = ["PjmPassGraph", "ReserveCapError", "fast_start", "pass_graph", "penalty_tables"]
