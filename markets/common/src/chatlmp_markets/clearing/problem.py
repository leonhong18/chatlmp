"""The clearing problem: a sparse LP/MIP on HiGHS over areas, nodes, offers, bids, links and rows.

    min  Σ offer cost − Σ bid benefit + Σ start-up and no-load + Σ link cost + Σ penalty·slack
         + Σ reserve offer cost + Σ demand-curve violation − Σ demand beyond the requirement
    s.t. Σ_{i∈a} (1 − ℓ_i)·inj_i + Σ links into a (net of loss) − Σ links out of a = offset_a     (dual λ_a)
         Σ_i SF_ki·inj_i + Σ_link SF_k,link·f_link + F0_k ≤ Lim_k + slack                         (dual μ_k)
         Σ_i c_gi·inj_i (+ links) ≤ Lim_g,  or Σ_o c_go·max_o·u_o ≥ Q (a capacity row)            (dual η_g)
         lo_link ≤ f_link ≤ hi_link   (directional limits, ramp)                                  (dual μ_link)
         Σ_{i∈loc(r)} Σ_{p∈prod(r)} r_ip (+ curve steps) ≥ Q_r, coupling, caps, scenario rows      (dual σ_r)

**Reserves** are `clearing.reserves`: `add_product`, `add_reserve_offer` (on an offer or bid already added),
`add_requirement`, `add_resource_cap`, `add_ramp_share`, `add_energy_limit` and `add_scenario` (after the network
rows it copies). `Solution.reserve`, `sigma`, `procured`, `reserve_shortfall`, `mcp()` and `mcp_terms()` read them.

**Areas** (`AreaSpec`) each have a balance row and an energy price λ_a. Its right-hand side is the area's loss
offset (`losses.loss_offset`) plus its nodes' fixed withdrawals, each at its delivery factor. An area may price its
balance (`price_cap`: a shortage column, so λ_a ≤ cap; `price_floor`: a surplus column, so λ_a ≥ floor).

**Nodes** (`Node`) carry their area, their exogenous loss factor ℓ (`losses`; 0 when lossless) and a fixed load. Every
node with something dispatchable gets a free injection column y_n and a definition row (Σ its columns − y_n = 0),
the back-cast's `inj:sp` columns (`backcast/nodal.py`): the balance and every row read y_n, so a row's size is its
nodes, not its resources, and the definition row's dual is the node's LMP.

**Offers and bids** (`Offer`, `Bid`) are curves (`curves.Curve`) between a fixed minimum and a maximum. A
three-part offer (`curves.ThreePart`) adds a commitment column: binary when its status is free, continuous on [0, 1]
when it is relaxed (a fast-start pricing run's integer relaxation, `clearing.fast_start`), fixed otherwise.

**Links** (`LinkSpec`), one flow column per direction and loss piece:
- `ac_transfer`: directional limits and an average loss rate (CAISO's TSR pairs);
- `dc`: directional limits, a piecewise directional loss curve ((flow, loss) points; points at positive flows only
  are mirrored for the reverse direction), a ramp (`LinkRamp`) and a shadow price (the link row's dual);
- `radial_intertie`, `proxy`: an internal node joined to an external zone, an area of its own (IESO's intertie zones,
  NYISO's proxy buses); limits, ramp and NISL rows (`nisl_row`); the zone's price splits into the internal LMP and
  the intertie congestion price (`prices.intertie_split`).
A link joins at an area's balance, or at a node (`at_a`, `at_b`), where the node's loss factor and shift factors
apply to it. Its loss is taken at the receiving end (`loss_at`). When prices are negative an LP can waste energy on a
lossy link: flow both ways at once, or a steeper loss piece filled before a flatter one. `exclusive` makes the link a
MIP that cannot (a direction binary and the incremental formulation of its loss curve); `"auto"`, the default, does
so only for a link the LP solution wasted energy on.

**Solving** (`Problem.solve`): the **dispatch run** (MIP when there are integers), then, when the run has a pricing
transform, the **pricing run** (an LP):
1. Every sloped curve piece is cut by the two-pass `curves.Cutter` (a coarse pass for the prices, then a fine cut
   around them, refined from each piece's own marginal value, read from the reduced costs). A pricing run re-cuts
   every sloped piece around its own marginal value in the pricing run, not the dispatch run's, whenever a partly
   loaded piece sits in a sub-step wider than the cutter's step. A marginal piece's price is then within half a step
   of its curve; a price derived through a binding row (a node with no marginal unit of its own) combines several such
   prices and can be off by many steps, so a solution with a binding row and a partly loaded sloped piece is
   polished: each such piece whose price can be more than a hundredth of a step off its curve gets a narrow sub-step
   centred on its MW, so its price there is its curve's, and the LP is solved again, at most `POLISH` times. Where the
   rows pin the marginal MW (as many marginal pieces as binding rows and balances), one pass makes every price exact;
   otherwise each pass narrows the error.
2. **The MIP dual convention:** the integers are fixed at the dispatch solution and the problem is
   re-solved as an LP; the duals come from that LP (IESO App. 7.5 §9.3.1; presumed for ERCOT). An exclusive link
   whose flow sits exactly at zero or at a loss-piece boundary keeps its direction and order binaries continuous on
   [0, 1] in that LP (fixed there, they would block the direction the next MW takes and price an end outside the
   convex dual range), unless that LP then wastes energy on it, when they are fixed after all.
3. The pricing run applies laminations' price-setting eligibility (`curves`), the pricing penalty table and the
   relaxation strategy (`constraints.Relaxation`) to the dispatch solution, and its duals are the prices. Every dual
   carries a penalty-priced flag (`Solution.penalty_priced`).
4. **An exact tie at an area's balance is priced at the incremental price.** An area with offers or bids none of whose
   supply, demand, shortage, surplus or link columns is free (strictly inside its piece and able to move both ways:
   a block exactly full, a held lamination, a link at its limit; a sloped piece inside its curve is free wherever it
   sits) has a range of optimal energy prices; the reported price is the cost of one more MW there: the run's last LP
   is solved once more with the demand of those areas raised by `HOLD_EPS` (1e-4 MW), and its duals are the prices,
   its quantities the unraised LP's (`Solution.info["incremental_areas"]`). So such a price does not depend on the
   order the inputs were added in, nor on presolve, and a marginal held lamination yields to the next eligible offer
   up. An area whose next MW only its shortage column (or nothing) could take is priced at the last MW served, its
   demand lowered by `HOLD_EPS` instead (`info["incremental_infeasible"]`; the unraised LP's price if that does not
   solve either), so load exactly meeting every offer is not priced at the cap with no shortage. Not covered: a
   degenerate split between a binding row's dual and its nodes' prices (the row exactly at its limit while every unit
   that could relieve it sits at a block edge): those duals are still whichever optimal ones the solver reaches. An
   area with no offers or bids of its own (an intertie zone) is priced through its links; at zero flow its price is any
   value in the gap (`prices.intertie_split`).
**Run chains** (`clearing.runs`). `Problem.copy` gives a problem to transform (`replace_offer`, `remove_offer`,
the `add_*` methods), and `solve(opts, source=solution)` makes the copy a pricing run on another run's solution: no
dispatch run of its own, step 3 applied to the source's commitments, violations and flows (matched by id and column
name), every sloped column re-cut around its own marginal value in this run (step 1), and the one LP's values as both
quantities and prices. `Relaxation("bounded_slack", also={"balance", "requirement"})` treats an area's shortage and
surplus and a requirement's violation steps as it treats rows (`constraints.Relaxation`; `Solution.info["bounded"]`,
`info["bounded_full"]`, `info["bounded_at_parameter"]`).
Objective units are $ per interval: rates in $/MWh and $/h are multiplied by `hours`, start-up costs are not; duals
are divided by `hours`, so prices are $/MWh.
"""
from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Literal

import numpy as np
import scipy.sparse as sp

from ..model._frozen import FrozenMap, ModelError, finish
from ..model.records import PenaltyClass
from .constraints import ConstraintError, PenaltyTable, Relaxation, Row, bands
from .curves import Curve, CurveError, Cutter, Segment, ThreePart, clean_cuts
from .reserves import (EnergyLimit, RampShare, ReserveError, ReserveOffer, ReserveRequirement, Reserves, ResourceCap,
                       Scenario)

TOL = 1e-6
SLOPE_TOL = 1e-12
HOLD_EPS = 1e-4  # MW: the demand increment that reads an exact tie's incremental price (Problem.solve, step 4)
POLISH = 3       # at most this many polish passes, each ten times finer (Problem.solve, step 1)
MIN_CUT_MW = 1e-7  # no polished sub-step narrower than this: the solver's feasibility tolerance is about as wide


class ClearingError(ModelError):
    """A clearing problem that cannot be built: unknown areas or nodes, curves an LP cannot clear, bad links."""


# ---- inputs --------------------------------------------------------------------------------------------------------
def _overload(r, flow: float) -> float:
    """How far a row's own flow is outside its limits (MW; 0 inside them)."""
    up = max(0.0, flow - r.upper) if r.upper is not None else 0.0
    down = max(0.0, r.lower - flow) if r.lower is not None else 0.0
    return max(up, down)


def _collective(run, rid: str) -> bool:
    """Whether the row shares its slack columns with others (a collective penalty on one facility): a shared column's
    owner names every row that uses it."""
    return any("," in run.cols[j].owner for j in run.slack_of.get(rid, ()))


def _finite(owner: str, name: str, v: float, *, allow_inf: bool = False) -> None:
    """A number the solver would silently drop or turn into nonsense, refused where it is written."""
    if not isinstance(v, (int, float)) or isinstance(v, bool) or math.isnan(v) or (math.isinf(v) and not allow_inf):
        raise ClearingError(f"{owner}: {name} = {v!r} must be a finite number")


@dataclass(frozen=True)
class AreaSpec:
    """An area for one interval: its loss offset (MW) and optional shortage and surplus prices ($/MWh)."""

    id: str
    offset: float = 0.0
    price_cap: float | None = None
    price_floor: float | None = None

    def __post_init__(self):
        finish(self)
        _finite(f"area {self.id!r}", "offset", self.offset)
        for name in ("price_cap", "price_floor"):
            if getattr(self, name) is not None:
                _finite(f"area {self.id!r}", name, getattr(self, name), allow_inf=True)
        if self.price_cap is not None and self.price_floor is not None and self.price_floor > self.price_cap:
            raise ClearingError(f"area {self.id!r}: price_floor is above price_cap")


@dataclass(frozen=True)
class Node:
    """A pricing node: its area, exogenous marginal-loss factor ℓ against the area's reference, and fixed load (MW)."""

    id: str
    area: str
    loss: float = 0.0
    load: float = 0.0

    def __post_init__(self):
        finish(self)
        if not (math.isfinite(self.loss) and self.loss < 1.0):
            raise ClearingError(f"node {self.id!r}: loss factor {self.loss} must be finite and below 1")
        _finite(f"node {self.id!r}", "load", self.load)


@dataclass(frozen=True)
class Offer:
    """A supply offer at a node: `curve` from `min_mw` (held fixed, or the three-part minimum) to `max_mw` (default:
    the curve's last point). `segments` may replace `curve` with pieces already cut (they start at `min_mw`); a
    three-part offer given as segments with a minimum above 0 and a commitment the LP chooses (`free` or `relaxed`)
    states its minimum's cost (`ThreePart.min_energy`).
    `min_cost` is the $/h of running at `min_mw` when that part is fixed (default: the curve's cost to it)."""

    id: str
    node: str
    curve: Curve | None = None
    max_mw: float | None = None
    min_mw: float = 0.0
    three_part: ThreePart | None = None
    segments: tuple[Segment, ...] | None = None
    min_cost: float | None = None

    def __post_init__(self):
        finish(self)
        if (self.curve is None) == (self.segments is None):
            raise ClearingError(f"offer {self.id!r}: give exactly one of curve and segments")
        if self.curve is not None and self.curve.side != "offer":
            raise ClearingError(f"offer {self.id!r}: its curve is a {self.curve.side} curve")
        for name in ("max_mw", "min_mw", "min_cost"):
            if getattr(self, name) is not None:
                _finite(f"offer {self.id!r}", name, getattr(self, name))
        tp = self.three_part
        if (self.segments is not None and tp is not None and tp.min_mw > 0 and tp.min_energy is None
                and tp.status in ("free", "relaxed")):
            # segments start at the minimum, so they say nothing of what its MW cost: a commitment the LP chooses
            # (free, or relaxed to [0, 1]) would take it at $0. On or off, the cost is a constant that moves nothing.
            raise ClearingError(f"offer {self.id!r}: a three-part offer cut into segments needs min_energy (the $/h of "
                                f"running at its {tp.min_mw:g} MW minimum, e.g. curve.cost(0, min_mw) of the curve it "
                                f"was cut from)")

    @property
    def lo(self) -> float:
        return float(self.three_part.min_mw if self.three_part is not None else self.min_mw)

    @property
    def hi(self) -> float:
        if self.max_mw is not None:
            return float(self.max_mw)
        if self.curve is not None:
            return max(self.curve.max_mw, self.lo)
        return self.lo + sum(s.width for s in self.segments or ())

    def pieces(self) -> list[Segment]:
        if self.segments is not None:
            return list(self.segments)
        return self.curve.segments(self.lo, self.hi)  # type: ignore[union-attr]

    def fixed_cost(self) -> float:
        """$/h of the part held at `lo` (non-three-part offers)."""
        if self.min_cost is not None:
            return float(self.min_cost)
        if self.curve is None or self.lo <= 0:
            return 0.0
        return self.curve.cost(0.0, self.lo)


@dataclass(frozen=True)
class Bid:
    """A demand bid at a node: `curve` (a bid curve) from `min_mw` (held fixed) to `max_mw`."""

    id: str
    node: str
    curve: Curve
    max_mw: float | None = None
    min_mw: float = 0.0

    def __post_init__(self):
        finish(self)
        if self.curve.side != "bid":
            raise ClearingError(f"bid {self.id!r}: its curve is an {self.curve.side} curve")
        # checked as an offer's quantities are: a NaN minimum left the LP unbounded, a maximum below the minimum cleared
        # the minimum
        for name in ("max_mw", "min_mw"):
            if getattr(self, name) is not None:
                _finite(f"bid {self.id!r}", name, getattr(self, name))
        if self.hi < self.min_mw - TOL:
            raise ClearingError(f"bid {self.id!r}: max {self.hi} is below min {self.min_mw}")

    @property
    def hi(self) -> float:
        return float(self.max_mw if self.max_mw is not None else max(self.curve.max_mw, self.min_mw))


@dataclass(frozen=True)
class LinkRamp:
    """How far a link's flow can move this interval from `prior` (signed MW, a→b positive) in `minutes`.

    `rates`: one MW/min rate, or segments `((from MW, to MW, MW/min), ...)` over signed flow giving the rate in each
    flow range (SPP's segmented ramp curves; outside every segment the nearest one's rate applies). `turnaround`
    scales the rate on the far side of zero when the move reverses the flow (SPP's turn-around ramp factor; 1 = no
    effect). The precise SPP semantics belong to the SPP package to confirm (IMP §4.2.7)."""

    prior: float
    minutes: float
    rates: float | tuple[tuple[float, float, float], ...]
    turnaround: float = 1.0

    def __post_init__(self):
        finish(self)
        if self.minutes < 0 or not 0 < self.turnaround <= 1:
            raise ClearingError("LinkRamp: minutes must be >= 0 and turnaround in (0, 1]")

    def _rate(self, f: float, up: bool) -> float:
        if isinstance(self.rates, (int, float)):
            return float(self.rates)
        segs = self.rates
        for a, b, r in segs:
            if (a <= f < b) if up else (a < f <= b):
                return float(r)
        near = min(segs, key=lambda s: min(abs(f - s[0]), abs(f - s[1])))
        return float(near[2])

    def reach(self, up: bool) -> float:
        """The flow reachable moving up (or down) from `prior` in `minutes`."""
        f, t = float(self.prior), float(self.minutes)
        sgn = 1.0 if up else -1.0
        bps = sorted({0.0} | ({x for s in self.rates for x in s[:2]} if not isinstance(self.rates, (int, float))
                              else set()))
        for _ in range(len(bps) + 2):
            if t <= 1e-12:
                break
            r = self._rate(f, up)
            # past zero on the far side from the prior flow: the reversal is slowed by the turn-around factor
            if (up and self.prior < 0 <= f) or (not up and self.prior > 0 >= f):
                r *= self.turnaround
            ahead = [b for b in bps if (b > f + 1e-12 if up else b < f - 1e-12)]
            nxt = (min(ahead) if up else max(ahead)) if ahead else None
            if r <= 0:
                break
            if nxt is None or abs(nxt - f) >= r * t:
                return f + sgn * r * t
            t -= abs(nxt - f) / r
            f = nxt
        return f

    def bounds(self) -> tuple[float, float]:
        return self.reach(False), self.reach(True)


@dataclass(frozen=True)
class LinkSpec:
    """A link for one interval (module docstring). Limits are MW (`limit_ba` is a magnitude); `loss` is a (flow,
    loss) curve for `dc`; `loss_rate` the average loss rate of an `ac_transfer`; `cost_ab`/`cost_ba` a $/MWh hurdle."""

    id: str
    kind: Literal["ac_transfer", "dc", "radial_intertie", "proxy"]
    a: str
    b: str
    limit_ab: float
    limit_ba: float
    loss: tuple[tuple[float, float], ...] | None = None
    loss_rate: float = 0.0
    at_a: str | None = None
    at_b: str | None = None
    ramp: LinkRamp | None = None
    cost_ab: float = 0.0
    cost_ba: float = 0.0
    loss_at: Literal["receiving", "sending"] = "receiving"
    exclusive: bool | Literal["auto"] = "auto"

    def __post_init__(self):
        finish(self)
        if self.a == self.b:
            raise ClearingError(f"link {self.id!r}: joins area {self.a!r} to itself")
        if not (self.limit_ab >= 0 and self.limit_ba >= 0):  # NaN fails the comparison: it reaches here as well
            raise ClearingError(f"link {self.id!r}: limits are magnitudes (>= 0)")
        for name in ("loss_rate", "cost_ab", "cost_ba"):
            _finite(f"link {self.id!r}", name, getattr(self, name))
        if not 0 <= self.loss_rate < 1:
            raise ClearingError(f"link {self.id!r}: loss_rate must be in [0, 1)")

    def pieces(self, direction: int) -> list[tuple[float, float]]:
        """(width MW, marginal loss) per piece in one direction (+1: a→b, −1: b→a), up to that direction's limit."""
        lim = self.limit_ab if direction > 0 else self.limit_ba
        if lim <= 0:
            return []
        if self.loss is None:
            return [(lim, self.loss_rate)]
        pts = sorted(self.loss)
        if direction > 0 or all(f >= 0 for f, _ in pts):
            side = [(f, l) for f, l in pts if f >= 0] if direction > 0 or any(f < 0 for f, _ in pts) else \
                [(f, l) for f, l in pts if f >= 0]
        else:
            side = sorted((-f, l) for f, l in pts if f <= 0)
        if not side or side[0][0] > 1e-9:
            # interpolate the loss at zero flow from the neighbouring points
            l0 = float(np.interp(0.0, [p[0] for p in pts], [p[1] for p in pts]))
            side = [(0.0, l0)] + side
        if abs(side[0][1]) > 1e-6:
            raise ClearingError(f"link {self.id!r}: its loss curve has {side[0][1]} MW of loss at zero flow; a constant "
                                f"loss is a fixed withdrawal, not a link loss")
        out, prev_m = [], -math.inf
        for (f0, l0), (f1, l1) in zip(side, side[1:]):
            if f1 <= f0 + 1e-9 or f0 >= lim:
                continue
            m = (l1 - l0) / (f1 - f0)
            if m < prev_m - 1e-9:
                raise ClearingError(f"link {self.id!r}: its loss curve is not convex (marginal loss falls from "
                                    f"{prev_m:.4g} to {m:.4g} at {f0:g} MW); the LP cannot honour it")
            prev_m = m
            out.append((min(f1, lim) - f0, m))
        top = side[-1][0]
        if top < lim:
            m = prev_m if out else 0.0
            out.append((lim - top, m))
        for w, m in out:
            if not 0 <= m < 1:
                raise ClearingError(f"link {self.id!r}: marginal loss {m:.4g} must be in [0, 1)")
        return out

    def flow_bounds(self) -> tuple[float, float]:
        lo, hi = -self.limit_ba, self.limit_ab
        if self.ramp is not None:
            rlo, rhi = self.ramp.bounds()
            lo, hi = max(lo, rlo), min(hi, rhi)
        if lo > hi:
            raise ClearingError(f"link {self.id!r}: its ramp range [{rlo:g}, {rhi:g}] misses its limits")
        return lo, hi

    def loss_of(self, flow: float) -> float:
        """MW lost at signed flow `flow` (the loss pieces filled in order)."""
        d = 1 if flow >= 0 else -1
        left, total = abs(flow), 0.0
        for w, m in self.pieces(d):
            take = min(w, left)
            total += m * take
            left -= take
        return total


def nisl_row(id: str, links: Mapping[str, float], prior: float, up: float, down: float | None = None, *,
             penalty: str | None = None, hard: bool = False) -> Row:
    """IESO's net interchange scheduling limit (NISL): the hour-to-hour change of the net interchange
    Σ c_l·f_l (c = ±1 orienting each intertie) stays within [prior − down, prior + up]."""
    down = up if down is None else down
    return Row(id, {}, prior + up, lower=prior - down, links=dict(links), kind="aggregate", cls="nisl",
               penalty=penalty, hard=hard, component="nisl")


@dataclass(frozen=True)
class SolveOptions:
    """How to solve: the dispatch and pricing penalty tables (a `Run.penalties` table each; `pricing_penalties`
    defaults to `penalties`), the penalty classes by id, external shadow prices by series key, the relaxation
    strategy, the curve cutter, and solver limits."""

    penalties: PenaltyTable | None = None
    pricing_penalties: PenaltyTable | None = None
    classes: Mapping[str, PenaltyClass] = field(default_factory=FrozenMap)
    external: Mapping[str, float] = field(default_factory=FrozenMap)
    relaxation: Relaxation | None = None
    cutter: Cutter = Cutter()
    apply_eligibility: bool = True
    presolve: bool = True
    warm: bool = True
    time_limit: float = 300.0
    mip_rel_gap: float = 1e-9

    def __post_init__(self):
        if not isinstance(self.classes, Mapping):  # a sequence of PenaltyClass records
            object.__setattr__(self, "classes", FrozenMap({c.id: c for c in self.classes}))
        finish(self)


# ---- the problem ---------------------------------------------------------------------------------------------------
class Problem:
    """One interval's clearing problem (module docstring). Add areas first, then nodes, offers, bids, fixed
    injections, links and rows; `solve()` returns a `Solution`."""

    def __init__(self, hours: float = 1.0):
        if not hours > 0:
            raise ClearingError("hours must be > 0")
        self.hours = float(hours)
        self.areas: dict[str, AreaSpec] = {}
        self.nodes: dict[str, Node] = {}
        self.offers: dict[str, Offer] = {}
        self.bids: dict[str, Bid] = {}
        self.fixed: dict[str, tuple[str, float]] = {}
        self.links: dict[str, LinkSpec] = {}
        self.rows: dict[str, Row] = {}
        self.reserves = Reserves()  # products, reserve offers, requirements, caps, scenarios (clearing.reserves)

    # -- building --------------------------------------------------------------------------------------------------
    def add_area(self, area: AreaSpec | str, **kw) -> AreaSpec:
        a = area if isinstance(area, AreaSpec) else AreaSpec(area, **kw)
        self._new(self.areas, a.id, "area")
        self.areas[a.id] = a
        return a

    def add_node(self, node: Node | str, area: str | None = None, **kw) -> Node:
        n = node if isinstance(node, Node) else Node(node, area, **kw)  # type: ignore[arg-type]
        self._new(self.nodes, n.id, "node")
        if n.area not in self.areas:
            raise ClearingError(f"node {n.id!r}: unknown area {n.area!r}")
        self.nodes[n.id] = n
        return n

    def add_offer(self, offer: Offer) -> Offer:
        self._new(self.offers, offer.id, "offer")
        self._node(offer.node, f"offer {offer.id!r}")
        prev = -math.inf
        for k, s in enumerate(offer.pieces()):
            if s.slope < -SLOPE_TOL:
                raise CurveError(f"offer {offer.id!r}: a piece's price falls along it; offers must not decrease")
            if s.width > 0 and s.price < prev - 1e-9:
                # pre-cut segments are held to the order a Curve is: an LP fills a cheaper later piece first
                raise CurveError(f"offer {offer.id!r}: piece {k + 1} starts at ${s.price:g}, so the price falls from "
                                 f"${prev:g} at the end of the piece before it; offers must not decrease")
            if s.width > 0:
                prev = s.end_price
        if offer.curve is not None and offer.curve.problems():
            raise CurveError(f"offer {offer.id!r}: " + "; ".join(offer.curve.problems()))
        if offer.hi < offer.lo - TOL:
            raise ClearingError(f"offer {offer.id!r}: max {offer.hi} is below min {offer.lo}")
        self.offers[offer.id] = offer
        return offer

    def add_bid(self, bid: Bid) -> Bid:
        self._new(self.bids, bid.id, "bid")
        self._node(bid.node, f"bid {bid.id!r}")
        if bid.curve.problems():
            raise CurveError(f"bid {bid.id!r}: " + "; ".join(bid.curve.problems()))
        self.bids[bid.id] = bid
        return bid

    def add_fixed(self, id: str, node: str, mw: float) -> None:
        """A fixed injection (MW; negative for a withdrawal): a block held at its award, a schedule, a PTP leg."""
        self._new(self.fixed, id, "fixed injection")
        self._node(node, f"fixed injection {id!r}")
        _finite(f"fixed injection {id!r}", "mw", float(mw))
        self.fixed[id] = (node, float(mw))

    def add_link(self, link: LinkSpec) -> LinkSpec:
        self._new(self.links, link.id, "link")
        for end, at in ((link.a, link.at_a), (link.b, link.at_b)):
            if end not in self.areas:
                raise ClearingError(f"link {link.id!r}: unknown area {end!r}")
            if at is not None and self._node(at, f"link {link.id!r}").area != end:
                raise ClearingError(f"link {link.id!r}: node {at!r} is not in area {end!r}")
        link.pieces(1), link.pieces(-1), link.flow_bounds()  # validate now
        self.links[link.id] = link
        return link

    def add_row(self, row: Row) -> Row:
        self._new(self.rows, row.id, "row")
        for n in row.nodes:
            self._node(n, f"row {row.id!r}")
        for l in row.links:
            if l not in self.links:
                raise ClearingError(f"row {row.id!r}: unknown link {l!r}")
        for o in row.capacity:
            if o not in self.offers:
                raise ClearingError(f"row {row.id!r}: unknown offer {o!r}")
        self.rows[row.id] = row
        return row

    def add_rows(self, rows: Iterable[Row]) -> None:
        for r in rows:
            self.add_row(r)

    # -- reserves (clearing.reserves): add the products first, then the offers and bids that carry reserves
    def add_product(self, product) -> object:
        """A reserve product (a `model.Product`)."""
        return self.reserves.add_product(self, product)

    def add_reserve_offer(self, offer: ReserveOffer) -> ReserveOffer:
        return self.reserves.add_offer(self, offer)

    def add_requirement(self, req: ReserveRequirement) -> ReserveRequirement:
        return self.reserves.add_requirement(self, req)

    def add_resource_cap(self, cap: ResourceCap) -> ResourceCap:
        return self.reserves.add_cap(self, cap)

    def add_ramp_share(self, rs: RampShare) -> RampShare:
        return self.reserves.add_ramp(self, rs)

    def add_energy_limit(self, el: EnergyLimit) -> EnergyLimit:
        return self.reserves.add_energy(self, el)

    def add_scenario(self, scenario: Scenario) -> list[Row]:
        """A deliverability scenario: copies of the constraint rows added so far (or those it names), returned."""
        return self.reserves.add_scenario(self, scenario)

    def _new(self, d: dict, id: str, what: str) -> None:
        if id in d:
            raise ClearingError(f"{what} {id!r} is defined twice")

    def _node(self, id: str, who: str) -> Node:
        n = self.nodes.get(id)
        if n is None:
            raise ClearingError(f"{who}: unknown node {id!r}")
        return n

    # -- fixed injections ------------------------------------------------------------------------------------------
    def fixed_injection(self) -> dict[str, float]:
        """Net fixed injection per node (MW): fixed injections and offer and bid minimums, less load. Three-part
        minimums are not fixed (they ride on the commitment column)."""
        inj = {n: -node.load for n, node in self.nodes.items()}
        for node, mw in self.fixed.values():
            inj[node] += mw
        for o in self.offers.values():
            if o.three_part is None:
                inj[o.node] += o.lo
        for b in self.bids.values():
            inj[b.node] -= b.min_mw
        return inj

    # -- solving ---------------------------------------------------------------------------------------------------
    def solve(self, opts: SolveOptions | None = None, *, source: Solution | None = None) -> Solution:
        """Solve the interval (module docstring, "Solving"). With `source`, a solution of this problem or of one it
        was transformed from (`copy`), this problem is a **pricing run on that solution** (`clearing.runs`): it
        has no dispatch run of its own; its integers are fixed at the source's, the relaxation strategy is applied
        to the source's violations and flows, and one LP gives both its quantities and its prices."""
        opts = opts or SolveOptions()
        if not self.areas:
            raise ClearingError("the problem has no area")
        if source is not None:
            return self._price_on(opts, source)
        exclusive = {l for l, s in self.links.items() if s.exclusive is True and self._lossy(s)}
        disp = _Run(self, opts, opts.penalties, exclusive)
        disp.dispatch()
        circ: list[str] = []
        # checked again after each re-solve: making one link exclusive can move the waste onto another (as storage
        # in a look-ahead shows)
        for _ in range(len(self.links) + 1):
            new = [l for l in self.links if l not in exclusive and self.links[l].exclusive == "auto"
                   and self._lossy(self.links[l]) and disp.circulating(l)]
            if not new:
                break
            circ += new
            exclusive |= set(new)
            disp = _Run(self, opts, opts.penalties, exclusive)
            disp.dispatch()
        if disp.status != "Optimal":
            return Solution.failed(self, disp)
        pricing = None
        if self._needs_pricing(opts, disp):
            pricing = _Run(self, opts, opts.pricing_penalties or opts.penalties, exclusive)
            pricing.price_from(disp)
        return Solution.of(self, disp, pricing, opts, sorted(circ))

    def _price_on(self, opts: SolveOptions, source: Solution) -> Solution:
        run = getattr(source, "_run", None)
        if run is None or not source.ok:
            raise ClearingError(f"a pricing run needs a solved source; the source ended {source.status!r}")
        exclusive = {l for l in run.exclusive if l in self.links}
        pricing = _Run(self, opts, opts.pricing_penalties or opts.penalties, exclusive)
        pricing.price_from(run)
        if pricing.status != "Optimal":
            return Solution(f"pricing run: {pricing.status}", info={"passes": pricing.passes}, problem=self)
        s = Solution.of(self, pricing, None, opts, [])
        s.info["priced_on_source"] = True
        return s

    def copy(self) -> Problem:
        """A copy to transform (`clearing.runs`, `clearing.fast_start`). The inputs are frozen records, so the copy
        shares them; its collections are its own, so `replace_offer`, `remove_offer` and the `add_*` methods on the
        copy leave this problem unchanged."""
        q = Problem(self.hours)
        for name in ("areas", "nodes", "offers", "bids", "fixed", "links", "rows"):
            setattr(q, name, dict(getattr(self, name)))
        q.reserves = self.reserves.copy()
        return q

    def replace_offer(self, offer: Offer) -> Offer:
        """Replace an offer by one with the same id (a transform's composite offer, a relaxed minimum), checked as
        `add_offer` checks a new one."""
        if offer.id not in self.offers:
            raise ClearingError(f"offer {offer.id!r}: not in the problem, nothing to replace")
        old = self.offers.pop(offer.id)
        try:
            return self.add_offer(offer)
        except Exception:
            self.offers[offer.id] = old
            raise

    def remove_offer(self, id: str) -> Offer:
        """Remove an offer and everything of the reserve framework that names it (its reserve offers, caps, ramp
        and energy rows)."""
        o = self.offers.pop(id, None)
        if o is None:
            raise ClearingError(f"offer {id!r}: not in the problem, nothing to remove")
        self.reserves.forget(id)
        return o

    def _lossy(self, s: LinkSpec) -> bool:
        return any(m > 0 for d in (1, -1) for _, m in s.pieces(d))

    def _needs_pricing(self, opts: SolveOptions, disp: _Run) -> bool:
        if opts.relaxation is not None:
            return True
        if opts.pricing_penalties is not None and opts.pricing_penalties != opts.penalties:
            return True
        if opts.apply_eligibility and (
                any(s.sets_price != "yes" for o in self.offers.values() for s in o.pieces()) or
                any(s.sets_price != "yes" for b in self.bids.values() for s in b.curve.segments(b.min_mw, b.hi))):
            return True
        return False


# ---- one run: build, cut, solve ------------------------------------------------------------------------------------
@dataclass
class _Col:
    name: str
    kind: str          # seg | bidseg | u | y | link | dir | slack | short | surplus | res | rviol | rbeyond
    owner: str
    a: float           # $/MWh (rates) or $ (start-up part, already in `fixed_cost`)
    b: float           # $/MWh per MW (sloped pieces, cost terms)
    lb: float
    ub: float
    entries: list
    integer: bool = False
    elig: str = "yes"
    scale: float = 1.0  # objective multiplier: hours for rates, 1 for $ amounts
    extra: float = 0.0  # $ added on top of a·scale per unit (start-up)


class _Run:
    def __init__(self, p: Problem, opts: SolveOptions, table: PenaltyTable | None, exclusive: set[str]):
        self.p, self.opts, self.table, self.exclusive = p, opts, table, exclusive
        self.cols: list[_Col] = []
        self.rows: dict[str, list[float]] = {}  # name -> [lb, ub]
        self.row_meta: dict[str, tuple] = {}
        self.slack_of: dict[str, list[int]] = {}  # row id -> slack column indices (incl. shared ones)
        self.band_min: dict[str, dict[str, float]] = {}  # row id -> {"up" | "lo": the lowest $/MW of that side's penalty}
        self.status = "Not solved"
        self.relaxed: dict[str, str] = {}
        self.fixed_int: dict[str, float] = {}
        self.adjust: dict[str, tuple] = {}
        self.slack_cap: dict[str, float] = {}
        self.cuts: list[np.ndarray] | None = None
        self.x_base = self.duals = self.rc = None
        self.lp_objective = math.nan
        self.mip_objective: float | None = None
        self.passes: list[str] = []
        self.held = False
        self.info_bounded: dict[tuple[str, str], str] = {}
        self.release: set[str] = set()        # exclusive links whose binaries are continuous in the fixed LP (step 2)
        self.raised: list[str] = []           # balance rows priced at their incremental price (step 4)
        self.raise_failed: list[str] = []     # balance rows at a tie that could not take one more MW
        self.x_inc: np.ndarray | None = None  # the incremental LP's base-column values, when one was solved
        self.lifted: list[tuple[str, str]] = []  # relaxed instances priced with their range lifted
        self.uncapped: set[str] = set()       # relaxed rows whose kept range is lifted to price them
        self.lift_other: set[tuple[str, str]] = set()  # the same for relaxed balances and requirements
        self.room: dict[tuple[str, str, str], list[tuple[int, float]]] = {}  # (kind, id, side) -> [(column, cap)]

    # -- build -----------------------------------------------------------------------------------------------------
    def _col(self, c: _Col) -> int:
        self.cols.append(c)
        return len(self.cols) - 1

    def _row(self, name: str, lb: float, ub: float, meta: tuple = ()) -> str:
        self.rows[name] = [lb, ub]
        self.row_meta[name] = meta
        return name

    def build(self) -> None:
        p, h = self.p, self.p.hours
        self.room = {}
        fixed = p.fixed_injection()
        self.seg_of: dict[str, list[int]] = {}   # offer -> its curve columns
        self.u_of: dict[str, int] = {}           # three-part offer -> its commitment column
        self.bid_of: dict[str, list[int]] = {}   # bid -> its curve columns
        self.res_cols: dict = {}
        self.req_viol: dict = {}
        self.req_beyond: dict = {}
        # balance rows
        rhs = {a: s.offset for a, s in p.areas.items()}
        for n, node in p.nodes.items():
            rhs[node.area] -= (1.0 - node.loss) * fixed[n]
        for a, s in p.areas.items():
            self._row(f"bal:{a}", rhs[a], rhs[a], ("balance", a))
            if s.price_cap is not None:
                self._col(_Col(f"short:{a}", "short", a, s.price_cap, 0.0, 0.0, math.inf, [(f"bal:{a}", 1.0)],
                               scale=h))
            if s.price_floor is not None:
                self._col(_Col(f"surplus:{a}", "surplus", a, -s.price_floor, 0.0, 0.0, math.inf,
                               [(f"bal:{a}", -1.0)], scale=h))
        # which nodes need an injection column
        used = {o.node for o in p.offers.values()} | {b.node for b in p.bids.values()}
        used |= {at for l in p.links.values() for at in (l.at_a, l.at_b) if at is not None}
        row_nodes: dict[str, list[tuple[str, float]]] = {}
        for r in p.rows.values():
            for n, v in r.nodes.items():
                if v != 0.0:
                    row_nodes.setdefault(n, []).append((f"row:{r.id}", float(v)))
        self.y: dict[str, int] = {}
        order = {n: i for i, n in enumerate(p.nodes)}
        for n in sorted(used, key=order.__getitem__):
            node = p.nodes[n]
            self._row(f"def:{n}", 0.0, 0.0, ("node", n))
            ent = [(f"def:{n}", -1.0), (f"bal:{node.area}", 1.0 - node.loss)] + row_nodes.get(n, [])
            self.y[n] = self._col(_Col(f"y:{n}", "y", n, 0.0, 0.0, -math.inf, math.inf, ent))
        # offers
        for o in p.offers.values():
            d = f"def:{o.node}"
            segs = o.pieces()
            tp = o.three_part
            if tp is not None and tp.status == "off":
                continue
            sj = [self._col(_Col(f"seg:{o.id}:{k}", "seg", o.id, s.price, s.slope, 0.0, s.width, [(d, 1.0)],
                                 elig=s.sets_price, scale=h)) for k, s in enumerate(segs)]
            self.seg_of[o.id] = sj
            if tp is not None:
                min_cost = tp.min_energy if tp.min_energy is not None else (
                    o.curve.cost(0.0, tp.min_mw) if o.curve is not None and tp.min_mw > 0 else 0.0)
                rate = tp.no_load + min_cost
                start = 0.0 if tp.initially_on else tp.startup
                free = tp.status == "free" and o.id not in self.fixed_int
                if tp.status == "relaxed":  # integer relaxation: continuous on [0, 1], whatever another run fixed
                    lb, ub = 0.0, 1.0
                else:
                    lb = self.fixed_int.get(o.id, 1.0 if tp.status == "on" else 0.0)
                    ub = self.fixed_int.get(o.id, 1.0)
                u = self._col(_Col(f"u:{o.id}", "u", o.id, rate, 0.0, lb, ub, [(d, tp.min_mw)], integer=free,
                                   scale=h, extra=start))
                self.u_of[o.id] = u
                width = o.hi - o.lo
                cap = self._row(f"cap:{o.id}", -math.inf, 0.0, ("cap", o.id))
                for j in sj:
                    self.cols[j].entries.append((cap, 1.0))
                self.cols[u].entries.append((cap, -width))
        for b in p.bids.values():
            d = f"def:{b.node}"
            self.bid_of[b.id] = [
                self._col(_Col(f"bid:{b.id}:{k}", "bidseg", b.id, -s.price, -s.slope, 0.0, s.width, [(d, -1.0)],
                               elig=s.sets_price, scale=h)) for k, s in enumerate(b.curve.segments(b.min_mw, b.hi))]
        # links
        link_cols: dict[str, list[tuple[int, float]]] = {}
        for l in p.links.values():
            lo, hi = l.flow_bounds()
            lr = self._row(f"link:{l.id}", lo, hi, ("link", l.id))
            link_cols[l.id] = []
            for d, (src, dst, at_s, at_d, cost) in ((1, (l.a, l.b, l.at_a, l.at_b, l.cost_ab)),
                                                    (-1, (l.b, l.a, l.at_b, l.at_a, l.cost_ba))):
                pcs = l.pieces(d)
                for k, (w, m) in enumerate(pcs):
                    # the last piece is left unbounded: the link row holds the limit, so its dual (not a column
                    # bound's reduced cost) is the link's shadow price
                    w = math.inf if k == len(pcs) - 1 else w
                    send = -(1.0 + m) if l.loss_at == "sending" else -1.0
                    recv = 1.0 if l.loss_at == "sending" else (1.0 - m)
                    ent = [(f"def:{at_s}" if at_s else f"bal:{src}", send),
                           (f"def:{at_d}" if at_d else f"bal:{dst}", recv), (lr, float(d))]
                    j = self._col(_Col(f"link:{l.id}:{'ab' if d > 0 else 'ba'}:{k}", "link", l.id, cost, 0.0, 0.0,
                                       w, ent, scale=h))
                    link_cols[l.id].append((j, float(d)))
            if l.id in self.exclusive:
                self._incremental(l, link_cols[l.id])
        self.link_cols = link_cols
        # rows
        for r in p.rows.values():
            name = f"row:{r.id}"
            base = r.f0 + sum(v * fixed[n] for n, v in r.nodes.items())
            for oid, c in r.capacity.items():
                o = p.offers.get(oid)
                if o is None or c == 0.0:
                    continue
                if o.three_part is None:
                    base += c * o.hi
                elif oid in self.u_of:  # an offer that is off has no commitment column and counts nothing
                    self.cols[self.u_of[oid]].entries.append((name, float(c) * o.hi))
            up, lo = r.upper, r.lower
            if r.id in self.adjust:
                up, lo = self.adjust[r.id]
            self._row(name, -math.inf if lo is None else lo - base, math.inf if up is None else up - base,
                      (r.kind, r.id))
            for lid, v in r.links.items():
                for j, d in link_cols[lid]:
                    if v != 0.0:
                        self.cols[j].entries.append((name, float(v) * d))
        p.reserves.build(self)
        self._slacks()

    def _binary(self, name: str, owner: str) -> int:
        if owner in self.release:  # a link at a tie: continuous in the fixed LP (module docstring, step 2)
            return self._col(_Col(name, "dir", owner, 0.0, 0.0, 0.0, 1.0, []))
        v = self.fixed_int.get(name)
        return self._col(_Col(name, "dir", owner, 0.0, 0.0, 0.0 if v is None else v, 1.0 if v is None else v, [],
                              integer=v is None))

    def _incremental(self, l: LinkSpec, cols: list[tuple[int, float]]) -> None:
        """A lossy link as a MIP that cannot waste energy: a direction binary z (flow a→b only when z = 1, b→a only
        when z = 0) and, per direction, the incremental formulation of the loss curve: piece k+1 carries flow only
        once piece k is full (binary δ_k)."""
        z = self._binary(f"dir:{l.id}", l.id)
        for d, lim in ((1, l.limit_ab), (-1, l.limit_ba)):
            js = [j for j, dd in cols if dd == d]
            if not js:
                continue
            tag = "ab" if d > 0 else "ba"
            r = self._row(f"dir:{l.id}:{tag}", -math.inf, 0.0 if d > 0 else lim)
            self.cols[js[0]].entries.append((r, 1.0))
            self.cols[z].entries.append((r, -lim if d > 0 else lim))
            widths = [w for w, _ in l.pieces(d)]
            for k in range(len(js) - 1):
                dk = self._binary(f"dir:{l.id}:{tag}:{k}", l.id)
                full = self._row(f"ord:{l.id}:{tag}:{k}:full", 0.0, math.inf)
                nxt = self._row(f"ord:{l.id}:{tag}:{k}:next", -math.inf, 0.0)
                self.cols[js[k]].entries.append((full, 1.0))
                self.cols[dk].entries += [(full, -widths[k]), (nxt, -lim)]
                self.cols[js[k + 1]].entries.append((nxt, 1.0))

    def _penalty(self, r: Row) -> PenaltyClass | None:
        if r.hard:
            return None
        try:
            pid = r.penalty if r.penalty is not None else (self.table.lookup(r.cls, r.kv) if self.table else None)
        except ConstraintError as e:
            raise ConstraintError(f"row {r.id!r}: {e}") from None
        if pid is None:
            return None
        pc = self.opts.classes.get(pid)
        if pc is None:
            raise ConstraintError(f"row {r.id!r}: penalty class {pid!r} is not among SolveOptions.classes")
        return pc

    def _slacks(self) -> None:
        p, h = self.p, self.p.hours
        groups: dict[tuple, list[Row]] = {}
        for r in p.rows.values():
            pc = self._penalty(r)
            if pc is None:
                continue
            key = (pc.id, r.facility) if pc.collective and r.facility is not None else (pc.id, "#" + r.id)
            groups.setdefault(key, []).append(r)
        for (pid, _), rows in groups.items():
            pc = self.opts.classes[pid]
            caps = [self.slack_cap[r.id] for r in rows if r.id in self.slack_cap]
            # a facility one of whose rows a bounded_slack pricing run prices at the parameter keeps its slack whole
            cap = max(caps) if caps and not any(r.id in self.uncapped for r in rows) else None
            # an external price is per row (per facility first, for a collective group), else the class-wide value
            fac = rows[0].facility
            named = [rows[0].id] if fac is None else ([fac, *(r.id for r in rows)] if pc.collective else [rows[0].id, fac])
            for side, sign in (("up", -1.0), ("lo", 1.0)):
                rs = [r for r in rows if (r.upper if side == "up" else r.lower) is not None]
                if not rs:
                    continue
                # each side's bands are a share of its own limit (MISO's RDT: 3,000 MW one way, 2,500 the other)
                limit = min(r.side_limit("upper" if side == "up" else "lower") for r in rs)
                steps = bands(pc, limit, self.opts.external, rows=named)
                for r in rs:  # each side's own first price: a 0 MW side's is its top band
                    self.band_min.setdefault(r.id, {})[side] = min(pr for _, pr in steps)
                left = cap
                capped = []
                for k, (w, price) in enumerate(steps):
                    ub = w if left is None else min(w, left)
                    if left is not None:
                        left -= ub
                    if ub <= 0 and left is not None:
                        break
                    ent = [(f"row:{r.id}", sign) for r in rs]
                    j = self._col(_Col(f"slack:{side}:{pid}:{rs[0].facility or rs[0].id}:{k}", "slack",
                                       ",".join(r.id for r in rs), price, 0.0, 0.0, ub, ent, scale=h))
                    capped.append((j, ub))
                    for r in rs:
                        self.slack_of.setdefault(r.id, []).append(j)
                if cap is not None:  # a bounded_slack run's room on this side (Solution.info["bounded_full"])
                    for r in rs:
                        self.room[(r.kind, r.id, side)] = capped

    # -- LP assembly -----------------------------------------------------------------------------------------------
    def _sloped(self, j: int) -> bool:
        c = self.cols[j]
        return c.b > SLOPE_TOL and 0 < c.ub < math.inf

    def _lp(self, cuts: list[np.ndarray | None], fix: dict[int, tuple[float, float]] | None = None,
            integers: bool = True):
        names = list(self.rows)
        rix = {r: i for i, r in enumerate(names)}
        cost, lb, ub, owner, integ = [], [], [], [], []
        for j, c in enumerate(self.cols):
            cut = cuts[j]
            if cut is not None:
                w = np.diff(cut)
                mids = 0.5 * (cut[1:] + cut[:-1])
                cost.extend((c.a + c.b * mids) * c.scale)
                ub.extend(w)
                lb.extend([0.0] * len(w))
                owner.extend([j] * len(w))
                integ.extend([0] * len(w))
            else:
                cost.append(c.a * c.scale + c.extra)
                lb.append(c.lb)
                ub.append(c.ub)
                owner.append(j)
                integ.append(1 if (c.integer and integers) else 0)
        owner = np.asarray(owner)
        lb, ub = np.asarray(lb, float), np.asarray(ub, float)
        if fix:
            for k, (a, b) in fix.items():
                lb[k], ub[k] = a, b
        per = [[(rix[r], v) for r, v in c.entries if r in rix] for c in self.cols]
        lens = np.array([len(per[j]) for j in owner], dtype=np.int64)
        starts = np.concatenate([[0], np.cumsum(lens)])
        idx = np.fromiter((r for j in owner for r, _ in per[j]), dtype=np.int32, count=int(starts[-1]))
        val = np.fromiter((v for j in owner for _, v in per[j]), dtype=float, count=int(starts[-1]))
        A = sp.csc_matrix((val, idx, starts), shape=(len(names), len(owner)))
        A.sum_duplicates()
        rl = np.array([self.rows[r][0] for r in names], float)
        ru = np.array([self.rows[r][1] for r in names], float)
        return dict(A=A, cost=np.asarray(cost, float), lb=lb, ub=ub, rl=rl, ru=ru), owner, np.asarray(integ), names

    def _solve(self, d, integ, names, start=None):
        import highspy
        from chatlmp.engine.opf import highs_instance, run_highs

        h = highs_instance(d)
        h.setOptionValue("time_limit", float(self.opts.time_limit))
        if not self.opts.presolve:
            h.setOptionValue("presolve", "off")
        mip = bool(integ.any())
        if mip:
            k = np.flatnonzero(integ).astype(np.int32)
            h.changeColsIntegrality(len(k), k, np.full(len(k), highspy.HighsVarType.kInteger))
            h.setOptionValue("mip_rel_gap", float(self.opts.mip_rel_gap))
            h.setOptionValue("mip_abs_gap", 1e-7)
        if start is not None and self.opts.warm:
            sol = highspy.HighsSolution()
            sol.col_value = list(start)
            sol.value_valid = True
            h.setSolution(sol)
        x, y, status, obj = run_highs(h)
        rc = np.asarray(h.getSolution().col_dual) if not mip else np.zeros(len(x))
        return status, x, y, rc, obj, mip

    def _pass(self, cuts, fix=None, integers=True, label="", hint=None):
        d, owner, integ, names = self._lp(cuts, fix, integers)
        st, x, y, rc, obj, mip = self._solve(d, integ, names, None if hint is None else _pour(hint, owner, d))
        self.passes.append(label + (" (MIP)" if mip else ""))
        return st, x, y, rc, obj, owner, names, d, mip

    # -- the cutter ------------------------------------------------------------------------------------------------
    def _seg(self, j: int) -> Segment:
        c = self.cols[j]
        return Segment(c.ub, c.a, c.b)

    def _coarse_cuts(self) -> list:
        return [self._coarse_cut(j) for j in range(len(self.cols))]

    def _value(self, x_sub, rc, owner, cost_sub) -> tuple[np.ndarray, np.ndarray]:
        """Per base column: its MW (sum of sub-steps) and its marginal value in $/MWh (cost − reduced cost of its
        first sub-step, over hours)."""
        n = len(self.cols)
        xb = np.bincount(owner, weights=x_sub, minlength=n)
        cols, first = np.unique(owner, return_index=True)
        val = np.zeros(n)
        scale = np.array([self.cols[j].scale for j in cols])
        val[cols] = (cost_sub[first] - rc[first]) / np.where(scale > 0, scale, 1.0)
        return xb, val

    def _refine(self, xb, val, wide: bool) -> list:
        cu = self.opts.cutter
        out = []
        for j, c in enumerate(self.cols):
            if not self._sloped(j):
                out.append(None)
                continue
            s = self._seg(j)
            w, dp = cu.window, cu.step
            if TOL < xb[j] < c.ub - TOL:
                v = c.a + c.b * xb[j]
                if wide and cu.coarse_step(s) > cu.window / 1.5:
                    w, dp = 1.5 * cu.coarse_step(s), cu.coarse_dp
            else:
                v = val[j]
            out.append(clean_cuts(cu.fine(s, v - w, v + w, dp), c.ub))
        return out

    def _cut_error(self, j: int, cut: np.ndarray, x: float) -> float:
        """How far the price the LP gives piece j at its MW `x` can be from its curve's (a + b·x): the distance from x
        to the middle of the sub-step holding it, in $/MWh (at a cut point, the wider of the two sub-steps' halves)."""
        b = abs(self.cols[j].b)
        k = min(max(int(np.searchsorted(cut, x)), 1), len(cut) - 1)  # cut[k-1] < x <= cut[k]
        if abs(cut[k] - x) <= 1e-9 and k + 1 < len(cut):
            pair = (k, k + 1)
        elif abs(cut[k - 1] - x) <= 1e-9 and k >= 2:
            pair = (k - 1, k)
        else:
            return b * abs(0.5 * (cut[k - 1] + cut[k]) - x)
        return max(b * 0.5 * (cut[i] - cut[i - 1]) for i in pair)

    def _center(self, j: int, cut: np.ndarray, x: float) -> np.ndarray:
        """`cut` with a sub-step a tenth of the cutter's step wide (in $/MWh) centred on `x`, so the piece's price there
        is its curve's at x exactly (the polish, step 1)."""
        c = self.cols[j]
        h = max(MIN_CUT_MW, self.opts.cutter.step / (20.0 * abs(c.b)))
        h = min(h, x, c.ub - x)
        if h <= 0:
            return cut
        return clean_cuts(np.unique(np.concatenate([cut[cut < x - h], [x - h, x + h], cut[cut > x + h]])), c.ub)

    def _fine_at(self, cuts: list, xb: np.ndarray) -> bool:
        """Whether every partly loaded sloped piece sits in sub-steps no wider than the cutter's step (a pricing run on
        the dispatch run's cuts then needs no re-cut)."""
        step = self.opts.cutter.step * (1 + 1e-6) + 1e-12
        for j, cut in enumerate(cuts):
            c = self.cols[j]
            if cut is None or not self._sloped(j) or not TOL < xb[j] < c.ub - TOL:
                continue
            k = min(max(int(np.searchsorted(cut, xb[j])), 1), len(cut) - 1)
            around = [k] + ([k + 1] if k + 1 < len(cut) and abs(cut[k] - xb[j]) <= 1e-9 else [])
            if any(abs(c.b) * (cut[i] - cut[i - 1]) > step for i in around):
                return False
        return True

    def _cut_passes(self, res, cuts, label: str, fix_of=None, integers: bool = True):
        """The cutter's passes after a solved first pass `res` (module docstring, "Solving" step 1): a middle pass when
        a partly loaded piece's coarse step is wider than `window / 1.5`, the fine pass (every sloped piece re-cut
        around its own marginal value in this run), then the polish. `fix_of(cuts)` gives a pass's held sub-steps.
        Returns the last pass and its cuts."""
        cu = self.opts.cutter
        if res[0] != "Optimal" or not cu.two_pass or all(c is None for c in cuts):
            return res, cuts

        def fix(c):
            return fix_of(c) if fix_of is not None else None

        xb, val = self._value(res[1], res[3], res[5], res[7]["cost"])
        steep = any(self._sloped(j) and TOL < xb[j] < self.cols[j].ub - TOL and
                    cu.coarse_step(self._seg(j)) > cu.window / 1.5 for j in range(len(self.cols)))
        if steep:
            cuts = self._refine(xb, val, True)
            res = self._pass(cuts, fix(cuts), integers, label=f"{label}: middle", hint=xb)
            if res[0] != "Optimal":
                return res, cuts
            xb, val = self._value(res[1], res[3], res[5], res[7]["cost"])
        cuts = self._refine(xb, val, False)
        res = self._pass(cuts, fix(cuts), integers, label=f"{label}: fine", hint=xb)
        return self._polish(res, cuts, label, fix_of, integers)

    def _polish(self, res, cuts, label: str, fix_of=None, integers: bool = True):
        """Step 1's polish: with a binding row, a price derived through it multiplies the marginal pieces' cut error,
        so each partly loaded sloped piece whose price can be more than a hundredth of a step off its curve gets a
        narrow sub-step centred on its MW (its price there is then its curve's exactly) and the LP is solved again,
        until every such piece is within that hundredth (at most `POLISH` passes). Where the binding rows pin the
        marginal MW, one pass makes every price exact."""
        cu = self.opts.cutter
        if res[0] != "Optimal" or not cu.two_pass or all(c is None for c in cuts):
            return res, cuts
        if not any(n.startswith("row:") and abs(v) > 1e-9 for n, v in zip(res[6], res[2])):
            return res, cuts
        tol = cu.step / 100.0
        for _ in range(POLISH):
            xb = np.bincount(res[5], weights=res[1], minlength=len(self.cols))
            off = [j for j, cut in enumerate(cuts) if cut is not None and self._sloped(j)
                   and TOL < xb[j] < self.cols[j].ub - TOL and self._cut_error(j, cut, float(xb[j])) > tol]
            if not off:
                break
            fine = list(cuts)
            for j in off:
                fine[j] = self._center(j, cuts[j], float(xb[j]))
            new = self._pass(fine, fix_of(fine) if fix_of is not None else None, integers, label=f"{label}: polish",
                             hint=xb)
            if new[0] != "Optimal":
                break
            res, cuts = new, fine
        return res, cuts

    def _ties(self, res) -> list[str]:
        """The balance rows at an exact tie in the LP `res` (module docstring, step 4): areas with offers or bids none
        of whose supply, demand, shortage, surplus or link columns is free, that is strictly inside its piece and able
        to move both ways in this LP (a link counts only while its own row is inside its limits). A sloped piece cut
        into sub-steps is free wherever it sits along its curve, a cut point included (its price is its curve's
        there); a piece held in the pricing run (a lamination) is not."""
        x, owner, names, d = np.asarray(res[1], float), res[5], res[6], res[7]
        n = len(self.cols)
        xb = np.bincount(owner, weights=x, minlength=n)
        up = np.bincount(owner, weights=(x < d["ub"] - TOL).astype(float), minlength=n) > 0
        down = np.bincount(owner, weights=(x > d["lb"] + TOL).astype(float), minlength=n) > 0
        ub = np.array([c.ub for c in self.cols], float)
        inside = up & down & (xb > TOL) & (xb < ub - TOL)
        bal_of: dict[str, str] = {}
        for c in self.cols:
            if c.kind == "y":
                dr = next((r for r, _ in c.entries if r.startswith("def:")), None)
                br = next((r for r, _ in c.entries if r.startswith("bal:")), None)
                if dr is not None and br is not None:
                    bal_of[dr] = br
        act = rix = None
        has: set[str] = set()
        free: set[str] = set()
        for j, c in enumerate(self.cols):
            if c.kind not in ("seg", "bidseg", "short", "surplus", "link"):
                continue
            areas = {a for a in (bal_of.get(r, r) for r, _ in c.entries if r.startswith(("def:", "bal:")))
                     if a.startswith("bal:")}
            if c.kind in ("seg", "bidseg"):
                has |= areas
            if not inside[j]:
                continue
            if c.kind == "link":
                if act is None:
                    act, rix = d["A"] @ x, {r: i for i, r in enumerate(names)}
                i = rix[next(r for r, _ in c.entries if r.startswith("link:"))]
                if not d["rl"][i] + TOL < act[i] < d["ru"][i] - TOL:
                    continue
            free |= areas
        return sorted(has - free)

    def _shifted(self, cuts, fix, shift: dict[str, float], label: str, hint):
        """The LP with each balance row in `shift` moved by its MW (+: one more MW of demand)."""
        saved = {r: list(self.rows[r]) for r in shift}
        for r, mw in shift.items():
            lo, hi = self.rows[r]
            self.rows[r] = [lo + mw, hi + mw]
        try:
            return self._pass(cuts, fix, False, label=label, hint=hint)
        finally:
            self.rows.update(saved)

    def _shortage(self, res) -> dict[str, float]:
        """MW on each area's shortage column in the LP `res`, by balance row."""
        xb = np.bincount(res[5], weights=res[1], minlength=len(self.cols))
        out: dict[str, float] = {}
        for j, c in enumerate(self.cols):
            if c.kind == "short":
                r = next(n for n, _ in c.entries if n.startswith("bal:"))
                out[r] = out.get(r, 0.0) + float(xb[j])
        return out

    def _tie_duals(self, res, cuts, fix, label: str) -> dict:
        """The duals of the LP `res` with each exact tie priced (module docstring, step 4): the LP solved once more with
        the tied areas' demand raised by `HOLD_EPS`. An area whose next MW only its shortage column (or nothing) can
        take is priced at the last MW served instead: its demand lowered by `HOLD_EPS` in that LP. When neither
        solves, the duals are `res`'s own. Returns {"y", "rc", "raised", "failed", "x_inc" (by column name)}."""
        out = {"y": res[2], "rc": res[3], "raised": [], "failed": [], "x_inc": None}
        ties = self._ties(res) if res[0] == "Optimal" else []
        if not ties:
            return out
        xb = np.bincount(res[5], weights=res[1], minlength=len(self.cols))
        base = self._shortage(res)
        up = self._shifted(cuts, fix, {r: HOLD_EPS for r in ties}, f"{label}: incremental", xb)
        if up[0] == "Optimal":
            got = self._shortage(up)
            short = [r for r in ties if got.get(r, 0.0) - base.get(r, 0.0) > 0.5 * HOLD_EPS]
        else:
            short = list(ties)
        if short:
            up = self._shifted(cuts, fix, {r: (-HOLD_EPS if r in short else HOLD_EPS) for r in ties},
                               f"{label}: incremental and last MW", xb)
        if up[0] != "Optimal":
            out["failed"] = list(ties)
            return out
        names = [c.name for c in self.cols]
        x_up = np.bincount(up[5], weights=up[1], minlength=len(self.cols))
        out.update(y=up[2], rc=up[3], raised=[r for r in ties if r not in short], failed=short,
                   x_inc=dict(zip(names, x_up)))
        return out

    def _finish(self, res, cuts, fix, label: str, priced: dict | None = None) -> None:
        """Keep the run's last LP `res`: its quantities, and its duals with each exact tie priced (`_tie_duals`), or
        the duals `priced` gives, computed on another LP of the same rows (`_at_parameter`)."""
        st, x, y, rc, obj, owner, names, d, mip = res
        self.raised, self.raise_failed, self.x_inc = [], [], None
        if st == "Optimal":
            out = priced if priced is not None else self._tie_duals(res, cuts, fix, label)
            y = out["y"]
            if priced is None:
                rc = out["rc"]
            self.raised, self.raise_failed = out["raised"], out["failed"]
            self.lifted = list(out.get("lifted", ()))
            if out["x_inc"] is not None:
                # where the incremental MW went: what sets the price at the tie (lookahead `setters`)
                self.x_inc = np.array([out["x_inc"].get(c.name, 0.0) for c in self.cols])
        self._keep(st, x, y, rc, obj, owner, names, d, cuts)
        self.held = bool(self.raised)

    def _rebuild(self) -> None:
        self.cols, self.rows, self.row_meta, self.slack_of = [], {}, {}, {}
        self.build()

    # -- exclusive links at a tie (step 2) -----------------------------------------------------------------------------
    def _links_x(self) -> list[tuple[str, LinkSpec, list[tuple[int, float]]]]:
        """(key, link, its columns) of each exclusive link of the run."""
        return [(l, self.p.links[l], self.link_cols[l]) for l in sorted(self.exclusive) if l in self.link_cols]

    def _link_ties(self, xb) -> set[str]:
        """Exclusive links whose solution sits exactly at zero flow or at a loss-piece boundary."""
        out = set()
        for key, l, cols in self._links_x():
            ab = [float(xb[j]) for j, d in cols if d > 0]
            ba = [float(xb[j]) for j, d in cols if d < 0]
            f = sum(ab) - sum(ba)
            if abs(f) <= TOL:
                out.add(key)
                continue
            xs, w = (ab, l.pieces(1)) if f > 0 else (ba, l.pieces(-1))
            if any(xs[k] >= w[k][0] - TOL and xs[k + 1] <= TOL for k in range(len(xs) - 1)):
                out.add(key)
        return out

    def _released_waste(self, res) -> set[str]:
        """Released links that the LP `res` wastes energy on: they are fixed after all."""
        if not self.release or res[0] != "Optimal":
            return set()
        xb = np.bincount(res[5], weights=res[1], minlength=len(self.cols))
        return {key for key, l, cols in self._links_x() if key in self.release and _wastes(l, cols, xb)}

    # -- the runs --------------------------------------------------------------------------------------------------
    def dispatch(self) -> None:
        self.build()
        cuts0 = self._coarse_cuts()
        res = self._pass(cuts0, label="dispatch: coarse")
        cuts = cuts0
        if res[0] == "Optimal" and res[8]:
            self.mip_objective = res[4]
            xb = np.bincount(res[5], weights=res[1], minlength=len(self.cols))
            for j, c in enumerate(self.cols):
                if c.integer:
                    key = c.owner if c.kind == "u" else c.name
                    self.fixed_int[key] = float(round(xb[j]))
            self.release = self._link_ties(xb)
            for _ in range(len(self.release) + 1):
                self._rebuild()  # the integers fixed at the dispatch solution (the MIP dual convention)
                res = self._pass(cuts0, label="dispatch: fixed integers")
                res, cuts = self._cut_passes(res, cuts0, "dispatch")
                waste = self._released_waste(res)
                if not waste:
                    break
                self.release -= waste
        else:
            res, cuts = self._cut_passes(res, cuts0, "dispatch")
        if res[0] != "Optimal":
            self.status = res[0]
            return
        self._finish(res, cuts, None, "dispatch")

    def _keep(self, st, x, y, rc, obj, owner, names, d, cuts) -> None:
        self.status, self.x_sub, self.owner, self.names, self.d, self.cuts = st, x, owner, names, d, cuts
        self.x_base = np.bincount(owner, weights=x, minlength=len(self.cols))
        self.duals = dict(zip(names, np.asarray(y, float)))
        self.rc = rc
        self.lp_objective = obj

    def circulating(self, lid: str) -> bool:
        """Whether the solution wastes energy on a lossy link: flow both ways at once, or a loss piece in use while
        an earlier (less lossy) one is not full."""
        if self.x_base is None:
            return False
        return _wastes(self.p.links[lid], self.link_cols[lid], self.x_base)

    def bounded_full(self) -> list[tuple[str, str]]:
        """(kind, id) of each instance a `bounded_slack` run left `delta` MW of room whose room this run used up: its
        price is set by what the bound holds back (`Solution.info["bounded_full"]`)."""
        if self.x_base is None:
            return []
        out = set()
        for (kind, rid, _), cols in self.room.items():
            cap = sum(u for _, u in cols)
            if cap > TOL and sum(float(self.x_base[j]) for j, _ in cols) >= cap - TOL:
                out.add((kind, rid))
        return sorted(out)

    def row_flow(self, rid: str) -> float:
        """The row's flow at this run's solution, F0 and fixed injections included (MW)."""
        r = self.p.rows[rid]
        if r.capacity:
            f = r.f0
            for oid, c in r.capacity.items():
                o = self.p.offers.get(oid)
                if o is not None and (o.three_part is None or oid in self.u_of):
                    f += c * o.hi * (1.0 if o.three_part is None else float(self.x_base[self.u_of[oid]]))
            return float(f)
        fixed = self.p.fixed_injection()
        inj = dict(fixed)
        for n, j in self.y.items():
            inj[n] = inj.get(n, 0.0) + float(self.x_base[j])
        f = r.f0 + sum(v * inj.get(n, 0.0) for n, v in r.nodes.items())
        for lid, v in r.links.items():
            f += v * sum(self.x_base[j] * d for j, d in self.link_cols[lid])
        return float(f)

    def slack_mw(self, rid: str) -> float:
        return float(sum(self.x_base[j] for j in self.slack_of.get(rid, ())))

    def price_from(self, disp: _Run) -> None:
        """The pricing run on a dispatch run's solution: integers fixed, eligibility and relaxation applied. `disp` may
        be a run of another problem (`Problem.solve(source=...)`, the run chains of `clearing.runs`): columns and rows
        are matched by name, and a column that is new or changed there (a composite offer, a minimum relaxed to zero,
        an offline unit let in) is cut afresh. Every sloped column is then refined around its own marginal value in
        this run, unless the dispatch run's cut is already fine where this run's solution sits (module docstring,
        step 1)."""
        self.fixed_int = dict(disp.fixed_int)
        self.release = set(disp.release)
        if disp.p is not self.p:
            for o in self.p.offers.values():
                tp = o.three_part
                if tp is not None and tp.status == "free" and o.id not in self.fixed_int:
                    raise ClearingError(f"offer {o.id!r}: its commitment is free, but the run it is priced on did not "
                                        f"commit it; give it status on, off or relaxed")
        rel = self.opts.relaxation
        if rel is not None:
            for rid, r in self.p.rows.items():
                if not rel.applies(r) or not disp.slack_of.get(rid):
                    continue
                s = disp.slack_mw(rid)
                if _collective(disp, rid):  # a shared slack is the facility's: this row's share is its own overload
                    s = min(s, _overload(r, disp.row_flow(rid)))
                if rel.strategy == "bounded_slack":
                    # the scheduling run's relaxation kept with a small range beyond it (BPM-MO §6.6.5.4); a relaxed
                    # row whose range binds is priced at the parameter after the solve (`_at_parameter`)
                    self.slack_cap[rid] = s + rel.delta
                    if s > TOL:
                        self.relaxed[rid] = rel.strategy
                    continue
                if s <= TOL:
                    continue
                flow = disp.row_flow(rid)
                up, lo = r.upper, r.lower
                # over_relax: past the flow by `over`; raise_to_flow: a hair below it, so the row stays priced by its
                # first band (a limit exactly at the flow leaves the pricing LP degenerate there)
                def over(limit: float) -> float:  # past the flow by `over` of the flow, or of the violation
                    if rel.strategy != "over_relax":
                        return -HOLD_EPS
                    return rel.over * (abs(flow - limit) if rel.over_of == "violation" else abs(flow))
                if up is not None and flow > up + TOL:
                    up = flow + over(up)
                if lo is not None and flow < lo - TOL:
                    lo = flow - over(lo)
                self.adjust[rid] = (up, lo)
                self.relaxed[rid] = rel.strategy
        src = {c.name: k for k, c in enumerate(disp.cols)}

        def fix_of(cuts: list) -> dict:
            # a held lamination is fixed at the dispatch MW; one that was marginal leaves this LP at a tie, which the
            # incremental price reads (step 4)
            return self._holds(disp, cuts, src) if self.opts.apply_eligibility else {}

        for _ in range(len(self.release) + 1):
            self._rebuild()
            if rel is not None and rel.also:
                self._bound_other(disp, rel)
            cuts, changed = [], False
            for j, c in enumerate(self.cols):
                k = src.get(c.name)
                if c.kind == "slack":
                    cuts.append(None)
                elif k is not None and _same_shape(disp.cols[k], c):
                    cuts.append(disp.cuts[k])
                else:
                    cuts.append(self._coarse_cut(j))
                    changed |= self._sloped(j)
            by_name = {c.name: disp.x_base[j] for j, c in enumerate(disp.cols)}
            hint = np.array([by_name.get(c.name, 0.0) for c in self.cols])
            res = self._pass(cuts, fix_of(cuts), integers=False, label="pricing", hint=hint)
            if res[0] == "Optimal":
                # re-cut around this run's own marginal values: the dispatch run's fine window sits where its
                # prices were, so a pricing run that moves them prices on the coarse steps
                xb = np.bincount(res[5], weights=res[1], minlength=len(self.cols))
                if changed or not self._fine_at(cuts, xb):
                    res, cuts = self._cut_passes(res, cuts, "pricing", fix_of, integers=False)
                else:
                    res, cuts = self._polish(res, cuts, "pricing", fix_of, integers=False)
            waste = self._released_waste(res)
            if not waste:
                break
            self.release -= waste
        priced = self._at_parameter(disp, rel, res, cuts, fix_of) if rel is not None and \
            rel.strategy == "bounded_slack" else None
        self._finish(res, cuts, fix_of(cuts), "pricing", priced=priced)

    def _at_parameter(self, disp: _Run, rel: Relaxation, res, cuts: list, fix_of):
        """A row, balance or requirement the scheduling run relaxed is priced at the pricing parameter (BPM-MO
        §6.6.5.4: a relaxed constraint is priced at its penalty). When its kept range binds in the pricing LP `res` (the
        redispatch the range holds back is dearer than the parameter), the duals are those of the same LP with that
        range lifted, its quantities `res`'s: returns `_tie_duals` of that LP, or None when no relaxed range binds."""
        if res[0] != "Optimal":
            return None
        xb = np.bincount(res[5], weights=res[1], minlength=len(self.cols))
        lift_rows, lift_other = set(), set()
        for (kind, rid, _), cols in self.room.items():
            cap = sum(u for _, u in cols)
            if cap <= TOL or sum(float(xb[j]) for j, _ in cols) < cap - TOL:
                continue
            if kind in ("balance", "requirement"):
                if (kind, rid) in self.info_bounded:
                    lift_other.add((kind, rid))
            elif self.relaxed.get(rid) == "bounded_slack":
                lift_rows.add(rid)
        if not lift_rows and not lift_other:
            return None
        names = [c.name for c in self.cols]
        by_cut = {n: cuts[j] for j, n in enumerate(names)}
        self.uncapped, self.lift_other = lift_rows, lift_other
        self._rebuild()
        if rel.also:
            self._bound_other(disp, rel)
        dcuts = [None if c.kind == "slack" else by_cut.get(c.name, self._coarse_cut(j)) for j, c in enumerate(self.cols)]
        by_x = dict(zip(names, xb))
        hint = np.array([by_x.get(c.name, 0.0) for c in self.cols])
        dres = self._pass(dcuts, fix_of(dcuts), False, label="pricing: relaxed rows at the parameter", hint=hint)
        out = self._tie_duals(dres, dcuts, fix_of(dcuts), "pricing") if dres[0] == "Optimal" else None
        # back to the LP whose quantities are kept: the same build, every range as the scheduling run left it
        self.uncapped, self.lift_other = set(), set()
        self._rebuild()
        if rel.also:
            self._bound_other(disp, rel)
        if out is not None:
            out["lifted"] = sorted([*((self.p.rows[r].kind, r) for r in lift_rows), *lift_other])
        return out

    def _coarse_cut(self, j: int):
        if not self._sloped(j):
            return None
        cu, c = self.opts.cutter, self.cols[j]
        if cu.two_pass:
            return clean_cuts(cu.coarse(self._seg(j)), c.ub)
        lo_p, hi_p = cu.one_pass_range
        return clean_cuts(cu.fine(self._seg(j), lo_p, hi_p), c.ub)

    def _holds(self, disp: _Run, cuts: list, src: dict[str, int]) -> dict[int, tuple[float, float]]:
        """Sub-step bounds holding the pieces that may not set the price (laminations) at the dispatch solution:
        `"no"` held at its MW, `"up_to_schedule"` between 0 and it. A piece cut as the dispatch run cut it is held
        sub-step by sub-step; one cut afresh is held at the dispatch MW poured into its sub-steps in order."""
        fix: dict[int, tuple[float, float]] = {}
        pos = 0
        for j, c in enumerate(self.cols):
            n = 1 if cuts[j] is None else len(cuts[j]) - 1
            k = src.get(c.name)
            if c.elig != "yes" and k is not None and disp.cols[k].elig != "yes":
                v = disp.x_sub[disp.owner == k]
                if len(v) != n:
                    w = np.diff(cuts[j]) if cuts[j] is not None else np.array([c.ub])
                    v = np.clip(float(disp.x_base[k]) - np.r_[0.0, np.cumsum(w)[:-1]], 0.0, w)
                for i in range(n):
                    fix[pos + i] = (float(v[i]), float(v[i])) if c.elig == "no" else (0.0, float(v[i]))
            pos += n
        return fix

    def _bound_other(self, disp: _Run, rel: Relaxation) -> None:
        """`bounded_slack` beyond the rows (CAISO; `Relaxation.also`), as for rows: an area's shortage and surplus
        columns (`"balance"`) and a requirement's violation steps (`"requirement"`) keep the dispatch run's MW plus
        `delta`, priced at this run's prices (its areas' caps, its requirements' curves); one the dispatch run used is
        priced at that price even where its range binds (`_at_parameter` lifts it, `lift_other`)."""
        x = {c.name: float(disp.x_base[j]) for j, c in enumerate(disp.cols)}
        on = rel.also.__contains__
        bounded = self.info_bounded = {}
        if on("balance"):
            for j, c in enumerate(self.cols):
                if c.kind in ("short", "surplus"):
                    v = x.get(c.name, 0.0)
                    if v > TOL:
                        bounded[("balance", c.owner)] = rel.strategy
                    if ("balance", c.owner) in self.lift_other and v > TOL:
                        continue
                    c.ub = v + rel.delta
                    self.room[("balance", c.owner, c.kind)] = [(j, c.ub)]
        if on("requirement"):
            for rid, steps in self.req_viol.items():
                v = sum(x.get(f"rviol:{rid}:{k}", 0.0) for k in range(len(disp.req_viol.get(rid, ()))))
                if v > TOL:
                    bounded[("requirement", rid)] = rel.strategy
                if ("requirement", rid) in self.lift_other and v > TOL:
                    continue
                left, capped = v + rel.delta, []
                whole = sum(w for _, w, _ in steps)
                for j, w, _ in steps:
                    self.cols[j].ub = min(w, left)
                    left -= self.cols[j].ub
                    capped.append((j, self.cols[j].ub))
                if v + rel.delta < whole - TOL:  # a room only where the bound cuts the curve short
                    self.room[("requirement", rid, "")] = capped


def _same_shape(a: _Col, b: _Col) -> bool:
    """Whether a column can reuse another run's cut of it: the same kind, prices and width."""
    return a.kind == b.kind and abs(a.a - b.a) <= 1e-12 and abs(a.b - b.b) <= 1e-12 and (
        a.ub == b.ub or abs(a.ub - b.ub) <= 1e-9)


def _wastes(link: LinkSpec, cols, xb) -> bool:
    """Whether a solution wastes energy on a lossy link: flow both ways at once, or a loss piece in use while an
    earlier (less lossy) one is not full."""
    ab = [float(xb[j]) for j, d in cols if d > 0]
    ba = [float(xb[j]) for j, d in cols if d < 0]
    if sum(ab) > TOL and sum(ba) > TOL:
        return True
    for d, xs in ((1, ab), (-1, ba)):
        widths = [w for w, _ in link.pieces(d)]
        if any(xs[k] < widths[k] - TOL and xs[k + 1] > TOL for k in range(len(xs) - 1)):
            return True
    return False


# ---- the solution --------------------------------------------------------------------------------------------------
@dataclass
class Solution:
    """A solved interval. Quantities come from the dispatch run; prices and duals from the pricing run when there
    was one (else from the dispatch run's last LP). All prices are $/MWh; `mu`, `eta` and `link_mu` are ≥ 0 when the
    upper side of their row binds (LMP_i = λ_a·(1 − ℓ_i) − Σ SF_ki·μ_k − Σ c_gi·η_g).

    `flows` is each link's signed MW (a→b positive), the MW its limits, ramp and rows bound: with `LinkSpec.loss_at`
    `"receiving"` (the default) the MW that leave the sending end, with `"sending"` the MW that arrive at the far
    end, the sending end then putting out `flows` + `link_loss`.

    `info` says how the prices were found: `passes`; `incremental_areas`, the areas priced at an exact tie's
    incremental price, and `incremental_infeasible`, those at a tie whose next MW no offer could take (module
    docstring, "Solving" step 4); `bounded`, `bounded_full` and `bounded_at_parameter` (`constraints.Relaxation`,
    `bounded_slack`)."""

    status: str
    objective: float = math.nan            # $ per interval at the exact curve costs
    lp_objective: float = math.nan         # $ per interval of the last LP (cut curves)
    dispatch: dict[str, float] = field(default_factory=dict)   # offer -> MW
    bids: dict[str, float] = field(default_factory=dict)       # bid -> MW
    commitment: dict[str, int] = field(default_factory=dict)   # three-part offer -> 0/1
    flows: dict[str, float] = field(default_factory=dict)      # link -> signed MW its limits bound (class docstring)
    link_loss: dict[str, float] = field(default_factory=dict)  # link -> MW lost
    injection: dict[str, float] = field(default_factory=dict)  # node -> net MW
    lam: dict[str, float] = field(default_factory=dict)        # area -> $/MWh
    mu: dict[str, float] = field(default_factory=dict)         # constraint row -> $/MWh per MW
    eta: dict[str, float] = field(default_factory=dict)        # aggregate row -> $/MWh per MW
    link_mu: dict[str, float] = field(default_factory=dict)    # link -> $/MWh (≥ 0 when the a→b limit binds)
    node_price: dict[str, float] = field(default_factory=dict)  # node -> definition-row dual (nodes with columns)
    row_flow: dict[str, float] = field(default_factory=dict)   # row -> MW (dispatch run)
    violation: dict[str, float] = field(default_factory=dict)  # row -> MW of slack (dispatch run)
    penalty_priced: dict[tuple[str, str], bool] = field(default_factory=dict)  # (kind, id) -> flag
    shortage: dict[str, float] = field(default_factory=dict)   # area -> MW (+ shortage, − surplus)
    relaxed: dict[str, str] = field(default_factory=dict)      # row -> strategy
    info: dict = field(default_factory=dict)
    problem: Problem | None = None
    reserve: dict[tuple[str, str], float] = field(default_factory=dict)  # (resource, product) -> MW awarded
    sigma: dict[str, float] = field(default_factory=dict)              # requirement -> $/MW (≤ 0 for a maximum)
    procured: dict[str, float] = field(default_factory=dict)           # requirement -> MW counted toward it
    reserve_shortfall: dict[str, float] = field(default_factory=dict)  # requirement -> MW on its violation steps
    commitment_level: dict[str, float] = field(default_factory=dict)   # three-part offer -> its commitment column

    @property
    def ok(self) -> bool:
        return self.status == "Optimal"

    @classmethod
    def failed(cls, p: Problem, run: _Run) -> Solution:
        return cls(run.status, info={"passes": run.passes}, problem=p)

    @classmethod
    def of(cls, p: Problem, disp: _Run, pricing: _Run | None, opts: SolveOptions, circ: list[str]) -> Solution:
        h = p.hours
        pr = pricing if pricing is not None else disp
        if pricing is not None and pricing.status != "Optimal":
            return cls(f"pricing run: {pricing.status}", info={"passes": disp.passes + pricing.passes}, problem=p)
        xb = disp.x_base
        s = cls("Optimal", problem=p)
        s.lp_objective = disp.lp_objective
        cost = 0.0
        disp_of: dict[str, float] = {}
        bid_of: dict[str, float] = {}
        for j, c in enumerate(disp.cols):
            v = float(xb[j])
            if c.kind in ("seg", "bidseg"):
                (disp_of if c.kind == "seg" else bid_of)[c.owner] = \
                    (disp_of if c.kind == "seg" else bid_of).get(c.owner, 0.0) + v
                cost += (c.a * v + 0.5 * c.b * v * v) * c.scale
            elif c.kind != "y":
                cost += c.a * v * c.scale + c.extra * v
        for o in p.offers.values():
            tp = o.three_part
            if tp is None:
                cost += o.fixed_cost() * h
                s.dispatch[o.id] = o.lo + disp_of.get(o.id, 0.0)
            else:
                lvl = 0.0 if tp.status == "off" else float(disp.x_base[_find(disp, f"u:{o.id}")])
                s.commitment_level[o.id] = lvl
                if tp.status == "relaxed":  # a fractional commitment: running when above zero
                    s.commitment[o.id] = int(lvl > TOL)
                    s.dispatch[o.id] = lvl * tp.min_mw + disp_of.get(o.id, 0.0)
                else:
                    u = int(round(lvl))
                    s.commitment[o.id] = u
                    s.dispatch[o.id] = u * tp.min_mw + disp_of.get(o.id, 0.0)
        for b in p.bids.values():
            s.bids[b.id] = b.min_mw + bid_of.get(b.id, 0.0)
            cost -= b.curve.cost(0.0, b.min_mw) * h if b.min_mw > 0 else 0.0
        s.objective = cost
        for lid, cols in disp.link_cols.items():
            s.flows[lid] = float(sum(xb[j] * d for j, d in cols))
            s.link_loss[lid] = float(sum(xb[j] * m for (j, d), (w, m) in
                                         zip(cols, [*p.links[lid].pieces(1), *p.links[lid].pieces(-1)])))
        inj = p.fixed_injection()
        for n, j in disp.y.items():
            inj[n] += float(xb[j])
        s.injection = inj
        du = pr.duals
        for rid, r in p.rows.items():
            v = -float(du[f"row:{rid}"]) / h
            (s.mu if r.kind == "constraint" else s.eta)[rid] = v
            s.row_flow[rid] = disp.row_flow(rid)
            own = _overload(r, s.row_flow[rid])
            collective = _collective(disp, rid)  # the shared slack is the facility's: it says nothing of this row
            s.violation[rid] = min(disp.slack_mw(rid), own) if collective else disp.slack_mw(rid)
            pslack = pr.slack_mw(rid) if pr is not disp else disp.slack_mw(rid)
            if collective:
                pslack = min(pslack, _overload(r, pr.row_flow(rid)))
            sides = pr.band_min.get(rid) or {}
            floor = sides.get("up" if v > 0 else "lo") if v else None  # the side whose limit the dual prices
            # every strategy the same way (raise_to_flow too): its slack in use, or its dual at its first band; a row
            # the redispatch prices below that band is not penalty-priced
            s.penalty_priced[(r.kind, rid)] = bool(pslack > TOL or (floor is not None and abs(v) >= floor - 1e-6))
        for a in p.areas:
            s.lam[a] = float(du[f"bal:{a}"]) / h
            short = sum(xb[j] for j, c in enumerate(disp.cols) if c.kind == "short" and c.owner == a)
            surp = sum(xb[j] for j, c in enumerate(disp.cols) if c.kind == "surplus" and c.owner == a)
            s.shortage[a] = float(short - surp)
            ar = p.areas[a]
            s.penalty_priced[("balance", a)] = bool(
                abs(short) > TOL or abs(surp) > TOL or
                (ar.price_cap is not None and s.lam[a] >= ar.price_cap - TOL) or
                (ar.price_floor is not None and s.lam[a] <= ar.price_floor + TOL))
        for lid, link in p.links.items():
            s.link_mu[lid] = -float(du[f"link:{lid}"]) / h
            # a binding link's price is the difference of its ends' prices, so a penalty at either end prices it
            s.penalty_priced[("link", lid)] = bool(abs(s.link_mu[lid]) > TOL and (
                s.penalty_priced.get(("balance", link.a)) or s.penalty_priced.get(("balance", link.b))))
        for n in disp.y:
            s.node_price[n] = float(du[f"def:{n}"]) / h
        s.relaxed = dict(pr.relaxed)
        p.reserves.collect(s, disp, pr)
        s.info = {"passes": disp.passes + (pricing.passes if pricing is not None else []),
                  "lp_columns": int(len(disp.x_sub)), "mip_objective": disp.mip_objective,
                  "exclusive_links": sorted(disp.exclusive), "circulation_resolved": circ,
                  "pricing_run": pricing is not None, "incremental_pricing": bool(pricing and pricing.held),
                  "incremental_areas": [n.partition(":")[2] for n in pr.raised],
                  "incremental_infeasible": [n.partition(":")[2] for n in pr.raise_failed]}
        if pricing is not None:
            s.info["pricing_lp_objective"] = pricing.lp_objective
        if pr.info_bounded:
            s.info["bounded"] = dict(pr.info_bounded)
        full = pr.bounded_full()
        if full:
            s.info["bounded_full"] = full
        if pr.lifted:
            s.info["bounded_at_parameter"] = list(pr.lifted)
        s._run = disp  # what a pricing run on this solution reads (Problem.solve(source=...))
        return s

    def lmp(self, node: str) -> float:
        """LMP_i = λ_a(1 − ℓ_i) − Σ_k SF_ki μ_k − Σ_g c_gi η_g, from the duals (prices.assemble splits it)."""
        p = self.problem
        nd = p.nodes[node]
        v = self.lam[nd.area] * (1.0 - nd.loss)
        for rid, r in p.rows.items():
            c = r.nodes.get(node)
            if c:
                v -= c * (self.mu.get(rid, 0.0) if r.kind == "constraint" else self.eta.get(rid, 0.0))
        return v

    def mcp(self, product: str, at: str) -> float:
        """A reserve product's clearing price ($/MW per hour) at a node, or at a resource's node (clearing.reserves):
        Σ σ of the requirements whose product set and node set contain it, less δ·dir·SF·μ of the scenario rows."""
        return float(sum(self.mcp_terms(product, at).values()))

    def mcp_terms(self, product: str, at: str) -> dict[tuple[str, str], float]:
        """The parts of `mcp`: {("requirement", id): σ, ("constraint", scenario row): −δ·dir·SF·μ}."""
        p = self.problem
        node = at if at in p.nodes else p.reserves.node_of(p, at) if (at in p.offers or at in p.bids) else at
        return p.reserves.mcp_terms(self, product, node)

    def duals(self):
        """The duals as `model.Dual` records (balance, constraint, aggregate, link, requirement), each with its
        flag."""
        from ..model.records import Dual

        out = [Dual(a, "balance", v, self.penalty_priced[("balance", a)]) for a, v in self.lam.items()]
        out += [Dual(r, "constraint", v, self.penalty_priced[("constraint", r)]) for r, v in self.mu.items()]
        out += [Dual(r, "aggregate", v, self.penalty_priced[("aggregate", r)], in_lmp=not self.problem.rows[r].capacity)
                for r, v in self.eta.items()]
        out += [Dual(l, "link", v, self.penalty_priced[("link", l)]) for l, v in self.link_mu.items()]
        out += [Dual(r, "requirement", v, self.penalty_priced[("requirement", r)]) for r, v in self.sigma.items()]
        return tuple(out)


def _pour(xb: np.ndarray, owner: np.ndarray, d: dict) -> np.ndarray:
    """A start for an LP from the base columns' values of an earlier pass: each value poured into its column's
    sub-steps in order (cheapest first), a warm start for the fine pass. Feasible when only the
    cuts changed; HiGHS repairs it otherwise."""
    lb, ub = d["lb"], d["ub"]
    n = len(owner)
    inf = ~np.isfinite(ub) | ~np.isfinite(lb)
    ubf = np.where(inf, 0.0, ub)
    first = np.r_[0, np.flatnonzero(np.diff(owner)) + 1]
    csum = np.cumsum(ubf)
    before = csum - ubf - np.repeat(csum[first] - ubf[first], np.diff(np.r_[first, n]))
    xv = np.clip(xb[owner] - before, 0.0, ubf)
    xv[inf] = xb[owner[inf]]
    return np.clip(xv, lb, ub)


def _find(run: _Run, name: str) -> int:
    for j, c in enumerate(run.cols):
        if c.name == name:
            return j
    raise KeyError(name)


# ---- from the data model -------------------------------------------------------------------------------------------
def _value_at(table, interval_end, base, resolve):
    """The value of a key field at one interval: `resolve(text, interval_end)` when given (references, v2), else the
    parameter table's row for the interval's operating day."""
    if resolve is not None:
        return lambda k: resolve(k, interval_end)
    return lambda k: table.at_interval(k, interval_end, base).value


def links_from_market(market, table, interval_end, base, *, prior: Mapping[str, float] | None = None,
                      minutes: float = 0.0, attach: Mapping[str, tuple[str | None, str | None]] | None = None,
                      resolve=None) -> tuple[list[LinkSpec], list[Row]]:
    """The market's links at one interval, their dated limits resolved from the parameter table, and one NISL row per
    NISL key. A link's `ramp` keys resolve to (rates[, turnaround]) and need its `prior` flow; `attach` gives the
    nodes a link joins at. Returns (links, NISL rows).

    v2: `resolve(text, interval_end)` resolves the key fields instead of the table (a `model.refs.Resolver` bound to
    the interval's day, for `series:` or `builder:` limits); a link's `turnaround` key, when set, gives its turn-around
    factor (else the ramp's second key, as in v1)."""
    prior = prior or {}
    attach = attach or {}
    links, nisl = [], {}
    val = _value_at(table, interval_end, base, resolve)
    for l in market.links:
        ramp = None
        if l.ramp:
            vals = [val(k) for k in l.ramp]
            rates = vals[0] if isinstance(vals[0], (int, float)) else tuple(tuple(map(float, s)) for s in vals[0])
            turn = float(val(l.turnaround)) if l.turnaround else float(vals[1]) if len(vals) > 1 else 1.0
            ramp = LinkRamp(float(prior.get(l.id, 0.0)), minutes, rates, turn)
        at_a, at_b = attach.get(l.id, (None, None))
        links.append(LinkSpec(l.id, l.kind, l.a, l.b, float(val(l.limit_ab)), float(val(l.limit_ba)), loss=l.loss,
                              at_a=at_a, at_b=at_b, ramp=ramp))
        if l.nisl:
            nisl.setdefault(l.nisl, []).append(l.id)
    rows = []
    for key, ids in nisl.items():
        lim = float(val(key))
        rows.append(nisl_row(f"nisl:{key}", {i: 1.0 for i in ids}, sum(float(prior.get(i, 0.0)) for i in ids), lim))
    return links, rows


def injection_rows_from_market(market, table, interval_end, base, *,
                               members: Mapping[str, Iterable[str]] | None = None,
                               coefficients: Mapping[str, Mapping[str, float]] | None = None,
                               prior: Mapping[str, float] | None = None, resolve=None,
                               delta_rows: bool = True) -> list[Row]:
    """The market's aggregate-injection rows (`model.InjectionRow`; v2) as clearing rows at one interval.

    - Node coefficients: `coefficients[row id]` when given (a row's `members` data, resolved by the caller; with
      `resolve`, `members` is read through it when not given: MISO's injection coefficients), plus, for each location
      set or area the row names in `sets`, its coefficient on every node of `members[set id]`.
    - Link coefficients are the row's `links`.
    - Limits: `limit` bounds Σ c·x from above and `reverse_limit` bounds −Σ c·x, resolved from the parameter table
      (or by `resolve`, as in `links_from_market`). A `delta` row bounds the change from the previous interval: both
      limits are shifted by Σ c·`prior` link flow (IESO's NISL, as `nisl_row`). `delta_rows=False` leaves them out
      (the first hour of IESO's day-ahead, which has no previous hour: Ch.7 §4.2.1).
    - A `floor` is a lower limit, as it stands. A `kind="capacity"` row (SPP's ILC) reads its coefficients as being on
      resources: `members[set id]` and `coefficients[row id]` hold offer ids; it becomes a `Row(capacity=...)`.
    The rows are `kind="aggregate"`, named by the row's id, priced by its `penalty` class (else the run's table under
    class `kind`), their duals entering the row's `component`."""
    members = members or {}
    coefficients = coefficients or {}
    prior = prior or {}
    val = _value_at(table, interval_end, base, resolve)
    out = []
    for g in market.injection_rows:
        if g.delta and not delta_rows:
            continue
        given = coefficients.get(g.id)
        if given is None and g.members and resolve is not None:
            given = resolve(g.members, interval_end)
            if not isinstance(given, Mapping):
                raise ClearingError(f"injection row {g.id!r}: {g.members!r} did not resolve to {{id: coefficient}}")
        nodes: dict[str, float] = {n: float(c) for n, c in (given or {}).items()}
        for sid, c in g.sets.items():
            if sid not in members:
                raise ClearingError(f"injection row {g.id!r}: no members given for {sid!r} (members=)")
            for n in members[sid]:
                nodes[n] = nodes.get(n, 0.0) + float(c)
        if g.members and given is None:
            raise ClearingError(f"injection row {g.id!r}: its coefficients come from {g.members!r}; pass them as "
                                f"coefficients[{g.id!r}]")
        shift = sum(float(c) * float(prior.get(l, 0.0)) for l, c in g.links.items()) if g.delta else 0.0
        upper = shift + float(val(g.limit)) if g.limit else None
        lower = shift - float(val(g.reverse_limit)) if g.reverse_limit else None
        if g.floor:
            lower = float(val(g.floor))
        if g.kind == "capacity":
            out.append(Row(g.id, {}, None, lower=lower, kind="aggregate", cls=g.kind, penalty=g.penalty,
                           component=g.component, capacity=nodes))
            continue
        out.append(Row(g.id, nodes, upper, lower=lower, links=dict(g.links), kind="aggregate", cls=g.kind,
                       penalty=g.penalty, component=g.component))
    return out


__all__ = ["AreaSpec", "Bid", "ClearingError", "LinkRamp", "LinkSpec", "Node", "Offer", "Problem", "Solution",
           "SolveOptions", "injection_rows_from_market", "links_from_market", "nisl_row"]
