"""Operating reserve: products, cascaded requirements, the pricing-run demand curve and the price cascade
(feature F4).

Sources: MR Ch.7 App. 7.5 s.4.3.3 (requirements TOT10S, TOT10R, TOT30R and the regional rows over ORREG) and
s.23.4.1 (reserve prices); MR Ch.5 s.4.5 (sizing); MM 4.2 s.3.2.8 (flexibility 30R); MM 4.3 App. A Table A-3 (the
demand curve). Rows `reserves.*`, `demand_curves.*`, `penalties.*.or_*`, `caps.orp_floor`, `caps.morp`.

- **Products** are the classes of `reserves.classes` (10S, 10N, 30R). The leading number is the response time in
  minutes; `S` is synchronized (online only), `N` non-synchronized (offline only; imports count here:
  `reserves.boundary_entity_class`), `R` either.
- **Requirements cascade**: 10S >= TOT10S over {10S}; 10-minute total over {10S, 10N}; 30-minute total over
  {10S, 10N, 30R}, plus regional minimum and maximum rows over each region of ORREG. Their quantities are the
  sizing-rule keys (`reserves.rule.*`); the MW themselves are published per hour (`QUANTITY_SERIES`).
- **Curves** differ by run: the scheduling run prices a shortfall at a flat penalty; the pricing run uses the
  Table A-3 laminations, whose MW ranges scale with the requirement (`demand_curves.or.scaling`). `demand_curve`
  gives the clearing curve, and the what-if's `reserve_curves` run transform (`rules.passes`) puts each run's on.
- **Prices** cascade: L10S = SP10S + SP10R + SP30R + regional duals, L10N = SP10R + SP30R + regional, L30R = SP30R +
  regional 30R duals (`reserves.price.*`), clipped to [ORPrcFlr, MORP] (`caps.morp`, C$2,000).

The shared reserve builder refuses a requirement over a family of regions (`LocationSet.family`), so
`regional_requirements` builds one `ReserveRequirement` per region from the published series.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import date

from .caps import bounds
from .penalties import RESERVE_PRIC_FLAT, RESERVE_SCHED

def regional_requirements(market, resolver, day: date, *, curves=None) -> list:
    """One `ReserveRequirement` per region and regional row of every family requirement (the `ORREG` rows): regions and
    their nodes from `LocationSet.members`, each row's MW from `Requirement.quantity` with `region=`. `curves` is
    {curve id: DemandCurve}."""
    from chatlmp_markets.clearing import ReserveRequirement

    family = {s.id: s for s in market.location_sets if s.family}
    out = []
    for q in market.requirements:
        if q.locations not in family:
            continue
        regions = resolver.value(family[q.locations].members, day)
        for region, members in regions.items():
            mw = float(resolver.value(q.quantity, day, region=region))
            out.append(ReserveRequirement(f"{q.id}:{region}", frozenset(q.products), q.sense, mw,
                                          (curves or {}).get(q.curve), frozenset(members), location=region, kind=q.kind))
    return out


# requirement curve id -> (the demand_curves key stem, the sizing-rule key that is its quantity)
CURVES = {"or_10s": "demand_curves.or_10s", "or_10t": "demand_curves.or_10t", "or_30t": "demand_curves.or_30t"}
QUANTITY_KEYS = {"or_10s": "reserves.rule.synchronized_share", "or_10t": "reserves.rule.ten_minute_minimum",
                 "or_30t": "reserves.rule.total_minimum"}
# where each requirement's MW are published (the totals of App. 7.5 s.4.3.3; DATotals and the RT totals report)
QUANTITY_SERIES = {"or_10s": ("TOT10S",), "or_10t": ("TOT10R",)}


@dataclass(frozen=True)
class ProductSpec:
    id: str
    response_min: float
    online: bool
    offline: bool


def product_specs(table, day: date) -> tuple[ProductSpec, ...]:
    out = []
    for c in str(table.value("reserves.classes", day)).split("|"):
        m = re.fullmatch(r"(\d+)([SNR])", c)
        if not m:
            raise ValueError(f"reserves.classes on {day}: cannot read the class {c!r} (expected e.g. 10S)")
        kind = m.group(2)
        out.append(ProductSpec(c, float(m.group(1)), online=kind in "SR", offline=kind in "NR"))
    return tuple(out)


def quantity_series(curve: str, table, day: date) -> tuple[str, ...]:
    """The published totals whose sum is the requirement of `curve` on `day`. The 30-minute requirement follows
    `reserves.rule.total_minimum` (TOT10R+TOT30R)."""
    if curve == "or_30t":
        rule = str(table.value("reserves.rule.total_minimum", day))
        return tuple(t.strip() for t in rule.split("+"))
    return QUANTITY_SERIES[curve]


@dataclass(frozen=True)
class Lamination:
    price: float  # C$/MW, this lamination's own price
    mw_from: float
    mw_to: float
    cum_price: float  # as printed: the sum over the cascade


def laminations(curve: str, table, day: date) -> tuple[Lamination, ...]:
    """The Table A-3 laminations of one curve (`or_10s`, `or_10t`, `or_30t`), in order."""
    stem = CURVES[curve]
    out, n = [], 1
    while f"{stem}.lam{n}.price" in table:
        def v(f):
            return float(table.value(f"{stem}.lam{n}.{f}", day))
        out.append(Lamination(v("price"), v("mw_from"), v("mw_to"), v("cum_price")))
        n += 1
    if not out:
        raise KeyError(f"no laminations for {curve!r} under {stem}")
    return tuple(out)


def scaled_steps(lams: tuple[Lamination, ...], requirement_mw: float) -> tuple[tuple[float, float], ...]:
    """(requirement MW up to, C$/MW) steps with the printed ranges scaled to `requirement_mw`
    (`demand_curves.or.scaling` = proportional_to_requirement): the printed ranges end at the nominal
    requirement (the last lamination's `mw_to`), and each breakpoint is scaled by requirement / nominal. The
    scaling formula is our reading of "scales with the requirement" (App. A.2), not a printed equation. The steps
    run in Table A-3's order, its "Requirement (MW)" column from 0 MW, prices falling: the first MW of a requirement
    are its dearest, so a shortfall is priced from the last step back (`demand_curve`)."""
    nominal = lams[-1].mw_to
    scale = requirement_mw / nominal if nominal else 0.0
    return tuple((lam.mw_to * scale, lam.price) for lam in lams)


def curve(curve_id: str, run_table: str, table, day: date, requirement_mw: float | None = None):
    """The shortfall curve of a requirement in one run table: (MW, C$/MW) steps. The scheduling run (`sched`) and the
    regional rows of the pricing run are one flat penalty (MW = None: any shortfall); the pricing run's 10S,
    10-minute and 30-minute rows follow the scaled laminations and need `requirement_mw`."""
    if table.value("demand_curves.or.scaling", day) != "proportional_to_requirement":
        raise ValueError("demand_curves.or.scaling changed; update rules/reserves.scaled_steps")
    if run_table == "sched":
        return ((None, float(table.value(RESERVE_SCHED[curve_id], day))),)
    if curve_id in RESERVE_PRIC_FLAT:
        return ((None, float(table.value(RESERVE_PRIC_FLAT[curve_id], day))),)
    if requirement_mw is None:
        raise ValueError(f"the pricing-run curve {curve_id!r} scales with the requirement: pass requirement_mw")
    return scaled_steps(laminations(curve_id, table, day), requirement_mw)


def demand_curve(curve_id: str, run_table: str, table, day: date, requirement_mw: float):
    """The clearing `DemandCurve` of a requirement of `requirement_mw` MW in one run table (`curve`): a flat penalty is
    one step over any shortfall; the pricing run's laminations are a demand curve from 0 MW, split at the
    requirement (`DemandCurve.from_demand`), so the first MW short take the last lamination's price."""
    from chatlmp_markets.clearing import DemandCurve

    steps = curve(curve_id, run_table, table, day, requirement_mw)
    if steps[0][0] is None:
        return DemandCurve(((math.inf, steps[0][1]),))
    widths, at = [], 0.0
    for upto, price in steps:
        widths.append((upto - at, price))
        at = upto
    return DemandCurve.from_demand(widths, requirement_mw)


def cumulative_ok(table, day: date) -> list[str]:
    """Problems with the printed cumulative prices: each cumulative price must be the lamination's own price plus
    the first lamination of every curve it cascades into (10S -> 10T -> 30T), and the top must equal
    `demand_curves.or.max_cumulative_price`. Empty when consistent."""
    order = ("or_10s", "or_10t", "or_30t")
    lams = {c: laminations(c, table, day) for c in order}
    bad = []
    for i, c in enumerate(order):
        below = sum(lams[d][0].price for d in order[i + 1:])
        for n, lam in enumerate(lams[c], 1):
            if abs(lam.cum_price - (lam.price + below)) > 1e-9:
                bad.append(f"{c} lamination {n}: cumulative {lam.cum_price} != {lam.price} + {below}")
    top = float(table.value("demand_curves.or.max_cumulative_price", day))
    if abs(lams["or_10s"][0].cum_price - top) > 1e-9:
        bad.append(f"max cumulative price {top} != the first 10S lamination's {lams['or_10s'][0].cum_price}")
    return bad


def reserve_prices(sp10s: float, sp10r: float, sp30r: float, regional_10r: float = 0.0, regional_30r: float = 0.0,
                   *, orp_floor: float = 0.0, morp: float | None = None) -> dict[str, float]:
    """The cascaded reserve prices of one bus (App. 7.5 s.23.4.1; `reserves.price.*`) from the requirement duals and
    the summed regional duals of the regions containing the bus, clipped to [orp_floor, morp]."""
    raw = {"30R": sp30r + regional_30r,
           "10N": sp10r + sp30r + regional_10r + regional_30r,
           "10S": sp10s + sp10r + sp30r + regional_10r + regional_30r}
    return {k: clip_price(v, orp_floor, morp) for k, v in raw.items()}


def clip_price(price: float, orp_floor: float, morp: float | None) -> float:
    """An operating reserve price at a bus clipped to [ORPrcFlr, MORP] (App. 7.5 s.23.4.1.3-23.4.1.4); no upper clip
    when MORP is unknown."""
    return min(max(float(price), orp_floor), math.inf if morp is None else morp)


def reserve_prices_at(table, day: date, *args, **kw) -> dict[str, float]:
    """`reserve_prices` with ORPrcFlr and MORP in force on `day` (a table with MORP `unknown` gives no upper clip)."""
    b = bounds(table, day)
    return reserve_prices(*args, orp_floor=b.orp_floor, morp=b.morp, **kw)


def regional_sharing_credit(table, day: date) -> float:
    """MW of the 10-minute requirement that regional reserve sharing may cover (`reserves.regional_sharing_max`)."""
    return float(table.value("reserves.regional_sharing_max", day))
