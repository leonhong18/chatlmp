"""CAISO's `Market`: CAISO, the WEIM and EDAM on the shared data model, built from the tables.

    from chatlmp_caiso.market import MARKET, build
    MARKET.processes()        # {"da": (edam_rse, ifm_mpm, ifm), "ruc": (ruc_mpm, ruc), "hasp": ..., "fmm": ..., "rtd": ...}
    m, keys = build_with_keys()  # the definition and every parameter key it read

**Where things come from.** Every value is read from the parameter tables (`params/*.csv`) by key through
`tables.Reader`; the code here holds only structure: which record a table entry becomes, the ids CAISO's terms map to
(MCE → `energy`), and the pass graph. Fields the shared model types as parameter keys (`WeightSet.members`,
`Requirement.quantity`) hold keys checked to exist. Quantities CAISO publishes as data rather than rules (AS, IR, RC
and FRP requirements) are named `series:<family>.<...>`; the data adapters bind them to OASIS reports
(`SERIES` lists each family and its report).

**The definition is date-free.** It holds every area and product that any row of the tables names, at any date. It
lists no aggregate location: hub, DLAP and ELAP ids are CAISO's registry, which comes from the user's own ATL_APNODE
file, never from the package (`_locations`). Who clears in which process on a day is `Area.active` (`area.active.<BAA>`, `chatlmp_markets.active_areas`);
dated values go through keys (`PenaltyClass.band_keys`, `Product.response_key`, `duration_key`, `duration_keys`, filled
by `chatlmp_markets.model.dated.resolve`). `build_on(day)` (the plug-in's `MARKET_ON`) is the same definition with only
the keys that have a row that day, so a day before a key's first row can still be read.

**Not here yet** (each a stub or a gap, listed in params/KEYS.md "Gaps the Market definition found"):
- links: the TSR transfer pairs between BAAs and their scheduling limits are published per interval
  (`ENE_EIM_TRANSFER_LIMITS*`), not as a catalogue, so `Market.links` is empty until a reader builds them
  (`rules.footprint.transfer_links`);
- the GHG regulation area's BAA membership (`rules.ghg`);
- the EDAM RSE's penalty table and integer policy.
"""
from __future__ import annotations

import dataclasses
from datetime import date

from chatlmp_markets import (CONGESTION, ENERGY, GHG, LOSS, Area, Component, Horizon, Location, LocationSet, Market,
                             Pass, PenaltyClass, ProcessClock, Product, Reference, Requirement, Run, WeightSet)
from chatlmp_markets.params import MissingParam, ParamTable
from chatlmp_markets.timeline import PT

from .backcast.ladder import rungs
from .data.oasis import LMP_PART_SIGN, LMP_PARTS
from .tables import MARKET_ID, Reader, table

TITLE = "CAISO: California ISO day-ahead and real-time markets, with the WEIM and EDAM"

# The CAISO balancing authority area, as the tables name it (edam.member.CISO). Some BPM tables call it "CAISO"
# (regime.constraint_relaxation_threshold.CAISO); rules.penalties maps that.
CISO = "CISO"

# The source key of OASIS (`Market.sources`): files the user downloads from OASIS and imports; the Market only names it.
OASIS = "caiso_oasis"

# CAISO's component names (the published LMP_TYPE values, data.oasis.LMP_PARTS) -> the shared model's canonical ids.
CANONICAL = {"MCE": ENERGY, "MCC": CONGESTION, "MCL": LOSS, "MGHG": GHG}
LMP = "lmp"

# Product traits that are definitions, not values (Appendix A; BPM-MO 2.2.2, 6.6.8, 7.1.3): direction, who may
# provide it (online = synchronized, offline = can be started or committed), and whether it carries mileage. The
# numbers (response window, duration) are table rows `product.<id>.response_min` / `.duration_min`. IR and RC
# eligibility of offline resources is inferred from their co-optimization with commitment (IFM, RUC): a gap.
# RC has no response window at all (`NO_RESPONSE_WINDOW`).
TRAITS = {
    "reg_up": ("up", True, False, True),
    "reg_down": ("down", True, False, True),
    "spin": ("up", True, False, False),
    "non_spin": ("up", True, True, False),
    "iru": ("up", True, True, False),
    "ird": ("down", True, True, False),
    "rcu": ("up", True, True, False),
    "rcd": ("down", True, True, False),
    "fru": ("up", True, False, False),
    "frd": ("down", True, False, False),
}

# AS regions as location sets (BPM-MO 4.1.1): the Expanded System Region (CAISO BAA plus System Resources at its
# scheduling points) contains the System Region (internal resources), which contains the AS Sub-Regions. An ASMP sums
# the shadow prices of every region containing the resource (reserves.as.region_price_rule), hence "nest".
REGION_SETS = {
    "expanded_system_region": "as_expanded_system",
    "system_region": "as_system",
    "sub_region": "as_sub_region",
}
NO_RESPONSE_WINDOW = frozenset({"rcu", "rcd"})
EDAM_AREA = "edam_area"
FRP_GROUP = "frp_group"

# The published series behind each requirement quantity (bound by the data adapters to these OASIS reports).
SERIES = {
    "as_req": "AS_REQ (ancillary service requirements by AS region, DAM and RTM)",
    "ir_req": "DAM_CAP_REQ_AWRD_GRP (imbalance reserve requirements by product and EDAM BAA)",
    "rc_req": "DAM_CAP_REQ_AWRD_GRP (reliability capacity requirements by BAA)",
    "frp_req": "ENE_FLEX_RAMP_REQT (flexible ramp requirements by BAA and the passing group)",
    "as_sub_region": "the AS Sub-Regions published in AS_REQ (ANC_REGION) with the members each holds",
}

# The builders named by `builder:` references (rules.references gives each one).
MILEAGE_BUILDER = "caiso.reserves.reg_mileage"

# Penalty tables a run names: "<market>.<run>"; the classes of a table are the PenaltyClass ids
# "<market>.<constraint>.<run>[.<basis>]" (the keys `penalty.<...>` minus the prefix). rules.penalties resolves them.
PENALTY_PREFIX = "penalty."


def _series(family: str, *parts: str) -> str:
    assert family in SERIES, family
    return "series:" + ".".join((family, *parts))


# ---- the parts -----------------------------------------------------------------------------------------------
def _areas(r: Reader) -> tuple[list[Area], list[WeightSet], list[str]]:
    edam = r.suffixes("edam.member.")
    weim = r.suffixes("weim.member.")
    ids = [CISO] + sorted((set(edam) | set(weim)) - {CISO})
    # App. C A.1: the energy reference is the distributed load of the Market Area (the EDAM area in the day-ahead,
    # the WEIM area in real time: interchange.market_area); MEC is per BAA.
    ref_key = r.key("losses.reference.energy")
    r.key("interchange.market_area")
    weights = [WeightSet("ref.da.market_area_load", rule="fixed", members=ref_key),
               WeightSet("ref.rt.market_area_load", rule="fixed", members=ref_key)]
    areas = [Area(a, interconnection="west", reference_da=Reference("weights", weights=weights[0].id),
                  reference_rt=Reference("weights", weights=weights[1].id), energy_name="MEC",
                  active=r.key(f"area.active.{a}")) for a in ids]
    return areas, weights, sorted(set(edam) | {CISO})


def _locations(r: Reader, area_ids: set[str]) -> tuple[list[Location], list[WeightSet]]:
    """The aggregate locations and their weight sets. The weight sets are rules (tariff and BPM rows); the locations
    themselves (hub, DLAP and ELAP ids) are CAISO's registry, which the package does not carry: they come from the
    user's own ATL_APNODE file at run time, so the date-free definition lists none."""
    method = r.key("aggregate.price_method")  # every CAISO aggregate is priced inside the optimization
    zone_w = WeightSet("hub.zone_generation", rule="gen_prior_year", members=r.key("aggregate.hub.weight_rule"))
    baa_w = WeightSet("hub.baa_generation", rule="in_opt", members=r.key("aggregate.baa_hub.weight_rule"))
    lap_w = WeightSet("lap.load", rule="in_opt", members=method)
    r.key("aggregate.effectiveness_threshold.hub_and_dlap")
    locs: list[Location] = []
    return locs, [zone_w, baa_w, lap_w]


def _products(r: Reader) -> dict[str, list[Product]]:
    groups = {"as": r.items("reserves.as.products"), "ir": r.items("reserves.ir.products"),
              "rc": r.items("reserves.rc.products"), "frp": r.items("frp.products")}
    out: dict[str, list[Product]] = {}
    for g, ids in groups.items():
        for p in ids:
            if p not in TRAITS:
                raise ValueError(f"the tables list a CAISO product {p!r} that market.TRAITS does not describe")
            direction, online, offline, mileage = TRAITS[p]
            response = None if p in NO_RESPONSE_WINDOW else r.key(f"product.{p}.response_min")
            duration, rt = f"product.{p}.duration_min", f"product.{p}.duration_rt_min"
            out.setdefault(g, []).append(Product(
                p, direction, None, online, offline, None, mileage, response_key=response,
                duration_key=r.key(duration) if duration in r.t else None,
                duration_keys={proc: r.key(rt) for proc in ("fmm", "rtd")} if rt in r.t else {}))
    return out


def _location_sets(r: Reader) -> list[LocationSet]:
    ex, sy, sub = (REGION_SETS[k] for k in ("expanded_system_region", "system_region", "sub_region"))
    r.key("reserves.as.region_price_rule")
    return [
        LocationSet(ex, within=(CISO,), title="AS Expanded System Region: the CAISO BAA plus System Resources at its "
                                              "scheduling points"),
        LocationSet(sy, within=(ex,), title="AS System Region: resources internal to the CAISO BAA (minimum "
                                            "reserves.as.region.system.min_pct_of_expanded of the expanded requirement)"),
        LocationSet(sub, within=(sy,), family=True, members=_series("as_sub_region", "members"),
                    title="the AS Sub-Regions (reserves.as.sub_region_count of them, for Path 15 and Path 26 "
                          "congestion), a family of regions the data lists; which one applies is set per hour"),
        LocationSet(EDAM_AREA, title="the EDAM area: the BAAs with edam.member.<BAA> on the day (rules.footprint)"),
        LocationSet(FRP_GROUP, title="the BAAs that passed the FRU/FRD sufficiency and capacity tests in the interval; "
                                     "a BAA that failed is procured on its own requirement"),
    ]


def _requirements(r: Reader, products: dict[str, list[Product]], edam: list[str], areas: list[str]) -> list[Requirement]:
    req: list[Requirement] = []
    cascade = r.items("reserves.as.cascade.order", sep=">") if r.value("reserves.as.cascade.enabled") else ()
    reg_region = REGION_SETS[r.text("reserves.regulation.enforced_region")]
    regions = list(REGION_SETS.values())
    r.key("reserves.as.region.system.min_pct_of_expanded")
    for p in products["as"]:
        served_by = cascade[: cascade.index(p.id) + 1] if p.id in cascade else (p.id,)
        for loc in ([reg_region] if p.mileage else regions):  # regulation is set for one region only
            req.append(Requirement(f"{p.id}.min.{loc}", frozenset(served_by), loc, "min",
                                   _series("as_req", p.id, loc), f"scarcity.{p.id}"))
        if p.mileage:  # regulation's movement requirement (the record only: rules.reserves.mileage_requirement)
            req.append(Requirement(f"{p.id}.mileage", frozenset({p.id}), reg_region, "min",
                                   f"builder:{MILEAGE_BUILDER}.{p.id}", None, kind="mileage"))
    if r.value("reserves.as.max_upward_capacity.enforced_per_region"):
        for loc in regions:
            req.append(Requirement(f"as_max_upward.{loc}", frozenset(cascade), loc, "max",
                                   _series("as_req", "max_upward", loc), "scarcity.upward_sum"))
    deploy = r.key("ir.deployment_factor")
    for p in products["ir"]:
        for b in edam:  # the requirement point's id is in the published file, not in these tables
            req.append(Requirement(f"{p.id}.{b}", frozenset({p.id}), b, "min", _series("ir_req", p.id, b),
                                   "ir.procurement_curve"))
        # the deployment scenario: a linear copy of the network with its own per-BAA balance (App. C B.1)
        req.append(Requirement(f"{p.id}.deployment", frozenset({p.id}), EDAM_AREA, "max", deploy, None,
                               kind="scenario"))
    for p in products["rc"]:
        for b in edam:
            req.append(Requirement(f"{p.id}.{b}", frozenset({p.id}), b, "min", _series("rc_req", p.id, b), None))
    for p in products["frp"]:
        req.append(Requirement(f"{p.id}.group", frozenset({p.id}), FRP_GROUP, "min", _series("frp_req", p.id, "group"),
                               "frp.surplus_curve"))
        for b in areas:
            req.append(Requirement(f"{p.id}.{b}", frozenset({p.id}), b, "min", _series("frp_req", p.id, b),
                                   "frp.surplus_curve"))
    return req


def _penalty_classes(r: Reader) -> list[PenaltyClass]:
    # CAISO's penalties are one price per constraint, run and basis (no graduated bands): one band from zero.
    return [PenaltyClass(k[len(PENALTY_PREFIX):], bands=(), basis="pct", band_keys=((0.0, k),))
            for k in r.under(PENALTY_PREFIX)]


def _runs_and_passes(r: Reader, products: dict[str, list[Product]]) -> tuple[list[Run], list[Pass], list[Pass]]:
    comps = frozenset(CANONICAL[c] for c in LMP_PARTS) | {LMP}
    ids = {g: frozenset(p.id for p in ps) for g, ps in products.items()}
    r.key("regime.pricing_run.slack_range")
    # The pricing run keeps the scheduling run's relaxations as bounded slack and prices them with its own table; its
    # integer policy and penalties are the Run's fields. backcast.clearing resolves the names onto the shared core.
    pricing_transforms = ("slack_around_scheduling_solution", "pricing_parameters")
    day_ahead = Horizon(r.key("dam.horizon_hours"), "h")

    def pair(name: str, table_id: str, integers: str, publishes: frozenset[str],
             horizon: Horizon | None = None) -> list[Run]:
        return [Run(f"{name}.scheduling", "dispatch", ("scheduling_parameters",), f"{table_id}.scheduling", integers,
                    None, frozenset(), horizon),
                Run(f"{name}.pricing", "pricing", pricing_transforms, f"{table_id}.pricing", "fixed",
                    f"{name}.scheduling", publishes, horizon)]

    runs: list[Run] = []
    da: list[Pass] = []
    for name in r.items("dam.passes", sep=">"):
        if name == "edam_rse":
            transforms = ("per_baa_balance",)
            if not r.value("edam.rse.enforces_intra_baa_transmission"):
                transforms += ("no_intra_baa_transmission",)
            runs.append(Run("edam_rse", "dispatch", transforms, "edam_rse", "relaxed", None, frozenset()))
            da.append(Pass("edam_rse", "forecast_avg", "free", None, ("edam_rse",), None, False, "da", horizon=day_ahead))
        elif name == "ifm_mpm":
            r.key("mitigation.dcpa.scenarios_ifm")
            runs.append(Run("ifm_mpm", "dispatch", ("dcpa_scenarios",), "ifm.scheduling", "free", None, frozenset()))
            da.append(Pass("ifm_mpm", "bids", "free", None, ("ifm_mpm",), "dcpa", False, "da", horizon=day_ahead))
        elif name == "ifm":
            runs += pair("ifm", "ifm", "free", comps | ids["as"] | ids["ir"])
            da.append(Pass("ifm", "bids", "free", None, ("ifm.scheduling", "ifm.pricing"), None, True, "da",
                           horizon=day_ahead))
        elif name == "ruc_mpm":
            # Tariff 31.9: after the IFM and before RUC, on unmitigated RUC Availability Bids; competitiveness per 39.7.2.
            runs.append(Run("ruc_mpm", "dispatch", ("dcpa_scenarios",), "ruc.scheduling", "free", None, frozenset()))
            da.append(Pass("ruc_mpm", "forecast_avg", "carry", "ifm", ("ruc_mpm",), "dcpa", False, "ruc",
                           horizon=day_ahead))
        elif name == "ruc":
            runs += pair("ruc", "ruc", "free", ids["rc"])
            da.append(Pass("ruc", "forecast_avg", "carry", "ifm", ("ruc.scheduling", "ruc.pricing"), None, True,
                           "ruc", horizon=day_ahead))
        else:
            raise ValueError(f"dam.passes names a pass {name!r} that market.py does not build")

    rt: list[Pass] = []
    prev: str | None = None
    for name in r.items("rtm.passes", sep=">"):
        r.key(f"rtm.{name}.periodicity_min")
        if name == "hasp":
            runs += pair("hasp", "rtm", "free", comps | ids["as"])
            p = Pass("hasp", "forecast_avg", "free", None, ("hasp.scheduling", "hasp.pricing"), "dcpa", True, "hasp",
                     carry_da=("ifm", "ruc"))
        elif name == "stuc":
            runs.append(Run("stuc", "dispatch", ("short_start_commitment",), "rtm.scheduling", "free", None,
                            frozenset(), Horizon(r.key("rtm.stuc.horizon_min"), "min")))
            p = Pass("stuc", "forecast_avg", "carry", prev, ("stuc",), None, False, "fmm")
        elif name == "rtuc":
            runs += pair("rtuc", "rtm", "free", comps | ids["as"] | ids["frp"])
            p = Pass("rtuc", "forecast_avg", "carry", prev, ("rtuc.scheduling", "rtuc.pricing"), "dcpa", True, "fmm")
        elif name == "rtd":
            r.key("rtm.rtd.intervals_max")
            runs += pair("rtd", "rtm", "fixed", comps | ids["frp"], Horizon(r.key("rtm.rtd.horizon_max_min"), "min"))
            p = Pass("rtd", "forecast_avg", "carry", prev, ("rtd.scheduling", "rtd.pricing"), "dcpa", True, "rtd")
        else:
            raise ValueError(f"rtm.passes names a pass {name!r} that market.py does not build")
        rt.append(p)
        prev = name
    return runs, da, rt


def _components(r: Reader) -> list[Component]:
    sources = r.suffixes("component.source.")
    out = []
    for name in LMP_PARTS:  # the published file format (data.oasis), not a table row
        col = r.text(f"component.oasis_item.{name}")
        sign = LMP_PART_SIGN[name]
        out.append(Component(CANONICAL[name], source_names={s: col for s in sources}, sign={s: sign for s in sources}))
    r.key("component.oasis_item.lmp")
    return out


def _clock(r: Reader) -> list[ProcessClock]:
    """When each process runs (`Market.clock`, read by `chatlmp_markets.model.dated.clock_on`); HASP runs as an RTUC
    mode, in 15-minute intervals."""
    return [ProcessClock("da", r.key("settlement.dam.interval_min"), deadlines={"bid_close": r.key("dam.bid_close_local")}),
            ProcessClock("ruc", r.key("settlement.dam.interval_min")),
            ProcessClock("hasp", r.key("rtm.rtuc.periodicity_min"), r.key("rtm.hasp.periodicity_min"),
                         {"bid_close_min_before_hour": r.key("rtm.bid_close_minutes_before_hour")}),
            ProcessClock("fmm", r.key("settlement.fmm.interval_min"), r.key("rtm.rtuc.periodicity_min")),
            ProcessClock("rtd", r.key("settlement.rtd.interval_min"), r.key("rtm.rtd.periodicity_min"))]


# ---- the market ----------------------------------------------------------------------------------------------
def build_with_keys(t: ParamTable | None = None) -> tuple[Market, frozenset[str]]:
    """CAISO's Market from a parameter table (default: the package's), and every key the build read."""
    r = Reader(t if t is not None else table())
    areas, ref_weights, edam = _areas(r)
    area_ids = [a.id for a in areas]
    locations, loc_weights = _locations(r, set(area_ids))
    products = _products(r)
    runs, da, rt = _runs_and_passes(r, products)
    components = _components(r)
    m = Market(
        id=MARKET_ID,
        title=TITLE,
        display_tz=PT.zone,
        areas=tuple(areas),
        links=(),
        locations=tuple(locations),
        weight_sets=tuple(ref_weights + loc_weights),
        products=tuple(p for ps in products.values() for p in ps),
        requirements=tuple(_requirements(r, products, edam, area_ids)),
        penalty_classes=tuple(_penalty_classes(r)),
        runs=tuple(runs),
        da_passes=tuple(da),
        rt_chain=tuple(rt),
        components=tuple(components),
        sources=(OASIS,),
        ladder=rungs(r),
        docs=("`chatlmp caiso footprint --help` (every CAISO caveat, inline)", "docs/guide/caiso.md"),
        location_sets=tuple(_location_sets(r)),
        clock=tuple(_clock(r)),
        time_base=PT.id,
    )
    return m, frozenset(r.read)


def build(t: ParamTable | None = None) -> Market:
    return build_with_keys(t)[0]


def build_on(day: date, market: Market | None = None, t: ParamTable | None = None) -> Market:
    """The definition on an operating day (the plug-in's `MARKET_ON`): the penalty classes and product numbers whose
    keys have a row that day. The tables only hold values from their first verified date (H1), and the price-only rungs
    must not stop on a day that predates a penalty key they never read. A real-time-only BAA stays in `areas`:
    `active_areas` says who clears where."""
    m = market if market is not None else MARKET
    t = t if t is not None else table()

    def has(key: str | None) -> bool:
        if key is None:
            return False
        try:
            t.at(key, day)
        except MissingParam:
            return False
        return True

    classes = tuple(c for c in m.penalty_classes if all(has(k) for _, k in c.band_keys))
    products = tuple(dataclasses.replace(
        p, response_key=p.response_key if has(p.response_key) else None,
        duration_key=p.duration_key if has(p.duration_key) else None,
        duration_keys={proc: k for proc, k in p.duration_keys.items() if has(k)}) for p in m.products)
    return dataclasses.replace(m, penalty_classes=classes, products=products)


MARKET = build()
