"""The mitigation-step interface: four shapes of a market-power test and its offer
rewrite, for **forward what-if runs only**.

**A replay never runs one.** A replay or back-cast reads the published prices, which already carry whatever mitigation
the market applied. Offers disclosed after the fact are already mitigated where a market discloses that (ERCOT's
SCED2 curves, medium confidence), and the inputs these tests need (reference levels, cost schedules, verifiable costs)
are mostly confidential. So a caller states its purpose (`mode`), and anything but `"what_if"` is refused
(`WHAT_IF_ONLY`).

**Every number is an input.** Thresholds, caps, floors, reference levels and owners are market data, kept in the
market packages' dated tables and passed in here. No market's value is a default of this module.

| Shape | Markets | Tests | Rewrites |
|---|---|---|---|
| `TwoStepSCED` | ERCOT | Constraint Competitiveness Test per constraint (ECI, pivotal, relieving SF) | step 1 on competitive rows gives Reference LMPs; step 2 floors every offer and caps flagged ones |
| `ThreePivotalSupplier` | PJM | a supplier jointly with the two largest others cannot be done without on the constraint | the failing owners' relieving units run on the cheaper of the cost and price schedules for the committed period |
| `ConductImpact` | MISO, SPP, NYISO, IESO | offer against reference (conduct), then the price effect of the conduct failures (impact) | offers failing both go to their reference levels |
| `DynamicPathAssessment` | CAISO | counter-flow supply with the largest net sellers removed against counter-flow demand | offers with a positive non-competitive congestion component go down to max(DEB, competitive LMP) |

**Using one.** Each step is a frozen record built from the market's data.

    step = ThreePivotalSupplier(TPSParams(3, 1.5, 0.0, 1.0), owners, cost_schedules)
    res = step.run(problem)                          # problem is not changed; mode="what_if" is the default
    res.tests, res.mitigated, res.offers, res.final  # the tests, what was rewritten, the new `Offer`s, the re-clear

- `res.reference` is the run the tests read (`res.reference_run` says which); `res.final` is the re-clear on the
  mitigated problem (`res.problem`). `run(..., clear=False)` leaves `final` None.
- A step is also a `clearing.runs` transform: `Chain(runs, transforms={"mitigate": step})` clears the rewritten problem
  in that run and writes `summary()` to the run's `notes["mitigation"]`.
- For a pass graph's mitigation hook (`clearing.passes`), `res.offers` is the {offer id: mitigated `Offer`} a hook
  returns.

**Rows** are tested as `Row`s are written: Σ SF·inj ≤ upper, so raising an injection relieves the upper side when its
SF is negative. A two-sided row is tested on the side the as-offered solve puts it (`_side`). Scenario copies
(`Problem.add_scenario`, CAISO's IRU/IRD/RCU deployments) are ordinary rows and are tested like any other.

**Not modelled.** Reserve offers are not rewritten (a reserve price moves only through the energy re-clear), and
start-up and no-load offers are not conduct-tested (`ConductImpact` tests the energy curve; a three-part offer keeps
its commitment costs). The exact form of each market's screen is that market's package to confirm; each shape's
docstring names what it assumes.
"""
from __future__ import annotations

import bisect
import math
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from typing import ClassVar, Literal, Protocol, runtime_checkable

from ..model._frozen import FrozenMap, ModelError, finish
from .constraints import Row
from .curves import EPS_MW, Curve, Segment
from .prices import assemble
from .problem import Offer, Problem, Solution, SolveOptions
from .runs import RunContext

TOL = 1e-6

WHAT_IF_ONLY = ("Mitigation steps are for forward what-if runs only: a replay or back-cast reads the published prices, "
                "which already carry whatever mitigation the market applied, and never runs one.")

Level = float | Curve


class MitigationError(ModelError):
    """A step that cannot run: a replay asked for one, or market data it needs is missing."""


def _what_if(mode: str) -> None:
    if mode != "what_if":
        raise MitigationError(f"mode {mode!r} refused. {WHAT_IF_ONLY}")


# ---- what a step reports -------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class StepTest:
    """One test: `subject` is a row id (`kind` "constraint") or an offer id ("conduct", "impact"). `passed` means no
    mitigation follows from it: the constraint is competitive, the offer's conduct or impact is within its threshold.
    `side` is +1 or −1 for a row's tested side, else 0. `metrics` holds the numbers the test read."""

    subject: str
    kind: Literal["constraint", "conduct", "impact"]
    passed: bool
    reasons: tuple[str, ...] = ()
    metrics: Mapping[str, float | int | str | tuple] = field(default_factory=FrozenMap)
    side: int = 0

    def __post_init__(self):
        finish(self)

    def as_dict(self) -> dict:
        return {"subject": self.subject, "kind": self.kind, "passed": self.passed, "reasons": list(self.reasons),
                "metrics": {k: list(v) if isinstance(v, tuple) else v for k, v in self.metrics.items()},
                "side": self.side}


@dataclass(frozen=True)
class MitigatedOffer:
    """An offer the step mitigated: which `rule` rewrote it and why."""

    offer: str
    rule: str
    reasons: tuple[str, ...] = ()

    def __post_init__(self):
        finish(self)

    def as_dict(self) -> dict:
        return {"offer": self.offer, "rule": self.rule, "reasons": list(self.reasons)}


@dataclass(frozen=True)
class HourState:
    """What carries between intervals of one operating hour (ERCOT, NP §3.19.4: a constraint found non-competitive
    stays so, and a mitigated resource stays mitigated, for the rest of the hour). Pass `run`'s `res.state` to the next
    interval's `run`, and an empty state at the top of the hour."""

    noncompetitive: frozenset[str] = frozenset()
    mitigated: frozenset[str] = frozenset()

    def __post_init__(self):
        finish(self)


@dataclass
class MitigationResult:
    """One step's outcome (module docstring). `offers` holds only the offers it changed; `problem` is a copy of the
    input with them in. `notice` is `WHAT_IF_ONLY`."""

    shape: str
    tests: tuple[StepTest, ...]
    mitigated: tuple[MitigatedOffer, ...]
    offers: Mapping[str, Offer]
    problem: Problem
    reference: Solution
    reference_run: str
    final: Solution | None = None
    state: HourState = HourState()
    notice: str = WHAT_IF_ONLY

    def prices(self) -> dict[str, dict[str, float | None]]:
        """{node: {"tested": LMP, "final": LMP or None, "reference": LMP}}, $/MWh. `tested` is the LMP of the run the
        tests read, `reference_run`: as offered for `ConductImpact` and the pivotal-supplier test (so never the price at
        reference levels, which is what `final` re-clears to), step 1 for ERCOT's two-step (its Reference LMP).
        `reference` is the same number under its earlier name, kept for callers that read it: deprecated, since next to
        "reference levels" it reads as the mitigated price."""
        ref = _lmps(self.reference)
        fin = _lmps(self.final) if self.final is not None else {}
        return {n: {"tested": v, "final": fin.get(n), "reference": v} for n, v in ref.items()}

    def summary(self) -> dict:
        return {"shape": self.shape, "notice": self.notice, "reference_run": self.reference_run,
                "tests": [t.as_dict() for t in self.tests], "mitigated": [m.as_dict() for m in self.mitigated],
                "offers_changed": sorted(self.offers), "state": {"noncompetitive": sorted(self.state.noncompetitive),
                                                                 "mitigated": sorted(self.state.mitigated)}}


@runtime_checkable
class MitigationStep(Protocol):
    """The pluggable interface: `shape`, `run`, and the `clearing.runs` transform call."""

    shape: str

    def run(self, problem: Problem, *, mode: str = "what_if", state: HourState | None = None,
            clear: bool = True) -> MitigationResult: ...

    def __call__(self, problem: Problem, ctx: RunContext) -> Problem: ...


class _Step:
    """The transform form shared by every shape."""

    shape: ClassVar[str] = ""

    def run(self, problem: Problem, *, mode: str = "what_if", state: HourState | None = None,
            clear: bool = True) -> MitigationResult:
        raise NotImplementedError

    def __call__(self, problem: Problem, ctx: RunContext) -> Problem:
        if ctx.replay:
            raise MitigationError(f"run {ctx.run.id!r}: {WHAT_IF_ONLY}")
        res = self.run(problem, clear=False)
        ctx.notes["mitigation"] = res.summary()
        return res.problem


@dataclass(frozen=True)
class WhatIfCase:
    """A what-if a market package offers `markets.mitigation` (`MarketData.mitigation_cases`): a built step and the
    one-interval problem it runs on, both synthetic or forward-looking, never a replayed day."""

    id: str
    title: str
    step: MitigationStep
    problem: Problem


# ---- piecewise-linear curves ---------------------------------------------------------------------------------------
def _flat(width: float, price: float) -> list[Segment]:
    return [Segment(width, float(price))] if width > EPS_MW else []


def _level_pieces(level: Level, lo: float, hi: float) -> list[Segment]:
    if isinstance(level, Curve):
        return level.segments(lo, hi)
    return _flat(hi - lo, level)


def _level_at(level: Level, mw: float) -> float:
    return level.price(mw) if isinstance(level, Curve) else float(level)


def _starts(pieces: list[Segment]) -> list[float]:
    out = [0.0]
    for s in pieces:
        out.append(out[-1] + s.width)
    return out


def _at(s: Segment, start: float, x: float) -> float:
    return s.price + s.slope * (x - start)


def _sections(a: list[Segment], b: list[Segment]) -> Iterator[tuple[float, float, Segment, float, Segment, float]]:
    """The MW sections (x0, x1, a's piece, its start, b's piece, its start) on which both curves are linear."""
    sa, sb = _starts(a), _starts(b)
    xs: list[float] = []
    for x in sorted(set(sa) | set(sb)):
        if not xs or x > xs[-1] + EPS_MW:
            xs.append(x)
    for x0, x1 in zip(xs, xs[1:]):
        mid = 0.5 * (x0 + x1)
        i = min(bisect.bisect_right(sa, mid) - 1, len(a) - 1)
        j = min(bisect.bisect_right(sb, mid) - 1, len(b) - 1)
        yield x0, x1, a[i], sa[i], b[j], sb[j]


def _merged(pieces: list[Segment]) -> list[Segment]:
    """Adjacent pieces of one line, joined."""
    out: list[Segment] = []
    for s in pieces:
        if out:
            p = out[-1]
            if p.sets_price == s.sets_price and abs(p.slope - s.slope) <= 1e-12 and abs(p.end_price - s.price) <= 1e-9:
                out[-1] = Segment(p.width + s.width, p.price, p.slope, p.sets_price)
                continue
        out.append(s)
    return out


def _envelope(a: list[Segment], b: list[Segment], pick: Callable) -> list[Segment]:
    """The pointwise `pick` (min or max) of two curves over the same MW, as pieces; `a`'s price-setting eligibility
    is kept."""
    if not a or not b:
        return list(a)
    out: list[Segment] = []
    for x0, x1, sa, ax, sb, bx in _sections(a, b):
        d0 = _at(sa, ax, x0) - _at(sb, bx, x0)
        d1 = _at(sa, ax, x1) - _at(sb, bx, x1)
        cuts = [x0, x1]
        if d0 * d1 < 0:
            cuts.insert(1, x0 + (x1 - x0) * d0 / (d0 - d1))
        for u, v in zip(cuts, cuts[1:]):
            if v - u <= EPS_MW:
                continue
            m = 0.5 * (u + v)
            fa, fb = _at(sa, ax, m), _at(sb, bx, m)
            use_a = fa == pick(fa, fb)
            s, x = (sa, ax) if use_a else (sb, bx)
            out.append(Segment(v - u, _at(s, x, u), s.slope, sa.sets_price))
    return _merged(out)


def _rewrite(o: Offer, pieces: list[Segment]) -> Offer:
    """`o` with its curve from `lo` to `hi` replaced by `pieces`; what it costs below `lo` and its commitment terms
    are kept."""
    tp = o.three_part
    if tp is not None and tp.min_energy is None and o.curve is not None and tp.min_mw > 0:
        tp = replace(tp, min_energy=o.curve.cost(0.0, tp.min_mw))
    return Offer(o.id, o.node, segments=tuple(pieces), max_mw=o.hi, min_mw=o.min_mw, three_part=tp,
                 min_cost=o.fixed_cost() if tp is None else o.min_cost)


def _same(a: list[Segment], b: list[Segment]) -> bool:
    for _, _, sa, ax, sb, bx in _sections(a, b):
        if abs(sa.price - ax * sa.slope - (sb.price - bx * sb.slope)) > 1e-9 or abs(sa.slope - sb.slope) > 1e-12:
            return False
    return True


# ---- rows, prices, runs --------------------------------------------------------------------------------------------
def _must(sol: Solution, what: str) -> Solution:
    if not sol.ok:
        raise MitigationError(f"{what} ended {sol.status!r}: the step has no prices to read")
    return sol


def _lmps(sol: Solution) -> dict[str, float]:
    return {n: float(v["lmp"]) for n, v in assemble(sol).items()}


def _tested(problem: Problem, names: Iterable[str] | None) -> list[Row]:
    if names is None:
        return [r for r in problem.rows.values() if r.kind == "constraint"]
    out = []
    for n in names:
        if n not in problem.rows:
            raise MitigationError(f"row {n!r} is not in the problem")
        out.append(problem.rows[n])
    return out


def _side(row: Row, sol: Solution | None) -> int:
    """+1 tests the upper limit, −1 the lower. A two-sided row is tested on the side the solve leaves it closest to."""
    if row.lower is None:
        return 1
    if row.upper is None:
        return -1
    assert sol is not None, "a two-sided row needs a solve to read its side"
    mu = sol.mu.get(row.id, 0.0)
    if abs(mu) > TOL:
        return 1 if mu > 0 else -1
    f = sol.row_flow.get(row.id, 0.0)
    return 1 if row.upper - f <= f - row.lower else -1


def _relievers(problem: Problem, row: Row, side: int, min_sf: float = 0.0) -> list[tuple[Offer, float]]:
    """(offer, |SF|) of the offers whose added MW relieve the row on `side`, with |SF| ≥ `min_sf`."""
    out = []
    for o in problem.offers.values():
        sf = float(row.nodes.get(o.node, 0.0))
        if side * sf < 0 and abs(sf) >= min_sf:
            out.append((o, abs(sf)))
    return out


def _owner(owners: Mapping[str, str], offer: str) -> str:
    who = owners.get(offer)
    if who is None:
        raise MitigationError(f"offer {offer!r} has no owner (decision-making entity, affiliate group or portfolio) "
                              "in the market's data")
    return who


def _need(mapping: Mapping, offer: str, what: str):
    v = mapping.get(offer)
    if v is None:
        raise MitigationError(f"offer {offer!r} has no {what} in the market's data")
    return v


def _flow(row: Row, sol: Solution) -> float:
    """The row's flow in a solve that does not contain the row."""
    return row.f0 + sum(sf * sol.injection.get(n, 0.0) for n, sf in row.nodes.items()) + \
        sum(sf * sol.flows.get(l, 0.0) for l, sf in row.links.items())


# ---- ERCOT: Constraint Competitiveness Test and two-step SCED ---------------------------------------------------------
@dataclass(frozen=True)
class CCTParams:
    """ERCOT's CCT numbers (NP §3.19.4), all market data: `eci_threshold` (ECIT2), `sf_share` and `sf_floor` (a resource
    counts toward ECI when |SF| > min(sf_share·max|SF|, sf_floor)), `relief_sf` (some relieving |SF| must reach it),
    `dme_share` (a share of ECI Effective Capacity above it flags the entity), `mitigate_sf` (a resource's import-side
    |SF| must exceed it), and `epsilon` (ε of Reference LMP + ε·MOC(LSL), NP §6.5.7.3(14))."""

    eci_threshold: float
    sf_share: float
    sf_floor: float
    relief_sf: float
    dme_share: float
    mitigate_sf: float
    epsilon: float

    def __post_init__(self):
        finish(self)


@dataclass(frozen=True)
class TwoStepSCED(_Step):
    """ERCOT's mitigation (NP §3.19.4, §6.5.7.3(14)), per SCED.

    **The test**, per active constraint, on the side that binds: ECI (an HHI of each entity's share of Σ capacity·SF²
    over relieving resources with |SF| above the cut). The constraint is competitive when all of these hold: ECI below
    the threshold; no entity pivotal (the row stays resolvable, hard, with the entity's import-side capacity removed,
    `keep_mw` of nuclear and coal/lignite minimum energy staying on); some relieving |SF| ≥ `relief_sf`; and it was not
    non-competitive earlier in this operating hour (`state`).

    A resource is flagged, and stays flagged for the hour, when its row is non-competitive, its entity is pivotal or
    holds more than `dme_share`, and its import-side |SF| exceeds `mitigate_sf`.

    **Step 1** solves with the competitive rows only, giving Reference LMPs. **Step 2** solves with every row, on offers
    bounded below at min(Reference LMP, floor), the flagged ones also capped at max(Reference LMP + ε·MOC(LSL),
    MOC). Bids (CLRs) are never touched.

    Inputs by offer: `owners`, `moc` (a number or a `Curve`; required for flagged offers), `floors` (the Mitigated Offer
    Floor; required for every offer), `available` (HSL by default; the market package computes an ESR's limit), and
    `keep_mw`. `rows` limits the rows tested (default: every constraint row)."""

    params: CCTParams
    owners: Mapping[str, str]
    moc: Mapping[str, Level]
    floors: Mapping[str, float]
    available: Mapping[str, float] = field(default_factory=FrozenMap)
    keep_mw: Mapping[str, float] = field(default_factory=FrozenMap)
    rows: tuple[str, ...] | None = None
    options: SolveOptions | None = None

    shape: ClassVar[str] = "cct_two_step"

    def __post_init__(self):
        finish(self)

    def _test(self, problem: Problem, row: Row, side: int, opts: SolveOptions, state: HourState):
        p = self.params
        rel = _relievers(problem, row, side)
        top = max((sf for _, sf in rel), default=0.0)
        cut = min(p.sf_share * top, p.sf_floor)
        eff: dict[str, float] = {}
        for o, sf in rel:
            if sf > cut:
                who = _owner(self.owners, o.id)
                eff[who] = eff.get(who, 0.0) + float(self.available.get(o.id, o.hi)) * sf * sf
        total = sum(eff.values())
        share = {d: v / total for d, v in eff.items()} if total > 0 else {}
        eci = sum((100.0 * s) ** 2 for s in share.values())
        entities = sorted({_owner(self.owners, o.id) for o, _ in rel})
        pivotal = [d for d in entities if self._pivotal(problem, row, rel, d, opts)]
        reasons = []
        if eci >= p.eci_threshold:
            reasons.append(f"ECI {eci:.1f} is not below {p.eci_threshold:g}")
        if pivotal:
            reasons.append("pivotal: " + ", ".join(pivotal))
        if top < p.relief_sf:
            reasons.append(f"no relieving |SF| reaches {p.relief_sf:g}")
        if row.id in state.noncompetitive:
            reasons.append("non-competitive earlier in this operating hour")
        flagged: dict[str, list[str]] = {}
        if reasons:
            for o, sf in rel:
                who = _owner(self.owners, o.id)
                if (who in pivotal or share.get(who, 0.0) > p.dme_share) and sf > p.mitigate_sf:
                    flagged.setdefault(o.id, []).append(f"{row.id}: {who} " +
                                                        ("pivotal" if who in pivotal else f"holds {share[who]:.1%}"))
        return StepTest(row.id, "constraint", not reasons, tuple(reasons),
                    {"eci": eci, "max_sf": top, "pivotal": tuple(pivotal)}, side), flagged

    def _pivotal(self, problem: Problem, row: Row, rel: list[tuple[Offer, float]], who: str, opts: SolveOptions) -> bool:
        """Whether the row stops being resolvable once `who`'s import-side capacity is gone. Load is held and the
        areas lose any shortage price, so shedding cannot resolve it; a system short of energy with or without the row
        says nothing about the row and is not pivotal."""
        q = problem.copy()
        for a, spec in list(q.areas.items()):
            q.areas[a] = replace(spec, price_cap=None, price_floor=None)
        q.rows[row.id] = replace(row, hard=True)
        for o, _ in rel:
            if self.owners.get(o.id) == who:
                keep = float(self.keep_mw.get(o.id, 0.0))
                q.remove_offer(o.id)
                if keep > 0:
                    q.add_fixed(f"keep:{o.id}", o.node, keep)
        if q.solve(opts).ok:
            return False
        del q.rows[row.id]
        return q.solve(opts).ok

    def run(self, problem, *, mode="what_if", state=None, clear=True) -> MitigationResult:
        _what_if(mode)
        opts = self.options or SolveOptions()
        state = state or HourState()
        rows = _tested(problem, self.rows)
        screen = _must(problem.solve(opts), "the as-offered solve") if any(
            r.upper is not None and r.lower is not None for r in rows) else None
        tests, flagged = [], {oid: [f"{oid}: mitigated earlier in this operating hour"] for oid in state.mitigated}
        for row in rows:
            t, f = self._test(problem, row, _side(row, screen), opts, state)
            tests.append(t)
            for oid, why in f.items():
                flagged.setdefault(oid, []).extend(why)
        noncompetitive = frozenset(t.subject for t in tests if not t.passed)

        step1 = problem.copy()
        for rid in noncompetitive:
            del step1.rows[rid]
            step1.reserves.copies.pop(rid, None)  # a deliverability-scenario copy leaves its record with its row
        reference = _must(step1.solve(opts), "step 1 (competitive constraints only)")
        ref = _lmps(reference)

        q = problem.copy()
        offers, mitigated = {}, []
        for o in problem.offers.values():
            old = o.pieces()
            if not old:
                continue
            width = o.hi - o.lo
            rl = ref[o.node]
            new = old
            if o.id in flagged:
                moc = _need(self.moc, o.id, "Mitigated Offer Cap")
                cap = _envelope(_level_pieces(moc, o.lo, o.hi),
                                _flat(width, rl + self.params.epsilon * _level_at(moc, o.lo)), max)
                new = _envelope(new, cap, min)
                mitigated.append(MitigatedOffer(o.id, "cap", tuple(flagged[o.id])))
            new = _envelope(new, _flat(width, min(rl, float(_need(self.floors, o.id, "Mitigated Offer Floor")))), max)
            if not _same(old, new):
                offers[o.id] = q.replace_offer(_rewrite(o, new))
        final = _must(q.solve(opts), "step 2 (all constraints, mitigated offers)") if clear else None
        after = HourState(state.noncompetitive | noncompetitive, state.mitigated | frozenset(flagged))
        return MitigationResult(self.shape, tuple(tests), tuple(mitigated), offers, q, reference,
                                "step 1: competitive constraints only", final, after)


# ---- PJM: the three-pivotal-supplier test -----------------------------------------------------------------------------
@dataclass(frozen=True)
class TPSParams:
    """PJM's TPS numbers (OA Sch.1 §6.4.1(e)–(f)), all market data: `n_pivotal` (3), `price_screen` (1.5 × the cost-based
    clearing price), `min_sf` (the DFAX below which a unit is not relevant supply), and `committed_hours`, the period
    over which the cost and price schedules are compared."""

    n_pivotal: int
    price_screen: float
    min_sf: float
    committed_hours: float

    def __post_init__(self):
        finish(self)
        if self.n_pivotal < 1:
            raise MitigationError("TPSParams.n_pivotal must be at least 1")
        if self.price_screen < 1:
            raise MitigationError("TPSParams.price_screen must be at least 1")


@dataclass(frozen=True)
class ThreePivotalSupplier(_Step):
    """PJM's test per constraint, at commitment time (DA stage 2, IT SCED, ASO).

    The relief needed `D` is the row's overflow in a solve without it (or `required[row]`; a row that does not overflow
    passes). The relevant market is relief supply: each relieving unit's MW above its unconstrained dispatch, at the
    cost-based relief price (cost − unconstrained LMP) / |SF|, on its cost schedule. The clearing price is the
    relief price reaching `D`; supply at or below `price_screen` × that price counts, in MW of relief, summed by
    `owners` (affiliates aggregated).

    A supplier fails when the relief left without it and the `n_pivotal − 1` largest others is less than `D`. Its
    relieving units run on the cheaper of their cost and price schedules for `committed_hours` at the scheduled MW
    (their maximum when not scheduled), start-up and no-load included; a mitigated unit still sets the LMP.

    The screen is taken in relief space (the clearing price of the relevant market), the IMM's description of it; the
    PJM package confirms it against the tariff. `cost_schedules` is required for a failing supplier's relieving units."""

    params: TPSParams
    owners: Mapping[str, str]
    cost_schedules: Mapping[str, Offer]
    required: Mapping[str, float] = field(default_factory=FrozenMap)
    rows: tuple[str, ...] | None = None
    options: SolveOptions | None = None

    shape: ClassVar[str] = "three_pivotal_supplier"

    def __post_init__(self):
        finish(self)

    def _relief_curve(self, rel: list[tuple[Offer, float]], free: Solution) -> list[tuple[float, float, str]]:
        """(relief price, relief MW, owner), ascending."""
        lmp = _lmps(free)
        out = []
        for o, sf in rel:
            who = _owner(self.owners, o.id)
            sched = self.cost_schedules.get(o.id, o)
            mw0 = free.dispatch.get(o.id, 0.0)
            x = sched.lo
            for s in sched.pieces():
                a, b = max(x, mw0), x + s.width
                if b - a > EPS_MW:
                    mid = s.price + s.slope * (0.5 * (a + b) - x)
                    out.append(((mid - lmp[o.node]) / sf, (b - a) * sf, who))
                x = b
        return sorted(out, key=lambda r: r[0])

    def _test(self, problem: Problem, row: Row, side: int, opts: SolveOptions):
        p = self.params
        rel = _relievers(problem, row, side, p.min_sf)
        q = problem.copy()
        del q.rows[row.id]
        free = _must(q.solve(opts), f"the solve without {row.id!r}")
        limit = row.upper if side > 0 else row.lower
        need = float(self.required.get(row.id, side * (_flow(row, free) - limit)))
        if need <= TOL:
            return StepTest(row.id, "constraint", True, (), {"relief_needed": need}, side), []
        curve = self._relief_curve(rel, free)
        cum, clearing = 0.0, curve[-1][0] if curve else 0.0
        for price, mw, _ in curve:
            cum += mw
            if cum >= need - TOL:
                clearing = price
                break
        bar = clearing + abs(clearing) * (p.price_screen - 1.0)
        supply: dict[str, float] = {}
        for price, mw, who in curve:
            if price <= bar + TOL:
                supply[who] = supply.get(who, 0.0) + mw
        total = sum(supply.values())
        failing = []
        lowest = math.inf
        for who, mine in supply.items():
            others = sorted((v for d, v in supply.items() if d != who), reverse=True)
            left = total - mine - sum(others[:p.n_pivotal - 1])
            lowest = min(lowest, left)
            if left < need - TOL:
                failing.append(who)
        if not supply:
            lowest, failing = 0.0, sorted({_owner(self.owners, o.id) for o, _ in rel})
        reasons = (f"jointly pivotal with the {p.n_pivotal - 1} largest others: {', '.join(sorted(failing))}",) \
            if failing else ("no relief supply to test",) if not supply else ()
        return StepTest(row.id, "constraint", not reasons, reasons,
                        {"relief_needed": need, "clearing": clearing, "screen": bar, "supply": total,
                         "lowest_remaining": lowest, "failing": tuple(sorted(failing))}, side), \
            [(o, self.owners[o.id]) for o, _ in rel if self.owners[o.id] in failing]

    def run(self, problem, *, mode="what_if", state=None, clear=True) -> MitigationResult:
        _what_if(mode)
        opts = self.options or SolveOptions()
        reference = _must(problem.solve(opts), "the as-offered solve")
        tests, failing = [], {}
        for row in _tested(problem, self.rows):
            t, f = self._test(problem, row, _side(row, reference), opts)
            tests.append(t)
            for o, who in f:
                failing.setdefault(o.id, []).append(f"{row.id}: {who}")
        q = problem.copy()
        offers, mitigated = {}, []
        for oid, why in failing.items():
            o = problem.offers[oid]
            sched = replace(_need(self.cost_schedules, oid, "cost schedule"), id=o.id, node=o.node)
            mw = reference.dispatch.get(oid, 0.0)
            mw = mw if mw > EPS_MW else o.hi
            h = self.params.committed_hours
            if _period_cost(sched, mw, h) < _period_cost(o, mw, h):
                offers[oid] = q.replace_offer(sched)
                mitigated.append(MitigatedOffer(oid, "cost_schedule", tuple(why)))
            else:
                mitigated.append(MitigatedOffer(oid, "price_schedule_kept", tuple(why)))
        final = _must(q.solve(opts), "the re-clear on mitigated offers") if clear else None
        return MitigationResult(self.shape, tuple(tests), tuple(mitigated), offers, q, reference, "as offered", final,
                                state or HourState())


def _period_cost(o: Offer, mw: float, hours: float) -> float:
    """$ of running `o` at `mw` for `hours`, start-up and no-load included."""
    left, energy = max(mw, o.lo) - o.lo, 0.0
    for s in o.pieces():
        take = min(s.width, left)
        if take <= 0:
            break
        energy += s.area(take)
        left -= take
    tp = o.three_part
    if tp is None:
        return (o.fixed_cost() + energy) * hours
    at_min = tp.min_energy if tp.min_energy is not None else (o.curve.cost(0.0, tp.min_mw) if o.curve else 0.0)
    return tp.startup + (tp.no_load + at_min + energy) * hours


# ---- MISO, SPP, NYISO, IESO: conduct and impact -----------------------------------------------------------------------
@dataclass(frozen=True)
class Threshold:
    """A conduct or impact limit, market data per constrained-area class: the reference plus `pct` of it (a fraction:
    3.0 is 300%), or plus `adder` ($/MWh), the `lower` or `higher` of those given. `exempt_below`: conduct only, an
    offer price below it is not tested (MISO's $25 exemption; IESO's laminations)."""

    pct: float | None = None
    adder: float | None = None
    combine: Literal["lower", "higher"] = "lower"
    exempt_below: float | None = None

    def __post_init__(self):
        finish(self)
        if self.pct is None and self.adder is None:
            raise MitigationError("a Threshold needs pct, adder or both")

    def limit(self, reference: float) -> float:
        got = []
        if self.pct is not None:
            got.append(reference + self.pct * abs(reference))
        if self.adder is not None:
            got.append(reference + self.adder)
        return min(got) if self.combine == "lower" else max(got)


@dataclass(frozen=True)
class ConductImpact(_Step):
    """Conduct and impact against reference levels (MISO BPM-009, SPP Att. AF, NYISO AMP, IESO App. 7.5).

    `groups` {offer: constrained-area class} is the market's scope test: an offer not listed is out of scope. Then:
    1. **Conduct:** an offer fails when any of its energy curve, at a price at or above the group's `exempt_below`,
       exceeds `conduct[group].limit(reference)`.
    2. **Reference run** (NYISO's 1B): the conduct failures at their reference levels, every other offer as offered.
    3. **Impact:** a failure's impact is the as-offered LMP minus the reference-run LMP. It fails when the as-offered
       LMP reaches `impact[group].limit(reference-run LMP)` at its own node (`scope="own_node"`) or at any node of its
       area (`"area"`, SPP's per-BAA test), and the LMP actually rose.
    4. **Mitigation** (1C): offers failing both, and only those, go to their reference levels: the whole curve
       (`mitigate_to="reference"`) or the lower of offer and reference at each MW (`"lower_of"`).

    `references` {offer: a number or a `Curve`} is required for every offer in scope. Prices at equal value count as
    not exceeding for conduct and as reaching for impact, each market's wording."""

    conduct: Mapping[str, Threshold]
    impact: Mapping[str, Threshold]
    groups: Mapping[str, str]
    references: Mapping[str, Level]
    scope: Literal["own_node", "area"]
    mitigate_to: Literal["reference", "lower_of"] = "reference"
    options: SolveOptions | None = None

    shape: ClassVar[str] = "conduct_impact"

    def __post_init__(self):
        finish(self)

    def _group(self, oid: str) -> tuple[str, Threshold, Threshold]:
        g = self.groups[oid]
        if g not in self.conduct or g not in self.impact:
            raise MitigationError(f"offer {oid!r}: constrained-area class {g!r} has no conduct or impact threshold")
        return g, self.conduct[g], self.impact[g]

    def _conduct(self, o: Offer, level: Level, th: Threshold) -> StepTest:
        worst = None
        for x0, x1, sa, ax, sb, bx in _sections(o.pieces(), _level_pieces(level, o.lo, o.hi)):
            for x in (x0, x1):
                p, r = _at(sa, ax, x), _at(sb, bx, x)
                if th.exempt_below is not None and p < th.exempt_below:
                    continue
                lim = th.limit(r)
                if p > lim + TOL and (worst is None or p - lim > worst[0]):
                    worst = (p - lim, p, lim, r)
        if worst is None:
            return StepTest(o.id, "conduct", True)
        _, p, lim, r = worst
        return StepTest(o.id, "conduct", False, (f"offer ${p:.2f} exceeds ${lim:.2f} (reference ${r:.2f})",),
                    {"offer": p, "limit": lim, "reference": r})

    def _to_reference(self, o: Offer, level: Level) -> Offer:
        pieces = _level_pieces(level, o.lo, o.hi)
        if self.mitigate_to == "lower_of":
            pieces = _envelope(o.pieces(), pieces, min)
        return _rewrite(o, pieces)

    def run(self, problem, *, mode="what_if", state=None, clear=True) -> MitigationResult:
        _what_if(mode)
        opts = self.options or SolveOptions()
        reference = _must(problem.solve(opts), "the as-offered solve")
        lmp0 = _lmps(reference)
        tests, failed = [], []
        for oid in self.groups:
            o = problem.offers.get(oid)
            if o is None:
                raise MitigationError(f"offer {oid!r} is in `groups` but not in the problem")
            _, conduct, _ = self._group(oid)
            t = self._conduct(o, _need(self.references, oid, "reference level"), conduct)
            tests.append(t)
            if not t.passed:
                failed.append(o)
        q = problem.copy()
        offers, mitigated = {}, []
        if failed:
            trial = problem.copy()
            for o in failed:
                trial.replace_offer(self._to_reference(o, self.references[o.id]))
            lmp1 = _lmps(_must(trial.solve(opts), "the reference run (conduct failures at reference levels)"))
            for o in failed:
                _, _, impact = self._group(o.id)
                area = problem.nodes[o.node].area
                nodes = [o.node] if self.scope == "own_node" else \
                    [n for n, nd in problem.nodes.items() if nd.area == area]
                hit = next((n for n in nodes if lmp0[n] - lmp1[n] > TOL and lmp0[n] >= impact.limit(lmp1[n]) - TOL), None)
                node = hit if hit is not None else max(nodes, key=lambda n: lmp0[n] - lmp1[n])
                metrics = {"node": node, "as_offered": lmp0[node], "at_reference": lmp1[node],
                           "limit": impact.limit(lmp1[node])}
                if hit is None:
                    tests.append(StepTest(o.id, "impact", True, (), metrics))
                    continue
                why = f"LMP at {hit}: ${lmp0[hit]:.2f} as offered, ${lmp1[hit]:.2f} at reference levels"
                tests.append(StepTest(o.id, "impact", False, (why,), metrics))
                offers[o.id] = q.replace_offer(self._to_reference(o, self.references[o.id]))
                mitigated.append(MitigatedOffer(o.id, "reference_level", (why,)))
        final = _must(q.solve(opts), "the re-clear on mitigated offers") if clear else None
        return MitigationResult(self.shape, tuple(tests), tuple(mitigated), offers, q, reference, "as offered", final,
                                state or HourState())


# ---- CAISO: dynamic competitive path assessment -----------------------------------------------------------------------
@dataclass(frozen=True)
class DCPAParams:
    """CAISO's DCPA numbers (T §39.7.2.2(B)(a)), market data: `n_pivotal` (the largest net sellers removed; 3) and
    `min_sf` (a resource with a smaller |SF| is not counter-flow supply)."""

    n_pivotal: int
    min_sf: float

    def __post_init__(self):
        finish(self)
        if self.n_pivotal < 0:
            raise MitigationError("DCPAParams.n_pivotal must be >= 0")


@dataclass(frozen=True)
class DynamicPathAssessment(_Step):
    """CAISO's market-power pass (MPM, T §39.7).

    The MPM pass solves as offered. Each binding row is assessed on its binding side: counter-flow supply is each
    relieving resource's maximum × |SF|, summed by portfolio; counter-flow demand is what the pass dispatched of it.
    With the `n_pivotal` largest net sellers' supply removed, the row is non-competitive when the rest cannot meet the
    demand. A portfolio is a net seller when `net_load` does not name it or its dispatch exceeds that load.

    An offer is mitigated when its node's non-competitive congestion component (−Σ SF·μ over the non-competitive rows)
    is positive: its curve becomes min(offer, max(DEB, competitive LMP)) at each MW, the competitive LMP being the
    LMP less that component. `debs` {offer: a number or a `Curve`} is required for a mitigated offer. The IFM's
    deployment-scenario copies are tested as rows when they are in the problem. Counter-flow demand as the dispatched
    relief is this module's reading; the CAISO package confirms it."""

    params: DCPAParams
    owners: Mapping[str, str]
    debs: Mapping[str, Level]
    net_load: Mapping[str, float] = field(default_factory=FrozenMap)
    rows: tuple[str, ...] | None = None
    options: SolveOptions | None = None

    shape: ClassVar[str] = "dcpa"

    def __post_init__(self):
        finish(self)

    def _test(self, problem: Problem, row: Row, sol: Solution) -> StepTest:
        p = self.params
        side = 1 if sol.mu.get(row.id, 0.0) > 0 else -1
        supply: dict[str, float] = {}
        demand = 0.0
        for o, sf in _relievers(problem, row, side, p.min_sf):
            who = _owner(self.owners, o.id)
            supply[who] = supply.get(who, 0.0) + o.hi * sf
            demand += sol.dispatch.get(o.id, 0.0) * sf
        gen: dict[str, float] = {}
        for oid, who in self.owners.items():
            gen[who] = gen.get(who, 0.0) + sol.dispatch.get(oid, 0.0)
        sellers = sorted((v, d) for d, v in supply.items() if d not in self.net_load or gen.get(d, 0.0) > self.net_load[d])
        removed = sellers[-p.n_pivotal:] if p.n_pivotal else []
        left = sum(supply.values()) - sum(v for v, _ in removed)
        passed = left >= demand - TOL
        names = tuple(sorted(d for _, d in removed))
        reasons = () if passed else (f"counter-flow supply left {left:g} MW < demand {demand:g} MW without "
                                     f"{', '.join(names)}",)
        return StepTest(row.id, "constraint", passed, reasons,
                    {"supply": sum(supply.values()), "demand": demand, "remaining": left, "removed": names}, side)

    def run(self, problem, *, mode="what_if", state=None, clear=True) -> MitigationResult:
        _what_if(mode)
        opts = self.options or SolveOptions()
        reference = _must(problem.solve(opts), "the MPM pass")
        tests = [self._test(problem, r, reference) for r in _tested(problem, self.rows)
                 if abs(reference.mu.get(r.id, 0.0)) > TOL]
        noncomp = [t.subject for t in tests if not t.passed]
        component: dict[str, float] = {}
        for rid in noncomp:
            for n, sf in problem.rows[rid].nodes.items():
                component[n] = component.get(n, 0.0) - sf * reference.mu.get(rid, 0.0)
        lmp = _lmps(reference)
        q = problem.copy()
        offers, mitigated = {}, []
        for o in problem.offers.values():
            nc = component.get(o.node, 0.0)
            old = o.pieces()
            if nc <= TOL or not old:
                continue
            comp = lmp[o.node] - nc
            bound = _envelope(_level_pieces(_need(self.debs, o.id, "Default Energy Bid"), o.lo, o.hi),
                              _flat(o.hi - o.lo, comp), max)
            new = _envelope(old, bound, min)
            if not _same(old, new):
                offers[o.id] = q.replace_offer(_rewrite(o, new))
                mitigated.append(MitigatedOffer(o.id, "deb", (f"non-competitive component ${nc:.2f}; competitive LMP "
                                                              f"${comp:.2f}",)))
        final = _must(q.solve(opts), "the IFM re-clear on mitigated bids") if clear else None
        return MitigationResult(self.shape, tuple(tests), tuple(mitigated), offers, q, reference,
                                "the MPM pass (as offered)", final, state or HourState())


__all__ = ["CCTParams", "ConductImpact", "DCPAParams", "DynamicPathAssessment", "HourState", "Level",
           "MitigatedOffer", "MitigationError", "MitigationResult", "MitigationStep", "StepTest", "TPSParams",
           "ThreePivotalSupplier", "Threshold", "TwoStepSCED", "WHAT_IF_ONLY", "WhatIfCase"]
