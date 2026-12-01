"""Runs and run chains (the `Run` record).

A market's clearing of one interval is a chain of **runs**. A run (`model.Run`) is a set of problem transforms, a
penalty table, an integer policy and the price components it publishes; a run takes commitments (and violations and
flows) from the run named by its `from_run`. Quantities come from one run, prices from another:

| Market | Runs |
|---|---|
| PJM | dispatch ($30,000 DA penalty) → pricing ($2,000; fast-start integer relaxation at composite offers) |
| SPP | dispatch → pricing (composite offers, fast-start minimums → 0, raise-to-flow relaxation) |
| MISO | SCED → SCED-Pricing (ELMP: fast-start commitment on [0, 1] at start-up/N + no-load, proxy offers) |
| CAISO | scheduling (scheduling penalties) → pricing (slack kept around the scheduling run's relaxations, pricing parameters under the soft or hard cap regime) |
| IESO | scheduling MIP → pricing LP (binaries fixed, its own penalty curves, lamination eligibility) |
| ERCOT | SCED (prices itself) → adder (RTRDPA: reliability deployments undone) |

**Executing a run** (`Chain.solve`, in `from_run` order). For each run:
1. The base problem is copied (`Problem.copy`).
2. **Integer policy** (`Run.integers`):
   - `"free"`: the run commits its own units (a MIP, then the MIP dual convention of `clearing.problem`: integers fixed at
     the MIP solution, re-solved as an LP, duals read there);
   - `"fixed"`: every free commitment is fixed at the `from_run`'s (IESO's pricing algorithm, Market Rules App. 7.5
     §9.3.1, holds the scheduling run's on/off decisions, hydro's included, and drops its start-up variables);
   - `"relaxed"`: fixed as for `"fixed"`; the run's fast-start transform then relaxes the eligible units to [0, 1].
     With no `from_run`, every free commitment is relaxed (the LP relaxation).
3. Its **transforms**, by name (`Run.transforms`), resolved from the chain's `transforms`:
   - a callable `(problem, ctx) -> problem` (`RunContext`): `fast_start.FastStartPricing`, `fast_start.ProxyOffers`,
     `ReleaseUnits`, `SetLimits`, `AddDemand`, `AreaPrices`, `RequirementCurves`, or the market package's own;
   - a `constraints.Relaxation`: the run's relaxation strategy (at most one), applied to the `from_run`'s violations
     and flows: raise the limit to the solved flow (SPP), over-relax by about 1% and re-solve (MISO), or keep
     the relaxation as bounded slack (CAISO; with `also`, the balance's shortage and the requirements'
     violation too).
4. Its **penalty table** (`Run.penalties`), from the chain's `tables`: a `PenaltyTable`, None (every row hard), or a
   `CapRegime`, which picks one of two tables (and the areas' energy pricing parameter) by CAISO's soft or hard cap
   regime (T §27.4.3.2–27.4.3.3).
5. **The solve.** A run with a `from_run` and a `"fixed"` or `"relaxed"` policy is a pricing run on the
   `from_run`'s solution (`Problem.solve(source=...)`): one LP, cut where the dispatch run cut, its prices the LP's
   duals and its quantities its own (the fractional fast-start commitments of MISO's "Fast Start Resource Partial
   Commitment"). Any other run is solved on its own.

**Publishing** (`ChainResult`). Quantities come from the chain's quantity run (default: the dispatch run the price-
setting run takes from). Each component comes from the run that publishes it, by id; a run publishing `"lmp"` gives
every component not published by another run. A reserve product's price comes from the run publishing the product,
else from the `"lmp"` run. A market that caps its MCPs after the solve gives the caps (`Chain(mcp_caps={product:
$/MW})`, `PassGraph(mcp_caps=)`; MISO's Pricing VOLL caps every MCP, BPM-002 Att. B 9.2): `ChainResult.mcp` publishes
at most the cap, adders included, and `mcp(..., capped=False)` reads the sum itself. A cap on the demand curves instead
would misprice a partial shortage. An **adder run** (`role="adder"`) publishes adders on top: for each id it publishes,
max(floor, its price − its `from_run`'s price), by area energy price (`Adder(basis="lambda")`, ERCOT's RTRDPA =
max(0, λ_pricing-run − λ_step2), NP §6.5.7.3.1) or by node LMP (`basis="lmp"`), or by product MCP for a product id.
`ChainResult.prices()` gives every node's components, its `lmp` (without adders), each adder, and `total`.

    chain = Chain(market.runs, transforms={"fs": fast_start_pricing}, tables={"da_disp": t1, "da_price": t2})
    res = chain.solve(problem)
    res.quantities.dispatch, res.prices()["n1"], res["pricing"].duals()
"""
from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from typing import Literal

from ..model._frozen import FrozenMap, ModelError, finish
from ..model.records import PriceOutput, Run
from .constraints import PenaltyTable, Relaxation
from .curves import Segment
from .prices import LMP, aggregate, assemble
from .problem import AreaSpec, Bid, Offer, Problem, Solution, SolveOptions

TOL = 1e-6


class RunError(ModelError):
    """A run chain that cannot be built or executed: an unknown run, transform or table; a cycle; a pricing run with
    no dispatch run; a component published twice."""


@dataclass
class RunContext:
    """What a transform sees: the run, the solution of its `from_run` (None for a root run), every solution so far,
    the untransformed problem, and the run's notes (transforms record what they did there)."""

    run: Run
    source: Solution | None
    results: Mapping[str, Solution]
    base: Problem
    notes: dict = field(default_factory=dict)
    replay: bool = False  # a back-cast of published data: a mitigation step refuses, replays read published prices


Transform = Callable[[Problem, RunContext], "Problem | None"]


# ---- penalty tables by regime --------------------------------------------------------------------------------------
@dataclass(frozen=True)
class CapRegime:
    """CAISO's soft and hard energy bid cap regimes (T §27.4.3.2–27.4.3.3; BPM-MO §6.6.5.4). Every parameter scales to
    the $1,000 soft cap unless a bid above `threshold` is accepted, when it scales to the $2,000 hard cap. `soft` and
    `hard` are penalty table ids of the chain; `area_caps` (soft, hard) sets every area's energy pricing parameter
    (its balance `price_cap`). `offers` limits the bids that switch the regime (cost-verified bids and import bids;
    None: any offer).

    `basis="submitted"` (default): hard when one of those offers has a piece priced above `threshold`, the same for
    every run of the chain. `basis="accepted"`: a run with a `from_run` is hard when one of them was dispatched there on
    such a piece; a root run, having no earlier run, reads the submitted offers. Which of the two CAISO applies, and
    the Constraint Relaxation Threshold of T §27.4.3.3.4, are the CAISO package's to confirm."""

    soft: str
    hard: str
    threshold: float = 1000.0
    offers: frozenset[str] | None = None
    area_caps: tuple[float, float] | None = None
    basis: Literal["submitted", "accepted"] = "submitted"

    def __post_init__(self):
        if self.offers is not None:
            object.__setattr__(self, "offers", frozenset(self.offers))
        finish(self)

    def is_hard(self, problem: Problem, source: Solution | None) -> bool:
        for oid, o in problem.offers.items():
            if self.offers is not None and oid not in self.offers:
                continue
            if source is None or self.basis == "submitted":
                if any(s.end_price > self.threshold + 1e-9 for s in o.pieces()):
                    return True
                continue
            left = source.dispatch.get(oid, 0.0) - o.lo
            for s, take in _widths(o.pieces(), left):
                if take > TOL and s.price_at(take) > self.threshold + 1e-9:
                    return True
        return False


# ---- generic transforms -----------------------------------------------------------------------------------------
@dataclass(frozen=True)
class ReleaseUnits:
    """Undo commitments (ERCOT's RTRDPA run, NP §6.5.7.3.1 step 1, which zeroes the low limits of RUC and RMR units and
    takes away their ancillary-service offers): each listed offer's minimum goes to 0 MW and, with `drop_reserves`, its
    reserve offers leave the problem."""

    offers: tuple[str, ...]
    drop_reserves: bool = True

    def __post_init__(self):
        finish(self)

    def __call__(self, problem: Problem, ctx: RunContext) -> Problem:
        from .fast_start import _pieces

        for oid in self.offers:
            o = _offer(problem, oid, "ReleaseUnits")
            tp = o.three_part
            if tp is None:
                problem.replace_offer(Offer(o.id, o.node, segments=tuple(_pieces(o, 0.0)), max_mw=o.hi))
            else:
                problem.replace_offer(Offer(o.id, o.node, segments=tuple(_pieces(o, 0.0)), max_mw=o.hi,
                                            three_part=replace(tp, min_mw=0.0, min_energy=0.0)))
            if self.drop_reserves:
                problem.reserves.offers = {k: v for k, v in problem.reserves.offers.items() if k[0] != oid}
        ctx.notes.setdefault("released", []).extend(self.offers)
        return problem


@dataclass(frozen=True)
class SetLimits:
    """New dispatch limits for offers (ERCOT's RTRDPA step 3 widens every other resource's dispatch limits to an hour
    of ramp each way; the market package computes them): {offer: (low MW, high MW)}; None keeps that side. Past the
    end of its curve an offer is priced at its last price."""

    limits: Mapping[str, tuple[float | None, float | None]]

    def __post_init__(self):
        finish(self)

    def __call__(self, problem: Problem, ctx: RunContext) -> Problem:
        from .fast_start import _pieces

        for oid, (lo, hi) in self.limits.items():
            o = _offer(problem, oid, "SetLimits")
            lo = o.lo if lo is None else float(lo)
            hi = o.hi if hi is None else float(hi)
            if hi < lo:
                raise RunError(f"SetLimits: offer {oid!r} gets a high limit {hi} below its low limit {lo}")
            if o.curve is not None:
                whole = o.curve.segments(0.0, hi)
            else:
                whole = _pieces(o, 0.0)
                if hi > o.hi + TOL:
                    whole.append(Segment(hi - o.hi, whole[-1].end_price if whole else 0.0))
            segs = _clip(whole, 0.0, lo, hi)
            below = sum(s.area(w) for s, w in _widths(whole, lo))
            if o.three_part is not None:
                tp = replace(o.three_part, min_mw=lo, min_energy=below)
                problem.replace_offer(Offer(o.id, o.node, segments=tuple(segs), max_mw=hi, three_part=tp))
            else:
                problem.replace_offer(Offer(o.id, o.node, segments=tuple(segs), max_mw=hi, min_mw=lo, min_cost=below))
        return problem


def _widths(segs, upto: float):
    """(piece, MW of it) for the pieces' first `upto` MW."""
    left = upto
    for s in segs:
        if left <= 0:
            break
        take = min(s.width, left)
        yield s, take
        left -= take


def _clip(segs, origin: float, lo: float, hi: float):
    out, x = [], origin
    for s in segs:
        a, b = max(x, lo), min(x + s.width, hi)
        if b > a + 1e-9:
            out.append(Segment(b - a, s.price_at(a - x), s.slope, s.sets_price))
        x += s.width
    return out


@dataclass(frozen=True)
class AddDemand:
    """Demand added to a run (ERCOT's RTRDPA step 4: deployed Load Resource MW added back with a $300→$700/MWh linear
    bid curve; ERS, DC-tie and BLT MW added as fixed demand): `bids` are new `Bid`s, `fixed` {node: MW} new fixed
    withdrawals."""

    bids: tuple[Bid, ...] = ()
    fixed: Mapping[str, float] = field(default_factory=FrozenMap)

    def __post_init__(self):
        finish(self)

    def __call__(self, problem: Problem, ctx: RunContext) -> Problem:
        for b in self.bids:
            problem.add_bid(b)
        for k, (node, mw) in enumerate(self.fixed.items()):
            problem.add_fixed(f"{ctx.run.id}:demand:{k}:{node}", node, -float(mw))
        return problem


@dataclass(frozen=True)
class AreaPrices:
    """A run's energy pricing parameters: every area's (or the listed areas') balance shortage price `cap` and
    surplus price `floor` (CAISO's energy balance: $4,900 in the IFM scheduling run, $1,000 in the pricing run).
    None leaves that side as it is."""

    cap: float | None = None
    floor: float | None = None
    areas: tuple[str, ...] | None = None

    def __post_init__(self):
        finish(self)

    def __call__(self, problem: Problem, ctx: RunContext) -> Problem:
        for aid in (self.areas if self.areas is not None else tuple(problem.areas)):
            a = problem.areas.get(aid)
            if a is None:
                raise RunError(f"AreaPrices: unknown area {aid!r}")
            problem.areas[aid] = AreaSpec(a.id, a.offset, a.price_cap if self.cap is None else self.cap,
                                          a.price_floor if self.floor is None else self.floor)
        return problem


@dataclass(frozen=True)
class RequirementCurves:
    """A run's reserve demand curves: {requirement id: `DemandCurve`} replacing the problem's (CAISO's AS minimum:
    $2,500 / $2,250 / $2,000 in the IFM scheduling run, $250 / $250 / $248 in the pricing run)."""

    curves: Mapping[str, object]

    def __post_init__(self):
        finish(self)

    def __call__(self, problem: Problem, ctx: RunContext) -> Problem:
        reqs = problem.reserves.requirements
        for rid, curve in self.curves.items():
            if rid not in reqs:
                raise RunError(f"RequirementCurves: unknown requirement {rid!r}")
            reqs[rid] = replace(reqs[rid], curve=curve)
        return problem


def _offer(problem: Problem, oid: str, who: str):
    o = problem.offers.get(oid)
    if o is None:
        raise RunError(f"{who}: unknown offer {oid!r}")
    return o


# ---- adders --------------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Adder:
    """How an adder run's prices become adders (module docstring): `basis` "lambda" (per area) or "lmp" (per node),
    floored at `floor`."""

    basis: Literal["lambda", "lmp"] = "lambda"
    floor: float = 0.0

    def __post_init__(self):
        finish(self)


# ---- the chain -----------------------------------------------------------------------------------------------------
class Chain:
    """Runs to execute in `from_run` order (module docstring). `transforms` and `tables` resolve the runs' transform
    names and penalty ids; `options` are the base solve options (classes, external prices, cutter, limits), each
    run's penalty table and relaxation replacing those of the base; `adders` the adder rule per adder run; `quantities`
    the run whose MW are the chain's (default: module docstring); `mcp_caps` {product: $/MW} the most each product's
    published MCP may be, applied after the solve and the adders (MISO's Pricing VOLL, which caps every MCP)."""

    def __init__(self, runs: Iterable[Run], *, transforms: Mapping[str, object] | None = None,
                 tables: Mapping[str, PenaltyTable | CapRegime | None] | None = None,
                 options: SolveOptions | None = None, adders: Mapping[str, Adder] | None = None,
                 quantities: str | None = None, mcp_caps: Mapping[str, float] | None = None):
        self.runs: dict[str, Run] = {}
        for r in runs:
            if not isinstance(r, Run):
                raise RunError(f"{r!r} is not a model.Run")
            if r.id in self.runs:
                raise RunError(f"run {r.id!r} is listed twice")
            self.runs[r.id] = r
        if not self.runs:
            raise RunError("a chain needs at least one run")
        self.transforms = dict(transforms or {})
        self.tables = dict(tables or {})
        self.options = options or SolveOptions()
        self.adders = dict(adders or {})
        self.mcp_caps = _mcp_caps(mcp_caps)
        self.order = self._order()
        self._check()
        self.quantity_run = quantities or self._quantity_run()
        if self.quantity_run not in self.runs:
            raise RunError(f"quantities: unknown run {self.quantity_run!r}")

    @classmethod
    def for_pass(cls, market, pass_id: str, **kw) -> Chain:
        """The chain of one pass of a market (`model.Pass.runs`)."""
        for p in (*market.da_passes, *market.rt_chain):
            if p.id == pass_id:
                return cls([market.run(r) for r in p.runs], **kw)
        raise RunError(f"market {market.id!r} has no pass {pass_id!r}")

    def _order(self) -> list[str]:
        out, state = [], {}

        def visit(rid: str, path: tuple[str, ...]) -> None:
            if state.get(rid) == "done":
                return
            if state.get(rid) == "open":
                raise RunError(f"runs take from each other in a cycle: {' → '.join(path + (rid,))}")
            state[rid] = "open"
            fr = self.runs[rid].from_run
            if fr is not None:
                if fr not in self.runs:
                    raise RunError(f"run {rid!r} takes from {fr!r}, which is not in the chain")
                visit(fr, path + (rid,))
            state[rid] = "done"
            out.append(rid)

        for rid in self.runs:
            visit(rid, ())
        return out

    def _check(self) -> None:
        errs = []
        relaxations = {}
        for r in self.runs.values():
            if r.role == "pricing" and self.runs[r.from_run].role != "dispatch":
                errs.append(f"pricing run {r.id!r} takes from {r.from_run!r}, a {self.runs[r.from_run].role} run")
            if r.role == "adder" and r.from_run is None:
                errs.append(f"adder run {r.id!r} names no run to add to (from_run)")
            for t in r.transforms:
                if t not in self.transforms:
                    errs.append(f"run {r.id!r}: transform {t!r} is not among the chain's transforms")
                elif isinstance(self.transforms[t], Relaxation):
                    relaxations.setdefault(r.id, []).append(t)
                elif not callable(self.transforms[t]):
                    errs.append(f"transform {t!r}: not a callable or a Relaxation")
            if r.penalties not in self.tables:
                errs.append(f"run {r.id!r}: penalty table {r.penalties!r} is not among the chain's tables")
            else:
                t = self.tables[r.penalties]
                if isinstance(t, CapRegime):
                    for k in (t.soft, t.hard):
                        if not isinstance(self.tables.get(k), PenaltyTable):
                            errs.append(f"cap regime {r.penalties!r}: table {k!r} is not a PenaltyTable of the chain")
                elif t is not None and not isinstance(t, PenaltyTable):
                    errs.append(f"table {r.penalties!r}: not a PenaltyTable, CapRegime or None")
            if r.role != "adder" and r.id in self.adders:
                errs.append(f"run {r.id!r}: an adder rule for a {r.role} run")
        for rid, ts in relaxations.items():
            if len(ts) > 1:
                errs.append(f"run {rid!r}: more than one relaxation strategy ({', '.join(ts)})")
        if not any(r.role == "dispatch" for r in self.runs.values()):
            errs.append("the chain has no dispatch run")
        comps = {c for r in self.runs.values() if r.role != "adder" for c in r.publishes}
        for c in sorted(comps):
            top = self._publishers(c)
            if len(top) > 1:
                errs.append(f"{c!r} is published by runs {top} of one role; which one settles is ambiguous")
        if errs:
            raise RunError("; ".join(errs))

    def _quantity_run(self) -> str:
        setter = self.price_run()
        if setter is not None:
            r = self.runs[setter]
            while r.role != "dispatch" and r.from_run is not None:
                r = self.runs[r.from_run]
            if r.role == "dispatch":
                return r.id
        return [rid for rid in self.order if self.runs[rid].role == "dispatch"][-1]

    def _publishers(self, c: str) -> list[str]:
        """The runs of the highest role (pricing over dispatch) publishing `c` explicitly."""
        cand = [rid for rid in self.order if self.runs[rid].role != "adder" and c in self.runs[rid].publishes]
        for role in ("pricing", "dispatch"):
            top = [rid for rid in cand if self.runs[rid].role == role]
            if top:
                return top
        return []

    def publisher(self, c: str) -> str | None:
        """The run whose price of `c` (a component or product id, or "lmp") is published: the run publishing it
        explicitly, else the run publishing "lmp"; a pricing run wins over a dispatch run."""
        top = self._publishers(c) or (self._publishers(LMP) if c != LMP else [])
        return top[0] if top else None

    def price_run(self) -> str | None:
        """The price-setting run: the publisher of "lmp", else of "energy", else the first run publishing anything."""
        for c in (LMP, "energy"):
            rid = self.publisher(c)
            if rid is not None:
                return rid
        for rid in self.order:
            r = self.runs[rid]
            if r.role != "adder" and r.publishes:
                return rid
        return None

    # -- executing --------------------------------------------------------------------------------------------------
    def solve(self, problem: Problem, *, replay: bool = False) -> ChainResult:
        """Execute every run (module docstring) on `problem`, which is not changed. `replay`: a back-cast of published
        data; a mitigation step among the run's transforms refuses it."""
        sols: dict[str, Solution] = {}
        notes: dict[str, dict] = {}
        for rid in self.order:
            r = self.runs[rid]
            src = sols.get(r.from_run) if r.from_run is not None else None
            if r.from_run is not None and (src is None or not src.ok):
                sols[rid] = Solution(f"not run: {r.from_run!r} ended {src.status if src else 'unsolved'!r}",
                                     problem=problem)
                notes[rid] = {}
                continue
            ctx = RunContext(r, src, dict(sols), problem, replay=replay)
            sols[rid] = self._run(r, problem, ctx)
            notes[rid] = ctx.notes
        return ChainResult(self, sols, notes)

    def _run(self, r: Run, base: Problem, ctx: RunContext) -> Solution:
        q, opts, on_source = self._prepare(r, base, ctx)
        sol = q.solve(opts, source=ctx.source) if on_source else q.solve(opts)
        sol.info["run"] = r.id
        return sol

    def _prepare(self, r: Run, base: Problem, ctx: RunContext) -> tuple[Problem, SolveOptions, bool]:
        """One run's problem and options before the solve: its integer policy, transforms and penalty table applied to
        a copy of `base`. `clearing.lookahead` calls this interval by interval."""
        q = base.copy()
        src = ctx.source
        on_source = src is not None and r.integers in ("fixed", "relaxed")
        if on_source:
            _fix_commitments(q, src)
        elif r.integers == "relaxed":
            for oid, o in list(q.offers.items()):
                if o.three_part is not None and o.three_part.status == "free":
                    q.offers[oid] = replace(o, three_part=replace(o.three_part, status="relaxed"))
        elif r.integers == "fixed":
            free = [o for o, x in q.offers.items() if x.three_part is not None and x.three_part.status == "free"]
            if free:
                raise RunError(f"run {r.id!r}: integers 'fixed' with no from_run, but {free} are free")
        relaxation = None
        for name in r.transforms:
            t = self.transforms[name]
            if isinstance(t, Relaxation):
                relaxation = t
                continue
            out = t(q, ctx)
            if out is not None:
                q = out
        table = self.tables[r.penalties]
        if isinstance(table, CapRegime):
            hard = table.is_hard(ctx.base, src)  # the submitted bids, not this run's transformed offers
            ctx.notes["regime"] = "hard" if hard else "soft"
            if table.area_caps is not None:
                cap = table.area_caps[1 if hard else 0]
                for aid, a in list(q.areas.items()):
                    q.areas[aid] = AreaSpec(a.id, a.offset, cap, a.price_floor)
            table = self.tables[table.hard if hard else table.soft]
        return q, replace(self.options, penalties=table, pricing_penalties=None, relaxation=relaxation), on_source


def _mcp_caps(caps: Mapping[str, float] | None) -> dict[str, float]:
    """The chain's per-product MCP caps, checked: each a finite number."""
    out: dict[str, float] = {}
    for product, cap in dict(caps or {}).items():
        if isinstance(cap, bool) or not isinstance(cap, (int, float)) or not math.isfinite(float(cap)):
            raise RunError(f"mcp_caps[{product!r}] is {cap!r}: a cap is a finite number ($/MW)")
        out[str(product)] = float(cap)
    return out


def _fix_commitments(q: Problem, src: Solution) -> None:
    """Every free commitment fixed at the source's (on or off)."""
    for oid, o in list(q.offers.items()):
        tp = o.three_part
        if tp is None or tp.status in ("on", "off"):
            continue
        if oid not in src.commitment:
            raise RunError(f"offer {oid!r}: free here but not in the run it takes commitments from")
        q.offers[oid] = replace(o, three_part=replace(tp, status="on" if src.commitment[oid] else "off"))


# ---- results -------------------------------------------------------------------------------------------------------
@dataclass
class ChainResult:
    """The solutions of a chain's runs, and the prices they publish (module docstring)."""

    chain: Chain
    solutions: dict[str, Solution]
    notes: dict[str, dict]

    def __getitem__(self, run_id: str) -> Solution:
        return self.solutions[run_id]

    @property
    def ok(self) -> bool:
        return all(s.ok for s in self.solutions.values())

    @property
    def quantities(self) -> Solution:
        """The solution whose MW are the chain's."""
        return self.solutions[self.chain.quantity_run]

    def _need(self) -> None:
        bad = {r: s.status for r, s in self.solutions.items() if not s.ok}
        if bad:
            raise RunError(f"runs did not solve: {bad}")

    def publisher(self, component: str) -> str | None:
        """The run whose price of `component` (a component or product id) is published (`Chain.publisher`)."""
        return self.chain.publisher(component)

    def prices(self, nodes: Iterable[str] | None = None, *,
               references: Mapping[str, Mapping[str, float]] | None = None) -> dict[str, dict[str, float]]:
        """{node: {component: $/MWh, ..., "lmp": Σ components, <adder id>: $/MWh, ..., "total": lmp + adders}}."""
        self._need()
        ch = self.chain
        runs = sorted({rid for c in {c for r in ch.runs.values() if r.role != "adder" for c in r.publishes}
                       if (rid := ch.publisher(c)) is not None}, key=ch.order.index)
        nodes = list(self.quantities.problem.nodes) if nodes is None else list(nodes)
        parts = {rid: assemble(self.solutions[rid], nodes, references=references) for rid in runs}
        out: dict[str, dict[str, float]] = {}
        for n in nodes:
            row: dict[str, float] = {}
            keys = []
            for rid in runs:
                keys += [k for k in parts[rid][n] if k != LMP and k not in keys]
            for k in keys:
                rid = self.publisher(k)
                if rid is not None and rid in parts:
                    row[k] = float(parts[rid][n].get(k, 0.0))
                elif any(abs(parts[r][n].get(k, 0.0)) > 1e-9 for r in runs):
                    raise RunError(f"component {k!r} at node {n!r} is non-zero but no run publishes it: the published "
                                   f"LMP would leave it out; add it to a run's `publishes`")
            row[LMP] = float(sum(row.values()))
            out[n] = row
        total = {n: out[n][LMP] for n in nodes}
        for rid in ch.order:
            r = ch.runs[rid]
            if r.role != "adder":
                continue
            ids = [c for c in sorted(r.publishes) if not self._is_product(c)]
            if ids:  # one adder per run, however many ids it is published under
                add = self.adder(rid, nodes)
                for n in nodes:
                    for c in ids:
                        out[n][c] = add[n]
                    total[n] += add[n]
        for n in nodes:
            out[n]["total"] = total[n]
        return out

    def _is_product(self, c: str) -> bool:
        p = self.quantities.problem
        return p is not None and c in p.reserves.products

    def adder(self, run_id: str, nodes: Iterable[str] | None = None) -> dict[str, float]:
        """An adder run's energy adder per node: max(floor, its price − its from_run's)."""
        self._need()
        r = self.chain.runs[run_id]
        if r.role != "adder":
            raise RunError(f"run {run_id!r} is a {r.role} run, not an adder run")
        rule = self.chain.adders.get(run_id, Adder())
        a, b = self.solutions[run_id], self.solutions[r.from_run]
        p = b.problem
        nodes = list(p.nodes) if nodes is None else list(nodes)
        out = {}
        for n in nodes:
            if rule.basis == "lambda":
                area = p.nodes[n].area
                d = a.lam[area] - b.lam[area]
            else:
                d = a.lmp(n) - b.lmp(n)
            out[n] = max(rule.floor, float(d))
        return out

    def mcp(self, product: str, at: str, *, capped: bool = True) -> float:
        """A reserve product's price at a node or resource: from the run publishing it, plus every adder run's
        max(floor, its MCP − its from_run's MCP) for that product; then at most the chain's cap for the product
        (`Chain(mcp_caps=)`), unless `capped=False` asks for the sum itself."""
        self._need()
        rid = self.publisher(product)
        if rid is None:
            raise RunError(f"no run publishes {product!r}")
        v = self.solutions[rid].mcp(product, at)
        for aid in self.chain.order:
            r = self.chain.runs[aid]
            if r.role == "adder" and product in r.publishes:
                rule = self.chain.adders.get(aid, Adder())
                v += max(rule.floor, self.solutions[aid].mcp(product, at) - self.solutions[r.from_run].mcp(product,
                                                                                                         at))
        cap = self.chain.mcp_caps.get(product) if capped else None
        return float(v if cap is None else min(v, cap))

    def price_output(self, *, market: str, interval_end: datetime, stamp: str, params_as_of: date,
                     nodes: Iterable[str] | None = None,
                     aggregates: Mapping[str, Mapping[str, float]] | None = None) -> PriceOutput:
        """A `model.PriceOutput`: the published prices (adders included) and the price-setting run's duals, each
        with its penalty-priced flag (invariant 5); `run` is the price-setting run."""
        prices = self.prices(nodes)
        for loc, w in (aggregates or {}).items():
            prices[loc] = aggregate(prices, w)
        rid = self.chain.price_run()
        if rid is None:
            raise RunError("no run of the chain publishes prices")
        return PriceOutput(market, rid, interval_end, stamp, params_as_of, prices, self.solutions[rid].duals())


__all__ = ["AddDemand", "Adder", "AreaPrices", "CapRegime", "Chain", "ChainResult", "ReleaseUnits",
           "RequirementCurves", "RunContext", "RunError", "SetLimits", "Transform"]
