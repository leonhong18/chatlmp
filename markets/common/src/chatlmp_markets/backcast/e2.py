"""Rung E2, the copper-plate energy price, for located and masked markets.

One copper plate per hour: each area is one node with its fixed demand, the areas are joined by their links, and the
supply clears on `clearing.Problem`. What differs is where the supply comes from:
- **Located** (`E2Hour.located`, ERCOT's kind): named offers, placed and committed by what the market publishes.
- **Masked** (`E2Source.masked`): the day's `MaskedDay`, its commitment inferred (`commitment.infer_commitment`) from
  the published aggregates, then spread by `SupplyMap`: `attributed`, `placed`, or one `aggregate` curve when no
  placement exists. Variant `commitment="all_on"` is the control: every offer eligible and no minimum held, as in SPP's crude copper
  plate.

**A market plugs in** with an `E2Source` (its files, inputs and published values) and gets an `HourModel`: `E2Model`
works with the `Harness` and `markets.backcast`, and `E2Model.scored_metrics()` is what `MarketData.scored("E2")`
returns.

**The rows** (one per hour): `hour`, `hour_class` (from published facts only, never the model's answer),
`solve_status`, `supply_mode`, `commitment_status` and `commitment_gap` (the inference MIP's relative gap when it
stopped: `markets.backcast` gives a reason for hours whose commitment did not solve to optimality, with the largest
gap), then a model and published column for each metric: `lam:<area>`
and `pub_lam:<area>`, `mcp:<product>@<area>` and `pub_mcp:...`, and for the aggregates `<measure>:<area>` and
`pub:<measure>:<area>`. `at_cap:<area>` is 1 where the model priced the area at its price cap (short of supply): the
hour class stays the published one, and `markets.backcast` counts these hours in a note.

**What is fitted.** Under an inferred commitment the capacity, generation and cleared reserves are the inference's
targets (`commitment.py`), so their scores say how well the fit met them, not that the model predicts them:
`fitted_metrics(variant)` names them and `markets.backcast` scores them as `fitted:<metric>`. λ and the MCPs are out
of sample. A metric that is an identity of the model's own inputs whatever the commitment (generation, where demand
and net interchange are the published row's) is named by `balance_metrics(variant)` and scored as
`balance:<metric>`, ahead of `fitted:`: its error is the published balance gap, never a test of the model.

**The aggregates of a re-cleared hour.** Capacity available is the commitment's; generation and cleared reserves are
the LP's; net interchange is the links' flows plus the fixed schedules (so it is informative only where the links
are endogenous: `commitment.score_aggregates` scores it for the inference as generation minus demand).

**Reserves.** A product with offers clears on them. Where no product of a requirement has an offer (SPP publishes no
reserve MW per code), every committed MW above the floor can hold its online-only products at no cost, so the cleared
MW are withheld from energy; those products' MCPs are an opportunity cost, not comparable with the published price, so
they are not scored. A requirement any of whose products is offered (CAISO's Spin requirement, met by Reg Up and Spin)
is met by the offers alone, so a shortage of them prices at its demand curve; a requirement with nothing offered that
shares a product with such a one (CAISO's Reg Up requirement beside it) is left out (`meta["unmodelled"]`), since free
headroom on that product would serve both. A requirement
nothing offers for and offline resources could meet is left out (`meta["unmodelled"]`, reported as missing, not zero):
the offline MW are not known here. Pooled areas' requirements on the same products add up when their areas are
disjoint; nested ones stay separate rows.

**A solve that fails** leaves its row's prices missing, so the hour is dropped from the scores: `solve_status` says so
and a bar's `min_n` catches it.

**Missing inputs.** An input that is missing or unreadable is never cleared as if it were zero or present. An hour is
not cleared, and its row says what it lacks in `missing` (empty when nothing is), with `solve_status` `missing_input`
and every model column missing, when:
- the source says so: `E2Hour.missing` names each input it could not read for that hour (a market package sets it
  instead of defaulting the value to 0);
- an area's demand is absent (and it has no bids) or not a finite number;
- the commitment inference had no generation target for the hour (`InferredCommitment.missing`: a fit group member
  published neither generation nor demand with net interchange), so the commitment is not fitted to what ran.
The published columns stay. `markets.backcast` names these hours and what each lacked, apart from failed solves.

**The stamp** (`backcast/stamps.py`, "What a stamp covers"). `engine_sources()` is every module this rung, the model's
class and the source's class reach by import, inside this package, the source's package and the core's solver path
(`CORE`: its HiGHS runner and case model, not its agent or plug-in plumbing), plus the market's parameter tables (its
package's `params/*.csv`, and the folder its `MarketData.params_dir()` names, where a checkout keeps them), plus
anything the source's `engine_sources()` names beyond them. The missing-input rule and the commitment cache sit in
`run_hours` and `_commitment`: a subclass that overrides `_row` keeps both; one that overrides `run_hours` must call
`missing_inputs`, `_commitment` and `_unscored` itself. `inputs_key` adds
under `e2_model` what this model decides about the rows: the source's areas and products, `mcp_keys`, and the hour
classifier as the day sees it. So a corrected parameter, rule, parser or clearing module re-clears the stored hours,
and so does a flagged window over the day.

**Inference is per day and a day may be split over tasks.** `run_hours` keeps the day's commitment on the instance
(last day only), keyed on the day's stamp, so changed inputs in a live process are inferred again; inference is
deterministic on a single thread unless `time_limit` cuts it off: split tasks in a process pool each solve it once
more, at a cost in time, not in consistency.
"""
from __future__ import annotations

import datetime as dt
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal, Protocol, runtime_checkable

import pandas as pd

from ..clearing.problem import AreaSpec, Bid, LinkSpec, Node, Offer, Problem, Solution, SolveOptions
from ..clearing.reserves import DemandCurve, ReserveOffer, ReserveRequirement
from ..model._frozen import FrozenMap, finish
from ..model.records import Product
from . import commitment as C
from .commitment import RESERVE, InferenceOptions, InferredCommitment
from .masked import POOL, Key, MaskedDay, MaskedError, Placement, SupplyMap, aggregate_curve, scaled
from .scoreboard import HourClassifier
from .stamps import classifier_key, module_sources, package_data, source_hash, stamp as make_stamp

Measure = Literal["capacity_available", "generation", "net_interchange"]
MEASURES: tuple[Measure, ...] = ("capacity_available", "generation", "net_interchange")
MISSING_INPUT = "missing_input"  # the `solve_status` of an hour not cleared because an input is missing
MODEL_KEY = "e2_model"           # the stamp input E2Model adds beside the source's (module docstring, "The stamp")
CORE = ("chatlmp.engine", "chatlmp.model")  # the core's part a cleared price depends on (its HiGHS runner and case model)


def _market_tables(market: str) -> dict[str, Path]:
    """The parameter CSVs of a loaded market, where its `MarketData.params_dir()` reads them (the folder `params.load`
    reads: its `*.csv`). Empty when the market is not loaded (a model used on its own) or names no folder."""
    from ..data import data_for

    try:
        d = data_for(market)
    except KeyError:
        return {}
    folder = d.params_dir()
    if folder is None or not Path(folder).is_dir():
        return {}
    return {f"{market}:params/{p.name}": p for p in sorted(Path(folder).glob("*.csv")) if p.is_file()}


@dataclass(frozen=True)
class E2Options:
    """A variant: `commitment` is `inferred` or `all_on` for a masked market (a located market's commitment is
    whatever its `located` offers carry)."""

    commitment: Literal["inferred", "all_on"] = "inferred"
    inference: InferenceOptions = InferenceOptions()
    solve_time_limit: float = 120.0

    def __post_init__(self):
        finish(self)


@dataclass(frozen=True)
class E2Hour:
    """One hour's copper-plate inputs and published values. A node of the plate is named for its area: `Offer.node`,
    `Bid.node` and a requirement's `nodes` are area ids. `demand` is fixed MW per area; `fixed` a net export (+) per
    area held fixed (external schedules). `published_lambda` is per area; `published_mcp` is keyed `<product>@<area>`.
    `binding` and `penalty_priced` come from the market's published constraint data and set the hour class.
    `missing` names each input the source could not read for this hour ("demand:<area>", or words such as "external
    flow: no row for HE6"): the hour is then not cleared and its row says so (module docstring, "Missing inputs")."""

    hour: int
    interval_end: dt.datetime
    areas: tuple[AreaSpec, ...]
    demand: Mapping[str, float]
    bids: tuple[Bid, ...] = ()
    links: tuple[LinkSpec, ...] = ()
    fixed: Mapping[str, float] = field(default_factory=FrozenMap)
    located: tuple[Offer, ...] = ()
    products: tuple[Product, ...] = ()
    requirements: tuple[ReserveRequirement, ...] = ()
    reserve_offers: tuple[ReserveOffer, ...] = ()
    published_lambda: Mapping[str, float] = field(default_factory=FrozenMap)
    published_mcp: Mapping[str, float] = field(default_factory=FrozenMap)
    binding: int = 0
    penalty_priced: bool = False
    missing: tuple[str, ...] = ()

    def __post_init__(self):
        finish(self)
        if isinstance(self.missing, str):
            raise ValueError(f"E2Hour {self.hour}: missing is a tuple of input names, not one string")

    @property
    def area_ids(self) -> tuple[str, ...]:
        return tuple(a.id for a in self.areas)


def missing_inputs(hour: E2Hour) -> tuple[str, ...]:
    """What `hour` lacks for a copper-plate price: its own `missing`, each area whose demand is absent (with no bids)
    or not a finite number, and each fixed schedule that is not a finite number. Empty when it has everything."""
    out = list(hour.missing)
    bid_areas = {b.node for b in hour.bids}
    for a in hour.areas:
        v = hour.demand.get(a.id)
        if (v is None and a.id not in bid_areas) or (v is not None and not _finite(v)):
            out.append(f"demand:{a.id}")
        f = hour.fixed.get(a.id)
        if f is not None and not _finite(f):
            out.append(f"fixed schedule:{a.id}")
    return tuple(dict.fromkeys(out))


def _finite(v) -> bool:
    try:
        return math.isfinite(float(v))
    except (TypeError, ValueError):
        return False


@runtime_checkable
class E2Source(Protocol):
    """What a market gives E2. `areas` are the plate's areas and `products` the reserve product ids it scores (the
    columns must exist on every day, so the scoreboard's metrics do not change with the data).

    Optional methods (a missing or None answer means the market has no such data):
        masked(day) -> MaskedDay: a masked market's offers. None: a located market.
        aggregates(day) -> DataFrame: the published aggregates (`commitment.check_aggregates`).
        placement(day) -> Placement: where public fleet data puts the supply.
        areas_of() -> {published attribution: area}, where the names differ.
    """

    market: str
    areas: tuple[str, ...]
    products: tuple[str, ...]

    def engine_sources(self) -> Mapping[str, str | Path]: ...
    def days(self) -> Sequence[dt.date]: ...
    def hours(self, day: dt.date) -> Sequence[int]: ...
    def inputs_key(self, day: dt.date) -> Mapping[str, Any] | None: ...
    def hour(self, day: dt.date, hour: int) -> E2Hour: ...


def _fragment_id(key: Key, area: str) -> str:
    return f"{key[0]}#{key[1]}@{area}"


def copper_plate(hour: E2Hour, stack: MaskedDay | None, supply: SupplyMap | None,
                 on: Mapping[Key, bool] | None) -> tuple[Problem, dict[str, Any]]:
    """The hour's clearing problem, and what `E2Model` reads back: `{"mode", "capacity": {area: MW}, "generators":
    {offer id: area}, "withheld": {products held at no cost}, "unmodelled": {products left out}}`. `on` is the commitment (None: every offer)."""
    pooled = supply is not None and supply.pooled
    node = (lambda a: POOL) if pooled else (lambda a: a)
    p = Problem()
    demand: dict[str, float] = {}
    no_demand = [a.id for a in hour.areas if a.id not in hour.demand and not any(b.node == a.id for b in hour.bids)]
    if no_demand:
        raise ValueError(f"hour {hour.hour}: no demand given for areas {no_demand}: a copper-plate price needs each one")
    for a in hour.areas:
        if pooled and POOL not in p.areas:
            p.add_area(AreaSpec(POOL, offset=sum(x.offset for x in hour.areas), price_cap=a.price_cap,
                                price_floor=a.price_floor))
        elif not pooled:
            p.add_area(a)
        demand[node(a.id)] = demand.get(node(a.id), 0.0) + float(hour.demand.get(a.id, 0.0)) \
            + float(hour.fixed.get(a.id, 0.0))
    for n, mw in demand.items():
        p.add_node(Node(n, n, load=mw))
    if not pooled:
        for l in hour.links:
            p.add_link(l)
    meta: dict[str, Any] = {"mode": "located", "capacity": {n: 0.0 for n in demand}, "generators": {}, "withheld": set()}
    res_offers: list[ReserveOffer] = list(hour.reserve_offers)
    for o in hour.located:
        o = replace(o, node=POOL) if pooled else o
        p.add_offer(o)
        area = p.nodes[o.node].area
        meta["generators"][o.id] = area
        if o.three_part is None or o.three_part.status != "off":
            meta["capacity"][area] += o.hi
    for b in hour.bids:
        p.add_bid(Bid(b.id, node(b.node), b.curve, b.max_mw, b.min_mw) if pooled else b)

    fragments: dict[str, float] = {}  # offer id -> MW a free reserve award could hold
    if stack is not None:
        meta["mode"] = supply.mode(stack)
        offers = stack.at(hour.hour)
        physical = [o for o in offers if not o.virtual and o.status != "unavailable"]
        if on is None:  # the control: every offer eligible, no minimum held
            physical = [replace(o, eco_min=None) for o in physical]
        else:
            physical = [o for o in physical if on.get(o.key, False)]
        virtual = [o for o in offers if o.virtual and o.status != "unavailable"]
        if meta["mode"] == "aggregate":
            sum_ = aggregate_curve(physical)
            for o in physical:
                for a, s in supply.shares_for(o.area).items():
                    meta["capacity"][a] += o.cap * s
            if sum_.top > 0:
                a = supply.nodes[0]
                curve = sum_.shifted()
                offer = Offer("aggregate", a, curve=curve, min_mw=sum_.floor, max_mw=sum_.top, min_cost=sum_.floor_cost) \
                    if curve is not None else Offer("aggregate", a, curve=_flat(sum_.floor), min_mw=sum_.floor,
                                                    max_mw=sum_.floor, min_cost=sum_.floor_cost)
                p.add_offer(offer)
                meta["generators"]["aggregate"] = a
                fragments["aggregate"] = sum_.top - sum_.floor
        else:
            for o in physical:
                for a, s in supply.shares_for(o.area).items():
                    oid = _fragment_id(o.key, a)
                    p.add_offer(Offer(oid, a, curve=scaled(o.curve, s), min_mw=o.floor * s, max_mw=o.cap * s))
                    meta["generators"][oid] = a
                    meta["capacity"][a] += o.cap * s
                    fragments[oid] = (o.cap - o.floor) * s
                    for pid, price in o.reserve.items():
                        res_offers.append(ReserveOffer(oid, pid, o.reserve_mw.get(pid, o.cap - o.floor) * s, price))
        for o in virtual:
            for a, s in supply.shares_for(o.area).items():
                p.add_offer(Offer(f"virtual:{_fragment_id(o.key, a)}", a, curve=scaled(o.curve, s)))
    for pr in hour.products:
        p.add_product(pr)
    requirements = _pooled_requirements(hour.requirements) if pooled else list(hour.requirements)
    offered = {o.product for o in res_offers}
    published = set(offered)  # what the market's own offers supply (never the free headroom below)
    # a requirement the market's offers serve (a cascade where one product is bid and another is not) is met by those
    # offers only; free headroom on any of its products would fill it at $0 and hide its shortage price
    served = frozenset().union(*[r.products for r in requirements if r.products & published])
    kinds = {pr.id: pr for pr in hour.products}
    meta["unmodelled"] = set()
    for r in requirements:
        if not r.products & offered and any(kinds[x].offline for x in r.products):
            meta["unmodelled"] |= set(r.products)  # nothing offers for it, and offline MW could meet it
            continue
        if r.products & published:
            p.add_requirement(r)
            continue
        if r.products & served:  # nothing offers for it, and free headroom here would also serve a served one
            meta["unmodelled"] |= set(r.products - published)
            continue
        p.add_requirement(r)
        for pid in sorted(r.products - offered):
            if kinds[pid].offline:
                continue
            meta["withheld"].add(pid)
            offered.add(pid)
            for oid, mw in fragments.items():
                if mw > 0:
                    res_offers.append(ReserveOffer(oid, pid, mw, 0.0))
    meta["unmodelled"] -= {o.product for o in res_offers}
    for o in res_offers:
        p.add_reserve_offer(o)
    return p, meta


def _pooled_requirements(reqs: Sequence[ReserveRequirement]) -> list[ReserveRequirement]:
    """Requirements on one pool: those over the same products and sense on disjoint areas add up; a system-wide or
    nested requirement stays its own row (the nested one only binds the pool as a whole)."""
    groups: dict[tuple, list[ReserveRequirement]] = {}
    for r in reqs:
        groups.setdefault((r.products, r.sense), []).append(r)
    out: list[ReserveRequirement] = []
    for group in groups.values():
        areal = [r for r in group if r.nodes is not None]
        disjoint = sum(len(r.nodes) for r in areal) == len(frozenset().union(*[r.nodes for r in areal])) if areal else False
        if len(areal) < 2 or not disjoint:
            out += [replace(r, nodes=frozenset({POOL}) if r.nodes is not None else None) for r in group]
            continue
        out += [r for r in group if r.nodes is None]
        first = areal[0]
        out.append(ReserveRequirement("+".join(r.id for r in areal), first.products, first.sense,
                                      sum(r.quantity for r in areal), _summed_curve(areal), frozenset({POOL}),
                                      first.location, None, first.kind))
    return out


def _summed_curve(reqs: Sequence[ReserveRequirement]) -> DemandCurve | None:
    """The horizontal sum of the requirements' step curves, in MW (a requirement with no curve adds only hard MW)."""
    if all(r.curve is None for r in reqs):
        return None
    viol, beyond = [], []
    for r in reqs:
        if r.curve is not None:
            v, b = r.curve.resolve(r.quantity, r.sense)
            viol += v
            beyond += b
    viol.sort(key=lambda x: x[1])
    upto = next((i for i, (w, _) in enumerate(viol) if math.isinf(w)), None)  # nothing lies past an unbounded step
    return DemandCurve(tuple(viol if upto is None else viol[:upto + 1]), tuple(sorted(beyond, key=lambda x: -x[1])))


def _flat(mw: float):
    from ..clearing.curves import Curve

    return Curve(((mw, 0.0),), "slope")


class E2Model:
    """A market's E2 rung as a back-cast `HourModel` (module docstring). `variants` maps names to `E2Options`."""

    def __init__(self, source: E2Source, *, variants: Mapping[str, E2Options] | None = None, default_variant: str = "inferred",
                 classifier: HourClassifier | None = None, mcp_keys: Sequence[str] = ()):
        self.source = source
        self.market = source.market
        self.variants = dict(variants or {"inferred": E2Options(), "all_on": E2Options(commitment="all_on")})
        self.default_variant = default_variant
        self.classifier = classifier or HourClassifier()
        self.mcp_keys = tuple(mcp_keys)
        self._last: dict[str, tuple[str, InferredCommitment | None]] = {}  # variant -> (the day's stamp, commitment)
        self._inp: tuple | None = None  # (day, hour, E2Hour) while `run_hours` clears that hour

    # -- the protocol ----------------------------------------------------------------------------------------------
    def engine_sources(self) -> Mapping[str, str | Path]:
        """Every file a stored row depends on (module docstring, "The stamp"): the modules this rung, this model's
        class and the source's class reach by import (this package, the core, the market's package), the market
        package's parameter tables, and whatever else the source's `engine_sources()` names."""
        mods = list(dict.fromkeys([__name__, type(self).__module__, type(self.source).__module__]))
        tops = {m.split(".")[0] for m in mods}
        files: dict[str, str | Path] = dict(module_sources(*mods, within={*CORE, "chatlmp_markets", *tops}))
        seen = {Path(p).resolve() for p in files.values()}
        extra = {}
        for top in sorted(tops - {"chatlmp_markets", "chatlmp"}):
            extra |= package_data(top)  # the market's params/*.csv inside its package (an installed wheel)
        extra |= _market_tables(self.market)  # and where its MarketData reads them (a checkout keeps them at the root)
        extra |= {str(k): v for k, v in dict(self.source.engine_sources()).items()}
        for name, p in extra.items():
            if Path(p).resolve() not in seen:
                seen.add(Path(p).resolve())
                files[name] = p
        return files

    def days(self):
        return self.source.days()

    def hours(self, day):
        return self.source.hours(day)

    def inputs_key(self, variant, day):
        key = self.source.inputs_key(day)
        if key is None:
            return None
        if MODEL_KEY in key:
            raise ValueError(f"E2 {self.market}: the source's inputs_key uses the name {MODEL_KEY!r}, which E2Model "
                             f"adds itself")
        return {**key, MODEL_KEY: {"areas": list(self.source.areas), "products": list(self.source.products),
                                   "mcp_keys": list(self.mcp_keys), "classifier": classifier_key(self.classifier, day)}}

    def stamp(self, variant, day) -> str | None:
        """The day's stamp as the harness computes it (None when the day has no inputs)."""
        inputs = self.inputs_key(variant, day)
        if inputs is None:
            return None
        return make_stamp(source_hash(self.engine_sources()), self.variants[variant], inputs)

    def run_hours(self, variant, day, hours):
        opt = self.variants[variant]
        stack = self._masked(day)
        pub = self._aggregates(day)
        supply = self._supply(day, stack)
        inferred = self._commitment(variant, opt, day, stack, pub, supply) if stack is not None else None
        lost = getattr(inferred, "missing", None) or {}
        rows = []
        for h in hours:
            inp = self.source.hour(day, h)
            self._inp = (day, h, inp)  # the base `_row` reads it rather than asking the source again
            try:
                # an hour with a missing input takes the shared row, even under a subclass's own `_row` (PJM's)
                row = (E2Model._row if missing_inputs(inp) else type(self)._row)(self, opt, day, h, stack, supply,
                                                                                inferred, pub)
            finally:
                self._inp = None
            row.setdefault("missing", "")  # a subclass's own `_row` may not write it
            rows.append(self._unscored(row, lost[h]) if h in lost else row)
        return rows

    def _unscored(self, row: dict, missing: Sequence[str]) -> dict:
        """A row whose hour lacks an input: every model column missing, the published ones kept, and what it lacks."""
        out = dict(row)
        for model_col, _ in self.scored_metrics().values():
            if model_col in out:
                out[model_col] = math.nan
        out["missing"] = "; ".join(dict.fromkeys([*filter(None, str(row.get("missing", "")).split("; ")), *missing]))
        out["solve_status"] = MISSING_INPUT
        return out

    # -- pieces ------------------------------------------------------------------------------------------------------
    def _masked(self, day):
        fn = getattr(self.source, "masked", None)
        return fn(day) if fn is not None else None

    def _aggregates(self, day):
        fn = getattr(self.source, "aggregates", None)
        return fn(day) if fn is not None else None

    def _supply(self, day, stack):
        if stack is None:
            return None
        place = getattr(self.source, "placement", None)
        placement: Placement | None = place(day) if place is not None else None
        amap = getattr(self.source, "areas_of", None)
        return SupplyMap.of(self.source.areas, placement, stack, amap() if amap is not None else None)

    def _commitment(self, variant, opt, day, stack, pub, supply):
        if opt.commitment == "all_on":
            return None
        key = self.stamp(variant, day)  # changed inputs, tables or code: inferred again, never reused
        last = self._last.get(variant)
        if key is not None and last is not None and last[0] == key:
            return last[1]
        if pub is None:
            raise MaskedError(f"E2 {self.market}: variant {variant!r} infers commitment on {day}, and the market "
                              f"gives no published aggregates for it")
        products = self._products(day)
        inferred = C.infer_commitment(stack, pub, supply, products=products, options=opt.inference)
        if key is not None:
            self._last[variant] = (key, inferred)
        return inferred

    def _products(self, day) -> tuple[Product, ...]:
        first = self.source.hours(day)[0]
        return self.source.hour(day, first).products

    def _row(self, opt, day, h, stack, supply, inferred, pub) -> dict:
        memo = getattr(self, "_inp", None)
        inp = memo[2] if memo is not None and memo[:2] == (day, h) else self.source.hour(day, h)
        on = inferred.on(h) if inferred is not None else None
        missing = missing_inputs(inp)
        if missing:  # never cleared as if the input were zero (module docstring, "Missing inputs")
            p, sol = Problem(), _NOT_CLEARED
            meta = {"mode": supply.mode(stack) if stack is not None else "located", "capacity": {}, "generators": {},
                    "withheld": set(), "unmodelled": set()}
        else:
            p, meta = copper_plate(inp, stack, supply, on)
            sol = p.solve(SolveOptions(time_limit=float(opt.solve_time_limit)))
        known = [float(v) for v in inp.published_lambda.values() if v is not None and math.isfinite(float(v))]
        energy = max(known) if known else None
        row: dict[str, Any] = {
            "hour": h, "solve_status": sol.status, "supply_mode": meta["mode"],
            "hour_class": self.classifier.classify(inp.interval_end, binding=inp.binding, energy=energy,
                                                   penalty_priced=inp.penalty_priced),
            "commitment_status": inferred.solver_status if inferred is not None else "",
            "commitment_gap": inferred.mip_gap if inferred is not None else math.nan,
            "missing": "; ".join(missing)}
        pooled = supply is not None and supply.pooled
        caps = {x.id: x.price_cap for x in inp.areas}
        for a in self.source.areas:
            row[f"lam:{a}"] = _value(sol, sol.lam.get(POOL if pooled else a))
            row[f"pub_lam:{a}"] = _opt(inp.published_lambda.get(a))
            cap = caps.get(a) if not pooled else next((c for c in caps.values() if c is not None), None)
            row[f"at_cap:{a}"] = float(cap is not None and math.isfinite(row[f"lam:{a}"]) and row[f"lam:{a}"] >= cap - 1e-6)
        for key in self.mcp_keys:
            pid, _, at = key.partition("@")
            priced = sol.ok and pid not in meta["withheld"] and pid not in meta.get("unmodelled", ()) and at in p.nodes
            row[f"mcp:{key}"] = sol.mcp(pid, at) if priced else math.nan
            row[f"pub_mcp:{key}"] = _opt(inp.published_mcp.get(key))
        self._aggregate_columns(row, inp, sol, meta, pub, pooled)
        return row

    def _aggregate_columns(self, row, inp, sol, meta, pub, pooled) -> None:
        """The aggregates of the re-cleared hour beside the published ones, on the clearing's areas."""
        nodes = (POOL,) if pooled else self.source.areas
        for a in (*self.source.areas, POOL):
            for m in (*MEASURES, *[f"{RESERVE}{x}" for x in self.source.products]):
                row[f"{m}:{a}"] = math.nan
                row[f"pub:{m}:{a}"] = math.nan
        cell = {}
        if pub is not None and len(pub):
            on_nodes = C._on_nodes(pub, SupplyMap(self.source.areas, pooled=pooled))
            cell = on_nodes[on_nodes.hour == inp.hour].set_index("area").to_dict("index")
        if not sol.ok:
            return
        gen = {a: 0.0 for a in nodes}
        for oid, a in meta["generators"].items():
            gen[a] += sol.dispatch.get(oid, 0.0)
        flows = {a: float(inp.fixed.get(a, 0.0)) for a in inp.area_ids} if not pooled else \
            {POOL: float(sum(inp.fixed.values()))}
        for l in (inp.links if not pooled else ()):
            f = sol.flows.get(l.id, 0.0)
            flows[l.a] = flows.get(l.a, 0.0) + f
            flows[l.b] = flows.get(l.b, 0.0) - f
        reserve: dict[tuple[str, str], float] = {}
        for (rid, pid), mw in sol.reserve.items():
            a = meta["generators"].get(rid)
            if a is not None:
                reserve[(pid, a)] = reserve.get((pid, a), 0.0) + mw
        for a in nodes:
            row[f"capacity_available:{a}"] = meta["capacity"].get(a, math.nan)
            row[f"generation:{a}"] = gen.get(a, math.nan)
            row[f"net_interchange:{a}"] = flows.get(a, math.nan)
            for x in self.source.products:
                row[f"{RESERVE}{x}:{a}"] = math.nan if x in meta["unmodelled"] else reserve.get((x, a), 0.0)
            pubrow = cell.get(a, {})
            for m in (*MEASURES, *[f"{RESERVE}{x}" for x in self.source.products]):
                row[f"pub:{m}:{a}"] = _opt(pubrow.get(m))

    def fitted_metrics(self, variant: str) -> tuple[str, ...]:
        """The scored metrics (patterns) that `variant`'s commitment inference was fitted to: the committed capacity
        (unless `InferenceOptions.fit_capacity` is off), generation and the cleared reserves. Their errors measure the
        fit, not the model, so `markets.backcast` scores them as `fitted:<metric>`. Empty for a variant that infers
        nothing (`all_on`) and for a located market."""
        opt = self.variants.get(variant)
        if opt is None or opt.commitment != "inferred" or getattr(self.source, "masked", None) is None:
            return ()
        return (*(("capacity_available:*",) if opt.inference.fit_capacity else ()), "generation:*", f"{RESERVE}*")

    def balance_metrics(self, variant: str) -> tuple[str, ...]:
        """The scored metrics (patterns) that are an identity of the model's own inputs under `variant`, whatever the
        commitment: a market whose demand and net interchange are fixed from the published row clears generation to
        their sum (SPP's plate), so that error shows the published balance gap, never the model. `markets.backcast`
        scores them as `balance:<metric>`, ahead of `fitted:`. A market package overrides this; the shared default
        names none."""
        return ()

    def scored_metrics(self) -> dict[str, tuple[str, str]]:
        """{metric: (model column, published column)}: what `MarketData.scored("E2")` returns."""
        out: dict[str, tuple[str, str]] = {f"lambda:{a}": (f"lam:{a}", f"pub_lam:{a}") for a in self.source.areas}
        out |= {f"mcp:{k}": (f"mcp:{k}", f"pub_mcp:{k}") for k in self.mcp_keys}
        for a in (*self.source.areas, POOL):
            for m in (*MEASURES, *[f"{RESERVE}{x}" for x in self.source.products]):
                out[f"{m}:{a}"] = (f"{m}:{a}", f"pub:{m}:{a}")
        return out


@dataclass(frozen=True)
class _NotCleared:
    """Stands in for the `Solution` of an hour not cleared because an input is missing."""

    status: str = MISSING_INPUT
    ok: bool = False
    lam: Mapping[str, float] = field(default_factory=FrozenMap)


_NOT_CLEARED = _NotCleared()


def _value(sol: Solution, v: float | None) -> float:
    return float(v) if sol.ok and v is not None else math.nan


def _opt(v) -> float:
    return math.nan if v is None or pd.isna(v) else float(v)


__all__ = ["E2Hour", "E2Model", "E2Options", "E2Source", "MISSING_INPUT", "copper_plate", "missing_inputs"]
