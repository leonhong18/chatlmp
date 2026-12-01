"""Offer-curve semantics: what a submitted curve means, how it becomes LP columns, and the discretizers.

**A curve** is a list of `(MW, $/MWh)` points in submitted order, with a slope/block flag (SPP, MISO and
PJM write 1 for slope, 0 for block):
- **slope** (`kind="slope"`): the price is piecewise LINEAR between successive points. Two points at the same MW are
  a vertical price jump. Below the first point the curve is flat at its first price, above the last at its last
  price.
- **block** (`kind="block"`): point k's price applies to the MW from point k-1 (exclusive) to point k (inclusive);
  below the first point the first price applies, above the last the last price. A zero-width block is dropped.

`side` says whose curve it is: an `offer` (supply, price non-decreasing) or a `bid` (demand, price non-increasing).
`Curve.problems()` lists the points that break that order; the clearing LP refuses such a curve, since an LP fills
a non-convex curve out of order.

**Laminations** (IESO Market Rules App. 7.5 §9.8). Each piece of a curve (a block, or a slope piece between two points)
may carry a price-setting eligibility: `"yes"` (default), `"no"` (it is held at its scheduled MW in the pricing run,
so it can never be marginal: IESO's hydro minimum-hourly-output laminations) or `"up_to_schedule"` (it can set the
price only on MW up to its schedule: IESO's energy-limited resource with a binding daily limit). The scheduling run
ignores eligibility; the pricing run applies it (`problem.Problem.solve`).

**Three-part offers** (`ThreePart`): start-up cost, no-load cost and a minimum output, with a commitment policy. The
energy curve prices the MW from the minimum to the maximum.

**Discretizers** turn a sloped curve into blocks, as each market's engine does:
- `steps`: price steps of `dp` (MISO's SCED: $0.10, at most 100 per curve), each step at its average
  price, so the cost at every step boundary is exact;
- `average_blocks`: each linear piece as one block at its average price (MISO's SCUC);
- `uniform`: `n` equal-MW pieces at their midpoint prices (the core's `model.costs.offer_curves` for a quadratic
  cost);
- `Cutter`: a two-pass LP cut, applied to every sloped piece inside the clearing LP: a coarse cut finds the prices,
  then the pieces near each price are re-cut finely.
"""
from __future__ import annotations

import math
import numbers
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Literal

import numpy as np

from ..model._frozen import ModelError, finish

Kind = Literal["slope", "block"]
Side = Literal["offer", "bid"]
Eligibility = Literal["yes", "no", "up_to_schedule"]
ELIGIBILITY = ("yes", "no", "up_to_schedule")
EPS_MW = 1e-9


class CurveError(ModelError):
    """A curve that cannot be cleared: malformed points, or a price order an LP cannot honour."""


@dataclass(frozen=True)
class Segment:
    """One LP piece of a curve: `width` MW starting at `price` $/MWh and rising by `slope` $/MWh per MW along it
    (0 for a block). Prices are as submitted: a bid's price is what the buyer pays."""

    width: float
    price: float
    slope: float = 0.0
    sets_price: Eligibility = "yes"

    def __post_init__(self):
        # a piece the LP could not honour is refused where it is written, as a curve's points are (an offer given as
        # pre-cut segments never passes through `Curve`)
        for name in ("width", "price", "slope"):
            v = getattr(self, name)
            if not (isinstance(v, numbers.Real) and not isinstance(v, bool) and math.isfinite(v)):
                raise CurveError(f"segment {name} = {v!r}: must be a finite number")
        if self.width < 0:
            raise CurveError(f"segment width {self.width!r}: must be >= 0")
        if self.sets_price not in ELIGIBILITY:
            raise CurveError(f"segment sets_price {self.sets_price!r}: must be one of {ELIGIBILITY}")

    def price_at(self, s: float) -> float:
        return self.price + self.slope * s

    @property
    def end_price(self) -> float:
        return self.price + self.slope * self.width

    def area(self, s: float | None = None) -> float:
        """$/h of the first `s` MW (default: all of it): ∫ price."""
        s = self.width if s is None else s
        return self.price * s + 0.5 * self.slope * s * s


@dataclass(frozen=True)
class Curve:
    """A submitted offer or bid curve (module docstring). `eligibility`, when given, has one entry per point: the
    price-setting eligibility of the piece that ends at that point (for a slope curve, the first point's entry also
    covers the flat part below it)."""

    points: tuple[tuple[float, float], ...]
    kind: Kind = "slope"
    side: Side = "offer"
    eligibility: tuple[Eligibility, ...] | None = None

    def __post_init__(self):
        finish(self)
        pts = self.points
        if not pts:
            raise CurveError("a curve needs at least one (MW, price) point")
        for p in pts:
            if len(p) != 2 or not all(isinstance(x, (int, float)) and math.isfinite(x) for x in p):
                raise CurveError(f"curve point {p!r}: must be a finite (MW, price) pair")
        if any(b[0] < a[0] - EPS_MW for a, b in zip(pts, pts[1:])):
            raise CurveError(f"curve MW must not decrease: {pts!r}")
        if self.eligibility is not None:
            if len(self.eligibility) != len(pts):
                raise CurveError(f"eligibility has {len(self.eligibility)} entries for {len(pts)} points")
            bad = [e for e in self.eligibility if e not in ELIGIBILITY]
            if bad:
                raise CurveError(f"eligibility {bad[0]!r}: must be one of {ELIGIBILITY}")

    @classmethod
    def blocks(cls, blocks: Sequence[tuple[float, float]], side: Side = "offer", start: float = 0.0,
               eligibility: Sequence[Eligibility] | None = None) -> Curve:
        """A block curve from (width MW, price) pairs, the first starting at `start` MW."""
        pts, q = [], start
        for w, p in blocks:
            q += w
            pts.append((q, p))
        return cls(tuple(pts), "block", side, tuple(eligibility) if eligibility is not None else None)

    @property
    def max_mw(self) -> float:
        return float(self.points[-1][0])

    @property
    def min_mw(self) -> float:
        return float(self.points[0][0])

    def problems(self) -> list[str]:
        """Points that break the price order of the curve's side (offers non-decreasing, bids non-increasing)."""
        sgn = 1.0 if self.side == "offer" else -1.0
        out = []
        for k, (a, b) in enumerate(zip(self.points, self.points[1:]), start=1):
            if sgn * (b[1] - a[1]) < -1e-9:
                out.append(f"point {k + 1} ({b[0]:g} MW, ${b[1]:g}) is {'below' if sgn > 0 else 'above'} the one "
                           f"before it (${a[1]:g}): a {self.side} curve must be "
                           f"{'non-decreasing' if sgn > 0 else 'non-increasing'}")
        return out

    def price(self, mw: float) -> float:
        """The curve's price at `mw` (at a vertical jump: the lower end, the price of the MW just before it)."""
        q = np.array([p[0] for p in self.points], float)
        p = np.array([p[1] for p in self.points], float)
        if self.kind == "block":
            k = int(np.searchsorted(q, mw - EPS_MW, side="left"))
            return float(p[min(k, len(p) - 1)])
        if mw <= q[0]:
            return float(p[0])
        if mw >= q[-1]:
            return float(p[-1])
        k = int(np.searchsorted(q, mw, side="left"))  # q[k-1] < mw <= q[k]
        x0, x1, p0, p1 = q[k - 1], q[k], p[k - 1], p[k]
        return float(p0 + (p1 - p0) * (mw - x0) / (x1 - x0)) if x1 > x0 + EPS_MW else float(p0)

    def segments(self, lo: float, hi: float) -> list[Segment]:
        """The curve on [lo, hi] MW as LP pieces, in order (module docstring for the conventions)."""
        if hi <= lo + EPS_MW:
            return []
        q = [float(p[0]) for p in self.points]
        p = [float(x[1]) for x in self.points]
        el = list(self.eligibility) if self.eligibility is not None else ["yes"] * len(q)
        pieces: list[tuple[float, float, float, float, str]] = []  # (x0, x1, p0, p1, eligibility)
        if self.kind == "block":
            prev = -math.inf
            for k in range(len(q)):
                if q[k] > prev + EPS_MW or k == 0:
                    pieces.append((prev, q[k], p[k], p[k], el[k]))
                prev = max(prev, q[k])
            pieces.append((q[-1], math.inf, p[-1], p[-1], el[-1]))
        else:
            pieces.append((-math.inf, q[0], p[0], p[0], el[0]))
            for k in range(len(q) - 1):
                if q[k + 1] > q[k] + EPS_MW:
                    pieces.append((q[k], q[k + 1], p[k], p[k + 1], el[k + 1]))
            pieces.append((q[-1], math.inf, p[-1], p[-1], el[-1]))
        out = []
        for x0, x1, p0, p1, e in pieces:
            s0, s1 = max(x0, lo), min(x1, hi)
            if s1 <= s0 + EPS_MW:
                continue
            finite = math.isfinite(x0) and math.isfinite(x1)
            slope = (p1 - p0) / (x1 - x0) if finite else 0.0
            a = p0 + slope * (s0 - x0) if math.isfinite(x0) else p0
            out.append(Segment(s1 - s0, a, slope, e))  # type: ignore[arg-type]
        return out

    def cost(self, lo: float, mw: float) -> float:
        """$/h of the MW from `lo` to `mw` along the curve (a bid: the buyer's benefit)."""
        total, left = 0.0, mw - lo
        for s in self.segments(lo, max(mw, lo)):
            take = min(s.width, left)
            if take <= 0:
                break
            total += s.area(take)
            left -= take
        return total


@dataclass(frozen=True)
class ThreePart:
    """A three-part offer's commitment part. `status`: `"free"` (the MIP commits it), `"on"` (committed, e.g. a self-
    commitment or a carried commitment), `"off"`, or `"relaxed"` (the commitment is a continuous variable on [0, 1]:
    the integer relaxation of a fast-start pricing run, `clearing.fast_start`). The cost of running at `min_mw` is `min_energy` $/h when given, else
    the energy curve's cost from 0 to `min_mw`. `startup` ($ per start) is paid when it starts this interval, that is
    when it is committed and `initially_on` is False."""

    startup: float = 0.0
    no_load: float = 0.0
    min_mw: float = 0.0
    min_energy: float | None = None
    status: Literal["free", "on", "off", "relaxed"] = "free"
    initially_on: bool = False

    def __post_init__(self):
        finish(self)
        for n in ("startup", "no_load", "min_mw"):
            v = getattr(self, n)
            if not (isinstance(v, (int, float)) and math.isfinite(v)):
                raise CurveError(f"ThreePart.{n} = {v!r}: must be a finite number")
        if self.min_mw < 0:
            raise CurveError("ThreePart.min_mw must be >= 0")
        if self.status not in ("free", "on", "off", "relaxed"):
            raise CurveError(f"ThreePart.status {self.status!r}: free, on, off or relaxed")


# ---- discretizers ------------------------------------------------------------------------------------------------
def steps(curve: Curve, lo: float, hi: float, dp: float = 0.10, max_steps: int = 100) -> list[Segment]:
    """Sloped pieces cut into blocks `dp` $/MWh apart, each at its average price (MISO's SCED: $0.10 steps, at most
    100). When the curve's sloped pieces need more than `max_steps` steps at `dp`, the step widens to the narrowest
    that fits them all in `max_steps` (each piece rounds its count up, so the step is chosen on the rounded counts;
    a curve with more sloped pieces than `max_steps` keeps one step per piece). Blocks pass through unchanged.
    Eligibility is kept."""
    segs = curve.segments(lo, hi)
    spans = [abs(s.slope) * s.width for s in segs if s.slope != 0.0]
    span = sum(spans)
    if span <= 0:
        return segs

    def count(step: float) -> int:
        return sum(max(1, int(math.ceil(x / step - 1e-9))) for x in spans)

    step = dp
    if count(dp) > max_steps:
        # the narrowest step whose rounded counts fit: between span/max_steps (too narrow once rounded) and the
        # widest piece's span (one step each)
        lo_s, hi_s = span / max_steps, max(spans)
        for _ in range(100):
            mid = 0.5 * (lo_s + hi_s)
            lo_s, hi_s = (mid, hi_s) if count(mid) > max_steps else (lo_s, mid)
        step = hi_s
    out: list[Segment] = []
    for s in segs:
        if s.slope == 0.0:
            out.append(s)
            continue
        n = max(1, int(math.ceil(abs(s.slope) * s.width / step - 1e-9)))
        out.extend(_cut(s, np.linspace(0.0, s.width, n + 1)))
    return out


def average_blocks(curve: Curve, lo: float, hi: float) -> list[Segment]:
    """Each linear piece as one block at its average price (MISO's SCUC)."""
    return [Segment(s.width, s.price + 0.5 * s.slope * s.width, 0.0, s.sets_price) for s in curve.segments(lo, hi)]


def uniform(curve: Curve, lo: float, hi: float, n: int) -> list[Segment]:
    """`n` equal-MW blocks from `lo` to `hi`, each at the curve's price at its midpoint (the core's quadratic offer
    curves, `model.costs.offer_curves`, without its tie-break)."""
    if hi <= lo + EPS_MW:
        return []
    w = (hi - lo) / n
    return [Segment(w, curve.price(lo + w * (k + 0.5)), 0.0) for k in range(n)]


def from_quadratic(c1: float, c2: float, lo: float, hi: float, n: int) -> list[Segment]:
    """A quadratic cost c2·P² + c1·P on [lo, hi] as `n` equal blocks priced at the marginal cost at their midpoints."""
    if hi <= lo + EPS_MW:
        return []
    w = (hi - lo) / n
    return [Segment(w, c1 + 2.0 * c2 * (lo + w * (k + 0.5)), 0.0) for k in range(n)]


def _cut(s: Segment, cuts: np.ndarray) -> list[Segment]:
    """A sloped segment as blocks between cut points (MW along it), each priced at its midpoint (its average)."""
    w = np.diff(cuts)
    mids = 0.5 * (cuts[1:] + cuts[:-1])
    return [Segment(float(wk), float(s.price + s.slope * m), 0.0, s.sets_price) for wk, m in zip(w, mids) if wk > 0]


@dataclass(frozen=True)
class Cutter:
    """The two-pass cut of every sloped piece in the clearing LP.

    Pass 1 cuts each sloped piece into steps `coarse_dp` $/MWh apart (at most `max_coarse` per piece) to find the
    prices. Pass 2 re-cuts the part of each piece within `window` $/MWh of its own marginal value (the price of its
    node, read from pass 1's duals) into `step`-dollar steps (at most `max_fine`). A partially loaded piece whose
    coarse step is wider than `window / 1.5` can leave pass 1's prices a step off (two steep elastic pieces crossing),
    so such problems get a middle pass first: those pieces re-cut at `coarse_dp` over 1.5 of their coarse steps.
    `two_pass=False` makes one pass at `step` over the prices in `one_pass_range`."""

    coarse_dp: float = 0.5
    max_coarse: int = 100
    window: float = 2.0
    step: float = 0.01
    max_fine: int = 5000
    two_pass: bool = True
    one_pass_range: tuple[float, float] = (-50.0, 250.0)

    def n_coarse(self, s: Segment) -> int:
        return int(min(self.max_coarse, max(1, math.ceil(abs(s.slope) * s.width / self.coarse_dp))))

    def coarse(self, s: Segment) -> np.ndarray:
        return np.linspace(0.0, s.width, self.n_coarse(s) + 1)

    def coarse_step(self, s: Segment) -> float:
        return abs(s.slope) * s.width / self.n_coarse(s)

    def fine(self, s: Segment, lo_p: float, hi_p: float, dp: float | None = None) -> np.ndarray:
        """Cut points (MW along `s`): the coarse cut, with the part priced in [lo_p, hi_p] re-cut every `dp`."""
        dp = self.step if dp is None else dp
        base = self.coarse(s)
        p0, p1 = s.price, s.end_price
        lo, hi = max(min(p0, p1), lo_p), min(max(p0, p1), hi_p)
        if hi <= lo:
            return base
        s0, s1 = sorted(((lo - s.price) / s.slope, (hi - s.price) / s.slope))
        s0, s1 = max(0.0, s0), min(s.width, s1)
        n = int(min(self.max_fine, max(1, math.ceil(abs(s.slope) * (s1 - s0) / dp))))
        return np.unique(np.concatenate([base[base < s0], np.linspace(s0, s1, n + 1), base[base > s1]]))


def clean_cuts(c: np.ndarray, width: float) -> np.ndarray:
    """Cut points with float near-duplicates (closer than 1e-9 MW) merged and the last one set to `width`: such
    sub-steps change nothing in the optimum but can leave HiGHS unable to clear its dual tolerance (backcast/clear.py)."""
    c = c[np.r_[True, np.diff(c) > 1e-9]]
    c[-1] = width
    return c


__all__ = ["Curve", "CurveError", "Cutter", "ELIGIBILITY", "Eligibility", "Kind", "Segment", "Side", "ThreePart",
           "average_blocks", "clean_cuts", "from_quadratic", "steps", "uniform"]
