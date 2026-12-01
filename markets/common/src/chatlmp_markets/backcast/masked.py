"""The masked, unlocated supply stack.

**The stack.** PJM, MISO, SPP, NYISO and CAISO publish offers under masked codes that persist from day to day, with
no unit and no location. `MaskedOffer` is one code's curve for one hour, with only what the market publishes:
- limits, no-load, start-up, minimum run and commitment flags where the market gives them (None where it does not);
- `area`, only where the market itself attributes the offer (MISO's region). Nothing here derives it.

`MaskedDay` is one operating day's offers. A key is `(code, seq)`: SPP's file carries several curves under some codes
in one hour, and `seq` numbers them.

**The identity boundary.** Nothing in this package
infers which unit or location sits behind a masked code, in any market. The shape of this module holds that line:
- `MaskedOffer` has no unit, plant, node or location field, and no record here maps a code to one.
- `FleetUnit`, the public fleet, has no code field, so a fleet row cannot be joined to a code.
- Placement is **code-blind**. `Placement` holds one set of shares for a whole market, and `SupplyMap.shares_for`
  takes only the area the market published, never a code. Two offers with the same published area are spread alike,
  so relabelling the codes changes nothing (`tests/test_masked_supply.py` tests this).

**Placement** (`place_fleet`). Public fleet rows (`FleetUnit`: EIA-860 and the market's own unit lists, no other
source is accepted) give each area's share of the operating capacity. An offer the market attributes goes to that
area; an unattributed offer is spread over the areas by those shares.

**Where no placement exists** (no fleet rows reach any area), there is no defensible split of the unattributed supply:
`SupplyMap` merges the areas into one pool, and the supply is one aggregate curve (`aggregate_curve`, the exact
horizontal sum of the committed curves).
"""
from __future__ import annotations

import datetime as dt
import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import cached_property
from typing import Literal

import numpy as np

from ..clearing.curves import Curve
from ..model._frozen import FrozenMap, ModelError, finish

POOL = "pool"  # the one area of a market whose unattributed supply has no placement
FLEET_SOURCES = ("eia860", "market_list")
Key = tuple[str, int]


class MaskedError(ModelError):
    """A masked stack, fleet table or aggregate table that cannot be used: what is wrong and where."""


def _number(who: str, name: str, v, low: float | None = 0.0) -> None:
    if v is None:
        return
    if not (isinstance(v, (int, float)) and math.isfinite(v)) or (low is not None and v < low):
        raise MaskedError(f"{who}: {name} = {v!r} must be a finite number" + (f" >= {low:g}" if low is not None else ""))


# ---- the stack -----------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class MaskedOffer:
    """One masked code's offer for one hour (module docstring). `curve` prices the MW as submitted; `eco_min` and
    `eco_max` are None where the market does not publish them, and then the minimum is 0 and the maximum the curve's
    last point. `status` is the market's published commitment flag. `virtual` is True only where the file says the
    row is a virtual offer: such a row has no commitment and enters neither inference nor the generation aggregates.
    `reserve` is {product: $/MW} and `reserve_mw` {product: MW} where those are published."""

    code: str
    hour: int
    curve: Curve
    seq: int = 0
    area: str | None = None
    eco_min: float | None = None
    eco_max: float | None = None
    no_load: float | None = None
    start_up: float | None = None
    min_up_h: float | None = None
    min_down_h: float | None = None
    status: Literal["free", "must_run", "unavailable"] = "free"
    virtual: bool = False
    reserve: Mapping[str, float] = field(default_factory=FrozenMap)
    reserve_mw: Mapping[str, float] = field(default_factory=FrozenMap)

    def __post_init__(self):
        finish(self)
        who = f"masked offer {self.code!r} hour {self.hour}"
        if not isinstance(self.code, str) or not self.code.strip():
            raise MaskedError(f"masked offer: code {self.code!r} must be a non-empty string")
        if self.curve.side != "offer":
            raise MaskedError(f"{who}: its curve is a {self.curve.side} curve")
        if self.curve.problems():
            raise MaskedError(f"{who}: " + "; ".join(self.curve.problems()))
        for name in ("eco_min", "eco_max", "no_load", "start_up", "min_up_h", "min_down_h"):
            _number(who, name, getattr(self, name), None if name in ("no_load", "start_up") else 0.0)
        if self.eco_min is not None and self.eco_max is not None and self.eco_max < self.eco_min:
            raise MaskedError(f"{who}: eco_max {self.eco_max} is below eco_min {self.eco_min}")
        extra = set(self.reserve_mw) - set(self.reserve)
        if extra:
            raise MaskedError(f"{who}: reserve_mw names {sorted(extra)} with no reserve price")

    @property
    def key(self) -> Key:
        return self.code, self.seq

    @property
    def floor(self) -> float:
        """The MW held while committed."""
        return float(self.eco_min) if self.eco_min is not None else 0.0

    @property
    def cap(self) -> float:
        """The most it can run while committed."""
        return float(self.eco_max) if self.eco_max is not None else max(self.curve.max_mw, self.floor)


@dataclass(frozen=True)
class MaskedDay:
    """One operating day's masked offers. `hours` are the day's labels in order (consecutive hours); `initial_on`
    optionally gives {key: on at the end of the previous day}."""

    day: dt.date
    hours: tuple[int, ...]
    offers: tuple[MaskedOffer, ...]
    initial_on: Mapping[Key, bool] = field(default_factory=FrozenMap)

    def __post_init__(self):
        finish(self)
        if not self.hours or len(set(self.hours)) != len(self.hours):
            raise MaskedError(f"masked day {self.day}: hours must be non-empty and unique")
        seen, attribution = set(), {}
        hours = set(self.hours)
        for o in self.offers:
            at = (*o.key, o.hour)
            if at in seen:
                raise MaskedError(f"masked day {self.day}: two offers for code {o.code!r} seq {o.seq} hour {o.hour}")
            seen.add(at)
            if o.hour not in hours:
                raise MaskedError(f"masked day {self.day}: code {o.code!r} has an offer for hour {o.hour}, not one of "
                                  f"the day's hours")
            if attribution.setdefault(o.key, o.area) != o.area:
                raise MaskedError(f"masked day {self.day}: code {o.code!r} is published in two areas "
                                  f"({attribution[o.key]!r} and {o.area!r})")

    @cached_property
    def _index(self) -> dict[tuple[Key, int], MaskedOffer]:
        return {(o.key, o.hour): o for o in self.offers}

    def offer(self, key: Key, hour: int) -> MaskedOffer | None:
        return self._index.get((key, hour))

    def at(self, hour: int) -> list[MaskedOffer]:
        return [o for o in self.offers if o.hour == hour]

    def keys(self, *, virtual: bool = False) -> list[Key]:
        """The offer keys of the day, without the rows marked virtual unless asked."""
        return sorted({o.key for o in self.offers if virtual or not o.virtual})


def code_days(stacks: Iterable[MaskedDay]) -> dict[str, tuple[dt.date, ...]]:
    """{masked code: the days it appears, in order}: how far each code persists."""
    out: dict[str, set[dt.date]] = {}
    for s in stacks:
        for o in s.offers:
            out.setdefault(o.code, set()).add(s.day)
    return {c: tuple(sorted(d)) for c, d in sorted(out.items())}


# ---- placement from public fleet data -------------------------------------------------------------------------------
@dataclass(frozen=True)
class FleetUnit:
    """A row of the public fleet: `source` is `eia860` or `market_list` and nothing else is accepted. It has no masked
    code, by design (module docstring). `area` and `node` are where the public source places it."""

    id: str
    source: Literal["eia860", "market_list"]
    capacity_mw: float
    area: str | None = None
    node: str | None = None
    status: str = "operating"

    def __post_init__(self):
        finish(self)
        _number(f"fleet unit {self.id!r}", "capacity_mw", self.capacity_mw)


@dataclass(frozen=True)
class Placement:
    """The share of public fleet capacity at each place (areas, or nodes for a nodal rung). One set of shares for the
    whole market: it holds no code, so it cannot place one code differently from another."""

    level: Literal["area", "node"]
    shares: Mapping[str, float]
    placed_mw: float
    unplaced_mw: float = 0.0
    sources: tuple[str, ...] = ()

    def __post_init__(self):
        finish(self)
        if not self.shares or any(not s > 0 for s in self.shares.values()):
            raise MaskedError("Placement: shares must be positive and at least one")
        if abs(sum(self.shares.values()) - 1.0) > 1e-9:
            raise MaskedError(f"Placement: shares sum to {sum(self.shares.values())}, not 1")

    @property
    def coverage(self) -> float:
        """The share of the fleet's operating capacity that has a place."""
        return self.placed_mw / (self.placed_mw + self.unplaced_mw)


def place_fleet(units: Iterable[FleetUnit], *, level: Literal["area", "node"] = "area",
                places: Sequence[str] | None = None) -> Placement | None:
    """Shares of operating capacity by `level` over `places` (default: every place the fleet names). Units with no
    place, or a place outside `places`, count as unplaced. None when no capacity is placed: there is no placement."""
    units = list(units)
    ids = [u.id for u in units]
    if len(set(ids)) != len(ids):
        dup = sorted({i for i in ids if ids.count(i) > 1})
        raise MaskedError(f"place_fleet: fleet ids repeat ({', '.join(dup[:5])}): settle the sources' overlap first, "
                          f"so one unit is not counted twice")
    allowed = None if places is None else set(places)
    mw: dict[str, float] = {}
    unplaced = 0.0
    sources: set[str] = set()
    for u in units:
        if u.status != "operating" or u.capacity_mw <= 0:
            continue
        where = u.area if level == "area" else u.node
        if where is None or (allowed is not None and where not in allowed):
            unplaced += u.capacity_mw
            continue
        mw[where] = mw.get(where, 0.0) + u.capacity_mw
        sources.add(u.source)
    total = sum(mw.values())
    if total <= 0:
        return None
    return Placement(level, {p: v / total for p, v in sorted(mw.items())}, total, unplaced, tuple(sorted(sources)))


def _usable(stack: MaskedDay) -> list[MaskedOffer]:
    """The rows that decide how supply is represented: physical offers that can run."""
    return [o for o in stack.offers if not o.virtual and o.status != "unavailable"]


@dataclass(frozen=True)
class SupplyMap:
    """Where a day's supply goes: an attributed offer to its area, an unattributed offer by the fleet's area shares,
    or, with no placement and several areas, everything to one pool (module docstring). Build it with `SupplyMap.of`.
    `areas_of` maps a published attribution to the area it means where the names differ."""

    areas: tuple[str, ...]
    placement: Placement | None = None
    areas_of: Mapping[str, str] = field(default_factory=FrozenMap)
    pooled: bool = False

    def __post_init__(self):
        finish(self)
        if not self.areas or len(set(self.areas)) != len(self.areas):
            raise MaskedError("SupplyMap: areas must be non-empty and unique")
        if self.placement is not None:
            if self.placement.level != "area":
                raise MaskedError("SupplyMap: a copper plate needs a placement by area")
            outside = set(self.placement.shares) - set(self.areas)
            if outside:
                raise MaskedError(f"SupplyMap: the placement names {sorted(outside)}, not areas of this market; "
                                  f"pass places=areas to place_fleet")

    @classmethod
    def of(cls, areas: Sequence[str], placement: Placement | None, stack: MaskedDay,
           areas_of: Mapping[str, str] | None = None) -> SupplyMap:
        unattributed = any(o.area is None for o in _usable(stack))
        return cls(tuple(areas), placement, areas_of or {}, placement is None and len(tuple(areas)) > 1 and unattributed)

    @property
    def nodes(self) -> tuple[str, ...]:
        """The areas of the clearing: the market's, or the single pool."""
        return (POOL,) if self.pooled else self.areas

    def shares_for(self, published_area: str | None) -> dict[str, float]:
        """Where one offer goes, given only the area the market published for it (None: none published). Empty when
        it has nowhere to go: a row with no attribution in a market of several areas, attributed otherwise and with no
        placement (only a virtual or unavailable row can be that; `SupplyMap.of` pools for any other)."""
        if self.pooled:
            return {POOL: 1.0}
        if published_area is not None:
            area = self.areas_of.get(published_area, published_area)
            if area not in self.areas:
                raise MaskedError(f"SupplyMap: the published attribution {published_area!r} is not one of the areas "
                                  f"{list(self.areas)}; give it in areas_of")
            return {area: 1.0}
        if self.placement is not None:
            return dict(self.placement.shares)
        return {self.areas[0]: 1.0} if len(self.areas) == 1 else {}  # one area and no placement: it can only be there

    def mode(self, stack: MaskedDay) -> Literal["attributed", "placed", "aggregate"]:
        """How the day's supply is represented in the copper plate."""
        if self.pooled:
            return "aggregate"
        if all(o.area is not None for o in _usable(stack)):
            return "attributed"
        return "placed" if self.placement is not None else "aggregate"


# ---- the aggregate curve --------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class AggregateSupply:
    """The horizontal sum of some offers: `floor` MW held at their minimums (costing `floor_cost` $/h), then `curve`,
    a slope curve over the MW above the floor (None when nothing lies above it)."""

    floor: float
    floor_cost: float
    curve: Curve | None

    @property
    def top(self) -> float:
        return self.floor + (self.curve.max_mw if self.curve is not None else 0.0)

    def shifted(self) -> Curve | None:
        """`curve` with its MW measured from 0, the form `clearing.Offer` takes alongside `min_mw=floor`."""
        if self.curve is None:
            return None
        return Curve(tuple((q + self.floor, p) for q, p in self.curve.points), "slope")


def aggregate_curve(offers: Iterable[MaskedOffer], on: Mapping[Key, bool] | None = None) -> AggregateSupply:
    """The exact horizontal sum of `offers` (those `on` says are committed, when given): between price breakpoints
    every curve's MW is linear in price, so the sum's cost at every MW equals the sum of the curves' costs."""
    floor = cost = 0.0
    width, start, slope = [], [], []
    for o in offers:
        if o.status == "unavailable" or (on is not None and not on.get(o.key, False)):
            continue
        floor += o.floor
        cost += o.curve.cost(0.0, o.floor) if o.floor > 0 else 0.0
        for s in o.curve.segments(o.floor, o.cap):
            width.append(s.width), start.append(s.price), slope.append(s.slope)
    if not width:
        return AggregateSupply(floor, cost, None)
    w, p0, m = np.array(width), np.array(start), np.array(slope)
    p1 = p0 + m * w
    sloped = p1 > p0 + 1e-12
    breaks = np.unique(np.concatenate((p0, p1)))

    def below(p: float) -> float:
        """MW offered strictly below price `p`."""
        out = float(w[~sloped & (p0 < p)].sum())
        if sloped.any():
            out += float(np.clip((p - p0[sloped]) / m[sloped], 0.0, w[sloped]).sum())
        return out

    points: list[tuple[float, float]] = []
    for p in breaks:
        p = float(p)
        q0, q1 = below(p), below(p) + float(w[~sloped & (p0 == p)].sum())
        for q in (q0, q1):
            if not points or q > points[-1][0] + 1e-12 or p > points[-1][1] + 1e-12:
                points.append((q, p))
    return AggregateSupply(floor, cost, Curve(tuple(points), "slope"))


def scaled(curve: Curve, share: float) -> Curve:
    """`curve` with every MW multiplied by `share`: one area's fragment of a spread offer."""
    return Curve(tuple((q * share, p) for q, p in curve.points), curve.kind, curve.side, curve.eligibility)


__all__ = ["AggregateSupply", "FLEET_SOURCES", "FleetUnit", "Key", "MaskedDay", "MaskedError", "MaskedOffer", "POOL",
           "Placement", "SupplyMap", "aggregate_curve", "code_days", "place_fleet", "scaled"]
