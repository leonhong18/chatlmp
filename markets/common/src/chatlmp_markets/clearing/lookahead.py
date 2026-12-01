"""Multi-interval look-ahead dispatch.

One LP over the intervals of a horizon: each interval is an ordinary `Problem` (its own `hours`, offers, bids, network
rows, reserves and penalties), and the problems are stacked and joined by rows that cross intervals.

    la = Lookahead([p0, p1, p2], ramps=[Ramp("g1", up=2.0)], storage=[Storage("b1", 0, 400, "b1:d", "b1:c")],
                   terminal=[Terminal("b1", lo=100)], initial=State(dispatch={"g1": 80}, soc={"b1": 200}))
    s = la.solve(opts)
    s.binding               # the first interval's `Solution`: the settled one
    s.steps[1:]             # the advisory intervals' `Solution`s
    s.prices()              # the binding interval's {node: {energy, loss, congestion, ..., lmp}}
    s.state()               # what the next run carries: dispatch and state of charge at the end of the binding interval

**The stack.** `_Stack` is the core's `problem._Run` over every interval's columns and rows, so the two-pass curve
cutter, the MIP dual convention (integers fixed at the dispatch solution, re-solved as an LP), the pricing run and the
lossy-link repair are the core's own code. One interval's rows and columns are those `Problem.solve` would build, in
the same order; a one-interval look-ahead with no prior state is therefore the same LP as `Problem.solve`, and its
prices are that LP's. Objective units are $ over the horizon: each column carries its own interval's `hours`.

**Rows across intervals.** m_t is the length of interval t in minutes, h_t in hours; p_t is an offer's MW, c_t a bid's.
- **Ramp** (`Ramp`): for t ≥ 1, `−down·m_t ≤ p_t − p_(t−1) ≤ up·m_t`; for t = 0 the same with p_(−1) the `State`'s
  carried MW. A dispatch is the MW at the end of its interval, so the ramp time of interval t is m_t, whatever the
  lengths on either side. A ramp row is built only between intervals in which the resource runs at both ends (an `off`
  three-part interval, or a carried commitment of 0, breaks the chain: a start is not a ramp). A `penalty` makes the
  row soft ($/MWh of violation in that interval).
- **State of charge** (`Storage`), E_t the energy at the end of interval t, in MWh:
  `E_t = E_(t−1) + η_c·c_t·h_t − d_t·h_t/η_d`, with `soc_min ≤ E_t ≤ soc_max` and E_(−1) the carried `State.soc`. Its
  discharge is an offer and its charge a bid of the interval problems, named by id. LMPs below the storage's own
  losses can make the LP charge and discharge at once; `exclusive` (`"auto"`: only where it did) makes one direction
  binary per interval, and the prices come from the fixed-integer LP (the core's dual convention).
- **Terminal conditions** (`Terminal`), on the last interval: `lo ≤ E_T ≤ hi` and a value per MWh left in store, or
  `lo ≤ p_T ≤ hi` for an offer; `penalty` makes the bound soft ($/MWh for a storage, $/MWh of the interval for a
  dispatch). An untreated end of horizon empties a storage, so a real run names one.

**What is not here.** Multi-interval commitment: a `free` commitment in a horizon of more than one interval is refused
(a start-up cost would be charged per interval, and minimum run times are not modelled). A market's look-ahead takes
commitments from the run that made them, as NYISO's RTD does from RTC and CAISO's RTD from STUC and the FMM. A relaxed commitment with a
start-up cost not yet paid is refused for the same reason; fast-start pricing's relaxed commitments carry no start-up
cost (it is amortized into their offer).

**Prices** (the binding interval, t = 0; every dual is in $/MWh of its own interval, as `Solution`'s are):

    LMP_i = λ_a·(1 − ℓ_i) − Σ_k SF_ki·μ_k − Σ_g c_gi·η_g              energy λ_a; loss −λ_a·ℓ_i; congestion −Σ SF·μ

`prices()` is `prices.assemble` on the binding `Solution`: the same three components, the same signs, the same identity
(`lmp` = their sum), and they are the duals of the binding interval's own rows divided by h_0. A row that crosses
intervals has no coefficient on a node's balance, so it adds no component; its effect is in λ_0 and the μ of interval 0.
That effect is exact and readable. For an offer or bid with a column strictly inside one of its pieces at interval t
(so the LP is free to move it either way), stationarity of that column gives

    LMP_(n(i),t) = marginal offer or bid price + Σ rent

where the rent terms, `rent(resource, t)`, are ($/MWh):
- the ramp row of its own interval: `+ramp_mu[r, t]`, and the row into the next one: `−ramp_mu[r, t+1]·h_(t+1)/h_t`.
  `ramp_mu` is ≥ 0 when the up limit binds and ≤ 0 when the down limit binds. It is in $/MWh of the row's own interval;
  the ratio of lengths is why a 15-minute interval's ramp shadow counts three times in a 5-minute one before it;
- the state-of-charge row, for a discharge offer: `+soc_value[s, t]/η_d`, for a charge bid: `+η_c·soc_value[s, t]`.
  `soc_value` is the value of 1 MWh more in store at the end of interval t ($/MWh; the negated dual of the row, not
  divided by h: the row is in MWh). It is equal across intervals until E hits a bound, where it changes;
- the terminal row of the last interval: `+terminal_mu[r]` (a dispatch bound).

So a binding interval's price shows a ramp or state-of-charge effect exactly when the resource that sets it has a
rent: `setters(0)` lists every resource strictly inside a piece with its price, its rent terms and the LMP at its node,
and the identity above holds term by term (`Setter.residual` is its error). A resource whose rent is 0 is priced as in a
single-interval dispatch. Several setters can carry different rents, so no single "ramp component" of λ is defined.

**Rolling** (`roll`): a `window(k, state, intervals)` gives the `Lookahead` of run k, solved with the state carried from
run k−1; its binding interval gives the next state, so the advisory intervals of one run constrain nothing in the next.

**Interval structures are data.** A market states a run's look-ahead on `Run.horizon` and its clock in a
`ProcessClock`; `plan` reads them into a `WindowPlan` of interval lengths, and `stages` reads a market's passes in
`carry_from` order. `Horizon("key", "steps")` is the shape for unequal intervals: the key's value is the list of each
interval's minutes (NYISO's RTD), while `"intervals"`, `"min"` and `"h"` mean equal intervals of the process's length
(RTC's and CAISO's 15 minutes, IESO's 11 × 5 minutes, PJM's IT SCED). The numbers live in each market's parameter tables.

**Runs.** `solve(opts, source=dispatch_solution)` is a pricing run on a look-ahead dispatch, as `Problem.solve(source=)` is
for one interval, and `solve_chain(chain, la)` runs a market's chain of runs over the horizon, each run's transforms
applied interval by interval.
"""
from __future__ import annotations

import math
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Literal

import numpy as np

from ..model._frozen import FrozenMap, ModelError, finish
from ..model.records import Horizon, Pass, ProcessClock, Run
from ..timeline import Interval
from .prices import NodePrices, assemble
from .problem import TOL, ClearingError, Problem, Solution, SolveOptions, _Col, _Run
from .runs import Chain, ChainResult, RunContext


class LookaheadError(ClearingError):
    """A look-ahead that cannot be built: an unknown resource, a free commitment over several intervals, a bad plan."""


# ---- inputs --------------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Ramp:
    """How fast a resource moves between intervals (module docstring). `up` and `down` are MW/min (`down` defaults to
    `up`); `kind` is what `resource` names: an offer, a bid or a link. `penalty` ($/MWh of violation) softens the row."""

    resource: str
    up: float
    down: float | None = None
    kind: Literal["offer", "bid", "link"] = "offer"
    penalty: float | None = None

    def __post_init__(self):
        finish(self)
        if self.up < 0 or (self.down is not None and self.down < 0):
            raise LookaheadError(f"ramp of {self.resource!r}: rates are MW/min magnitudes (>= 0)")
        if self.penalty is not None and self.penalty <= 0:
            raise LookaheadError(f"ramp of {self.resource!r}: penalty must be positive")

    @property
    def key(self) -> str:
        return f"{self.kind}:{self.resource}"

    @property
    def down_rate(self) -> float:
        return self.up if self.down is None else self.down


@dataclass(frozen=True)
class Storage:
    """A resource with a state of charge (module docstring): its energy range in MWh, the offer that discharges it and
    the bid that charges it (either may be None), and the efficiency of each direction in (0, 1]."""

    id: str
    soc_min: float
    soc_max: float
    discharge: str | None = None
    charge: str | None = None
    eta_discharge: float = 1.0
    eta_charge: float = 1.0
    exclusive: bool | Literal["auto"] = "auto"

    def __post_init__(self):
        finish(self)
        if self.soc_max < self.soc_min:
            raise LookaheadError(f"storage {self.id!r}: soc_max is below soc_min")
        if not (0 < self.eta_discharge <= 1 and 0 < self.eta_charge <= 1):
            raise LookaheadError(f"storage {self.id!r}: efficiencies must be in (0, 1]")
        if self.discharge is None and self.charge is None:
            raise LookaheadError(f"storage {self.id!r}: names neither a discharge offer nor a charge bid")


@dataclass(frozen=True)
class Terminal:
    """A condition on the last interval: a storage's end energy in [lo, hi] MWh and a value in $/MWh of what is left
    (`kind="storage"`), or an offer's end dispatch in [lo, hi] MW (`kind="offer"`). `penalty` softens the bounds."""

    resource: str
    lo: float | None = None
    hi: float | None = None
    value: float = 0.0
    penalty: float | None = None
    kind: Literal["storage", "offer"] = "storage"

    def __post_init__(self):
        finish(self)
        if self.lo is not None and self.hi is not None and self.hi < self.lo:
            raise LookaheadError(f"terminal condition of {self.resource!r}: hi is below lo")
        if self.kind == "offer" and self.value:
            raise LookaheadError(f"terminal condition of {self.resource!r}: an end dispatch has no value per MWh")
        if self.penalty is not None and self.penalty <= 0:
            raise LookaheadError(f"terminal condition of {self.resource!r}: penalty must be positive")

    @property
    def key(self) -> str:
        return f"{self.kind}:{self.resource}"


@dataclass(frozen=True)
class State:
    """What a run carries from the binding interval before it: dispatch and flows in MW, bids' MW, the state of charge
    in MWh, and commitment 0 or 1 of three-part offers (an offer not listed counts as running)."""

    dispatch: Mapping[str, float] = field(default_factory=FrozenMap)
    soc: Mapping[str, float] = field(default_factory=FrozenMap)
    flows: Mapping[str, float] = field(default_factory=FrozenMap)
    bids: Mapping[str, float] = field(default_factory=FrozenMap)
    commitment: Mapping[str, int] = field(default_factory=FrozenMap)

    def __post_init__(self):
        finish(self)


# ---- the horizon ---------------------------------------------------------------------------------------------------
class Lookahead:
    """The intervals of one run and the rows that join them (module docstring). `steps` are the interval `Problem`s,
    binding first, each with its own `hours`; `initial` is the carried `State`."""

    def __init__(self, steps: Sequence[Problem], *, ramps: Iterable[Ramp] = (), storage: Iterable[Storage] = (),
                 terminal: Iterable[Terminal] = (), initial: State | None = None):
        self.steps = list(steps)
        self.ramps = tuple(ramps)
        self.storage = tuple(storage)
        self.terminal = tuple(terminal)
        self.initial = initial if initial is not None else State()

    def copy(self, steps: Sequence[Problem] | None = None) -> Lookahead:
        """A copy with its own interval problems (`steps`, or copies of these)."""
        return Lookahead([p.copy() for p in self.steps] if steps is None else steps, ramps=self.ramps,
                         storage=self.storage, terminal=self.terminal, initial=self.initial)

    def map(self, fn: Callable[[Problem, int], Problem | None]) -> Lookahead:
        """Apply a transform to each interval's problem, in place (`fn(problem, index)` may return a replacement)."""
        for t, p in enumerate(self.steps):
            out = fn(p, t)
            if out is not None:
                self.steps[t] = out
        return self

    @property
    def minutes(self) -> list[float]:
        return [p.hours * 60.0 for p in self.steps]

    def _check(self) -> None:
        if not self.steps:
            raise LookaheadError("a look-ahead needs at least one interval")
        errs: list[str] = []
        many = len(self.steps) > 1
        for t, p in enumerate(self.steps):
            for o in p.offers.values():
                tp = o.three_part
                if not many or tp is None:
                    continue
                if tp.status == "free":
                    errs.append(f"interval {t}: offer {o.id!r} has a free commitment; a look-ahead takes commitments "
                                f"from the run that made them (status on, off or relaxed)")
                elif tp.status == "relaxed" and tp.startup and not tp.initially_on:
                    errs.append(f"interval {t}: offer {o.id!r} is relaxed with an unpaid start-up cost, which would be "
                                f"charged per interval; amortize it into the offer")
        seen: set[str] = set()
        for r in self.ramps:
            if r.key in seen:
                errs.append(f"{r.kind} {r.resource!r} has two ramps")
            seen.add(r.key)
            pool = {"offer": "offers", "bid": "bids", "link": "links"}[r.kind]
            for t, p in enumerate(self.steps):
                if r.resource not in getattr(p, pool):
                    errs.append(f"ramp: {r.kind} {r.resource!r} is not in interval {t}")
                elif r.kind == "link" and p.links[r.resource].ramp is not None:
                    errs.append(f"link {r.resource!r} has a ramp row and a one-interval `LinkRamp` in interval {t}; "
                                f"give it one of the two")
        seen = set()
        for s in self.storage:
            if s.id in seen:
                errs.append(f"storage {s.id!r} is listed twice")
            seen.add(s.id)
            if s.id not in self.initial.soc:
                errs.append(f"storage {s.id!r}: no state of charge in the initial state")
            for t, p in enumerate(self.steps):
                if s.discharge is not None and s.discharge not in p.offers:
                    errs.append(f"storage {s.id!r}: offer {s.discharge!r} is not in interval {t}")
                if s.charge is not None and s.charge not in p.bids:
                    errs.append(f"storage {s.id!r}: bid {s.charge!r} is not in interval {t}")
        ids = {s.id for s in self.storage}
        last = self.steps[-1]
        seen = set()
        for c in self.terminal:
            if c.key in seen:
                errs.append(f"{c.kind} {c.resource!r} has two terminal conditions")
            seen.add(c.key)
            if c.kind == "storage" and c.resource not in ids:
                errs.append(f"terminal condition: unknown storage {c.resource!r}")
            if c.kind == "offer" and c.resource not in last.offers:
                errs.append(f"terminal condition: offer {c.resource!r} is not in the last interval")
        if errs:
            raise LookaheadError("; ".join(errs))

    def solve(self, opts: SolveOptions | None = None, *, source: LookaheadSolution | None = None) -> LookaheadSolution:
        """Solve the horizon (module docstring). With `source`, a solved look-ahead of the same intervals, this is a
        pricing run on it (`Problem.solve(source=)`): integers fixed at the source's, the relaxation strategy applied
        to its violations and flows, and one LP's duals are the prices."""
        opts = opts or SolveOptions()
        self._check()
        if source is not None:
            return self._price_on(opts, source)
        links = [{l for l, s in p.links.items() if s.exclusive is True and p._lossy(s)} for p in self.steps]
        store = {(s.id, t) for s in self.storage if s.exclusive is True for t in range(len(self.steps))}
        disp = _Stack(self, opts, opts.penalties, links, store)
        disp.dispatch()
        circ: list[list[str]] = [[] for _ in self.steps]
        # checked again after every re-solve: the binaries added for one interval can move the waste to another,
        # so the loop ends only when no link circulates and no storage charges and discharges at once
        for _ in range(sum(len(p.links) for p in self.steps) + len(self.storage) * len(self.steps) + 1):
            new = [sorted(l for l in p.links if l not in links[t] and p.links[l].exclusive == "auto"
                          and p._lossy(p.links[l]) and disp.inner[t].circulating(l)) for t, p in enumerate(self.steps)]
            waste = disp.wasting() - store
            if not (any(new) or waste):
                break
            circ = [sorted(set(circ[t]) | set(new[t])) for t in range(len(self.steps))]
            links = [links[t] | set(new[t]) for t in range(len(self.steps))]
            store |= waste
            disp = _Stack(self, opts, opts.penalties, links, store)
            disp.dispatch()
        if disp.status != "Optimal":
            return LookaheadSolution.failed(self, disp.status, disp)
        pricing = None
        if any(p._needs_pricing(opts, None) for p in self.steps):
            pricing = _Stack(self, opts, opts.pricing_penalties or opts.penalties, links, store)
            pricing.price_from(disp)
            if pricing.status != "Optimal":
                return LookaheadSolution.failed(self, f"pricing run: {pricing.status}", pricing)
        return LookaheadSolution.of(self, disp, pricing, opts, circ)

    def _price_on(self, opts: SolveOptions, source: LookaheadSolution) -> LookaheadSolution:
        run = source._disp
        if run is None or not source.ok:
            raise LookaheadError(f"a pricing run needs a solved source; the source ended {source.status!r}")
        if len(run.inner) != len(self.steps):
            raise LookaheadError(f"the source has {len(run.inner)} intervals and this look-ahead {len(self.steps)}")
        links = []
        for t, p in enumerate(self.steps):
            links.append({l for l in run.inner[t].exclusive if l in p.links})
            for o in p.offers.values():
                tp = o.three_part
                if tp is not None and tp.status == "free" and o.id not in run.inner[t].fixed_int:
                    raise ClearingError(f"offer {o.id!r}: its commitment is free, but the run it is priced on did not "
                                        f"commit it; give it status on, off or relaxed")
        pricing = _Stack(self, opts, opts.pricing_penalties or opts.penalties, links, set(run.store))
        pricing.price_from(run)
        if pricing.status != "Optimal":
            return LookaheadSolution.failed(self, f"pricing run: {pricing.status}", pricing)
        s = LookaheadSolution.of(self, pricing, None, opts, [[] for _ in self.steps])
        s.info["priced_on_source"] = True
        for step in s.steps:
            step.info["priced_on_source"] = True
        return s


# ---- the stacked run -----------------------------------------------------------------------------------------------
_TAGGED = re.compile(r"^(?:([^:@]*):)?@(\d+)\|(.*)$", re.S)


def _name(name: str, t: int) -> str:
    """A row or column name of interval t: the kind before the first colon stays first (`bal:@2|A`), so names the core
    forms from an id (`f"bal:{area}"`, `f"rviol:{req}:{k}"`) also match when the id is tagged (`_id`)."""
    head, sep, rest = name.partition(":")
    return f"{head}:@{t}|{rest}" if sep else f"@{t}|{name}"


def _id(id: str, t: int) -> str:
    return f"@{t}|{id}"


def _strip(key: str, t: int) -> str | None:
    """`key` of interval t without its tag; None for another interval's key or a name not tagged."""
    m = _TAGGED.match(key)
    if m is None or int(m[2]) != t:
        return None
    return f"{m[1]}:{m[3]}" if m[1] is not None else m[3]


def _select(d: Mapping[str, Any], t: int) -> dict[str, Any]:
    return {raw: v for k, v in d.items() if (raw := _strip(k, t)) is not None}


class _Joint:
    """What the inherited pricing run reads of `self.p`: each interval's areas and rows under their tagged ids. Offers
    are empty: the check that a free commitment was committed is per interval (`Lookahead._price_on`)."""

    hours = 1.0

    def __init__(self, steps: Sequence[Problem]):
        self.offers: dict = {}
        self.areas = {_id(a, t): s for t, p in enumerate(steps) for a, s in p.areas.items()}
        self.rows = {_id(r, t): row for t, p in enumerate(steps) for r, row in p.rows.items()}


class _Stack(_Run):
    """A `_Run` over every interval's columns and rows, each interval built by its own `_Run` (`inner`), joined by the
    rows that cross intervals. After a solve, each `inner` run holds its interval's share of the solution, so
    `Solution.of` reads it as it reads any run."""

    def __init__(self, la: Lookahead, opts: SolveOptions, table, links: list[set[str]], store: set[tuple[str, int]]):
        super().__init__(_Joint(la.steps), opts, table, set())
        self.la = la
        self.links_x = links
        self.store = set(store)
        self.inner: list[_Run] = []
        self.offset: list[int] = []
        self.n_inner = 0
        self.ramp_rows: dict[tuple[str, int], tuple[str, list[int]]] = {}
        self.soc_cols: dict[tuple[str, int], int] = {}
        self.soc_rows: dict[tuple[str, int], str] = {}
        self.term_rows: dict[str, tuple[str, list[int]]] = {}

    def build(self) -> None:
        self.cols, self.rows, self.row_meta, self.slack_of = [], {}, {}, {}
        self.band_min, self.req_viol, self.req_beyond = {}, {}, {}
        self.room = {}
        self.inner, self.offset = [], []
        self.ramp_rows, self.soc_cols, self.soc_rows, self.term_rows = {}, {}, {}, {}
        for t, p in enumerate(self.la.steps):
            r = _Run(p, self.opts, self.table, self.links_x[t])
            r.fixed_int, r.adjust, r.slack_cap = (_select(d, t) for d in (self.fixed_int, self.adjust, self.slack_cap))
            r.release = {raw for k in self.release if (raw := _strip(k, t)) is not None}
            r.uncapped = {raw for k in self.uncapped if (raw := _strip(k, t)) is not None}
            r.build()
            off = len(self.cols)
            for c in r.cols:
                self.cols.append(_Col(_name(c.name, t), c.kind, _id(c.owner, t), c.a, c.b, c.lb, c.ub,
                                      [(_name(n, t), v) for n, v in c.entries], c.integer, c.elig, c.scale, c.extra))
            for n, b in r.rows.items():
                self.rows[_name(n, t)] = list(b)
                self.row_meta[_name(n, t)] = r.row_meta[n]
            for rid, js in r.slack_of.items():
                self.slack_of[_id(rid, t)] = [off + j for j in js]
            for (kind, rid, side), cols in r.room.items():  # the rows' bounded room, in the stack's columns
                self.room[(kind, _id(rid, t), side)] = [(off + j, u) for j, u in cols]
            self.band_min.update({_id(rid, t): v for rid, v in r.band_min.items()})
            self.req_viol.update({_id(q, t): [(off + j, w, x) for j, w, x in s] for q, s in r.req_viol.items()})
            self.req_beyond.update({_id(q, t): [(off + j, w, x) for j, w, x in s] for q, s in r.req_beyond.items()})
            self.inner.append(r)
            self.offset.append(off)
        self.n_inner = len(self.cols)
        for rp in self.la.ramps:
            self._ramp(rp)
        for s in self.la.storage:
            self._storage(s)
        for c in self.la.terminal:
            self._terminal(c)

    # -- the rows across intervals -----------------------------------------------------------------------------------
    def _mw(self, kind: str, rid: str, t: int) -> tuple[float, list[tuple[int, float]], bool]:
        """A resource's MW in interval t as (constant, [(column, coefficient)], running)."""
        r, off = self.inner[t], self.offset[t]
        if kind == "link":
            return 0.0, [(off + j, d) for j, d in r.link_cols[rid]], True
        if kind == "bid":
            b = r.p.bids[rid]
            return float(b.min_mw), [(off + j, 1.0) for j in r.bid_of[rid]], True
        o = r.p.offers[rid]
        if rid not in r.seg_of:  # a three-part offer with status off has no columns
            return 0.0, [], False
        cols = [(off + j, 1.0) for j in r.seg_of[rid]]
        tp = o.three_part
        if tp is None:
            return float(o.lo), cols, True
        return 0.0, cols + [(off + r.u_of[rid], float(tp.min_mw))], True

    def _soft(self, row: str, tag: str, t: int, price: float, scale: float) -> list[int]:
        """Slack columns on a two-sided row: + relieves the upper side, − the lower."""
        out = []
        for side, sign in (("up", -1.0), ("lo", 1.0)):
            out.append(self._col(_Col(_name(f"slack:{tag}:{side}", t), "slack", _id(tag, t), price, 0.0, 0.0, math.inf,
                                      [(row, sign)], scale=scale)))
        return out

    def _prior(self, rp: Ramp) -> float | None:
        s = self.la.initial
        if rp.kind == "offer":
            if s.commitment.get(rp.resource, 1) == 0:
                return None
            if s.dispatch and rp.resource not in s.dispatch:
                raise ClearingError(f"look-ahead: the initial state gives no dispatch for {rp.resource!r}: an empty state "
                                    "means no prior interval, a partial one would drop its ramp from the first interval")
            return s.dispatch.get(rp.resource)
        return (s.flows if rp.kind == "link" else s.bids).get(rp.resource)

    def _ramp(self, rp: Ramp) -> None:
        up, down = float(rp.up), float(rp.down_rate)
        before: tuple[float, list[tuple[int, float]], bool] | None = None
        for t, p in enumerate(self.la.steps):
            const, cols, on = self._mw(rp.kind, rp.resource, t)
            if t == 0:
                prior = self._prior(rp)
                base = None if prior is None else prior
                prev: list[tuple[int, float]] = []
            elif before is None or not before[2]:
                base, prev = None, []
            else:
                base, prev = before[0], before[1]
            before = (const, cols, on)
            if not on or base is None:
                continue
            m = p.hours * 60.0
            name = self._row(_name(f"lramp:{rp.key}", t), base - const - down * m, base - const + up * m,
                             ("ramp", rp.key))
            for j, v in cols:
                self.cols[j].entries.append((name, v))
            for j, v in prev:
                self.cols[j].entries.append((name, -v))
            slack = [] if rp.penalty is None else self._soft(name, f"lramp:{rp.key}", t, float(rp.penalty), p.hours)
            self.ramp_rows[(rp.key, t)] = (name, slack)

    def _storage(self, s: Storage) -> None:
        init = float(self.la.initial.soc[s.id])
        last = len(self.la.steps) - 1
        lo_end, hi_end, value = float(s.soc_min), float(s.soc_max), 0.0
        soft = None
        for c in self.la.terminal:
            if c.kind == "storage" and c.resource == s.id:
                value += float(c.value)
                if c.penalty is not None:
                    soft = c
                else:
                    lo_end = max(lo_end, c.lo) if c.lo is not None else lo_end
                    hi_end = min(hi_end, c.hi) if c.hi is not None else hi_end
        before = None
        for t, p in enumerate(self.la.steps):
            h = p.hours
            lb, ub = (lo_end, hi_end) if t == last else (float(s.soc_min), float(s.soc_max))
            e = self._col(_Col(_name(f"soc:{s.id}", t), "soc", _id(s.id, t), -value if t == last else 0.0, 0.0, lb, ub, []))
            rhs = init if t == 0 else 0.0
            d_c, d_cols, _ = self._mw("offer", s.discharge, t) if s.discharge is not None else (0.0, [], True)
            c_c, c_cols, _ = self._mw("bid", s.charge, t) if s.charge is not None else (0.0, [], True)
            rhs -= h / s.eta_discharge * d_c
            rhs += s.eta_charge * h * c_c
            row = self._row(_name(f"soc:{s.id}", t), rhs, rhs, ("soc", s.id))
            self.cols[e].entries.append((row, 1.0))
            if before is not None:
                self.cols[before].entries.append((row, -1.0))
            for j, v in d_cols:
                self.cols[j].entries.append((row, h / s.eta_discharge * v))
            for j, v in c_cols:
                self.cols[j].entries.append((row, -s.eta_charge * h * v))
            self.soc_cols[(s.id, t)] = e
            self.soc_rows[(s.id, t)] = row
            before = e
            if (s.id, t) in self.store and d_cols and c_cols:
                self._exclusive(s, t, d_c, d_cols, c_c, c_cols)
        if soft is not None:
            row = self._row(_name(f"term:{soft.key}", last), -math.inf if soft.lo is None else soft.lo,
                            math.inf if soft.hi is None else soft.hi, ("terminal", soft.key))
            self.cols[self.soc_cols[(s.id, last)]].entries.append((row, 1.0))
            self.term_rows[soft.key] = (row, self._soft(row, f"term:{soft.key}", last, float(soft.penalty), 1.0))

    def _exclusive(self, s: Storage, t: int, d_c, d_cols, c_c, c_cols) -> None:
        """Discharge only when z = 1, charge only when z = 0, in interval t (module docstring)."""
        p = self.la.steps[t]
        z = self._binary(_name(f"sdir:{s.id}", t), s.id)
        d_hi = float(p.offers[s.discharge].hi)
        c_hi = float(p.bids[s.charge].hi)
        rd = self._row(_name(f"sdis:{s.id}", t), -math.inf, -d_c)
        rc = self._row(_name(f"schg:{s.id}", t), -math.inf, c_hi - c_c)
        for j, v in d_cols:
            self.cols[j].entries.append((rd, v))
        for j, v in c_cols:
            self.cols[j].entries.append((rc, v))
        self.cols[z].entries += [(rd, -d_hi), (rc, c_hi)]

    def _terminal(self, c: Terminal) -> None:
        if c.kind != "offer":
            return  # a storage's end energy is built with its state of charge
        t = len(self.la.steps) - 1
        const, cols, on = self._mw("offer", c.resource, t)
        if not on:
            return
        row = self._row(_name(f"term:{c.key}", t), -math.inf if c.lo is None else c.lo - const,
                        math.inf if c.hi is None else c.hi - const, ("terminal", c.key))
        for j, v in cols:
            self.cols[j].entries.append((row, v))
        slack = [] if c.penalty is None else self._soft(row, f"term:{c.key}", t, float(c.penalty), self.la.steps[t].hours)
        self.term_rows[c.key] = (row, slack)

    def wasting(self) -> set[tuple[str, int]]:
        """(storage, interval) where the solution charges and discharges at once."""
        if self.x_base is None:
            return set()
        out = set()
        for s in self.la.storage:
            if s.exclusive != "auto" or s.discharge is None or s.charge is None:
                continue
            for t in range(len(self.la.steps)):
                d = self.value("offer", s.discharge, t)
                c = self.value("bid", s.charge, t)
                if d > TOL and c > TOL:
                    out.add((s.id, t))
        return out

    def value(self, kind: str, rid: str, t: int) -> float:
        const, cols, _ = self._mw(kind, rid, t)
        return float(const + sum(self.x_base[j] * v for j, v in cols))

    def _links_x(self):
        """Each interval's exclusive links, keyed by tagged id, with their columns in the stack."""
        out = []
        for t, r in enumerate(self.inner):
            off = self.offset[t]
            out += [(_id(l, t), r.p.links[l], [(off + j, d) for j, d in r.link_cols[l]])
                    for l in sorted(r.exclusive) if l in r.link_cols]
        return out

    def row_flow(self, rid: str) -> float:
        m = _TAGGED.match(rid)
        return self.inner[int(m[2])].row_flow(m[3])

    # -- each interval's share of the solution -----------------------------------------------------------------------
    def _keep(self, st, x, y, rc, obj, owner, names, d, cuts) -> None:
        super()._keep(st, x, y, rc, obj, owner, names, d, cuts)
        x, owner, rc = np.asarray(x, float), np.asarray(owner), np.asarray(rc, float)
        per: list[dict[str, float]] = [{} for _ in self.inner]
        for name, v in self.duals.items():
            m = _TAGGED.match(name)
            per[int(m[2])][f"{m[1]}:{m[3]}" if m[1] is not None else m[3]] = v
        cost = np.asarray(d["cost"], float)
        for t, r in enumerate(self.inner):
            off, n = self.offset[t], len(r.cols)
            keep = (owner >= off) & (owner < off + n)
            r.status, r.x_sub, r.owner, r.names, r.d = st, x[keep], owner[keep] - off, names, d
            r.cuts = cuts[off:off + n]
            r.x_base = self.x_base[off:off + n]
            r.duals, r.rc = per[t], rc[keep]
            r.lp_objective = float(cost[keep] @ x[keep])
            r.mip_objective, r.passes, r.held = self.mip_objective, self.passes, self.held
            r.relaxed = _select(self.relaxed, t)
            r.info_bounded = {(k, raw): v for (k, i), v in self.info_bounded.items()
                              if (raw := _strip(i, t)) is not None}
            r.x_inc = None if self.x_inc is None else self.x_inc[off:off + n]
            r.raised = [raw for n in self.raised if (raw := _strip(n, t)) is not None]
            r.raise_failed = [raw for n in self.raise_failed if (raw := _strip(n, t)) is not None]
            r.lifted = [(k, raw) for k, i in self.lifted if (raw := _strip(i, t)) is not None]
            r.release = {raw for k in self.release if (raw := _strip(k, t)) is not None}
            # the stack's own bounded room (balance, requirements) of this interval, in the interval's columns
            for (kind, owner_id, side), cols in self.room.items():
                raw = _strip(owner_id, t)
                if raw is not None:
                    r.room[(kind, raw, side)] = [(j - off, u) for j, u in cols]


# ---- the solution --------------------------------------------------------------------------------------------------
@dataclass
class Setter:
    """A resource strictly inside one of its pieces at an interval: `price` its marginal offer or bid price there, `rent`
    the terms of `LookaheadSolution.rent`, `lmp` the price at its node (module docstring)."""

    resource: str
    node: str
    price: float
    lmp: float
    rent: dict[tuple[str, str, int], float]

    @property
    def residual(self) -> float:
        """`lmp − price − Σ rent`: 0 up to the solver's tolerance and, on a sloped piece, the cut's width."""
        return self.lmp - self.price - sum(self.rent.values())


@dataclass
class LookaheadSolution:
    """A solved horizon. `steps[t]` is interval t's `Solution` (quantities from the dispatch run, prices from the pricing
    run when there was one); `binding` is the first. `objective` is $ over the horizon at the exact curve costs, the
    rows across intervals' penalties and terminal values included.

    `ramp_mu[(key, t)]` ($/MWh of interval t; ≥ 0 when the up limit binds, ≤ 0 when the down limit binds, key = `Ramp.key`),
    `ramp_slack`, `soc[(s, t)]` (MWh at the end of t), `soc_value[(s, t)]` ($/MWh in store), `terminal_mu[key]` ($/MWh of
    the last interval for a dispatch bound, $/MWh in store for a storage bound; same signs), and each flag in
    `penalty_priced` (`("ramp", key, t)`, `("terminal", key)`), as `Solution.penalty_priced` flags its rows."""

    status: str
    steps: list[Solution] = field(default_factory=list)
    objective: float = math.nan
    ramp_mu: dict[tuple[str, int], float] = field(default_factory=dict)
    ramp_slack: dict[tuple[str, int], float] = field(default_factory=dict)
    soc: dict[tuple[str, int], float] = field(default_factory=dict)
    soc_value: dict[tuple[str, int], float] = field(default_factory=dict)
    terminal_mu: dict[str, float] = field(default_factory=dict)
    penalty_priced: dict[tuple, bool] = field(default_factory=dict)
    info: dict = field(default_factory=dict)
    lookahead: Lookahead | None = None
    _disp: _Stack | None = None
    _pricing: _Stack | None = None

    @property
    def ok(self) -> bool:
        return self.status == "Optimal"

    @property
    def binding(self) -> Solution:
        """The binding (first) interval's `Solution`; a failed one when the horizon did not solve."""
        if self.steps:
            return self.steps[0]
        return Solution(self.status, problem=self.lookahead.steps[0] if self.lookahead and self.lookahead.steps else None)

    @property
    def advisory(self) -> list[Solution]:
        return self.steps[1:]

    @classmethod
    def failed(cls, la: Lookahead, status: str, run: _Stack) -> LookaheadSolution:
        return cls(status, info={"passes": run.passes}, lookahead=la)

    @classmethod
    def of(cls, la: Lookahead, disp: _Stack, pricing: _Stack | None, opts: SolveOptions, circ: list[list[str]]
           ) -> LookaheadSolution:
        pr = pricing if pricing is not None else disp
        steps = [Solution.of(p, disp.inner[t], pricing.inner[t] if pricing is not None else None, opts, circ[t])
                 for t, p in enumerate(la.steps)]
        s = cls("Optimal", steps=steps, lookahead=la, _disp=disp, _pricing=pricing)
        hours = [p.hours for p in la.steps]
        extra = sum(float(disp.x_base[j]) * c.a * c.scale for j, c in enumerate(disp.cols) if j >= disp.n_inner)
        s.objective = float(sum(x.objective for x in steps)) + extra
        for (key, t), (row, slack) in pr.ramp_rows.items():
            mu = -float(pr.duals[row]) / hours[t]
            s.ramp_mu[(key, t)] = mu
            sl = float(sum(disp.x_base[j] for j in disp.ramp_rows[(key, t)][1])) if (key, t) in disp.ramp_rows else 0.0
            s.ramp_slack[(key, t)] = sl
            pen = next((r.penalty for r in la.ramps if r.key == key), None)
            s.penalty_priced[("ramp", key, t)] = bool(sl > TOL or (pen is not None and abs(mu) >= pen - 1e-6))
        for (sid, t), j in disp.soc_cols.items():
            s.soc[(sid, t)] = float(disp.x_base[j])
            s.soc_value[(sid, t)] = -float(pr.duals[pr.soc_rows[(sid, t)]])
        last = len(la.steps) - 1
        for key, (row, slack) in pr.term_rows.items():
            scale = 1.0 if key.startswith("storage:") else hours[last]
            mu = -float(pr.duals[row]) / scale
            s.terminal_mu[key] = mu
            sl = float(sum(disp.x_base[j] for j in disp.term_rows[key][1])) if key in disp.term_rows else 0.0
            pen = next((c.penalty for c in la.terminal if c.key == key), None)
            s.penalty_priced[("terminal", key)] = bool(sl > TOL or (pen is not None and abs(mu) >= pen - 1e-6))
        s.info = {"passes": list(pr.passes), "storage_exclusive": sorted(disp.store),
                  "pricing_run": pricing is not None}
        return s

    # -- prices ------------------------------------------------------------------------------------------------------
    def prices(self, nodes: Iterable[str] | None = None, *, step: int = 0,
               references: Mapping[str, Mapping[str, float]] | None = None) -> NodePrices:
        """The interval's price components (default: the binding interval), `prices.assemble` on its `Solution`."""
        return assemble(self.steps[step], nodes, references=references)

    def rent(self, resource: str, step: int = 0) -> dict[tuple[str, str, int], float]:
        """The terms of `LMP = price + Σ rent` for a resource at an interval, $/MWh (module docstring), by (row kind, id,
        interval of the row): `("ramp", key, t)`, `("soc", storage, t)`, `("terminal", key, last)`. Only rows that exist."""
        la = self.lookahead
        out: dict[tuple[str, str, int], float] = {}
        h = [p.hours for p in la.steps]
        p = la.steps[step]
        kind = "offer" if resource in p.offers else "bid" if resource in p.bids else None
        if kind is None:
            raise LookaheadError(f"{resource!r} is neither an offer nor a bid of interval {step}")
        key = f"{kind}:{resource}"
        if (key, step) in self.ramp_mu:
            out[("ramp", key, step)] = self.ramp_mu[(key, step)]
        if (key, step + 1) in self.ramp_mu:
            out[("ramp", key, step + 1)] = -self.ramp_mu[(key, step + 1)] * h[step + 1] / h[step]
        for s in la.storage:
            v = self.soc_value[(s.id, step)]
            if kind == "offer" and s.discharge == resource:
                out[("soc", s.id, step)] = v / s.eta_discharge
            if kind == "bid" and s.charge == resource:
                out[("soc", s.id, step)] = s.eta_charge * v
        if step == len(la.steps) - 1 and key in self.terminal_mu and kind == "offer":
            out[("terminal", key, step)] = self.terminal_mu[key]
        return out

    def setters(self, step: int = 0) -> list[Setter]:
        """Every offer and bid strictly inside one of its pieces at interval `step`, with its rent (module docstring).
        At an exact tie the prices are the incremental ones (`problem`, "Solving" step 4), so the setters are read where
        the incremental MW went."""
        pr = self._pricing if self._pricing is not None else self._disp
        r = pr.inner[step]
        sol = self.steps[step]
        held = pr.opts.apply_eligibility and any(x.startswith("pricing") for x in pr.passes)
        xs = r.x_inc if r.x_inc is not None else r.x_base
        out: list[Setter] = []
        for kind, pool, table in (("offer", r.p.offers, r.seg_of), ("bid", r.p.bids, r.bid_of)):
            for rid, res in pool.items():
                for j in table.get(rid, ()):
                    c, x = r.cols[j], float(xs[j])
                    if held and c.elig != "yes":  # a lamination the pricing run holds: not free to move, so no setter
                        continue
                    if TOL < x < c.ub - TOL:
                        price = c.a + c.b * x if kind == "offer" else -(c.a + c.b * x)
                        out.append(Setter(rid, res.node, price, sol.lmp(res.node), self.rent(rid, step)))
                        break
        return out

    def state(self) -> State:
        """The state the next run carries: the binding interval's dispatch, bids, flows, commitments, end energy."""
        b = self.binding
        la = self.lookahead
        return State(dispatch=dict(b.dispatch), soc={s.id: self.soc[(s.id, 0)] for s in la.storage}, flows=dict(b.flows),
                     bids=dict(b.bids), commitment=dict(b.commitment))


# ---- a chain of runs over a horizon --------------------------------------------------------------------------------
@dataclass
class LookaheadChainResult:
    """The horizons of a chain's runs. `binding` is the chain's `ChainResult` on the binding interval (its `prices()`,
    `mcp`, adders and `price_output` work as for one interval); `step(t)` the same for an advisory interval."""

    chain: Chain
    solutions: dict[str, LookaheadSolution]
    notes: dict[str, list[dict]]

    def __getitem__(self, run_id: str) -> LookaheadSolution:
        return self.solutions[run_id]

    @property
    def ok(self) -> bool:
        return all(s.ok for s in self.solutions.values())

    @property
    def quantities(self) -> LookaheadSolution:
        return self.solutions[self.chain.quantity_run]

    def step(self, t: int) -> ChainResult:
        sols = {rid: (s.steps[t] if s.steps else s.binding) for rid, s in self.solutions.items()}
        return ChainResult(self.chain, sols, {rid: (n[t] if t < len(n) else {}) for rid, n in self.notes.items()})

    @property
    def binding(self) -> ChainResult:
        return self.step(0)


def solve_chain(chain: Chain, la: Lookahead, *, replay: bool = False) -> LookaheadChainResult:
    """Execute a chain's runs (`Chain.solve`) over a horizon: each run's integer policy, transforms and penalty table
    are applied interval by interval, then one LP is solved across the horizon, a pricing run on its `from_run`'s
    horizon when the run takes from one. Every interval of a run must end with the same penalty table (a `CapRegime`
    that splits across a horizon is refused). `replay`: a back-cast of published data, as for `Chain.solve`; every
    interval's transforms see it, so a mitigation step among them refuses it."""
    sols: dict[str, LookaheadSolution] = {}
    notes: dict[str, list[dict]] = {}
    for rid in chain.order:
        r = chain.runs[rid]
        src = sols.get(r.from_run) if r.from_run is not None else None
        if r.from_run is not None and (src is None or not src.ok):
            sols[rid] = LookaheadSolution(f"not run: {r.from_run!r} ended {src.status if src else 'unsolved'!r}",
                                          lookahead=la)
            notes[rid] = []
            continue
        steps, per_step, opts, on_source = [], [], None, False
        for t, p in enumerate(la.steps):
            src_t = src.steps[t] if src is not None else None
            earlier = {k: v.steps[t] for k, v in sols.items() if v.ok}
            ctx = RunContext(r, src_t, earlier, p, replay=replay)
            q, o, on_source = chain._prepare(r, p, ctx)
            if opts is not None and o.penalties != opts.penalties:
                raise LookaheadError(f"run {rid!r}: its intervals end under different penalty tables")
            opts = o
            steps.append(q)
            per_step.append(ctx.notes)
        h = la.copy(steps=steps)
        sols[rid] = h.solve(opts, source=src if on_source else None)
        sols[rid].info["run"] = rid
        notes[rid] = per_step
    return LookaheadChainResult(chain, sols, notes)


# ---- rolling a horizon forward -------------------------------------------------------------------------------------
@dataclass
class Rolled:
    """One run of a rolling horizon: its index, the state it started from and ended with, its intervals (when a
    `WindowPlan` gave them), and its solution."""

    index: int
    state_in: State
    state_out: State | None
    solution: LookaheadSolution
    intervals: tuple[Interval, ...] | None = None

    @property
    def ok(self) -> bool:
        return self.solution.ok


@dataclass
class RollResult:
    """The runs of a rolling horizon, in order. It stops at the first run that does not solve."""

    runs: list[Rolled]

    @property
    def ok(self) -> bool:
        return all(r.ok for r in self.runs)

    @property
    def binding(self) -> list[Solution]:
        """Each run's binding `Solution`, in order: the settled series."""
        return [r.solution.binding for r in self.runs]

    def __len__(self) -> int:
        return len(self.runs)


def roll(window: Callable[[int, State, tuple[Interval, ...] | None], Lookahead], n: int, initial: State | None = None,
         *, opts: SolveOptions | None = None, chain: Chain | None = None, plan: WindowPlan | None = None,
         first_end: datetime | None = None, replay: bool = False) -> RollResult:
    """Solve `n` runs of a rolling horizon. `window(k, state, intervals)` builds run k's `Lookahead` (`intervals` are
    the run's, when `plan` and `first_end`, the end of run 0's binding interval, are given). The run starts from the
    state carried from run k−1's binding interval, whatever `initial` the window set; a chain's quantity run gives the
    carried state when `chain` is given. `replay` reaches every chain run (`solve_chain`)."""
    if n < 1:
        raise LookaheadError("a rolling horizon needs at least one run")
    if (plan is None) != (first_end is None):
        raise LookaheadError("give both plan and first_end, or neither")
    state = initial if initial is not None else State()
    runs: list[Rolled] = []
    for k in range(n):
        ivs = plan.intervals(first_end + timedelta(minutes=plan.advance_min * k)) if plan is not None else None
        la = window(k, state, ivs)
        la.initial = state
        if plan is not None and (len(la.steps) != len(plan.minutes) or any(
                abs(a - b) > 1e-9 for a, b in zip(la.minutes, plan.minutes))):
            raise LookaheadError(f"run {k}: the window's intervals ({la.minutes}) are not its plan's ({list(plan.minutes)})")
        if chain is not None:
            res = solve_chain(chain, la, replay=replay)
            sol = res.quantities if res.ok else next((s for s in res.solutions.values() if not s.ok), res.quantities)
        else:
            sol = la.solve(opts)
        out = sol.state() if sol.ok else None
        runs.append(Rolled(k, state, out, sol, ivs))
        if out is None:
            break
        state = out
    return RollResult(runs)


# ---- interval structures as data -----------------------------------------------------------------------------------
@dataclass(frozen=True)
class WindowPlan:
    """A run's intervals as data: `minutes` per interval (binding first) and `advance_min`, the minutes between runs."""

    run: str
    minutes: tuple[float, ...]
    advance_min: float

    def __post_init__(self):
        finish(self)
        if not self.minutes or any(not (isinstance(m, (int, float)) and m > 0 and math.isfinite(m)) for m in self.minutes):
            raise LookaheadError(f"plan of run {self.run!r}: every interval needs a positive length")
        if not self.advance_min > 0:
            raise LookaheadError(f"plan of run {self.run!r}: advance_min must be positive")

    @property
    def hours(self) -> list[float]:
        return [m / 60.0 for m in self.minutes]

    @property
    def horizon_min(self) -> float:
        return float(sum(self.minutes))

    def intervals(self, first_end: datetime) -> tuple[Interval, ...]:
        """The run's `timeline.Interval`s, the binding one ending at `first_end`."""
        out, end = [], first_end
        for k, m in enumerate(self.minutes):
            if k:
                end = end + timedelta(minutes=m)
            sec = m * 60.0
            if sec != int(sec):
                raise LookaheadError(f"plan of run {self.run!r}: {m} minutes is not a whole number of seconds")
            out.append(Interval(end, int(sec)))
        return tuple(out)


def step_minutes(horizon: Horizon | None, value_of: Callable[[str], Any], interval_min: float) -> tuple[float, ...]:
    """Each interval's minutes (module docstring). `value_of` reads a parameter key; `interval_min` is the process's
    interval length. No horizon is one interval."""
    if horizon is None:
        return (float(interval_min),)
    v = value_of(horizon.key)
    if horizon.unit == "steps":
        if isinstance(v, (str, bytes)) or not isinstance(v, Iterable):
            raise LookaheadError(f"horizon {horizon.key!r}: unit 'steps' reads a list of minutes per interval, not {v!r}")
        mins = tuple(float(m) for m in v)
        if not mins:
            raise LookaheadError(f"horizon {horizon.key!r}: an empty list of intervals")
        return mins
    total = float(v)
    if horizon.unit == "intervals":
        if total != int(total) or total < 1:
            raise LookaheadError(f"horizon {horizon.key!r}: {v!r} is not a whole number of intervals")
        return (float(interval_min),) * int(total)
    total_min = total if horizon.unit == "min" else total * 60.0
    n = total_min / float(interval_min)
    if abs(n - round(n)) > 1e-9 or round(n) < 1:
        raise LookaheadError(f"horizon {horizon.key!r}: {total_min:g} min is not a whole number of "
                             f"{interval_min:g} min intervals; give unit 'steps' for unequal intervals")
    return (float(interval_min),) * int(round(n))


def plan(run: Run, clock: ProcessClock, value_of: Callable[[str], Any]) -> WindowPlan:
    """A `WindowPlan` from a run's `Horizon` and its process's `ProcessClock` (keys read through `value_of`). The cadence
    defaults to the interval length."""
    interval = float(value_of(clock.interval))
    advance = float(value_of(clock.cadence)) if clock.cadence else interval
    return WindowPlan(run.id, step_minutes(run.horizon, value_of, interval), advance)


@dataclass(frozen=True)
class Stage:
    """One look-ahead stage of a market's real-time chain: its pass, the run that carries the horizon, the pass it
    takes commitments from, and its plan (RTC then RTD; FMM then RTD)."""

    pass_id: str
    run: str
    carries_from: str | None
    plan: WindowPlan


def stages(passes: Iterable[Pass], runs: Mapping[str, Run], clocks: Mapping[str, ProcessClock],
           value_of: Callable[[str], Any]) -> list[Stage]:
    """Each pass's plan, in the order given (a market's `rt_chain`, parents first). A pass's run is its first run with a
    horizon, else its first run; its clock is `clocks[pass.process]`, else `clocks[pass.id]`."""
    out = []
    for p in passes:
        rs = [runs[r] for r in p.runs]
        if not rs:
            raise LookaheadError(f"pass {p.id!r} has no runs")
        run = next((r for r in rs if r.horizon is not None), rs[0])
        clock = clocks.get(p.process) if p.process is not None else None
        clock = clock or clocks.get(p.id)
        if clock is None:
            raise LookaheadError(f"pass {p.id!r}: no clock for process {p.process!r}")
        out.append(Stage(p.id, run.id, p.carry_from, plan(run, clock, value_of)))
    return out


__all__ = ["Lookahead", "LookaheadChainResult", "LookaheadError", "LookaheadSolution", "Ramp", "Rolled", "RollResult",
           "Setter", "Stage", "State", "Storage", "Terminal", "WindowPlan", "plan", "roll", "solve_chain", "stages",
           "step_minutes"]
