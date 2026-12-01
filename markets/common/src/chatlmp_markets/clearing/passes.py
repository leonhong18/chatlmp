"""Multi-pass clearing (the `Pass` record): the passes of a market process, run in order.

A day-ahead market is several clearings of the same interval, each with its own demand and its own commitment rule,
and only one of them sets the prices that settle:

| Market | Passes |
|---|---|
| NYISO | 1 (bids, automated mitigation) → 2 (forecast, adds commitment) → 4 (forecast redispatch) → 5 (bids, sets prices) |
| IESO | 1 (average forecast, mitigation) → 2 (peak forecast, adds commitment) → 3 (average forecast, fixed, sets prices) |
| SPP, MISO | the DA market (bids, sets prices) → RUC or RAC (forecast, adds commitment) |
| CAISO | MPM → IFM (sets prices) → RUC |

**A pass** (`model.Pass`) names its demand source, its commitment rule, its runs (a `runs.Chain`), a mitigation step
and whether it sets prices. `PassGraph(market, process, ...)` runs the passes of one market process, each pass taking
what it carries from passes before it; `solve(problem, demand)` leaves `problem` as it was. A `Problem` is one interval,
so a day is one `solve` per hour and multi-interval coupling is look-ahead (`clearing.lookahead`).

**Demand** (`Demand`, one per source a pass names: `bids`, `forecast_avg`, `forecast_peak`) is added to a copy of the
base problem, which holds supply and network only: fixed withdrawals, demand bids, and what clears only with that
demand (NYISO's virtual supply in Passes 1 and 5, as `offers`; a load resource's `reserve_offers`).

**Commitment carry-over.** A pass with `commitment="carry"` takes the commitments of its `carry_from` pass:
- `"floor"`: a unit the earlier pass committed stays on, and the pass may commit more (NYISO's Pass 2, IESO's Pass 2,
  a RUC after the day-ahead market).
- `"fix"`: every unit is fixed on or off as the earlier pass left it (IESO's Pass 3, "ODG³ = ODG²"; NYISO's Pass 5).
Unset (`Carry.mode="inherit"`), the pass's first run's integer policy decides: `"free"` is `"floor"`, otherwise
`"fix"`, which is how every market skeleton writes it. `Carry.exclude` takes units out of the carry and `Carry.others`
says what they do instead: stay free, go off, or take another pass's commitment (NYISO's Pass 5 excludes the fixed-block
units Pass 2 chose, which take Pass 1's). Only `"free"` three-part offers are touched: a self-commitment or an outage
stands.

**Across chains.** `Pass.carry_da` names day-ahead passes whose commitments a real-time pass honours: a unit committed
in any of them is on, whatever its own `carry_from` said (MISO's LAC on DA and RAC; CAISO's HASP). A unit none of them
committed is left to the pass's own rule. `solve(..., prior=)` gives commitments of passes not solved here: a
`GraphResult` of the day-ahead process, or {pass id: {offer: 0 or 1}}.

**Mitigation.** A pass's `mitigation` names a hook in `PassGraph(mitigations=)`. It is called with a `PassContext`
after the pass solves; returning a `Mitigated` replaces offers (a pass re-solve by default, the first result kept as
`PassResult.unmitigated`) and carries them into later passes (IESO's Pass 3 clears on offers mitigated in Pass 1).
What the hook tests is the market's (`clearing.mitigation`); this is where it plugs in.

**The price-setting pass** is the one `sets_prices` names (invariant 4). `GraphResult.prices()`, `quantities` and
`price_output()` read it.

**Back-cast mode** (`PassGraph.backcast`) runs only the price-setting pass, on commitments that are given (published
or fixed) or inferred. Every free unit must have one; no earlier pass and no mitigation runs.

`prepare={pass id: callable (problem, PassContext) -> problem or None}` adjusts one pass's problem (a pass-specific
constraint set, a reliability rule), applied after demand and carry-over.

    graph = PassGraph(market, "da", tables={...}, transforms={...}, carry={"p5": Carry(exclude=blocks, others="p1")})
    res = graph.solve(problem, {"bids": bid_demand, "forecast_avg": forecast})
    res.prices()["n1"], res["p2"].commitments, res.setter
"""
from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from typing import Literal

from ..model._frozen import FrozenMap, finish
from ..model.records import Pass, PriceOutput
from .problem import Bid, Offer, Problem
from .reserves import ReserveOffer
from .runs import Chain, ChainResult, RunError


@dataclass(frozen=True)
class Demand:
    """One demand source: `fixed` {node: MW withdrawn}, demand `bids`, the `offers` that clear only with it (virtual
    supply) and `reserve_offers` on those bids or offers."""

    fixed: Mapping[str, float] = field(default_factory=FrozenMap)
    bids: tuple[Bid, ...] = ()
    offers: tuple[Offer, ...] = ()
    reserve_offers: tuple[ReserveOffer, ...] = ()

    def __post_init__(self):
        finish(self)


@dataclass(frozen=True)
class Carry:
    """How a `commitment="carry"` pass takes its commitments (module docstring). `mode` `"inherit"` follows the pass's
    first run's integer policy. `exclude`: offers left out of the carry. `others`: what those do, `"free"`, `"off"`, or
    a pass id whose commitment they take."""

    mode: Literal["inherit", "fix", "floor"] = "inherit"
    exclude: frozenset[str] = frozenset()
    others: str = "free"

    def __post_init__(self):
        if isinstance(self.exclude, str):
            raise RunError(f"Carry.exclude must be a set of offer ids, not the string {self.exclude!r}")
        object.__setattr__(self, "exclude", frozenset(self.exclude))
        finish(self)


@dataclass
class PassContext:
    """What `prepare` and a mitigation hook see: the pass, its problem, the results of the passes before it, the
    pass's notes, and (for a hook) the pass's first result."""

    pass_: Pass
    problem: Problem
    results: Mapping[str, PassResult]
    notes: dict
    result: ChainResult | None = None


@dataclass(frozen=True)
class Mitigated:
    """What a mitigation hook returns when it mitigates: `offers` {offer id: its mitigated `Offer`}, whether the pass
    re-solves on them (`resolve`), whether later passes clear on them (`carry`), and `notes`. None means no mitigation."""

    offers: Mapping[str, Offer]
    resolve: bool = True
    carry: bool = True
    notes: Mapping = field(default_factory=FrozenMap)

    def __post_init__(self):
        finish(self)


Prepare = Callable[[Problem, PassContext], "Problem | None"]
Mitigation = Callable[[PassContext], "Mitigated | None"]


@dataclass
class PassResult:
    """One pass: its chain's result (None when it was not run), the result before mitigation, the commitments it leaves
    {offer: 0 or 1}, what it did (`notes`: `demand`, `carried`, `mitigation` when its own hook mitigated, and
    `mitigated_offers`, {offer: the pass that mitigated it}, when it cleared on offers an earlier pass carried), and
    `status`."""

    pass_: Pass
    result: ChainResult | None
    unmitigated: ChainResult | None = None
    commitments: dict[str, int] = field(default_factory=dict)
    notes: dict = field(default_factory=dict)
    status: str = "Optimal"

    @property
    def ok(self) -> bool:
        return self.result is not None and self.result.ok

    def __getitem__(self, run_id: str):
        if self.result is None:
            raise RunError(f"pass {self.pass_.id!r} was not run: {self.status}")
        return self.result[run_id]


@dataclass
class GraphResult:
    """The passes of one solve, and the prices the price-setting pass publishes. `mode` is `"solve"` or `"backcast"`."""

    process: str
    setter: str
    passes: dict[str, PassResult]
    mode: str = "solve"

    def __getitem__(self, pass_id: str) -> PassResult:
        return self.passes[pass_id]

    @property
    def ok(self) -> bool:
        return all(p.ok for p in self.passes.values())

    @property
    def order(self) -> tuple[str, ...]:
        """The passes solved, in the order they ran."""
        return tuple(self.passes)

    def commitments(self) -> dict[str, dict[str, int]]:
        """{pass id: {offer: 0 or 1}}, the form `solve(prior=)` takes."""
        return {pid: dict(p.commitments) for pid, p in self.passes.items()}

    def _setter(self) -> ChainResult:
        p = self.passes.get(self.setter)
        if p is None:
            raise RunError(f"the price-setting pass {self.setter!r} was not solved here (solved: {list(self.passes)})")
        if not p.ok or p.result is None:
            raise RunError(f"the price-setting pass {self.setter!r} ended {p.status!r}")
        return p.result

    @property
    def result(self) -> ChainResult:
        """The price-setting pass's chain result."""
        return self._setter()

    @property
    def quantities(self):
        """The price-setting pass's quantities (a `Solution`)."""
        return self._setter().quantities

    def prices(self, nodes: Iterable[str] | None = None, *,
               references: Mapping[str, Mapping[str, float]] | None = None) -> dict[str, dict[str, float]]:
        """The price-setting pass's prices (`ChainResult.prices`)."""
        return self._setter().prices(nodes, references=references)

    def price_output(self, *, market: str, interval_end: datetime, stamp: str, params_as_of: date,
                     nodes: Iterable[str] | None = None,
                     aggregates: Mapping[str, Mapping[str, float]] | None = None) -> PriceOutput:
        """The price-setting pass's `model.PriceOutput` (`ChainResult.price_output`)."""
        return self._setter().price_output(market=market, interval_end=interval_end, stamp=stamp,
                                           params_as_of=params_as_of, nodes=nodes, aggregates=aggregates)


_Prior = Mapping[str, Mapping[str, int]]


def _status(offer: Offer, status: str) -> Offer:
    return replace(offer, three_part=replace(offer.three_part, status=status))


class PassGraph:
    """The passes of one market process (module docstring). `transforms`, `tables`, `options`, `adders` and `mcp_caps`
    ({product: $/MW}, `Chain`) build each pass's `Chain`; `chains` {pass id: Chain} replaces one (a pass needing its
    own `quantities` run, say, which then carries its own caps); `carry` {pass id: Carry}; `mitigations` {name: hook};
    `prepare` {pass id: callable}. Every name a pass needs is checked here."""

    def __init__(self, market, process: str, *, transforms: Mapping[str, object] | None = None,
                 tables: Mapping[str, object] | None = None, options=None, adders: Mapping | None = None,
                 mitigations: Mapping[str, Mitigation] | None = None,
                 carry: Mapping[str, Carry] | None = None, prepare: Mapping[str, Prepare] | None = None,
                 chains: Mapping[str, Chain] | None = None, mcp_caps: Mapping[str, float] | None = None):
        processes = market.processes()
        if process not in processes:
            raise RunError(f"market {market.id!r} has no process {process!r} (it has: {', '.join(processes) or 'none'})")
        self.market, self.process = market, process
        self.passes: dict[str, Pass] = {p.id: p for p in processes[process]}
        self.setter = market.price_setter(process).id
        self.mitigations = dict(mitigations or {})
        self.carry = dict(carry or {})
        self.prepare = dict(prepare or {})
        errs = []
        for name, rule in self.carry.items():
            if name not in self.passes:
                errs.append(f"carry names {name!r}, which is not a pass of process {process!r}")
            elif self.passes[name].commitment != "carry":
                errs.append(f"carry names pass {name!r}, whose commitment is {self.passes[name].commitment!r}")
            elif not isinstance(rule, Carry):
                errs.append(f"carry[{name!r}] is not a Carry")
        for name in self.prepare:
            if name not in self.passes:
                errs.append(f"prepare names {name!r}, which is not a pass of process {process!r}")
        for p in self.passes.values():
            if p.mitigation is not None and p.mitigation not in self.mitigations:
                errs.append(f"pass {p.id!r}: mitigation {p.mitigation!r} is not among the graph's mitigations")
        if errs:
            raise RunError("; ".join(errs))
        self.chains: dict[str, Chain] = {}
        given = dict(chains or {})
        for pid, p in self.passes.items():
            if pid in given:
                self.chains[pid] = given[pid]
                continue
            try:
                self.chains[pid] = Chain([market.run(r) for r in p.runs], transforms=transforms, tables=tables,
                                         options=options, adders=adders, mcp_caps=mcp_caps)
            except RunError as e:
                raise RunError(f"pass {pid!r}: {e}") from e
        self.order = self._order()

    def _needs(self, p: Pass) -> list[str]:
        """The passes `p` reads commitments from."""
        out = [p.carry_from] if p.commitment == "carry" else []
        rule = self.carry.get(p.id)
        if rule is not None and rule.exclude and rule.others not in ("free", "off"):
            out.append(rule.others)
        return out + list(p.carry_da)

    def _order(self) -> list[str]:
        out: list[str] = []
        state: dict[str, str] = {}

        def visit(pid: str, path: tuple[str, ...]) -> None:
            if state.get(pid) == "done":
                return
            if state.get(pid) == "open":
                raise RunError(f"passes take commitments from each other in a cycle: {' → '.join(path + (pid,))}")
            state[pid] = "open"
            for need in self._needs(self.passes[pid]):
                if need in self.passes:  # a pass of another process comes through prior=
                    visit(need, path + (pid,))
            state[pid] = "done"
            out.append(pid)

        for pid in self.passes:
            visit(pid, ())
        return out

    # -- one pass --------------------------------------------------------------------------------------------------
    def _with_demand(self, problem: Problem, p: Pass, demand: Mapping[str, Demand]) -> Problem:
        d = demand.get(p.demand)
        if d is None:
            raise RunError(f"pass {p.id!r} clears on demand {p.demand!r}, which was not given (given: {list(demand)})")
        q = problem.copy()
        for o in d.offers:
            q.add_offer(o)
        for b in d.bids:
            q.add_bid(b)
        for node, mw in d.fixed.items():
            q.add_fixed(f"{p.id}:{p.demand}:{node}", node, -float(mw))
        for r in d.reserve_offers:
            q.add_reserve_offer(r)
        return q

    def _committed(self, p: Pass, source: str, results: Mapping[str, PassResult], prior: _Prior) -> Mapping[str, int]:
        if source in results:
            return results[source].commitments
        if source in prior:
            return prior[source]
        raise RunError(f"pass {p.id!r} takes commitments from {source!r}, which was neither solved before it nor "
                       f"given in prior= (prior holds: {list(prior)})")

    def _carry(self, q: Problem, p: Pass, results: Mapping[str, PassResult], prior: _Prior) -> dict:
        """Apply the pass's carry-over to its problem (module docstring); returns what it did."""
        done: dict = {}
        turned_off: set[str] = set()
        if p.commitment == "carry":
            rule = self.carry.get(p.id, Carry())
            root = self.chains[p.id].runs[self.chains[p.id].order[0]].integers
            mode = rule.mode if rule.mode != "inherit" else ("floor" if root == "free" else "fix")
            src = self._committed(p, p.carry_from, results, prior)
            others = None
            if rule.exclude and rule.others not in ("free", "off"):
                others = self._committed(p, rule.others, results, prior)
            on, off, excluded = [], [], []
            for oid, o in list(q.offers.items()):
                if o.three_part is None or o.three_part.status != "free":
                    continue
                if oid in rule.exclude:
                    excluded.append(oid)
                    if rule.others == "off":
                        q.offers[oid] = _status(o, "off")
                        turned_off.add(oid)
                    elif others is not None:
                        if oid not in others:
                            raise RunError(f"pass {p.id!r}: offer {oid!r} is not in pass {rule.others!r}'s commitments")
                        q.offers[oid] = _status(o, "on" if others[oid] else "off")
                        if not others[oid]:
                            turned_off.add(oid)
                    continue
                if oid not in src:
                    if mode == "fix":
                        raise RunError(f"pass {p.id!r}: offer {oid!r} is free here but not in pass {p.carry_from!r}'s "
                                       "commitments")
                    continue
                if src[oid]:
                    q.offers[oid] = _status(o, "on")
                    on.append(oid)
                elif mode == "fix":
                    q.offers[oid] = _status(o, "off")
                    off.append(oid)
                    turned_off.add(oid)
            done = {"from": p.carry_from, "mode": mode, "on": sorted(on), "off": sorted(off),
                    "excluded": sorted(excluded)}
        if p.carry_da:
            kept = []
            for da in p.carry_da:
                src = self._committed(p, da, results, prior)
                for oid, o in list(q.offers.items()):
                    if o.three_part is None or not src.get(oid):
                        continue
                    if o.three_part.status == "free" or oid in turned_off:
                        q.offers[oid] = _status(o, "on")
                        turned_off.discard(oid)
                        kept.append(oid)
            done["da"] = {"from": list(p.carry_da), "on": sorted(set(kept))}
        return done

    def _run(self, p: Pass, q: Problem, results: Mapping[str, PassResult], notes: dict,
             mitigated: dict[str, Offer] | None, *, replay: bool = False) -> PassResult:
        hook = self.prepare.get(p.id)
        if hook is not None:
            out = hook(q, PassContext(p, q, dict(results), notes))
            if out is not None:
                q = out
        chain = self.chains[p.id]
        res = chain.solve(q, replay=replay)
        unmitigated = None
        if p.mitigation is not None and mitigated is not None and res.ok:
            out = self.mitigations[p.mitigation](PassContext(p, q, dict(results), notes, res))
            if out is not None:
                if not isinstance(out, Mitigated):
                    raise RunError(f"pass {p.id!r}: mitigation {p.mitigation!r} returned {type(out).__name__}, "
                                   "not Mitigated or None")
                redo = q.copy()
                for oid, o in out.offers.items():
                    if oid != o.id:
                        raise RunError(f"pass {p.id!r}: mitigation gave offer {o.id!r} under the id {oid!r}")
                    was = redo.offers.get(oid)
                    if was is not None and was.three_part is not None and o.three_part is not None:
                        o = _status(o, was.three_part.status)  # the pass's carry-over still stands
                    redo.replace_offer(o)
                notes["mitigation"] = {"offers": sorted(out.offers), "resolved": out.resolve, "carried": out.carry,
                                       **dict(out.notes)}
                if out.carry:
                    mitigated.update(out.offers)
                if out.resolve:
                    unmitigated, res = res, chain.solve(redo)
        status = "Optimal" if res.ok else "; ".join(f"{r}: {s.status}" for r, s in res.solutions.items() if not s.ok)
        return PassResult(p, res, unmitigated, dict(res.quantities.commitment) if res.ok else {}, notes, status)

    # -- solving ---------------------------------------------------------------------------------------------------
    def solve(self, problem: Problem, demand: Mapping[str, Demand], *, prior: GraphResult | _Prior | None = None,
              only: Iterable[str] | None = None) -> GraphResult:
        """Run the passes on `problem` (not changed), in carry order. `prior`: commitments of passes not solved here.
        `only`: solve just these passes (the rest must be in `prior` if they are read). A pass whose source failed is
        not run."""
        known = prior.commitments() if isinstance(prior, GraphResult) else dict(prior or {})
        wanted = set(self.passes) if only is None else set(only)
        if wanted - set(self.passes):
            raise RunError(f"only= names {sorted(wanted - set(self.passes))}, not passes of {self.process!r}")
        results: dict[str, PassResult] = {}
        mitigated: dict[str, Offer] = {}
        mitigated_in: dict[str, str] = {}  # offer id -> the pass whose hook mitigated it
        for pid in self.order:
            if pid not in wanted:
                continue
            p = self.passes[pid]
            failed = [s for s in self._needs(p) if s in results and not results[s].ok]
            if failed:
                results[pid] = PassResult(p, None, notes={"demand": p.demand},
                                          status=f"not run: {failed[0]!r} ended {results[failed[0]].status!r}")
                continue
            q = self._with_demand(problem, p, demand)
            used = {}
            for oid, o in mitigated.items():
                if oid in q.offers:
                    q.replace_offer(o)
                    used[oid] = mitigated_in[oid]
            notes: dict = {"demand": p.demand, "carried": self._carry(q, p, results, known)}
            if used:  # this pass clears on offers an earlier pass mitigated: its prices are mitigated prices
                notes["mitigated_offers"] = dict(sorted(used.items()))
            before = dict(mitigated)
            results[pid] = self._run(p, q, results, notes, mitigated)
            mitigated_in.update({oid: pid for oid, o in mitigated.items() if before.get(oid) is not o})
        return GraphResult(self.process, self.setter, results)

    def backcast(self, problem: Problem, demand: Mapping[str, Demand], commitments: Mapping[str, int], *,
                 provenance: Literal["fixed", "inferred"] = "fixed") -> GraphResult:
        """Run only the price-setting pass on given commitments (module docstring). Every free three-part offer needs
        one; an offer the problem already fixes keeps its status, and a disagreement is noted (`commitment_conflicts`)."""
        p = self.passes[self.setter]
        q = self._with_demand(problem, p, demand)
        unknown = sorted(set(commitments) - set(q.offers))
        missing, conflicts = [], []
        for oid, o in list(q.offers.items()):
            tp = o.three_part
            if tp is None:
                continue
            if tp.status != "free":
                if oid in commitments and tp.status in ("on", "off") and bool(commitments[oid]) != (tp.status == "on"):
                    conflicts.append(oid)
                continue
            if oid not in commitments:
                missing.append(oid)
                continue
            q.offers[oid] = _status(o, "on" if commitments[oid] else "off")
        if unknown or missing:
            raise RunError(f"pass {p.id!r} back-cast: commitments for offers not in the problem: {unknown}; free offers "
                           f"with no commitment: {missing}")
        notes = {"demand": p.demand, "carried": {"mode": "backcast", "provenance": provenance},
                 "commitment_conflicts": sorted(conflicts), "mitigation": "not run"}
        return GraphResult(self.process, self.setter, {p.id: self._run(p, q, {}, notes, None, replay=True)}, "backcast")


__all__ = ["Carry", "Demand", "GraphResult", "Mitigated", "Mitigation", "PassContext", "PassGraph", "PassResult",
           "Prepare"]
