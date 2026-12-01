"""Fast-start pricing transforms: composite offers and the relaxed commitment (ELMP).

A fast-start transform is a problem transform of a pricing run (`clearing.runs`): it rewrites the offers of the
eligible fast-start units so that the pricing LP lets them set the price, and their commitment costs enter it. The
dispatch run is untouched; quantities stay its own.

**Units and eligibility.** `FastStartUnit` carries what the rules read: start-up and notification times, minimum run
time, the commitment costs to amortize, the economic and emergency maxima, and the flags the rules exclude on.
`Eligibility` is the rule, with the market's thresholds as fields:
- PJM (M11 §2.1.1, §2.1.3): notification plus start-up ≤ 60 min and minimum run (or, for demand response, minimum
  down time) ≤ 60 min; not self-scheduled, and not a pumped-storage unit under the DA hydro optimizer, a partial
  pseudo-tie or a dynamically scheduled unit (`excluded`).
- SPP (IMP §3.1.1): start-up ≤ 10 min and minimum run ≤ 60 min, committed by SPP (self-committed units excluded).
- MISO (BPM-002 Att. D §6): online units starting in ≤ 60 min with minimum run ≤ 60 min; offline units only if they
  start in ≤ 10 min and are not fuel-limited (`offline_max_start_min`).

**Amortization** (`Amortization`): the commitment costs spread over a minimum run time rounded to the market's grain:
- PJM real time (OA Sch.1 §2.4; M11 §2.7.1): start-up ÷ (economic max × minimum run time rounded up to a twelfth of an
  hour, at least 5 minutes), only during the minimum run time; no-load ÷ economic max, in every interval
  (`Amortization("twelfth_hour", floor_min=5)`). Day ahead (M11 §5.2.7.2) the minimum run time is set to one hour
  (`fixed_min=60`). The emergency maximum replaces the economic maximum when PJM declares emergency procedures
  (`FastStartPricing.emergency`).
- SPP (IMP §3.1.1): start-up ÷ (max economic limit × minimum run time rounded up to whole intervals); no-load ÷ (max
  economic limit × the same time in hours); both from the commitment interval through the minimum run time
  (`Amortization("interval", interval_min=60 or 5, no_load="per_mw_run", no_load_after_run=False)`). The IMP's
  worked example (start-up $100, no-load $50, 10 MW, $15, 26 minutes) gives $30/MWh day ahead and $45/MWh in RTBM.
- MISO's ELMP (BPM-002 Att. B §7.1.2, §7.2.1): start-up ÷ N, N the minimum run time rounded up to hours, plus
  no-load, as $/h on the relaxed commitment (`Amortization("hour")`).

**The transform** (`FastStartPricing`), for each eligible unit:
- `method="composite"` (PJM, SPP): the amortized costs are added to every price of the energy curve (the Composite
  Energy Offer), and the commitment costs leave the three-part offer, so they are counted once. `cap` (PJM's and
  SPP's $2,000 offer cap): segments whose composite exceeds it have the amortized start-up, then the amortized
  no-load, adjusted down by the excess (`cap_drop` gives the order; PJM M11 §2.7.4, §2.7.5), so they land at the
  cap; a segment below it keeps its whole adder. `Composite` states the adjustment at the top segment (`cut`, and
  `dropped` for a part cut to zero). `cap_drop=()` attributes nothing and only clips: the prices are the same.
- `method="commitment"` (MISO's ELMP): the energy curve is kept and the amortized commitment cost rides on the
  relaxed commitment, so a unit running at a fraction u of its commitment pays u × (start-up/N + no-load).
- `relax="integer"` (PJM, MISO): the commitment becomes a continuous variable on [0, 1] (`ThreePart.status =
  "relaxed"`): the unit can run anywhere from 0 to its maximum. `relax="min_to_zero"` (SPP): the commitment stays
  fixed and the minimum operating limit becomes 0 MW. An offer with no commitment part has its fixed minimum relaxed
  to 0 MW either way.
- **Offline units** (an open question, so the caller states it). MISO's BPM (Att. B §7.1.2.2) lets offline
  fast-start units enter the ELMP run under a shortage or a violated constraint with |GSF| ≥ 6%; the Module A redline cited for MISO keeps
  offline Generation Resources out of price setting; the tariff controls. When the eligibility admits offline units,
  `offline` must be stated (True: they enter, under `offline_rule`; False: they stay off). PJM's offline units never
  enter: the pricing run may commit only what the dispatch run committed (M11 §2.1).

**Proxy offers** (`ProxyOffers`, MISO's emergency pricing, BPM-002 §5.2 and Att. D §6): in the pricing run, the MW
of the listed offers above a point (their emergency range) are priced at least at a proxy-offer floor, and at most
at a cap. The floor (Tier I: max($500, the highest economic offer); Tier II: at least $1,000; capped at $2,000) is
the market package's to compute.

What each transform did is written to the run's notes (`RunContext.notes["fast_start"]`, by offer).

    from chatlmp_markets.clearing.fast_start import Amortization, Eligibility, FastStartPricing, FastStartUnit
    fs = FastStartPricing(units, Eligibility(60, 60), "composite", Amortization("twelfth_hour", floor_min=5))
"""
from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Literal

from ..model._frozen import ModelError, finish
from .curves import Segment
from .problem import ClearingError, Offer, Problem

if TYPE_CHECKING:
    from .runs import RunContext

TOL = 1e-6


class FastStartError(ModelError):
    """A fast-start transform that cannot be applied: an unknown offer, a unit with no amortization base, whether
    offline units enter left unstated."""


@dataclass(frozen=True)
class FastStartUnit:
    """What the fast-start rules read of one unit (module docstring). `offer` is the problem's offer id. Times are
    minutes; `startup` ($ per start) and `no_load` ($/h) default to the offer's three-part costs; `eco_max` defaults
    to the offer's maximum. `elapsed_min` is how long the unit has run in its current commitment before this interval
    (0: it starts in this interval), for the rules that apply only during the minimum run time. For demand response
    the market package passes the minimum down time as `min_run_min` and the shutdown cost as `startup`."""

    offer: str
    start_min: float
    min_run_min: float
    notification_min: float = 0.0
    startup: float | None = None
    no_load: float | None = None
    eco_max: float | None = None
    emergency_max: float | None = None
    self_scheduled: bool = False
    market_committed: bool = True
    fuel_limited: bool = False
    excluded: bool = False
    elapsed_min: float = 0.0

    def __post_init__(self):
        finish(self)
        for n in ("start_min", "min_run_min", "notification_min", "elapsed_min"):
            v = getattr(self, n)
            if not (isinstance(v, (int, float)) and math.isfinite(v) and v >= 0):
                raise FastStartError(f"fast-start unit {self.offer!r}: {n} = {v!r} must be a finite number >= 0")


@dataclass(frozen=True)
class Eligibility:
    """A fast-start eligibility rule (module docstring). An online unit is eligible when its start time (plus its
    notification time, when `with_notification`) is at most `max_start_min` and its minimum run time at most
    `max_min_run_min`, and it is not excluded: self-scheduled (unless `self_scheduled`), not committed by the market
    (when `market_committed_only`), or `excluded` by the package. An offline unit is eligible only when
    `offline_max_start_min` is set: it must start within that time, and not be fuel-limited (unless
    `offline_fuel_limited`)."""

    max_start_min: float = 60.0
    max_min_run_min: float = 60.0
    with_notification: bool = True
    self_scheduled: bool = False
    market_committed_only: bool = False
    offline_max_start_min: float | None = None
    offline_fuel_limited: bool = False

    def __post_init__(self):
        finish(self)

    def _start(self, u: FastStartUnit) -> float:
        return u.start_min + (u.notification_min if self.with_notification else 0.0)

    def _excluded(self, u: FastStartUnit) -> bool:
        return u.excluded or (u.self_scheduled and not self.self_scheduled) or (
            self.market_committed_only and not u.market_committed)

    def online(self, u: FastStartUnit) -> bool:
        return (not self._excluded(u) and self._start(u) <= self.max_start_min + 1e-9
                and u.min_run_min <= self.max_min_run_min + 1e-9)

    def offline(self, u: FastStartUnit) -> bool:
        if self.offline_max_start_min is None or self._excluded(u):
            return False
        if u.fuel_limited and not self.offline_fuel_limited:
            return False
        return self._start(u) <= self.offline_max_start_min + 1e-9 and u.min_run_min <= self.max_min_run_min + 1e-9


@dataclass(frozen=True)
class Amortization:
    """How commitment costs are amortized (module docstring). The minimum run time used is `fixed_min` when set (PJM
    day ahead: 60), else the unit's, raised to `floor_min` (PJM real time: 5), then rounded up: to a twelfth of an hour
    (`"twelfth_hour"`, PJM), to whole intervals of `interval_min` (`"interval"`, SPP), to hours (`"hour"`, MISO's
    N), or not at all. No-load is spread over the maximum (`"per_mw"`) or over maximum × run hours (`"per_mw_run"`,
    SPP). A rounded run time is at least one grain. Start-up applies only during the run time unless
    `startup_after_run`; no-load after it only when `no_load_after_run`."""

    rounding: Literal["twelfth_hour", "interval", "hour", "none"] = "none"
    interval_min: float = 60.0
    floor_min: float = 0.0
    fixed_min: float | None = None
    no_load: Literal["per_mw", "per_mw_run"] = "per_mw"
    no_load_after_run: bool = True
    startup_after_run: bool = False

    def __post_init__(self):
        finish(self)
        if not self.interval_min > 0:
            raise FastStartError("Amortization.interval_min must be > 0")

    def run_minutes(self, min_run_min: float) -> float:
        """The minimum run time the amortization uses, in minutes."""
        m = float(self.fixed_min if self.fixed_min is not None else min_run_min)
        m = max(m, float(self.floor_min))
        grain = {"twelfth_hour": 5.0, "interval": float(self.interval_min), "hour": 60.0}.get(self.rounding)
        if grain is not None:  # at least one grain: the commitment interval itself meets a zero run time
            m = max(math.ceil(m / grain - 1e-9), 1) * grain
        return m

    def run_hours(self, min_run_min: float) -> float:
        return self.run_minutes(min_run_min) / 60.0

    def adders(self, startup: float, no_load: float, max_mw: float, min_run_min: float,
               elapsed_min: float = 0.0) -> tuple[float, float]:
        """(amortized start-up, amortized no-load) in $/MWh, for an interval starting `elapsed_min` into the
        commitment."""
        if not max_mw > 0:
            raise FastStartError(f"amortization over a maximum of {max_mw} MW: it must be > 0")
        h = self.run_hours(min_run_min)
        if h <= 0 and (startup or self.no_load == "per_mw_run"):
            raise FastStartError("amortization over a minimum run time of 0: give the unit's minimum run time, a "
                                 "floor_min or a fixed_min")
        within = elapsed_min < h * 60.0 - 1e-9
        asu = startup / (max_mw * h) if startup and (within or self.startup_after_run) else 0.0
        if self.no_load == "per_mw":
            anl = no_load / max_mw
        else:
            anl = no_load / (max_mw * h) if no_load else 0.0
        if not (within or self.no_load_after_run):
            anl = 0.0
        return float(asu), float(anl)

    def hourly(self, startup: float, no_load: float, min_run_min: float, elapsed_min: float = 0.0) -> float:
        """ELMP's commitment cost in $/h: start-up/N (during the run time, unless `startup_after_run`) + no-load."""
        h = self.run_hours(min_run_min)
        if startup and h <= 0:
            raise FastStartError("ELMP amortization over N = 0 hours: give the unit's minimum run time")
        within = elapsed_min < h * 60.0 - 1e-9
        su = startup / h if startup and (within or self.startup_after_run) else 0.0
        nl = no_load if (within or self.no_load_after_run) else 0.0
        return float(su + nl)


# ---- offer rewriting --------------------------------------------------------------------------------------------
def _pieces(o: Offer, lo: float) -> list[Segment]:
    """The offer's pieces from `lo` (its own minimum, or 0) to its maximum. Pre-cut segments start at the offer's
    minimum; the MW below it become one block at the minimum's average price."""
    if o.curve is not None:
        return o.curve.segments(lo, o.hi)
    segs = list(o.segments or ())
    if lo < o.lo - TOL:
        mc = _min_cost(o)
        segs = [Segment(o.lo - lo, mc / o.lo if o.lo > 0 else 0.0)] + segs
    return segs


def _min_cost(o: Offer) -> float:
    """$/h of running at the offer's minimum."""
    tp = o.three_part
    if tp is None:
        return o.fixed_cost()
    if tp.min_energy is not None:
        return float(tp.min_energy)
    if tp.min_mw <= 0:
        return 0.0
    if o.curve is None:
        raise FastStartError(f"offer {o.id!r}: a three-part offer cut into segments needs min_energy (the cost of its "
                             f"minimum)")
    return o.curve.cost(0.0, tp.min_mw)


def _split(s: Segment, at: float) -> list[Segment]:
    if at <= TOL or at >= s.width - TOL:
        return [s]
    return [Segment(at, s.price, s.slope, s.sets_price), Segment(s.width - at, s.price_at(at), s.slope, s.sets_price)]


def _map(segs: list[Segment], *, add: float = 0.0, floor: float | None = None, cap: float | None = None,
         start: float = 0.0, origin: float = 0.0) -> list[Segment]:
    """Pieces with `add` added to every price, then raised to `floor` on the MW past `start` (the pieces start at
    `origin` MW) and clipped to `cap`; a sloped piece crossing the floor or the cap is split there."""
    out: list[Segment] = []
    x = origin
    for s in segs:
        for q in (_split(s, start - x) if floor is not None else [s]):
            q = Segment(q.width, q.price + add, q.slope, q.sets_price)
            above = floor is not None and x >= start - TOL
            pieces = [q]
            for bound in ([floor] if above else []) + ([cap] if cap is not None else []):
                pieces = [r for p in pieces for r in (_split(p, (bound - p.price) / p.slope) if p.slope else [p])]
            for r in pieces:
                mid = r.price_at(r.width / 2)
                price, slope = r.price, r.slope
                if above and mid < floor - 1e-12:
                    price, slope = floor, 0.0
                if cap is not None and mid > cap + 1e-12:
                    price, slope = cap, 0.0
                out.append(Segment(r.width, price, slope, r.sets_price))
                x += r.width
    return out


def _with_segments(o: Offer, segs: list[Segment], lo: float, three_part=None, min_cost: float | None = None) -> Offer:
    return Offer(o.id, o.node, segments=tuple(segs), max_mw=o.hi, min_mw=lo if three_part is None else 0.0,
                 three_part=three_part, min_cost=min_cost)


def composite_offer(o: Offer, adder: float, *, relax: Literal["integer", "min_to_zero"], cap: float | None = None,
                    status: str | None = None) -> Offer:
    """`o` as a Composite Energy Offer: `adder` $/MWh on every price (clipped to `cap`), its commitment costs moved
    into the curve, its commitment relaxed to [0, 1] (`relax="integer"`) or its minimum to 0 MW (`"min_to_zero"`).
    `status` overrides the relaxed offer's commitment status."""
    tp = o.three_part
    if tp is None:  # no commitment to relax: the fixed minimum goes to zero
        return _with_segments(o, _map(_pieces(o, 0.0), add=adder, cap=cap), 0.0)
    if relax == "integer":
        segs = _map(_pieces(o, tp.min_mw), add=adder, cap=cap)
        mc = _min_cost(o) + adder * tp.min_mw
        if cap is not None and tp.min_mw > 0:
            mc = min(mc, cap * tp.min_mw)
        new = replace(tp, startup=0.0, no_load=0.0, min_energy=mc, status=status or "relaxed")
    else:
        segs = _map(_pieces(o, 0.0), add=adder, cap=cap)
        new = replace(tp, startup=0.0, no_load=0.0, min_mw=0.0, min_energy=0.0, status=status or tp.status)
    return _with_segments(o, segs, 0.0, new)


@dataclass(frozen=True)
class Composite:
    """One unit's Composite Energy Offer adders ($/MWh) at its top segment, after the cap's adjustment: `startup` and
    `no_load` are what remains of each, `dropped` the parts the cap cut to zero, and `cut` the $/MWh the cap took off
    them in all (`adder + cut` is the uncut adder)."""

    offer: str
    startup: float
    no_load: float
    dropped: tuple[str, ...] = ()
    cut: float = 0.0

    @property
    def adder(self) -> float:
        return self.startup + self.no_load


def composite(unit: FastStartUnit, offer: Offer, amort: Amortization, *, emergency: bool = False,
              cap: float | None = None, cap_drop: tuple[str, ...] = ("startup", "no_load")) -> Composite:
    """The amortized start-up and no-load of `unit` over its (emergency) maximum, after the cap: when the top
    segment's composite exceeds `cap`, the parts in `cap_drop` are adjusted down in that order by the excess only,
    so the top segment lands at the cap (PJM M11 §2.7.5: start-up first, then no-load)."""
    tp = offer.three_part
    su = unit.startup if unit.startup is not None else (tp.startup if tp is not None else 0.0)
    nl = unit.no_load if unit.no_load is not None else (tp.no_load if tp is not None else 0.0)
    mx = (unit.emergency_max if emergency and unit.emergency_max is not None else
          unit.eco_max if unit.eco_max is not None else offer.hi)
    asu, anl = amort.adders(float(su), float(nl), float(mx), unit.min_run_min, unit.elapsed_min)
    dropped: list[str] = []
    cut = 0.0
    if cap is not None:
        top = max((s.end_price for s in _pieces(offer, offer.lo)), default=0.0)
        part_of = {"startup": asu, "no_load": anl}
        for part in cap_drop:
            over = top + part_of["startup"] + part_of["no_load"] - cap
            if over <= 1e-9:
                break
            take = min(part_of[part], over)
            if take <= 0:
                continue
            part_of[part] -= take
            cut += take
            if part_of[part] <= 1e-9:
                part_of[part] = 0.0
                dropped.append(part)
        asu, anl = part_of["startup"], part_of["no_load"]
    return Composite(unit.offer, float(asu), float(anl), tuple(dropped), float(cut))


# ---- the transforms ---------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class FastStartPricing:
    """The fast-start transform of a pricing run (module docstring). `units`: the fast-start units (others are left
    alone). `method`: `"composite"` or `"commitment"` (ELMP). `relax`: `"integer"` or `"min_to_zero"`. `offline`:
    whether offline eligible units enter (required when `eligibility` admits offline units), under
    `offline_rule`: `"always"`, or `"shortage_or_gsf"` (a shortage of energy or of a reserve requirement in the run
    it is priced on, or a violated row with |shift factor| ≥ `gsf` at the unit's node). `emergency`: amortize over
    emergency maxima. `cap`, `cap_drop`: the composite offer cap.

    A transform of a run whose integer policy has fixed the commitments (`Run.integers` "fixed" or "relaxed"):
    a unit committed in the run it is priced on is online, an uncommitted one offline."""

    units: tuple[FastStartUnit, ...]
    eligibility: Eligibility
    method: Literal["composite", "commitment"]
    amortization: Amortization
    relax: Literal["integer", "min_to_zero"] = "integer"
    offline: bool | None = None
    offline_rule: Literal["always", "shortage_or_gsf"] = "shortage_or_gsf"
    gsf: float = 0.06
    emergency: bool = False
    cap: float | None = None
    cap_drop: tuple[str, ...] = ("startup", "no_load")

    def __post_init__(self):
        finish(self)
        ids = [u.offer for u in self.units]
        if len(set(ids)) != len(ids):
            raise FastStartError("FastStartPricing: a unit is listed twice")
        if self.eligibility.offline_max_start_min is not None and self.offline is None:
            raise FastStartError("FastStartPricing: the eligibility admits offline units; state offline=True or False "
                                 "(an open question: MISO's BPM lets them set price, the tariff redline does not)")
        if self.method == "commitment" and self.relax != "integer":
            raise FastStartError("FastStartPricing: ELMP (method='commitment') relaxes the commitment (relax='integer')")
        for p in self.cap_drop:
            if p not in ("startup", "no_load"):
                raise FastStartError(f"FastStartPricing.cap_drop: {p!r} is not startup or no_load")

    def offline_allowed(self, problem: Problem, unit: FastStartUnit, source) -> bool:
        """Whether an offline eligible unit enters the run (the `offline` flag and `offline_rule`)."""
        if not self.offline:
            return False
        if self.offline_rule == "always":
            return True
        if source is None:
            raise FastStartError("offline fast-start units under 'shortage_or_gsf' need the run priced on (from_run)")
        if any(v > TOL for v in source.shortage.values()) or any(v > TOL for v in source.reserve_shortfall.values()):
            return True
        node = problem.offers[unit.offer].node
        return any(source.violation.get(rid, 0.0) > TOL and abs(r.nodes.get(node, 0.0)) >= self.gsf - 1e-12
                   for rid, r in problem.rows.items())

    def __call__(self, problem: Problem, ctx: RunContext) -> Problem:
        notes = ctx.notes.setdefault("fast_start", {})
        for u in self.units:
            o = problem.offers.get(u.offer)
            if o is None:
                raise FastStartError(f"fast-start unit {u.offer!r}: no such offer in the problem")
            tp = o.three_part
            if tp is not None and tp.status == "free":
                raise FastStartError(f"fast-start unit {u.offer!r}: its commitment is free; a fast-start transform "
                                     f"belongs to a run whose integer policy fixes the commitments (from its from_run)")
            online = tp is None or tp.status in ("on", "relaxed")
            if online:
                if not self.eligibility.online(u):
                    notes[u.offer] = {"eligible": False}
                    continue
                mode = "online"
            else:
                if not (self.eligibility.offline(u) and self.offline_allowed(problem, u, ctx.source)):
                    notes[u.offer] = {"eligible": False, "offline": True}
                    continue
                mode = "offline"
            if self.method == "composite":
                c = composite(u, o, self.amortization, emergency=self.emergency, cap=self.cap, cap_drop=self.cap_drop)
                status = "relaxed" if mode == "offline" else None
                if mode == "offline" and tp is None:
                    raise FastStartError(f"fast-start unit {u.offer!r}: offline without a commitment part")
                # the cap adjusts each segment above it only: every segment takes the uncut adder, clipped to the cap
                # (the top one lands at the cap, as `c` states; a segment below it keeps its whole adder up to it)
                new = composite_offer(o, c.adder + c.cut, relax="integer" if mode == "offline" else self.relax,
                                      cap=self.cap, status=status)
                notes[u.offer] = {"eligible": True, "mode": mode, "startup": c.startup, "no_load": c.no_load,
                                  "adder": c.adder, "dropped": c.dropped, "cut": c.cut}
            else:
                if tp is None:
                    raise FastStartError(f"fast-start unit {u.offer!r}: ELMP relaxes a commitment; the offer has no "
                                         f"three-part commitment")
                su = u.startup if u.startup is not None else tp.startup
                nl = u.no_load if u.no_load is not None else tp.no_load
                rate = self.amortization.hourly(float(su), float(nl), u.min_run_min, u.elapsed_min)
                mc = _min_cost(o)
                new = replace(o, three_part=replace(tp, startup=0.0, no_load=rate, min_energy=mc, status="relaxed"))
                notes[u.offer] = {"eligible": True, "mode": mode, "hourly": rate,
                                  "n_hours": self.amortization.run_hours(u.min_run_min)}
            try:
                problem.replace_offer(new)
            except ClearingError as e:
                raise FastStartError(f"fast-start unit {u.offer!r}: {e}") from e
        return problem


@dataclass(frozen=True)
class ProxyOffers:
    """Proxy offers in a pricing run (module docstring): every MW of each listed offer above its given MW
    (`offers`: {offer: MW the proxy starts at}) priced at least at `floor`, and at most at `cap`."""

    offers: Mapping[str, float]
    floor: float
    cap: float | None = None

    def __post_init__(self):
        finish(self)
        if self.cap is not None and self.cap < self.floor:
            raise FastStartError("ProxyOffers: cap is below floor")

    def __call__(self, problem: Problem, ctx: RunContext) -> Problem:
        notes = ctx.notes.setdefault("proxy", {})
        for oid, start in self.offers.items():
            o = problem.offers.get(oid)
            if o is None:
                raise FastStartError(f"proxy offer {oid!r}: no such offer in the problem")
            segs = _map(o.pieces(), floor=self.floor, cap=self.cap, start=float(start), origin=o.lo)
            tp = o.three_part
            if tp is None:
                new = Offer(o.id, o.node, segments=tuple(segs), max_mw=o.hi, min_mw=o.lo, min_cost=o.fixed_cost())
            else:
                new = Offer(o.id, o.node, segments=tuple(segs), max_mw=o.hi,
                            three_part=replace(tp, min_energy=_min_cost(o)))
            problem.replace_offer(new)
            notes[oid] = {"from_mw": float(start), "floor": self.floor, "cap": self.cap}
        return problem


__all__ = ["Amortization", "Composite", "Eligibility", "FastStartError", "FastStartPricing", "FastStartUnit",
           "ProxyOffers", "composite", "composite_offer"]
