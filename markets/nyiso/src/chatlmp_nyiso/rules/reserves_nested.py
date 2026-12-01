"""NYISO's nested reserve regions, the product cascade and the requirement quantities.

Source: MST Rate Schedule 4 §15.4.1.1 (requirements for Spinning, 10-Minute and 30-Minute Reserve, NYCA-wide and East
of Central-East, Southeastern New York, New York City and Long Island), §15.4.1.2 (supplier eligibility, giving each
product's response time and on-/off-line eligibility), §15.4.4.1 (prices for five locations), §15.4.4.2 (Long Island
suppliers settle as SENY), §15.4.4.3 and §15.4.6.1 (cascading: a clearing price is the sum of the shadow prices of
every requirement the product counts toward), §15.4.7 (targets and the Uncertainty Reserve Requirement); the
Locational Reserve Requirements posting for the MW. Tables: `params/reserves.csv`.

**Hierarchy.** NYCA (the area, an implicit root) ⊃ EAST (zones F–K) ⊃ SENY (G–K) ⊃ NYC (J) and LI (K), all `nest`:
a reserve located in NYC counts toward the NYC, SENY, EAST and NYCA requirements. **Products** cascade by the
requirement product sets: Spinning counts toward the spinning, 10-minute and 30-minute requirements; 10-minute
non-synchronized toward 10- and 30-minute; 30-minute only toward 30-minute. So prices are monotone (spin ≥ 10-min ≥
30-min) in each region.

**Quantities.** `Requirement.quantity` is a parameter key where one key gives the MW (EAST, NYC, SENY spinning and
10-minute, LI spinning and 10-minute), and a builder id where the MW combine keys: NYCA (a fraction of the largest
contingency, `reserves.largest_contingency_mw`), SENY 30-minute (an hourly profile) and LI 30-minute (an ISO-set value
inside a published range). `requirement_mw` resolves either, adding the URR MW where the tariff includes it (day ahead
30-minute only; real time 10- and 30-minute: `reserves.urr.dam_applies_to`, `reserves.urr.rt_applies_to`; never
spinning or SENY 10-minute, MST 15.4.7), by the rule the demand curves place their band by
(`reserve_curves.urr_applies`).

**References (interface v2).** A key field holds a bare parameter key, or `builder:nyiso.req.<...>` for MW that
combine keys, and a demand curve is `builder:nyiso.curve.<...>`.

Implemented: the products, location sets and requirement rows of the `Market`; `requirement_mw`; the cascade price
`clearing_price` from requirement duals. Engine needs: requirement rows over product sets × location sets with
the curves of `reserve_curves`, energy-reserve capacity coupling, and a dynamic Scarcity Reserve Region (RT only).
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import date

from chatlmp_markets import LocationSet, Product, Requirement
from chatlmp_markets.model.refs import parse_ref
from chatlmp_markets.params import MissingParam

from . import Builder, EngineNeeded
from . import regulation
from .reserve_curves import curve_id, urr_applies

AREA = "NYCA"
# location set id -> (parent, region key segment, title)
REGIONS = {
    "EAST": ("NYCA", "east", "East of Central-East (zones F-K)"),
    "SENY": ("EAST", "seny", "Southeastern New York (zones G-K)"),
    "NYC": ("SENY", "nyc", "New York City (zone J)"),
    "LI": ("SENY", "li", "Long Island (zone K)"),
}
SEGMENT = {AREA: "nyca", **{k: v[1] for k, v in REGIONS.items()}}
PRODUCTS = ("spin10", "nsr10", "res30")
# requirement kind -> the products that count toward it (the cascade)
KINDS = {"spin10": ("spin10",), "t10": ("spin10", "nsr10"), "t30": ("spin10", "nsr10", "res30")}


def products(r) -> tuple[Product, ...]:
    """The three operating-reserve products, from `reserves.product.<id>.*`, and regulation (`rules.regulation`).
    `response_key` is set where its key has a row on the day the market is defined for (`r.day`): `model.dated.resolve`
    reads it there. On an earlier day the number is the key's first row, the earliest value verified."""
    out = []
    for p in PRODUCTS:
        key = f"reserves.product.{p}.response_min"
        response = float(r.v(key))
        out.append(Product(p, "up", response, online=bool(r.v(f"reserves.product.{p}.online")),
                           offline=bool(r.v(f"reserves.product.{p}.offline")),
                           response_key=key if key in r.table and r.has_row(key) else None))
    out.append(regulation.product())
    return tuple(out)


def location_sets(r) -> tuple[LocationSet, ...]:
    """EAST ⊃ SENY ⊃ NYC, LI inside the NYCA area; membership is the dated zone list `reserves.region.<r>.zones`."""
    r.v(f"reserves.region.{SEGMENT[AREA]}.zones")  # the root's zones (every internal zone): read to check it exists
    out = []
    for sid, (parent, seg, title) in REGIONS.items():
        key = f"reserves.region.{seg}.zones"
        r.v(key)
        out.append(LocationSet(sid, within=(parent,), relation="nest", members=key, title=title))
    return tuple(out)


def quantity_ref(region: str, kind: str) -> str:
    """What `Requirement.quantity` holds for a region's requirement: a parameter key or a builder reference."""
    seg = SEGMENT[region]
    if region == AREA or (region == "SENY" and kind == "t30") or (region == "LI" and kind == "t30"):
        return f"builder:nyiso.req.{seg}.{kind}"
    return f"reserves.{seg}.{kind}.mw"


def requirements(r) -> tuple[Requirement, ...]:
    out = []
    for region in (AREA, *REGIONS):
        seg = SEGMENT[region]
        for kind, prods in KINDS.items():
            q = quantity_ref(region, kind)
            if parse_ref(q).scheme == "key":
                r.v(q)  # a direct key must exist on the reading day
            out.append(Requirement(f"{kind}.{seg}", frozenset(prods), region, "min", q,
                                   f"builder:{curve_id(kind, seg)}"))
    out.append(regulation.requirement(r))
    return tuple(out)


# ---- quantities ------------------------------------------------------------------------------------------------
_HB = re.compile(r"^reserves\.seny\.t30\.hb(\d{2})(?:_(\d{2}))?\.mw$")


def _seny_t30(table, day: date, hour: int) -> float:
    for key in table.keys():
        m = _HB.match(key)
        if m:
            lo = int(m.group(1))
            hi = int(m.group(2) or m.group(1))
            if lo <= hour <= hi:
                return float(table.value(key, day))
    raise MissingParam(table.market, f"reserves.seny.t30.hb{hour:02d}.mw", day, False)


def _urr_applies(table, day: date, process: str, req: Requirement) -> bool:
    """`reserve_curves.urr_applies` for requirement `req` (id `<kind>.<region>`): the curve's band and the MW agree."""
    kind, region = req.id.split(".", 1)
    return urr_applies(table, day, process, kind, region)


def requirement_mw(table, req: Requirement, day: date, hour: int, process: str = "da", urr_mw: float = 0.0,
                   li_t30_mw: float | None = None) -> float:
    """The MW target of requirement `req` on operating day `day`, hour beginning `hour`, in `process` ("da" or "rt"),
    including `urr_mw` where the tariff includes the URR in that requirement. LI 30-minute is ISO-set inside
    [reserves.li.t30.min_mw, reserves.li.t30.max_mw]: pass `li_t30_mw` (it is not published)."""
    kind = req.id.split(".")[0]
    q = parse_ref(req.quantity).name
    if q.startswith("nyiso.req.nyca."):
        base = float(table.value(f"reserves.nyca.{kind}.fraction_of_A", day)) * \
            float(table.value("reserves.largest_contingency_mw", day))
    elif q == "nyiso.req.seny.t30":
        base = _seny_t30(table, day, hour)
    elif q == "nyiso.req.li.t30":
        lo, hi = float(table.value("reserves.li.t30.min_mw", day)), float(table.value("reserves.li.t30.max_mw", day))
        if li_t30_mw is None:
            raise ValueError(f"LI 30-minute requirement is ISO-set within [{lo:g}, {hi:g}] MW and not published; pass "
                             "li_t30_mw")
        if not lo <= li_t30_mw <= hi:
            raise ValueError(f"li_t30_mw {li_t30_mw:g} is outside the published range [{lo:g}, {hi:g}]")
        base = float(li_t30_mw)
    else:
        base = float(table.value(q, day))
    return base + (urr_mw if _urr_applies(table, day, process, req) else 0.0)


# ---- the cascade -----------------------------------------------------------------------------------------------
def ancestors(market, region: str) -> tuple[str, ...]:
    """`region` and every set it nests in, up to the area (e.g. NYC -> NYC, SENY, EAST, NYCA)."""
    parents = {s.id: s.within for s in market.location_sets}
    out, todo = [], [region]
    while todo:
        x = todo.pop(0)
        if x not in out:
            out.append(x)
            todo.extend(parents.get(x, ()))
    return tuple(out)


def clearing_price(market, duals: Mapping[str, float], product: str, region: str) -> float:
    """MCP of `product` for reserves located in `region` (the most specific set: NYCA means West of Central-East):
    the sum of the duals of every requirement that counts the product and sits in `region` or above it
    (MST 15.4.6.1). `duals` maps requirement id -> shadow price. Long Island suppliers settle at the SENY price
    (MST 15.4.4.2), which a caller gets with `region="SENY"`."""
    up = set(ancestors(market, region))
    return float(sum(duals.get(r.id, 0.0) for r in market.requirements
                     if product in r.products and r.locations in up))


def scarcity_requirement(*_args, **_kwargs):
    """A real-time Scarcity Reserve Requirement over a region set at activation (MST 15.4.6.2)."""
    raise EngineNeeded("reserves_nested.scarcity_requirement", "a dynamic requirement location set (RT only)")


def _q_builder(seg: str, kind: str, reads: tuple[str, ...]) -> Builder:
    return Builder(f"nyiso.req.{seg}.{kind}", requirement_mw, reads, doc=f"{seg.upper()} {kind} requirement MW",
                   optional=("reserves.urr.enabled", "reserves.urr.dam_applies_to", "reserves.urr.rt_applies_to"))


BUILDERS = (
    *(_q_builder("nyca", k, (f"reserves.nyca.{k}.fraction_of_A", "reserves.largest_contingency_mw")) for k in KINDS),
    _q_builder("seny", "t30", ("reserves.seny.t30.hb*",)),
    _q_builder("li", "t30", ("reserves.li.t30.min_mw", "reserves.li.t30.max_mw")),
)
