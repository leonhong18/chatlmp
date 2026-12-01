"""Synthetic cases for the masked-supply back-cast (no market's real data).

**A masked case with known commitment** (`masked_case`). Hidden units, each with a masked code, a curve, limits and a
hidden area, are committed by a rule that has nothing to do with the inference MIP: a priority list on each unit's
own average price plus per-unit noise of $6 by default (real commitments are not cost-minimal), with minimum run
times. The
dispatch and the price come from a merit-order bisection on the committed curves, which never touches
`clearing.Problem` or `infer_commitment`. Only what a market would publish leaves the case: the masked stack, and
per area and hour the capacity available, generation, net interchange, cleared spin and demand, each published to
the MW and, for capacity and generation, with a measurement noise (`noise`), because a market's published capacity is
never exactly the sum of the offers' maxima. With no noise a capacity target of distinct MW would decode the
committed set exactly, and the gate would prove nothing.

What the stack shows depends on `attribution` ("published": each offer names its area, as MISO's region does; "none":
no offer does, as SPP's) and `params` ("full": limits, no-load, start-up, minimum run; "curve": the curve only, as
SPP's).

**A located case** (`located_case`) has named offers with their commitment, like ERCOT's disclosure; its published
price and reserve price come from the same bisection.

`MaskedSource` and `LocatedSource` give them to `E2Model`.
"""
from __future__ import annotations

import datetime as dt
import os
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

from chatlmp_markets.backcast.e2 import E2Hour, E2Model, E2Options
from chatlmp_markets.backcast.masked import FleetUnit, MaskedDay, MaskedOffer, place_fleet
from chatlmp_markets.clearing.curves import Curve, ThreePart
from chatlmp_markets.clearing.problem import AreaSpec, LinkSpec, Offer
from chatlmp_markets.clearing.reserves import DemandCurve, ReserveOffer, ReserveRequirement
from chatlmp_markets.data import MarketData
from chatlmp_markets.model import Area, Market, Reference, Rung
from chatlmp_markets.model.records import Product

UTC = dt.timezone.utc
DAY = dt.date(2026, 1, 5)  # a Monday
FLAGGED_DAY = dt.date(2026, 1, 6)
SPIN = Product("spin", "up", 10, True, False)
HERE = Path(__file__).resolve()
PRICE_CAP = 3000.0


def interval_end(day: dt.date, hour: int) -> dt.datetime:
    return dt.datetime(day.year, day.month, day.day, tzinfo=UTC) + dt.timedelta(hours=hour)


# ---- the hidden world ------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Unit:
    code: str
    area: str
    cap: float
    floor: float
    curve: Curve
    no_load: float
    start_up: float
    min_up: int
    order: float  # the hidden priority of the commitment rule


def units(seed: int, n: int, areas: tuple[str, ...], priority_noise: float = 1.5) -> list[Unit]:
    """`n` units with distinct capacities, drawn from a seed. Codes are random, so their order says nothing."""
    rng = np.random.default_rng(seed)
    caps = np.round(np.sort(rng.uniform(60.0, 900.0, n))[::-1] + rng.uniform(0.0, 1.0, n), 1)
    codes = [f"R{x:05d}" for x in rng.choice(90000, size=n, replace=False) + 10000]
    out = []
    for i, cap in enumerate(caps):
        base = float(rng.uniform(14.0, 70.0))
        floor = round(float(cap) * float(rng.uniform(0.25, 0.45)), 1)
        steps = int(rng.integers(3, 6))
        mw = np.linspace(floor, float(cap), steps + 1)[1:]
        prices = base + np.cumsum(rng.uniform(0.3, 3.0, steps))
        kind = "block" if i % 3 else "slope"
        curve = Curve(tuple((round(float(q), 3), round(float(p), 3)) for q, p in zip(mw, prices)), kind)
        avg = float(prices.mean())
        out.append(Unit(codes[i], areas[i % len(areas)], float(cap), floor, curve, round(float(rng.uniform(100, 900)), 1),
                        round(float(rng.uniform(1000, 9000)), 1), int(rng.integers(1, 5)),
                        avg + float(rng.normal(0.0, priority_noise))))
    return out


def cheap_idle_units(seed: int, n: int, areas: tuple[str, ...]) -> list[Unit]:
    """Units that offer cheaply and are never committed: the MW a copper plate over every offer wrongly clears."""
    rng = np.random.default_rng(seed + 31)
    out = []
    for i in range(n):
        cap = round(float(rng.uniform(200.0, 500.0)), 1)
        curve = Curve(((cap, round(float(rng.uniform(4.0, 9.0)), 2)),), "block")
        out.append(Unit(f"D{i:05d}", areas[i % len(areas)], cap, 0.0, curve, 0.0, 0.0, 1, 1e9))
    return out


def demand_shape(seed: int, hours: tuple[int, ...]) -> np.ndarray:
    rng = np.random.default_rng(seed + 7)
    t = np.array(hours, float)
    return 0.62 + 0.26 * np.exp(-((t - 18.0) / 5.5) ** 2) + 0.10 * np.exp(-((t - 9.0) / 3.0) ** 2) + rng.normal(0, 0.004, len(t))


def clearing_price(segs: list[tuple[float, float, float]], target: float) -> float:
    """The price at which (width, start price, slope) segments supply `target` MW: a bisection on the merit order."""
    lo, hi = -10.0, PRICE_CAP
    for _ in range(200):
        mid = 0.5 * (lo + hi)
        q = 0.0
        for w, p, m in segs:
            if m > 1e-12:
                q += min(max((mid - p) / m, 0.0), w)
            elif mid >= p:
                q += w
        if q >= target:
            hi = mid
        else:
            lo = mid
    return hi


@dataclass
class Case:
    day: dt.date
    hours: tuple[int, ...]
    areas: tuple[str, ...]
    units: list[Unit]
    stack: MaskedDay
    published: pd.DataFrame
    truth: dict
    lam: dict
    demand: dict
    binding: dict = field(default_factory=dict)
    penalty: dict = field(default_factory=dict)
    fleet: tuple = ()
    spin: float = 0.0


def commit(us: list[Unit], need: np.ndarray, hours: tuple[int, ...]) -> dict:
    """The hidden commitment rule: the shortest prefix of the priority list covering `need`, honouring minimum run."""
    order = sorted(us, key=lambda u: u.order)
    on_until: dict[str, int] = {}
    out: dict = {}
    for t, h in enumerate(hours):
        total, chosen = 0.0, set()
        for u in order:
            if total >= need[t]:
                break
            total += u.cap
            chosen.add(u.code)
        for u in us:
            if u.code in chosen and on_until.get(u.code, -1) < t:
                on_until[u.code] = t + u.min_up - 1
            if on_until.get(u.code, -1) >= t:
                chosen.add(u.code)
        for u in us:
            out[((u.code, 0), h)] = u.code in chosen
    return out


def masked_case(seed: int = 3, n: int = 30, areas: tuple[str, ...] = ("N", "S"), attribution: str = "published",
                params: str = "full", day: dt.date = DAY, hours: tuple[int, ...] = tuple(range(1, 25)),
                margin: float = 1.06, noise: float = 0.01, priority_noise: float = 6.0, idle: int = 0) -> Case:
    us = units(seed, n, areas, priority_noise)
    dark = cheap_idle_units(seed, idle, areas)
    fleet_cap = sum(u.cap for u in us)
    shape = demand_shape(seed, hours)
    measure = np.random.default_rng(seed + 23)
    peak = 0.80 * fleet_cap
    demand_total = peak * shape / shape.max()
    spin = round(0.03 * peak, 1)
    need = margin * demand_total + spin
    truth = commit(us, need, hours)
    load_share = {a: sum(u.cap for u in us if u.area == a) / fleet_cap for a in areas}

    rows, lam, demand = [], {}, {}
    for t, h in enumerate(hours):
        on = [u for u in us if truth[((u.code, 0), h)]]
        floors = sum(u.floor for u in on)
        segs = [(s.width, s.price, s.slope) for u in on for s in u.curve.segments(u.floor, u.cap)]
        total = float(demand_total[t])
        if floors >= total:
            lam[h] = min(p for _, p, _ in segs)
            dispatch = {u.code: u.floor for u in on}
        else:
            lam[h] = clearing_price(segs, total - floors)
            dispatch = {}
            for u in on:
                extra = 0.0
                for s in u.curve.segments(u.floor, u.cap):
                    if s.slope > 1e-12:
                        extra += min(max((lam[h] - s.price) / s.slope, 0.0), s.width)
                    elif lam[h] >= s.price:
                        extra += s.width
                dispatch[u.code] = u.floor + extra
            over = sum(dispatch.values()) - total
            if over > 1e-6:  # a block clears partly: the marginal unit gives back the excess
                marginal = max((u for u in on if dispatch[u.code] > u.floor), key=lambda u: u.curve.price(dispatch[u.code]))
                dispatch[marginal.code] -= over
        demand[h] = {a: total * load_share[a] for a in areas}
        for a in areas:
            mine = [u for u in on if u.area == a]
            gen = sum(dispatch[u.code] for u in mine)
            # published to the MW, off the offers' own MW by derates and definitions: not a sum of the codes' maxima
            rows.append({"hour": h, "area": a,
                         "capacity_available": round(sum(u.cap for u in mine) * (1.0 + measure.normal(0.0, noise))),
                         "generation": round(gen * (1.0 + measure.normal(0.0, noise / 4.0))),
                         "net_interchange": round(gen - demand[h][a]), "demand": demand[h][a],
                         "reserves:spin": round(spin * load_share[a], 1)})

    offers = []
    for u in [*us, *dark]:
        for h in hours:
            full = params == "full"
            offers.append(MaskedOffer(u.code, h, u.curve, area=u.area if attribution == "published" else None,
                                      eco_min=u.floor if full else None, eco_max=u.cap if full else None,
                                      no_load=u.no_load if full else None, start_up=u.start_up if full else None,
                                      min_up_h=float(u.min_up) if full else None))
    rng = np.random.default_rng(seed + 11)
    fleet = tuple(FleetUnit(f"plant-{i}", "eia860" if i % 2 else "market_list",
                            round(u.cap * float(rng.uniform(0.95, 1.05)), 0), area=u.area)
                  for i, u in enumerate(rng.permutation(us)))
    binding = {h: (0 if h <= 4 or h in (14, 15) else 1) for h in hours}
    penalty = {h: h == 19 for h in hours}
    return Case(day, hours, areas, us, MaskedDay(day, hours, tuple(offers)), pd.DataFrame(rows), truth, lam, demand,
                binding, penalty, fleet, spin)


# ---- what E2 reads ---------------------------------------------------------------------------------------------------
class MaskedSource:
    """A masked market on the case: optionally no placement, for the aggregate-curve path."""

    market = "fx_masked"
    products = ("spin",)

    def __init__(self, case: Case, placement: bool = True):
        self.case, self.use_placement = case, placement
        self.areas = case.areas

    def engine_sources(self):
        return {"fixtures/masked_world.py": HERE}

    def days(self):
        return [self.case.day]

    def hours(self, day):
        return list(self.case.hours)

    def inputs_key(self, day):
        return {"package": f"fx-{day.isoformat()}"} if day == self.case.day else None

    def masked(self, day):
        return self.case.stack

    def aggregates(self, day):
        return self.case.published

    def placement(self, day):
        return place_fleet(self.case.fleet, places=self.areas) if self.use_placement else None

    def hour(self, day, hour) -> E2Hour:
        c = self.case
        pairs = list(zip(c.areas, c.areas[1:]))
        return E2Hour(hour, interval_end(c.day, hour), tuple(AreaSpec(a, price_cap=PRICE_CAP) for a in c.areas),
                      c.demand[hour], links=tuple(LinkSpec(f"{a}-{b}", "ac_transfer", a, b, 1e6, 1e6) for a, b in pairs),
                      products=(SPIN,),
                      requirements=(ReserveRequirement("spin_all", frozenset({"spin"}), "min", c.spin,
                                                       DemandCurve((((float("inf")), 500.0),))),),
                      published_lambda={a: c.lam[hour] for a in c.areas},
                      binding=c.binding[hour], penalty_priced=c.penalty[hour])


@dataclass
class LocatedCase:
    day: dt.date
    hours: tuple[int, ...]
    units: list[Unit]
    demand: dict
    on: dict
    lam: dict
    mcp: dict
    spin: dict
    sellers: dict
    rp: dict
    binding: dict
    penalty: dict


def located_case(seed: int = 5, n: int = 16, day: dt.date = DAY, hours: tuple[int, ...] = tuple(range(1, 25))) -> LocatedCase:
    """Named, located offers with published commitment and a spin market on $/MW offers (a located market's E2). Spin
    is offered only by committed units above the marginal price, so reserve does not couple with energy and the
    published prices stay independent of the LP: the reserve price is the marginal offer in merit order."""
    us = units(seed, n, ("L",))
    fleet = sum(u.cap for u in us)
    shape = demand_shape(seed, hours)
    total = 0.70 * fleet * shape / shape.max()
    truth = commit(us, 1.16 * total, hours)
    rp_all = np.random.default_rng(seed + 3).uniform(1.0, 9.0, n)
    rp = {u.code: float(p) for u, p in zip(us, rp_all)}
    lam, mcp, demand, on_by_hour, spin_mw, sellers = {}, {}, {}, {}, {}, {}
    for t, h in enumerate(hours):
        on = [u for u in us if truth[((u.code, 0), h)]]
        floors = sum(u.floor for u in on)
        segs = [(s.width, s.price, s.slope) for u in on for s in u.curve.segments(u.floor, u.cap)]
        lam[h] = clearing_price(segs, float(total[t]) - floors)
        idle = sorted((u for u in on if u.curve.segments(u.floor, u.cap)[0].price > lam[h] + 1.0), key=lambda x: rp[x.code])
        offered = [0.1 * (u.cap - u.floor) for u in idle]
        spin_mw[h] = 0.6 * sum(offered)
        left, price = spin_mw[h], 0.0
        for u, mw in zip(idle, offered):
            left -= mw
            if left <= 0:
                price = rp[u.code]
                break
        mcp[h] = price
        demand[h] = float(total[t])
        on_by_hour[h] = {u.code for u in on}
        sellers[h] = {u.code for u in idle}
    return LocatedCase(day, hours, us, demand, on_by_hour, lam, mcp, spin_mw, sellers, rp,
                       {h: (0 if h <= 6 else 2) for h in hours}, {h: False for h in hours})


class LocatedSource:
    market = "fx_located"
    areas = ("L",)
    products = ("spin",)

    def __init__(self, case: LocatedCase):
        self.case = case

    def engine_sources(self):
        return {"fixtures/masked_world.py": HERE}

    def days(self):
        return [self.case.day]

    def hours(self, day):
        return list(self.case.hours)

    def inputs_key(self, day):
        return {"package": f"located-{day.isoformat()}"}

    def hour(self, day, hour) -> E2Hour:
        c = self.case
        offers, reserve = [], []
        for u in c.units:
            status = "on" if u.code in c.on[hour] else "off"
            offers.append(Offer(u.code, "L", u.curve, max_mw=u.cap, three_part=ThreePart(min_mw=u.floor, status=status)))
            if u.code in c.sellers[hour]:
                reserve.append(ReserveOffer(u.code, "spin", 0.1 * (u.cap - u.floor), c.rp[u.code]))
        return E2Hour(hour, interval_end(c.day, hour), (AreaSpec("L", price_cap=PRICE_CAP),), {"L": c.demand[hour]},
                      located=tuple(offers), products=(SPIN,),
                      requirements=(ReserveRequirement("spin_all", frozenset({"spin"}), "min", c.spin[hour]),),
                      reserve_offers=tuple(reserve), published_lambda={"L": c.lam[hour]},
                      published_mcp={"spin@L": c.mcp[hour]}, binding=c.binding[hour], penalty_priced=c.penalty[hour])


# ---- as market plug-ins, for the markets.backcast op ---------------------------------------------------------------
def _root(market: str) -> Path:
    v = os.environ.get("FX_MARKETS_ROOT", "").strip()
    return (Path(v) if v else HERE.parents[2] / "sandbox" / "pytest" / "fx-masked") / market


def _market(mid: str, title: str, areas: tuple[str, ...], bars: dict) -> Market:
    ref = Reference("bus", bus="R")
    return Market(id=mid, title=title, display_tz="UTC", areas=tuple(Area(a, "east", ref, ref, "energy") for a in areas),
                  ladder=(Rung("E2", "copper-plate energy price", "median |Δλ| $2", config={"bars": bars}),))


def masked_market() -> Market:
    return _market("fx_masked", "Masked synthetic market", ("N", "S"), {"lambda:*": {"stat": "median", "le": 2.0, "min_n": 24}})


def located_market() -> Market:
    return _market("fx_located", "Located synthetic market", ("L",),
                   {"lambda:L": {"stat": "max", "le": 0.01, "min_n": 24}, "mcp:spin@L": {"stat": "max", "le": 0.01, "min_n": 12}})


class _Data(MarketData):
    def results_root(self):
        return _root(self.mid) / "results"

    def scored(self, rung):
        return self.hour_model().scored_metrics() if rung == "E2" else None


class MaskedData(_Data):
    mid = "fx_masked"

    def hour_model(self):
        return E2Model(MaskedSource(masked_case()))


class LocatedData(_Data):
    mid = "fx_located"

    def hour_model(self):
        return E2Model(LocatedSource(located_case()), default_variant="fixed", variants={"fixed": E2Options()},
                       mcp_keys=("spin@L",))
