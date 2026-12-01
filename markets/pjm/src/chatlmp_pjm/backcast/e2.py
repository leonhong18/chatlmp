"""Rung E2 for PJM: the copper-plate system energy price from masked offers, with inferred commitment and the
day-ahead market's own runs.

**The supply.** `energy_market_offers` carries masked codes with no location and no awards. Offers are never attributed
to a unit or a location: `MaskedOffer.area` stays None, the
area is the one PJM area, and nothing here reads a code except as an opaque key.

**The commitment** is inferred from the published aggregates by the shared `infer_commitment` (variant `inferred`);
`all_on` is the control. Each hour is then cleared by the market's own day-ahead runs, `graph.backcast`:
- the dispatch runs (`da_rsc`, `da_spd`, $30,000 penalty table) give the MW;
- the pricing run (`da_pricing`, $2,000) sets the price, with every eligible fast-start unit relaxed at its composite
  offer (M11 §2.7.1, §5.2.7.2: incremental + start-up over economic max for one hour + no-load / economic max). The
  start-up is carried only in a unit's first committed hour (the one-hour minimum run time): each unit's run so far
  comes from the hourly commitment (`_elapsed`), counted from the day's first hour.

**What the masked feed gives for one hour.** The economic minimum and maximum are the day's averages (`avg_ecomin`,
`avg_ecomax`; the feed has no hourly value), and the start-up cost is the hot start (`hot_start_cost`; the unit's
start state, hot, intermediate or cold, is not published). Where the economic maximum is past the curve's last point
the curve runs on at its last price, as PJM extends an offer curve at zero slope (M11 §2.3.7).

There are no network rows on a copper plate, so the $30,000/$2,000 pair binds nothing here; it is wired so the same
graph prices a constrained case (`tests/test_backcast_runs.py`).

**Fast-start eligibility from the masked feed.** The feed gives the minimum run time but not the notification or
start-up times, so an offer is treated as fast-start when `min_runtime` is at most the rule's one hour and its
start-up and no-load costs are present. That is an inference from offer content, not an identification of a unit.

**What PJM publishes for the plate** (with what is missing, which the error includes):
- demand: `hrl_dmd_bids`, the RTO row only, cleared demand as fixed MW (the file's regions and zones may nest, so
  their sum is not the RTO's); a day with no demand row has no inputs;
- not modelled: price-sensitive demand and virtual bids are aggregated by price point with no cleared MW per hour;
  net interchange is not published day-ahead, so generation is taken as the cleared demand;
- reserves: `da_reserve_market_results`. Only the synchronized requirement enters the plate, held as free headroom on
  committed units (no reserve offers are public); the offline-served primary and secondary requirements are left out
  as `unmodelled`. So reserve prices are not scored in E2;
- binding constraints: `da_marginal_value`, read only for the hour class (whether a constraint bound).

**Hours** are the operating day's hours in EPT (23, 24 or 25), from the time base: a price hour missing from the file
leaves that hour without a published price, and every other hour keeps its label.

**Missing inputs** (chatlmp-markets `backcast/e2.py`, "Missing inputs"): an hour is not cleared, and its row says what
it lacks, when its RTO demand is absent ("demand:PJM"), when the day's constraint report is not on file (its hour class
would otherwise read "uncongested"), or when an offer of the hour publishes no economic minimum (`_eco_min`; never 0 MW).
`markets.backcast` names these hours in one reason and leaves them out of the scores.

**The price scored** is the published system energy price (`system_energy_price_da`), not a hub. Generation and the
cleared synchronized reserve are kept in the rows but not scored: each echoes an input of the plate
(`PjmE2Model.scored_metrics`).

**The stamp** of a stored row is the shared one: the modules reached by import and this package's `params/*.csv`
(`E2Model.engine_sources`), and `inputs_key`, every per-day input file by content.
"""
from __future__ import annotations

import datetime as dt
import math
from collections.abc import Mapping
from pathlib import Path

import pandas as pd
from chatlmp_markets.backcast import E2Hour, E2Model, E2Options, MaskedDay, MaskedOffer
from chatlmp_markets import timeline as tl
from chatlmp_markets.backcast.commitment import RESERVE
from chatlmp_markets.clearing import Curve, FastStartUnit
from chatlmp_markets.clearing.curves import ThreePart
from chatlmp_markets.clearing.problem import AreaSpec, Node, Offer, Problem
from chatlmp_markets.clearing.reserves import ReserveOffer, ReserveRequirement
from chatlmp_markets.clearing.passes import Demand
from chatlmp_markets.params import MissingParam
from chatlmp_markets.registry import NotDefinedOn

from chatlmp.agent import testhooks

from .. import market as pm
from ..data.common import BASE, operating_day
from ..rules import reserves as reserve_rules
from ..tables import Reads
from . import ladder, runs
from .provider import PjmData

AREA = "PJM"
RTO_LOCALE = "PJM_RTO"
RTO_AREAS = ("PJM_RTO", "RTO", "PJM")
NOT_FAST = "fast_start.eligible_min_run_or_min_down_max"
PRODUCTS = ("synchronized", "nonsynchronized", "secondary")


class PjmE2Source:
    """The `E2Source` of `chatlmp_markets.backcast` for PJM (module docstring)."""

    market = "pjm"
    areas = (AREA,)
    products = PRODUCTS

    def __init__(self, data: PjmData):
        self.data = data
        self.t = Reads()
        self._stacks: dict = {}  # day -> (the offers' content key, the day's masked offers)

    @property
    def files(self):
        f = self.data.files()
        if f is None:
            raise RuntimeError(f"{self.market}: no market data folder is set")
        return f

    # -- the protocol ------------------------------------------------------------------------------------------------
    def engine_sources(self) -> Mapping[str, str | Path]:
        """Nothing beyond what `E2Model.engine_sources` derives (chatlmp-markets `backcast/stamps.py`): every module
        this source and model reach by import, inside this package, chatlmp-markets and the core's solver path, and
        this package's `params/*.csv`. Nothing here is loaded by name, and no data sits outside `params/`."""
        return {}

    def days(self) -> list[dt.date]:
        f = self.files
        if not f.has("energy_market_offers") or not f.has("da_hrl_lmps"):
            return []
        have = set(f.days("energy_market_offers")) & set(f.days("da_hrl_lmps"))
        return sorted(d for d in have if self._market(d) is not None)

    def hours(self, day: dt.date) -> list[int]:
        return list(range(1, len(self._ends(day)) + 1))

    def inputs_key(self, day: dt.date) -> Mapping[str, object] | None:
        """Every per-day input by content: the SHA-256 of each file that gave the day's rows, per feed, and whether
        the day's constraint report is on file (module docstring, "Missing inputs")."""
        f = self.files
        if not f.on_day("energy_market_offers", day) or self._market(day) is None or not f.on_day("da_hrl_lmps", day) \
                or not self._demand_rows(day):
            return None
        return {"files": {n: f.content(n, day) for n in INPUT_FEEDS},
                "constraints": "on file" if self._constraints_known(day) else "missing"}

    def masked(self, day: dt.date) -> MaskedDay | None:
        """The day's stack: `hours` are the operating day's hours, codes opaque. An offer whose economic minimum is not
        published (`_eco_min`) carries None, and its hours are missing-input hours (`hour`), never cleared at 0 MW."""
        f = self.files
        ends = self._ends(day)
        index = {t: i + 1 for i, t in enumerate(ends)}
        offers = []
        for o in f.on_day("energy_market_offers", day):
            h = index.get(o.interval_end)
            if h is None or not o.points:
                continue
            offers.append(MaskedOffer(o.unit_code, h, _curve(o), eco_min=_eco_min(o),
                                      eco_max=_value(o, "avg_ecomax", None), no_load=o.term("no_load_cost"),
                                      start_up=o.term("hot_start_cost"), min_up_h=o.term("min_runtime")))
        return MaskedDay(day, tuple(index.values()), tuple(offers)) if offers else None

    def aggregates(self, day: dt.date) -> pd.DataFrame:
        """The published aggregates (`check_aggregates`): cleared demand as generation, and cleared synchronized
        reserve. PJM publishes neither day-ahead generation nor net interchange (module docstring)."""
        rows = []
        res = self._reserve_results(day)
        for h, t in enumerate(self._ends(day), start=1):
            load = self._demand(day).get(t)
            row = {"hour": h, "area": AREA, "generation": load, "demand": load}
            r = res.get((RTO_LOCALE, "SR", t))
            if r is not None and r.quantity("total_mw") is not None:
                row[f"{RESERVE}synchronized"] = r.quantity("total_mw")
            rows.append(row)
        return pd.DataFrame(rows)

    def hour(self, day: dt.date, hour: int) -> E2Hour:
        m = self._market(day)
        t = self._ends(day)[hour - 1]
        price_cap = float(self.t.value("offer.cost_based_price_setting_limit", day)) + \
            float(self.t.value("reserve_price_cap.synchronized", day))
        requirements = self._requirement(day, t)
        pub_mcp = {}
        r = self._reserve_results(day).get((RTO_LOCALE, "SR", t))
        if r is not None:
            pub_mcp[f"synchronized@{AREA}"] = r.mcp
        cons = self._constraints(day).get(t, [])
        penalty = float({c.id: c.bands for c in m.penalty_classes}["da_pricing"][0][1])
        load = self._demand(day).get(t)  # none published: the shared rule makes it a missing-input hour ("demand:PJM")
        missing = []
        if load is None and self._demand_rows(day).get(t):
            missing.append(f"demand:{AREA}: hrl_dmd_bids has area rows but no RTO row for this hour (areas nest, so "
                           "they are not summed)")
        if not self._constraints_known(day):
            missing.append(f"constraints: {CONSTRAINTS} is not on file for {day}, so whether a constraint bound (the "
                           "hour class) is unknown")
        blank = sorted({o.code for o in self._stack(day) if o.hour == hour and o.eco_min is None})
        if blank:
            missing.append(f"eco_min: {len(blank)} offer(s) publish no economic minimum (avg_ecomin blank, and "
                           "min_ecomin and max_ecomin do not agree)")
        return E2Hour(hour, t, (AreaSpec(AREA, price_cap=price_cap),), {} if load is None else {AREA: load},
                      products=tuple(m.products), requirements=tuple(requirements), published_mcp=pub_mcp,
                      published_lambda={AREA: self._smp(day).get(t, math.nan)}, binding=len(cons),
                      penalty_priced=any(abs(s) >= penalty - 0.005 for s in cons), missing=tuple(missing))

    # -- the feeds ----------------------------------------------------------------------------------------------------
    def _market(self, day):
        try:
            return pm.on_day(day)
        except (MissingParam, ValueError, NotDefinedOn):
            return None

    def _ends(self, day: dt.date) -> list[dt.datetime]:
        """The operating day's hourly interval ends (23, 24 or 25), from the time base, never from the rows a file
        happens to hold: a price hour missing from the file leaves its own hour unpriced and every other label in place."""
        start = tl.day_start(day, BASE)
        return [start + dt.timedelta(hours=i + 1) for i in range(tl.hours_in_day(day, BASE))]

    def _stack(self, day) -> tuple[MaskedOffer, ...]:
        hit = self._stacks.get(day)
        key = self.files.content("energy_market_offers", day)
        if hit is None or hit[0] != key:
            stack = self.masked(day)
            hit = (key, stack.offers if stack is not None else ())
            self._stacks[day] = hit
        return hit[1]

    def _smp(self, day) -> dict:
        out: dict = {}
        for r in self.files.on_day("da_hrl_lmps", day):
            if r.energy is not None:
                out.setdefault(r.interval_end, r.energy)
        return out

    def _demand_rows(self, day) -> dict:
        """{interval end: {area: MW}} of `hrl_dmd_bids`, blank cells left out."""
        by_area: dict = {}
        for s in self.files.on_day(DEMAND, day):
            v = s.value("hrly_da_demand_bid")
            if v is not None:
                by_area.setdefault(s.interval_end, {})[s.key[0]] = float(v)
        return by_area

    def _demand(self, day) -> dict:
        """Cleared demand MW per interval from `hrl_dmd_bids`: the RTO row only. The file's other areas (regions,
        zones) may nest inside each other, so their sum is not the RTO's: an hour with no RTO value has no demand."""
        out = {}
        for t, areas in self._demand_rows(day).items():
            rto = next((areas[a] for a in RTO_AREAS if a in areas), None)
            if rto is not None:
                out[t] = rto
        return out

    def _reserve_results(self, day) -> dict:
        return {(r.locale, r.service, r.interval_end): r for r in self.files.on_day("da_reserve_market_results", day)}

    def _constraints(self, day) -> dict:
        out: dict = {}
        for r in self.files.on_day(CONSTRAINTS, day):
            out.setdefault(r.interval_end, []).append(r.shadow_price)
        return out

    def _constraints_known(self, day) -> bool:
        """Whether the day's binding constraints are known: `da_marginal_value` has rows that day, or a file of it covers
        the day (`PjmFiles.covers`; PJM posts only constraints that bind, so a covered day with no row bound nothing).
        Not saved, or a day no file covers (a missing file between two saved days), the hour class is unknown, never
        "uncongested", as `PjmData.constraints` answers too."""
        f = self.files
        if not f.has(CONSTRAINTS):
            return False
        return bool(f.on_day(CONSTRAINTS, day)) or f.covers(CONSTRAINTS, day)

    def _requirement(self, day, t) -> list[ReserveRequirement]:
        r = self._reserve_results(day).get((RTO_LOCALE, "SR", t))
        if r is None or r.requirement_mw is None:
            return []
        curve = reserve_rules.demand_curve(self.t, day, float(r.requirement_mw))
        return [ReserveRequirement("synchronized.rto", frozenset({"synchronized"}), "min", float(r.requirement_mw),
                                   curve, location=AREA)]


class _Given:
    """A commitment known in advance (synthetic truth), in `InferredCommitment`'s shape."""

    solver_status = "given"

    def __init__(self, status: Mapping[int, Mapping[tuple[str, int], bool]]):
        self.status = status

    def on(self, hour: int) -> dict:
        return dict(self.status[hour])


class PjmE2Model(E2Model):
    """`E2Model` with each hour cleared by PJM's day-ahead runs on three-part masked offers (module docstring). `given`
    ({day: {hour: {key: on}}}, for fixtures with a known answer) adds a variant `given` that fixes the commitment."""

    inferred_inputs = ("commitment: inferred from the published aggregates (variant `inferred`; `all_on` is the control)",
                       "fast-start eligibility: an offer whose minimum run time is at most the rule's one hour",
                       "generation: taken as the cleared demand, because net interchange is not published day-ahead",
                       "synchronized reserve: held as free headroom on committed units, because no reserve offers are public")

    def __init__(self, source: PjmE2Source, *, given: Mapping[dt.date, Mapping[int, Mapping]] | None = None, **kw):
        variants = {"inferred": E2Options(), "all_on": E2Options(commitment="all_on")}
        if given is not None:
            variants["given"] = E2Options()
        super().__init__(source, variants=variants, classifier=ladder.classifier(), **kw)
        self.given = given

    def _commitment(self, variant, opt, day, stack, pub, supply):
        if variant == "given":
            return _Given(self.given[day])
        return super()._commitment(variant, opt, day, stack, pub, supply)

    def scored_metrics(self) -> dict[str, tuple[str, str]]:
        """The shared metrics less those that echo an input of the plate, which a score cannot test (their columns stay
        in the rows): `generation:*`, whose published figure is the cleared demand the plate clears (PJM publishes no
        day-ahead generation), and the cleared reserves, which free headroom fills to the requirement it was
        given (no reserve offers are public). What is scored: the system energy price."""
        echo = ("generation:", RESERVE)
        return {k: v for k, v in super().scored_metrics().items() if not k.startswith(echo)}

    def _row(self, opt, day, h, stack, supply, inferred, pub):
        """Called only for an hour with every input (the shared `run_hours` gives a missing-input hour the shared row)."""
        testhooks.at("pjm.e2.hour")  # test-only: a kill point before each hour's re-clear (tests/test_hardening_crash.py)
        memo = getattr(self, "_inp", None)
        inp = memo[2] if memo is not None and memo[:2] == (day, h) else self.source.hour(day, h)
        on = inferred.on(h) if inferred is not None else None
        problem, demand, meta, commitments, units = self._plate(inp, stack, on, _elapsed(inferred, h))
        graph = runs.pass_graph(self.source._market(day), "da", day, table=self.source.t, units=units,
                                time_limit=float(opt.solve_time_limit))
        res = graph.backcast(problem, {"bids": demand}, commitments, provenance="fixed" if on is None else "inferred")
        priced = res.ok
        row = {"hour": h, "solve_status": res[res.setter].status,
               "supply_mode": "three_part",
               "hour_class": self.classifier.classify(inp.interval_end, binding=inp.binding,
                                                      energy=_max_finite(inp.published_lambda.values()),
                                                      penalty_priced=inp.penalty_priced),
               "commitment_status": inferred.solver_status if inferred is not None else "", "missing": ""}
        lam = float(res.prices()[AREA]["energy"]) if priced else math.nan
        row[f"lam:{AREA}"] = lam
        cap = inp.areas[0].price_cap
        row[f"at_cap:{AREA}"] = float(cap is not None and math.isfinite(lam) and lam >= cap - 1e-6)
        row[f"lam_dispatch:{AREA}"] = float(res.result["da_spd"].lam.get(AREA, math.nan)) if priced else math.nan
        row[f"pub_lam:{AREA}"] = _opt(inp.published_lambda.get(AREA))
        row["fast_start_units"] = len(units)
        for key in self.mcp_keys:
            row[f"mcp:{key}"] = math.nan
            row[f"pub_mcp:{key}"] = _opt(inp.published_mcp.get(key))
        self._aggregate_columns(row, inp, res.quantities if priced else _Unsolved(), meta, pub, False)
        return row

    def _plate(self, inp: E2Hour, stack: MaskedDay, on, elapsed):
        """The hour's problem on one node, every physical offer a three-part offer, and the commitments of `on`.
        `elapsed` gives each fast-start unit's minutes in its current commitment before this hour (`_elapsed`)."""
        offers = [o for o in stack.at(inp.hour) if not o.virtual and o.status != "unavailable"]
        p = Problem()
        a = inp.areas[0]
        p.add_area(a)
        p.add_node(Node(AREA, a.id))
        for pr in inp.products:
            p.add_product(pr)
        res_offers: list[ReserveOffer] = []
        commitments: dict[str, int] = {}
        units: list[FastStartUnit] = []
        meta = {"mode": "three_part", "capacity": {AREA: 0.0}, "generators": {}, "withheld": set(), "unmodelled": set()}
        # the operating day's row, not the UTC date of the interval end (HE21-24 EDT end on the next UTC day)
        fast_max_h = float(self.source.t.value(NOT_FAST, operating_day(inp.interval_end)))
        for o in offers:
            oid = _oid(o)
            floor = 0.0 if on is None else o.floor
            p.add_offer(Offer(oid, AREA, curve=o.curve, max_mw=o.cap,
                              three_part=ThreePart(startup=o.start_up or 0.0, no_load=o.no_load or 0.0, min_mw=floor)))
            committed = True if on is None else bool(on.get(o.key, False))
            commitments[oid] = 1 if committed else 0
            meta["generators"][oid] = AREA
            if committed:
                meta["capacity"][AREA] += o.cap
                if o.cap > floor:
                    res_offers.append(ReserveOffer(oid, "synchronized", o.cap - floor, 0.0))
            if (o.min_up_h is not None and o.min_up_h <= fast_max_h and o.start_up is not None and o.no_load is not None
                    and o.cap > 0):
                units.append(FastStartUnit(oid, start_min=0.0, min_run_min=60.0 * o.min_up_h, startup=o.start_up,
                                           no_load=o.no_load, eco_max=o.cap, elapsed_min=elapsed(o.key)))
        offered = {"synchronized"} if res_offers else set()
        for r in inp.requirements:
            if r.products <= offered:
                p.add_requirement(r)
                meta["withheld"].add("synchronized")
        for ro in res_offers:
            if "synchronized" in meta["withheld"]:
                p.add_reserve_offer(ro)
        meta["unmodelled"] = {"nonsynchronized", "secondary"}
        demand = Demand(fixed=dict(inp.demand))
        return p, demand, meta, commitments, tuple(units)


class _Unsolved:
    ok = False
    dispatch: Mapping = {}
    flows: Mapping = {}
    reserve: Mapping = {}


DEMAND = "hrl_dmd_bids"
CONSTRAINTS = "da_marginal_value"
# the per-day files an hour's re-clear reads (`inputs_key` names each by content)
INPUT_FEEDS = ("energy_market_offers", "da_hrl_lmps", DEMAND, CONSTRAINTS, "da_reserve_market_results")


def _elapsed(inferred, hour: int):
    """offer key -> minutes the unit has been committed, without a break, in the day's hours before `hour` (each hour
    60 minutes), so the amortized start-up is carried only during the minimum run time (M11 §5.2.7.2). `inferred` None
    is the all-on control: every unit on from the day's first hour. The day before is not read, so a unit on in the
    first hour counts as starting then."""
    if inferred is None:
        return lambda key: 60.0 * (hour - 1)
    run: dict = {}
    for h in range(1, hour):
        on = inferred.on(h)
        for key in set(run) | set(on):
            run[key] = run.get(key, 0) + 1 if on.get(key) else 0
    return lambda key: 60.0 * run.get(key, 0)


def _oid(o: MaskedOffer) -> str:
    return f"{o.code}#{o.seq}"


def _curve(o) -> Curve:
    """The offer curve as published: `bid_slope_flag` picks slope or block; a blank flag is block (M11 §2.3.7's
    default, "use offer slope: no")."""
    return Curve(tuple(o.points), "slope" if o.slope else "block")


def _value(o, name, default):
    v = o.term(name)
    return default if v is None else float(v)


def _eco_min(o) -> float | None:
    """The hour's economic minimum: the day's average `avg_ecomin`; where it is blank, the minimum and maximum of the
    day when they agree (the average is then that value); else None, not published (never 0 MW)."""
    avg = o.term("avg_ecomin")
    if avg is not None:
        return float(avg)
    lo, hi = o.term("min_ecomin"), o.term("max_ecomin")
    if lo is not None and hi is not None and float(lo) == float(hi):
        return float(lo)
    return None


def _opt(v) -> float:
    return math.nan if v is None or pd.isna(v) else float(v)


def _max_finite(values) -> float | None:
    known = [float(v) for v in values if v is not None and math.isfinite(float(v))]
    return max(known) if known else None


__all__ = ["AREA", "PjmE2Model", "PjmE2Source"]
