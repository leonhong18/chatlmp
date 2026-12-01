"""The data model (docs/interfaces.md "Data model"): immutable, dated records that market packages instantiate and the engine reads.

The engine never hard-codes a market: a market package builds one `Market` from these records and exposes it as its
plug-in module's `MARKET` (registry.py). Every record is a frozen dataclass whose containers are frozen on
construction (`_frozen.finish`), and whose `Literal` fields are checked, so a bad value fails where it is written.

Values that change over time (limits, requirements, penalties) are not stored here: a field such as `Link.limit_ab`
or `Requirement.quantity` holds a parameter *key*, resolved against the market's dated parameter table
(`chatlmp_markets.params`) at the interval being cleared.

Additions to the model's first version, all backward compatible (defaults): `Param.unit` (the CSV's unit column), `LocationSet` and
`Market.location_sets` (the reserve-location hierarchy invariant 3 checks), `Pass.process` (which market process a
pass belongs to, for invariant 4 where one chain holds two settling processes, such as CAISO's FMM and RTD), `Rung`
(the back-cast ladder's entries), and `Dual` and `PriceOutput` (the price output invariant 5 checks). docs/interfaces.md
lists each with what market packages may rely on.

Interface version 2 adds, all with defaults (docs/interface-gaps.md has the evidence for each): dated keys beside the
numbers of `PenaltyClass` and `Product` (`model.dated.resolve` fills them on a day), `Area.active` and `Area.balance`,
`Link.turnaround`, `LocationSet.family`, the weight-set rules `load_same_interval` and `input`, the `symmetric`
product direction, per-process product durations, the `mileage` requirement kind, `Pass.carry_da` (real-time passes
that honour day-ahead commitments), `Horizon` on runs and passes, `InjectionRow` (aggregate-injection rows),
`ProcessClock` with `Market.clock` and `Market.time_base`, and `Dual.in_lmp` with the `unit_cap` dual kind.
"""
from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Literal

from ._frozen import FrozenMap, ModelError, finish
from .components import Component

Confidence = Literal["high", "medium", "low"]


def _text(owner: str, name: str, value: Any, *, empty: bool = False) -> None:
    if not isinstance(value, str) or (not empty and not value.strip()):
        raise ModelError(f"{owner}.{name} = {value!r}: must be a non-empty string")


def _is_day(v: Any) -> bool:
    return isinstance(v, date) and not isinstance(v, datetime)


# ---- parameters ------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Citation:
    """Where a value comes from: document, its version (or date), the section; e.g. ("OA Sch.1", "2026-11-07",
    "§5.6.2", url)."""

    doc: str
    version: str
    section: str
    url: str | None = None

    def __post_init__(self):
        finish(self)
        for n in ("doc", "version", "section"):
            _text("Citation", n, getattr(self, n))
        if self.url is not None:
            _text("Citation", "url", self.url)

    def __str__(self) -> str:
        return f"{self.doc} ({self.version}) {self.section}"


@dataclass(frozen=True)
class Param:
    """One dated value of one market parameter. `effective_to` is the last day it applies (inclusive); None means
    still in force. Days are the market's operating days (params/table.py explains lookup and boundaries)."""

    market: str
    key: str
    value: Any
    effective_from: date
    effective_to: date | None
    cite: Citation
    confidence: Confidence
    note: str = ""
    unit: str = ""

    def __post_init__(self):
        finish(self)
        _text("Param", "market", self.market)
        _text("Param", "key", self.key)
        if any(ch.isspace() for ch in self.key):
            raise ModelError(f"Param.key {self.key!r}: must not contain whitespace")
        if not isinstance(self.cite, Citation):
            raise ModelError(f"Param {self.key!r}: has no Citation (cite = {self.cite!r})")
        if not _is_day(self.effective_from):
            raise ModelError(f"Param {self.key!r}: effective_from must be a date, not {self.effective_from!r}")
        if self.effective_to is not None:
            if not _is_day(self.effective_to):
                raise ModelError(f"Param {self.key!r}: effective_to must be a date or None")
            if self.effective_to < self.effective_from:
                raise ModelError(f"Param {self.key!r}: effective_to {self.effective_to} is before effective_from "
                                 f"{self.effective_from}")

    def covers(self, day: date) -> bool:
        return self.effective_from <= day and (self.effective_to is None or day <= self.effective_to)

    @property
    def last_day(self) -> date | None:
        return self.effective_to

    @property
    def end_exclusive(self) -> date | None:
        return None if self.effective_to is None else self.effective_to + timedelta(days=1)


# ---- areas, links, locations -----------------------------------------------------------------------------------
@dataclass(frozen=True)
class Reference:
    """An area's price reference: one bus, or a weight set (per run: DA load weights, RT state-estimator load)."""

    kind: Literal["bus", "weights"]
    bus: str | None = None
    weights: str | None = None  # a WeightSet id

    def __post_init__(self):
        finish(self)
        if self.kind == "bus" and (not self.bus or self.weights is not None):
            raise ModelError("Reference(kind='bus') needs `bus` and no `weights`")
        if self.kind == "weights" and (not self.weights or self.bus is not None):
            raise ModelError("Reference(kind='weights') needs `weights` (a WeightSet id) and no `bus`")


@dataclass(frozen=True)
class Area:
    """A balancing area with its own balance row and energy price.

    v2: `active` is a parameter key saying on which days the area takes part in the market (CAISO's WEIM and EDAM
    members): its value is true or false, or a list of the market processes the area clears in; a day with no row
    means the area is out (`model.dated.active_areas`). None: always in. `balance=False` marks an external area
    with no balance row of its own (NYISO's neighbours: their transactions are priced at the near area's LMP at the
    proxy bus); only `proxy` and `radial_intertie` links may join one."""

    id: str
    interconnection: Literal["east", "west", "ercot", "quebec"]
    reference_da: Reference
    reference_rt: Reference
    energy_name: str  # what the market calls the energy component: "System Lambda", "SMP", "MEC", "LBMP_ref", "SPL"
    active: str | None = None
    balance: bool = True

    def __post_init__(self):
        finish(self)
        for n in ("reference_da", "reference_rt"):
            if not isinstance(getattr(self, n), Reference):
                raise ModelError(f"Area {self.id!r}: {n} must be a Reference")
        _text(f"Area {self.id!r}", "energy_name", self.energy_name)
        if self.active is not None:
            _text(f"Area {self.id!r}", "active", self.active)
        if not isinstance(self.balance, bool):
            raise ModelError(f"Area {self.id!r}: balance must be a bool")


@dataclass(frozen=True)
class Link:
    """A link between two areas. Limits, ramp and NISL are parameter keys (dated series), or references
    (`model.refs`: `series:`, `builder:`). v2: `turnaround` is the key of a DC tie's turn-around factor (SPP)."""

    id: str
    kind: Literal["ac_transfer", "dc", "radial_intertie", "proxy"]
    a: str
    b: str
    limit_ab: str
    limit_ba: str
    loss: tuple[tuple[float, float], ...] | None = None  # directional piecewise curve (dc): (flow MW, loss MW)
    ramp: tuple | None = None
    nisl: str | None = None
    turnaround: str | None = None

    def __post_init__(self):
        finish(self)
        if self.turnaround is not None:
            _text(f"Link {self.id!r}", "turnaround", self.turnaround)
        if self.a == self.b:
            raise ModelError(f"Link {self.id!r}: joins area {self.a!r} to itself")
        _text(f"Link {self.id!r}", "limit_ab", self.limit_ab)
        _text(f"Link {self.id!r}", "limit_ba", self.limit_ba)
        if self.loss is not None:
            pts = self.loss
            if not pts or any(len(p) != 2 or not all(isinstance(x, (int, float)) and math.isfinite(x) for x in p)
                              for p in pts):
                raise ModelError(f"Link {self.id!r}: loss must be (flow, loss) number pairs")
            if any(b[0] <= a[0] for a, b in zip(pts, pts[1:])):
                raise ModelError(f"Link {self.id!r}: loss curve flows must increase")


@dataclass(frozen=True)
class Location:
    """A pricing location: a node or an aggregate (hub, zone, interface, LAP, virtual hub, proxy bus)."""

    id: str
    kind: Literal["node", "hub", "zone", "interface", "lap", "virtual_hub", "proxy"]
    area: str
    weights: str | None = None  # a WeightSet id, for aggregates

    def __post_init__(self):
        finish(self)
        _text(f"Location {self.id!r}", "area", self.area)


@dataclass(frozen=True)
class LocationSet:
    """A set of locations a requirement is written over (a reserve zone, region or sub-zone). `within` names the
    sets (or areas) it sits inside: "nest" means its quantities are part of the parent's (NYISO's SENY inside EAST,
    PJM's sub-zone counting toward the RTO); "add" means its requirement adds to the parent's (SPP's balancing-area
    and zone curves). `members` is a dated membership table's key, when membership is data.

    v2: `family=True` makes it a family of regions defined by data (IESO's ORREG, CAISO's AS Sub-Regions): `members`
    names a reference whose value on a day is {region: members}, and a requirement over the family stands for one
    row per region (its quantity is resolved with `region=`, `refs.Resolver.value`)."""

    id: str
    within: tuple[str, ...] = ()
    relation: Literal["nest", "add"] = "nest"
    members: str | None = None
    title: str = ""
    family: bool = False

    def __post_init__(self):
        finish(self)
        if self.id in self.within:
            raise ModelError(f"LocationSet {self.id!r}: sits within itself")
        if not isinstance(self.family, bool):
            raise ModelError(f"LocationSet {self.id!r}: family must be a bool")
        if self.family and not self.members:
            raise ModelError(f"LocationSet {self.id!r}: a family needs `members`, the data that names its regions")


@dataclass(frozen=True)
class WeightSet:
    """How an aggregate's members are weighted. `members` is a dated membership table; `lag` a lag rule such as
    "OD-7" (MISO zones weighted by state-estimator load from seven operating days earlier).

    v2 rules: `load_same_interval` (weights are the members' load in the interval priced: PJM's reference, NYISO's
    zones) and `input` (hourly weights the market applies as inputs and does not publish, so they are fitted: IESO's
    load distribution factors). The lag grammar is `refs.parse_lag`: `OD-<n>`, `same_interval`, `latest`."""

    id: str
    rule: Literal["fixed", "equal", "load_lagged", "sensitivity", "gen_prior_year", "in_opt", "load_same_interval",
                  "input"]
    members: str
    lag: str | None = None

    def __post_init__(self):
        finish(self)
        _text(f"WeightSet {self.id!r}", "members", self.members)
        if self.rule == "load_lagged" and not self.lag:
            raise ModelError(f"WeightSet {self.id!r}: rule 'load_lagged' needs a `lag`")


# ---- reserves --------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Product:
    """A reserve product.

    v2: `direction="symmetric"` is one product a resource must provide both up and down (MISO's and NYISO's
    regulation). `response_min` may be None: the product has no response window (CAISO's reliability capacity).
    `response_key` and `duration_key` are the parameter keys of those numbers (both in minutes), `duration_keys`
    and `durations` give a duration per market process (CAISO's regulation: 60 minutes day-ahead, 30 in real time);
    `model.dated.resolve` fills the numbers from the keys on a day, and `duration_in(process)` reads them."""

    id: str
    direction: Literal["up", "down", "symmetric"]
    response_min: float | None
    online: bool
    offline: bool
    duration_h: float | None = None
    mileage: bool = False
    response_key: str | None = None
    duration_key: str | None = None
    durations: Mapping[str, float] = field(default_factory=FrozenMap)  # process -> hours
    duration_keys: Mapping[str, str] = field(default_factory=FrozenMap)  # process -> parameter key (minutes)

    def __post_init__(self):
        finish(self)
        r = self.response_min
        if r is not None and not (isinstance(r, (int, float)) and r >= 0):  # v1's check, unchanged for numbers
            raise ModelError(f"Product {self.id!r}: response_min must be >= 0 (or None: no response window)")
        if not (self.online or self.offline):
            raise ModelError(f"Product {self.id!r}: neither online nor offline resources can provide it")
        if self.duration_h is not None and not self.duration_h > 0:
            raise ModelError(f"Product {self.id!r}: duration_h must be > 0")
        for n in ("response_key", "duration_key"):
            if getattr(self, n) is not None:
                _text(f"Product {self.id!r}", n, getattr(self, n))
        for proc, h in self.durations.items():
            if not (isinstance(h, (int, float)) and not isinstance(h, bool) and h > 0):
                raise ModelError(f"Product {self.id!r}: the duration of process {proc!r} must be > 0 hours")
        for proc, k in self.duration_keys.items():
            _text(f"Product {self.id!r}", f"duration_keys[{proc!r}]", k)

    def duration_in(self, process: str) -> float | None:
        """The product's duration in hours in a market process: its own entry in `durations`, else `duration_h`."""
        return self.durations.get(process, self.duration_h)


@dataclass(frozen=True)
class Requirement:
    """A requirement row over a set of products in one location set, with a step demand curve. A product's clearing
    price is the sum of the duals of every requirement whose set contains it."""

    id: str
    products: frozenset[str]
    locations: str  # a LocationSet id, or an Area id (an area is a root location set)
    sense: Literal["min", "max"]
    quantity: str  # a parameter key or a reference (model.refs: series:, registry:, builder:)
    curve: str | None  # a step-curve id or builder name (builder:<name>)
    kind: Literal["cumulative", "zonal", "deliverability", "scenario", "mileage"] = "cumulative"

    def __post_init__(self):
        if isinstance(self.products, str):
            raise ModelError(f"Requirement {self.id!r}: products must be a set of product ids, not a string")
        object.__setattr__(self, "products", frozenset(self.products))
        finish(self)
        if not self.products:
            raise ModelError(f"Requirement {self.id!r}: names no product")
        _text(f"Requirement {self.id!r}", "locations", self.locations)
        _text(f"Requirement {self.id!r}", "quantity", self.quantity)


# ---- penalties, runs, passes -----------------------------------------------------------------------------------
@dataclass(frozen=True)
class PenaltyClass:
    """A constraint penalty shape: (from, $/MW) bands, `from` in % overload or margin MW by `basis`; `collective`
    applies the steps to all rows of one facility together (NYISO); `external` prices the row at another market's
    shadow price (M2M), named by a series key.

    v2: `band_keys` are the same bands with each price a parameter key, so one `Market` serves every day:
    `model.dated.resolve(market, table, day)` fills `bands` from them. With `band_keys`, `bands` may be empty; when
    both are given they start at the same points."""

    id: str
    bands: tuple[tuple[float, float], ...]
    basis: Literal["pct", "margin_mw"]
    collective: bool = False
    external: str | None = None
    band_keys: tuple[tuple[float, str], ...] = ()

    def __post_init__(self):
        finish(self)
        if not self.bands and not self.band_keys and self.external is None:
            raise ModelError(f"PenaltyClass {self.id!r}: no bands and no external price")
        for b in self.band_keys:
            if (len(b) != 2 or not isinstance(b[0], (int, float)) or isinstance(b[0], bool)
                    or not math.isfinite(b[0]) or b[0] < 0 or not isinstance(b[1], str) or not b[1].strip()):
                raise ModelError(f"PenaltyClass {self.id!r}: band_keys must be (from >= 0, parameter key) pairs")
        if any(b[0] <= a[0] for a, b in zip(self.band_keys, self.band_keys[1:])):
            raise ModelError(f"PenaltyClass {self.id!r}: band_keys starts must increase")
        if self.bands and self.band_keys and [b[0] for b in self.bands] != [b[0] for b in self.band_keys]:
            raise ModelError(f"PenaltyClass {self.id!r}: bands and band_keys start at different points")
        for b in self.bands:
            if len(b) != 2 or not all(isinstance(x, (int, float)) and math.isfinite(x) for x in b):
                raise ModelError(f"PenaltyClass {self.id!r}: bands must be (from, $/MW) number pairs")
            if b[0] < 0:
                raise ModelError(f"PenaltyClass {self.id!r}: a band starts below 0")
        if any(b[0] <= a[0] for a, b in zip(self.bands, self.bands[1:])):
            raise ModelError(f"PenaltyClass {self.id!r}: band starts must increase")


@dataclass(frozen=True)
class Horizon:
    """How far a run looks ahead, or a pass studies: a parameter key and the unit of its value (v2). Unit "steps":
    the value is the list of each interval's minutes, binding first, for unequal intervals."""

    key: str
    unit: Literal["intervals", "min", "h", "steps"] = "intervals"

    def __post_init__(self):
        finish(self)
        _text("Horizon", "key", self.key)


@dataclass(frozen=True)
class Run:
    """One optimization run: transforms applied to the problem, its penalty table, its integer policy, the run it
    takes commitments from, and the price components it publishes. v2: `horizon`, the run's look-ahead (IESO's RT
    dispatch, NYISO's RTC and RTD, CAISO's RTD), where v1 named it only as a transform."""

    id: str
    role: Literal["dispatch", "pricing", "adder"]
    transforms: tuple[str, ...]
    penalties: str  # a penalty table id (per run and constraint class)
    integers: Literal["free", "fixed", "relaxed"]
    from_run: str | None
    publishes: frozenset[str]  # components it sets, e.g. {"energy", "loss", "congestion"}
    horizon: Horizon | None = None

    def __post_init__(self):
        if isinstance(self.publishes, str):
            raise ModelError(f"Run {self.id!r}: publishes must be a set of component ids, not a string")
        object.__setattr__(self, "publishes", frozenset(self.publishes))
        finish(self)
        if self.horizon is not None and not isinstance(self.horizon, Horizon):
            raise ModelError(f"Run {self.id!r}: horizon must be a Horizon")
        if self.role == "pricing" and not self.from_run:
            raise ModelError(f"Run {self.id!r}: a pricing run must name its dispatch run (from_run)")
        if self.from_run == self.id:
            raise ModelError(f"Run {self.id!r}: takes its commitments from itself")


@dataclass(frozen=True)
class Pass:
    """One pass of a market process (a DA pass, an RT stage): its demand, commitment rule, runs, mitigation step, and
    whether it sets the settled prices. `process` groups passes into processes (default: "da" for `da_passes`, "rt"
    for `rt_chain`); exactly one pass per process sets prices (invariant 4).

    v2: `carry_da` names the day-ahead passes whose commitments a real-time pass honours as fixed inputs (MISO's LAC
    on DA and RAC, NYISO's RTC, CAISO's HASP, IESO's pre-dispatch); `carry_from` still names the pass of its own chain
    it continues from. `horizon` is the pass's study period (RTC's 2 h 15 min, a multi-day assessment)."""

    id: str
    demand: Literal["bids", "forecast_avg", "forecast_peak"]
    commitment: Literal["free", "carry"]
    carry_from: str | None
    runs: tuple[str, ...]
    mitigation: str | None
    sets_prices: bool
    process: str | None = None
    carry_da: tuple[str, ...] = ()
    horizon: Horizon | None = None

    def __post_init__(self):
        finish(self)
        if isinstance(self.carry_da, str):
            raise ModelError(f"Pass {self.id!r}: carry_da must be a tuple of pass ids, not a string")
        if self.horizon is not None and not isinstance(self.horizon, Horizon):
            raise ModelError(f"Pass {self.id!r}: horizon must be a Horizon")
        if self.commitment == "carry" and not self.carry_from:
            raise ModelError(f"Pass {self.id!r}: commitment 'carry' needs carry_from")
        if self.commitment == "free" and self.carry_from is not None:
            raise ModelError(f"Pass {self.id!r}: carry_from is set but commitment is 'free'")
        if not self.runs:
            raise ModelError(f"Pass {self.id!r}: has no runs")
        if not isinstance(self.sets_prices, bool):
            raise ModelError(f"Pass {self.id!r}: sets_prices must be a bool")


@dataclass(frozen=True)
class Rung:
    """One rung of a market's back-cast ladder: E0 exact decomposition ... E4 RT replay. `metric` and
    `bar` say what is scored and what passes; `needs` names the inputs; `config` is the harness's
    (`backcast.harness`)."""

    id: Literal["E0", "E1", "E2", "E3", "E4"]
    metric: str
    bar: str
    needs: tuple[str, ...] = ()
    config: Mapping[str, Any] = field(default_factory=FrozenMap)

    def __post_init__(self):
        finish(self)


# ---- aggregate-injection rows and the clock (v2) ----------------------------------------------------------------
@dataclass(frozen=True)
class InjectionRow:
    """An aggregate-injection row (the η_g rows): Σ c·injection over nodes, plus Σ c·flow
    over links, held within limits, its dual entering each node's price through its coefficient. MISO's Regional
    Directional Transfer (`kind="transfer"`, over the North/Central and South sets), IESO's one system NISL row
    (`"nisl"`, over every intertie link, `delta=True`: the change from the previous interval), NYISO's DNI rows
    (`"interchange"`), SPP's Instantaneous Load Capacity (`"capacity"`: Σ c·committed capacity over resources, at least
    `floor`, with no price).

    - `limit` bounds Σ c·x from above, `reverse_limit` bounds −Σ c·x (both positive magnitudes, parameter keys or
      references, as `Link.limit_ab` and `limit_ba`); `floor` is a minimum of Σ c·x (its value as it stands, not a
      magnitude). At least one; `floor` excludes `reverse_limit`. A `capacity` row needs `floor` and takes no limit,
      link or `delta`; its coefficients are on resources (offers), not nodes.
    - Coefficients: `sets` maps location sets (or areas) to the coefficient of every member node; `links` maps link
      ids to theirs; `members` names data that gives per-node coefficients directly. At least one of the three.
    - `penalty` names a `PenaltyClass` (None: the run's penalty table decides); `component` is the price component
      its dual enters ("congestion" for MISO's MCC, "nisl" for IESO's intertie price); `published` the constraint
      names the market publishes it under.

    `clearing.injection_rows_from_market` turns them into clearing rows on an interval."""

    id: str
    kind: Literal["transfer", "nisl", "interchange", "other", "capacity"]
    limit: str | None = None
    reverse_limit: str | None = None
    sets: Mapping[str, float] = field(default_factory=FrozenMap)
    links: Mapping[str, float] = field(default_factory=FrozenMap)
    members: str | None = None
    delta: bool = False
    penalty: str | None = None
    component: str = "congestion"
    published: tuple[str, ...] = ()
    title: str = ""
    floor: str | None = None

    def __post_init__(self):
        finish(self)
        owner = f"InjectionRow {self.id!r}"
        if self.limit is None and self.reverse_limit is None and self.floor is None:
            raise ModelError(f"{owner}: has neither a limit nor a reverse_limit")
        if self.floor is not None and self.reverse_limit is not None:
            raise ModelError(f"{owner}: floor and reverse_limit both bound it from below; give one")
        if self.kind == "capacity" and (self.floor is None or self.limit is not None or self.links or self.delta):
            raise ModelError(f"{owner}: a capacity row needs a floor and takes no limit, links or delta")
        for n in ("limit", "reverse_limit", "members", "penalty", "floor"):
            if getattr(self, n) is not None:
                _text(owner, n, getattr(self, n))
        _text(owner, "component", self.component)
        if not (self.sets or self.links or self.members):
            raise ModelError(f"{owner}: names no coefficients (sets, links or members)")
        for what in ("sets", "links"):
            for k, c in getattr(self, what).items():
                if not (isinstance(c, (int, float)) and not isinstance(c, bool) and math.isfinite(c)):
                    raise ModelError(f"{owner}: the coefficient of {what} {k!r} must be a finite number")
        if not isinstance(self.delta, bool):
            raise ModelError(f"{owner}: delta must be a bool")
        if self.delta and not self.links:
            raise ModelError(f"{owner}: delta=True (a change from the previous interval) needs links")


@dataclass(frozen=True)
class ProcessClock:
    """One market process's clock (v2): `interval` is the parameter key of its interval length in minutes,
    `cadence` the key of the minutes between its runs, `deadlines` {name: parameter key} of its daily deadlines
    (a bid close, a results posting), as the market's tables state them. `model.dated.clock_on` reads it on a day."""

    process: str
    interval: str
    cadence: str | None = None
    deadlines: Mapping[str, str] = field(default_factory=FrozenMap)

    def __post_init__(self):
        finish(self)
        _text("ProcessClock", "process", self.process)
        _text(f"ProcessClock {self.process!r}", "interval", self.interval)
        if self.cadence is not None:
            _text(f"ProcessClock {self.process!r}", "cadence", self.cadence)
        for n, k in self.deadlines.items():
            _text(f"ProcessClock {self.process!r}", f"deadlines[{n!r}]", k)


# ---- the market ------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Market:
    """A whole market definition. Construction checks invariants 2–4 and every cross-reference (validate.py)."""

    id: str
    title: str
    display_tz: str
    areas: tuple[Area, ...] = ()
    links: tuple[Link, ...] = ()
    locations: tuple[Location, ...] = ()
    weight_sets: tuple[WeightSet, ...] = ()
    products: tuple[Product, ...] = ()
    requirements: tuple[Requirement, ...] = ()
    penalty_classes: tuple[PenaltyClass, ...] = ()
    runs: tuple[Run, ...] = ()
    da_passes: tuple[Pass, ...] = ()
    rt_chain: tuple[Pass, ...] = ()
    components: tuple[Component, ...] = ()
    sources: tuple[str, ...] = ()  # the keys of the market's data sources (its published reports or hosts)
    ladder: tuple[Rung, ...] = ()
    docs: tuple[str, ...] = ()  # the market's agent docs, paths relative to its package
    location_sets: tuple[LocationSet, ...] = ()
    injection_rows: tuple[InjectionRow, ...] = ()  # v2: aggregate-injection rows
    clock: tuple[ProcessClock, ...] = ()  # v2: each process's interval, cadence and deadlines
    time_base: str | None = None  # v2: the timeline base id its tables' times are in (chatlmp_markets.timeline)
    currency: str = "USD"  # v2: ISO 4217 code of every price and money figure of this market; nothing is ever converted
    currency_key: str | None = None  # v2: the parameter key of the code in force on a day (`dated.resolve` fills `currency`)

    def __post_init__(self):
        finish(self)
        from .validate import check_market

        check_market(self)

    def area(self, id: str) -> Area:
        return _by_id(self.areas, id, "area", self.id)

    def run(self, id: str) -> Run:
        return _by_id(self.runs, id, "run", self.id)

    def product(self, id: str) -> Product:
        return _by_id(self.products, id, "product", self.id)

    def component(self, id: str) -> Component:
        return _by_id(self.components, id, "component", self.id)

    def location(self, id: str) -> Location:
        return _by_id(self.locations, id, "location", self.id)

    def processes(self) -> dict[str, tuple[Pass, ...]]:
        """Passes grouped by market process, in order: {"da": (...), "rt": (...), ...}."""
        out: dict[str, list[Pass]] = {}
        for default, chain in (("da", self.da_passes), ("rt", self.rt_chain)):
            for p in chain:
                out.setdefault(p.process or default, []).append(p)
        return {k: tuple(v) for k, v in out.items()}

    def price_setter(self, process: str) -> Pass:
        """The one pass of `process` that sets its prices."""
        return next(p for p in self.processes()[process] if p.sets_prices)


def _by_id(items, id: str, what: str, market: str):
    for x in items:
        if x.id == id:
            return x
    raise KeyError(f"market {market!r} has no {what} {id!r}; it has: {', '.join(x.id for x in items) or 'none'}")


# ---- price outputs (invariant 5) -------------------------------------------------------------------------------
@dataclass(frozen=True)
class Dual:
    """One dual of a solved run, with whether a penalty band (not redispatch) priced it. v2: `in_lmp=False` marks a
    dual that stays out of every LMP component (PJM's stability limits, written as unit output caps: kind
    `unit_cap`)."""

    id: str
    kind: Literal["balance", "constraint", "requirement", "link", "aggregate", "unit_cap"]
    value: float
    penalty_priced: bool
    in_lmp: bool = True

    def __post_init__(self):
        finish(self)
        if not isinstance(self.in_lmp, bool):
            raise ModelError(f"Dual {self.id!r}: in_lmp must be a bool, not {self.in_lmp!r}")
        if not isinstance(self.penalty_priced, bool):
            raise ModelError(f"Dual {self.id!r}: penalty_priced must be a bool, not {self.penalty_priced!r}")
        if not isinstance(self.value, (int, float)) or isinstance(self.value, bool):
            raise ModelError(f"Dual {self.id!r}: value must be a number")


@dataclass(frozen=True)
class PriceOutput:
    """Prices of one market interval from one run. `stamp` identifies the inputs and code that produced them (the
    back-cast's row stamp); `params_as_of` is the operating day the parameter table was read at; `prices` maps a
    location id to {component id, or "lmp" for the total: $/MWh}; every dual says whether it was penalty-priced."""

    market: str
    run: str
    interval_end: datetime  # timezone-aware UTC (timeline: canonical UTC interval ends)
    stamp: str
    params_as_of: date
    prices: Mapping[str, Mapping[str, float]]
    duals: tuple[Dual, ...] = ()

    def __post_init__(self):
        finish(self)
        _text("PriceOutput", "market", self.market)
        _text("PriceOutput", "run", self.run)
        _text("PriceOutput", "stamp", self.stamp)
        if not _is_day(self.params_as_of):
            raise ModelError(f"PriceOutput: params_as_of must be a date, not {self.params_as_of!r}")
        t = self.interval_end
        if not isinstance(t, datetime) or t.tzinfo is None or t.utcoffset() != timedelta(0):
            raise ModelError(f"PriceOutput: interval_end must be a timezone-aware UTC datetime, not {t!r}")
        for d in self.duals:
            if not isinstance(d, Dual):
                raise ModelError(f"PriceOutput: duals must be Dual records, not {d!r}")
        ids = [(d.kind, d.id) for d in self.duals]
        if len(set(ids)) != len(ids):
            raise ModelError("PriceOutput: a dual appears twice")
        for loc, comps in self.prices.items():
            if not isinstance(comps, Mapping):
                raise ModelError(f"PriceOutput: prices[{loc!r}] must map component ids to values")

    @property
    def penalty_priced(self) -> dict[tuple[str, str], bool]:
        """{(kind, id): penalty_priced} over every dual."""
        return {(d.kind, d.id): d.penalty_priced for d in self.duals}

    @property
    def outside_lmp(self) -> tuple[tuple[str, str], ...]:
        """(kind, id) of every dual that stays out of the LMP (v2, `Dual.in_lmp`)."""
        return tuple((d.kind, d.id) for d in self.duals if not d.in_lmp)


__all__ = ["Citation", "Param", "Reference", "Area", "Link", "Location", "LocationSet", "WeightSet", "Product",
           "Requirement", "PenaltyClass", "Run", "Pass", "Rung", "Market", "Dual", "PriceOutput", "Confidence",
           "Component", "ModelError", "FrozenMap", "Horizon", "InjectionRow", "ProcessClock"]
