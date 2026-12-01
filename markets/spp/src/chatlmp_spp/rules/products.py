"""SPP's reserve products, the seven nested requirement families, Reserve Zones and price cascading.

Sources: IMP Rev 121 §4.1.3 (requirements per BAA and Reserve Zone), §4.1.3.1 (zone minimum and maximum),
§4.1.3.3-4.1.3.4 (ramp capability, Uncertainty Reserve), §4.5.3.2 (MCPs: seven constraint families at BAA and zone
level, cascading); Tariff Attachment AE §3.1.3 (semi-annual zone configuration), §3.1.7 (substitution), §8.3.4
(MCP formulas).

What the shared engine must provide (feature F4): requirement rows over product sets and location sets
with min and max sense, and a product's clearing price as the sum of the duals of every requirement whose set holds
it, summed over the zone and its area (SPP's zone and BAA curves add: `LocationSet.relation = "add"`). The shared
reserve framework builds the rows; the cascading itself is the sum in `mcp` below, which needs only the duals.

Implemented: the `Product`, `LocationSet` and `Requirement` records from the tables, and `mcp`. Requirement
quantities are published series (BAA level) or not published (zone minimum and maximum), so each requirement names a
`series:` reference (`chatlmp_spp.references`); the demand-curve builders are in `demand_curves.py`.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from chatlmp_markets import LocationSet, Market, Product, Requirement

from ..tables import Reader
from . import areas as _areas

# What each product is (its id in reserve.products). Directions and AGC deployment are definitions, not values.
_CATALOGUE: dict[str, tuple[str, str, str | None]] = {
    # id: (title, direction, response key; None = regulation, deployed by AGC, with no response window in the Protocols)
    "regup": ("Regulation-Up", "up", None),
    "regdn": ("Regulation-Down", "down", None),
    "spin": ("Spinning Reserve", "up", "reserve.response_min.spin"),
    "supp": ("Supplemental Reserve", "up", "reserve.response_min.supp"),
    "ramp_up": ("Ramp Capability Up", "up", "reserve.response_min.ramp"),
    "ramp_dn": ("Ramp Capability Down", "down", "reserve.response_min.ramp"),
    "uncertainty": ("Uncertainty Reserve", "up", "reserve.response_min.uncertainty"),
}


@dataclass(frozen=True)
class Family:
    """One of the seven nested requirement families (IMP §4.5.3.2), at BAA and at Reserve Zone level."""

    id: str
    title: str
    products: frozenset[str]
    curve: str  # a demand_curves.BUILDERS id


def product_ids(r: Reader) -> tuple[str, ...]:
    ids = r.items("reserve.products")
    unknown = set(ids) - set(_CATALOGUE)
    if unknown:
        raise ValueError(f"spp tables on {r.day}: reserve.products names {sorted(unknown)}, which this package does "
                         "not describe")
    return ids


def products(r: Reader) -> tuple[Product, ...]:
    offline = set(r.items("reserve.offline_eligible"))
    mileage = set(r.items("reserve.mileage_products"))
    out = []
    for pid in product_ids(r):
        _, direction, key = _CATALOGUE[pid]
        if key is not None:
            r.number(key)  # the key must hold on the build day; `resolve` reads it on the day a run clears
        out.append(Product(pid, direction, None, online=True, offline=pid in offline, mileage=pid in mileage,
                           response_key=key))
    return tuple(out)


def families(r: Reader) -> tuple[Family, ...]:
    """The families whose products all clear on the day, from the tables' contingency and substitution rules."""
    live = set(product_ids(r))
    contingency = frozenset(r.items("reserve.contingency.products"))
    regup_counts = r.flag("reserve.substitution.regup_for_contingency")
    if not r.flag("reserve.substitution.spin_for_supp"):
        raise ValueError(f"spp tables on {r.day}: Spin no longer substitutes for Supplemental; the Operating Reserve "
                         "family needs a separate Supplemental row")
    if r.flag("reserve.substitution.ramp_and_uncertainty"):
        raise ValueError(f"spp tables on {r.day}: ramp and Uncertainty Reserve now substitute; revise the families")
    if not r.flag("reserve.price_cascading"):
        raise ValueError(f"spp tables on {r.day}: price cascading is off; the nested families no longer apply")
    fams = (
        Family("or", "Operating Reserve (Regulation-Up + Contingency Reserve)",
               contingency | ({"regup"} if regup_counts else set()), "spp.curve.contingency"),
        Family("regup_spin", "Regulation-Up + Spinning", frozenset({"regup", "spin"}), "spp.curve.regup_spin"),
        Family("regup", "Regulation-Up", frozenset({"regup"}), "spp.curve.reg_up"),
        Family("regdn", "Regulation-Down", frozenset({"regdn"}), "spp.curve.reg_dn"),
        Family("ramp_up", "Ramp Capability Up", frozenset({"ramp_up"}), "spp.curve.ramp_up"),
        Family("ramp_dn", "Ramp Capability Down", frozenset({"ramp_dn"}), "spp.curve.ramp_dn"),
        Family("uncertainty", "Uncertainty Reserve", frozenset({"uncertainty"}), "spp.curve.uncertainty"),
    )
    out = tuple(f for f in fams if f.products <= live)
    if len(out) == len(fams) and r.has("reserve.constraint_families"):
        if r.number("reserve.constraint_families") != len(out):
            raise ValueError(f"spp tables on {r.day}: reserve.constraint_families is "
                             f"{r.value('reserve.constraint_families')}, this package builds {len(out)}")
    return out


def zone_set_id(zone: str) -> str:
    return f"zone_{zone}"


def zones(r: Reader) -> dict[str, tuple[str, ...]]:
    """{area id: Reserve Zone ids}: none from the tables. The zone ids are SPP's own identifiers, read from the user's
    registry file (its RESZONE column, `data.registry`), so the definition names no zone and its requirements are per
    balancing area (zone-level ones would read `series:` references nothing supplies: Reserve Zone minimums are not
    published)."""
    east, west = _areas.east_west(r)
    return {east: ()} | ({west: ()} if west is not None else {})


def location_sets(r: Reader) -> tuple[LocationSet, ...]:
    relation = "add" if r.flag("curve.levels_add") else "nest"
    r.items("reserve.zone.config_effective_dates")  # membership changes on these days: the registry is dated
    return tuple(LocationSet(zone_set_id(z), within=(area,), relation=relation,
                             members=f"registry:reserve_zone.{z}", title=f"Reserve Zone {z}")
                 for area, zs in zones(r).items() for z in zs)


def quantity_key(family: str, where: str, sense: str = "min") -> str:
    base = f"series:requirement.{family}.{where.lower()}"
    return base if sense == "min" else f"{base}.max"


def requirements(r: Reader) -> tuple[Requirement, ...]:
    fams = families(r)
    out = []
    for area, zs in zones(r).items():
        for f in fams:
            out.append(Requirement(f"{f.id}.{area.lower()}", f.products, area, "min", quantity_key(f.id, area),
                                   f.curve, kind="cumulative"))
        for z in zs:
            zid = zone_set_id(z)
            for f in fams:
                out.append(Requirement(f"{f.id}.{zid}", f.products, zid, "min", quantity_key(f.id, zid), f.curve,
                                       kind="zonal"))
            orf = next(f for f in fams if f.id == "or")
            out.append(Requirement(f"or.{zid}.max", orf.products, zid, "max", quantity_key("or", zid, "max"), None,
                                   kind="deliverability"))
    return tuple(out)


def mcp(market: Market, product: str, where: str, duals: Mapping[str, float]) -> float:
    """A product's clearing price in a balancing area (`where`, an area id) or in a Reserve Zone the market defines (its
    zone id): the sum of the duals of every requirement that holds the product, over the zone and its area (IMP
    §4.5.3.2: MCP_RegUp = σ_RegUp + σ_RegUp+Spin + σ_OR, each over BAA and zone). The tables define no zone (`zones`),
    so today `where` is an area. `duals` maps requirement ids to their duals; a requirement with no dual counts 0."""
    market.product(product)
    zset = next((s for s in market.location_sets if s.id == zone_set_id(where)), None)
    if zset is not None:
        scope = {zset.id, *zset.within}
    elif any(a.id == where for a in market.areas):
        scope = {where}
    else:
        raise ValueError(f"{where!r} is neither an area nor a Reserve Zone of the market")
    return sum(duals.get(req.id, 0.0) for req in market.requirements
               if product in req.products and req.locations in scope and req.sense == "min")


__all__ = ["Family", "families", "location_sets", "mcp", "product_ids", "products",
           "quantity_key", "requirements", "zone_set_id", "zones"]
