"""The MISO `Market`, on interface version 2, built from the parameter tables (`params/*.csv`).

`MARKET` is `build()`: the definition as of `tables.newest_rule_day()`, the latest day any open-ended row starts.
`build(as_of=day)` gives the structure in force on another day. Dated numbers are parameter keys: penalty bands
(`PenaltyClass.band_keys`) and product times (`Product.response_key`) are filled on a day by
`chatlmp_markets.model.dated.resolve`, and limits, requirements and curves resolve at the interval cleared.

`market_on(day)` is the plug-in's `MARKET_ON`: `build` for the day. Fields that hold a reference use the grammar of
`chatlmp_markets.model.refs` (a bare key, `series:`, `registry:`); `resolver()` builds the `Resolver` that resolves
them from `SERIES` and `REGISTRIES`, and `tests/test_market.py` checks `Resolver.unresolved` is empty.

Prices have a derived energy column (`Component.derived`, MISO publishes no MEC); the RDT is `Market.injection_rows`
(`rules/rdt.injection_row`); the timeline is `Market.clock` and `Market.time_base`.
"""
from __future__ import annotations

from datetime import date
from types import MappingProxyType

from chatlmp_markets import (Area, Component, Horizon, Location, LocationSet, Market, Pass, ProcessClock, Product,
                             Reference, Requirement, Resolver, Run, WeightSet)
from chatlmp_markets.timeline import BASES

from .backcast.ladder import ladder
from .rules import decompose, rdt, runs, schedules
from .tables import Unresolved, latest, newest_rule_day, starts, table, value

ID, TITLE = "miso", "MISO (Midcontinent ISO)"
AREA = "MISO"

# ---- references the data model holds as strings ------------------------------------------------------------------
# name -> (what it is, what supplies it, parameter keys that document or bound it)
SERIES = MappingProxyType({
    "da_fixed_demand_bids": ("hourly DA fixed demand bids by node: the DA reference-bus weights",
                             "a cleared-bids reader (masked, 3-month lag; not built)", ("lmp.reference_bus.da",)),
    "rt_stlf_by_lba": ("short-term load forecast by local balancing area: the RT reference-bus weights",
                       "not public at the needed resolution; inferred and flagged", ("lmp.reference_bus.rt",)),
    "reg_requirement": ("hourly market-wide Regulating Reserve requirement", "a reader (source file not yet identified)",
                        ("reserve.regulating.requirement_mw",)),
    "reg_spin_requirement": ("hourly Reg+Spin requirement (regulating plus spinning)",
                             "a reader (source file not yet identified)",
                             ("reserve.regulating.requirement_mw", "reserve.spinning.requirement_mw")),
    "or_requirement": ("hourly Operating Reserve requirement (regulating plus contingency)",
                       "a reader (source file not yet identified)",
                       ("reserve.regulating.requirement_mw", "reserve.spinning.requirement_mw",
                        "reserve.supplemental.requirement_mw", "reserve.contingency.min_requirement")),
    "largest_unit_contingency": ("the generation-based (largest-unit) reserve rows' quantities (GOR, GRS)",
                                 "inferred from public fleet data; flagged", ("reserve.contingency.min_requirement",)),
    "zonal_or_minimum": ("minimum Operating Reserve per reserve zone", "a reader (source file not yet identified)",
                         ("reserve.zone.count", "reserve.zone.reconfiguration")),
    "str_requirement": ("hourly market-wide STR requirement", "a reader (source file not yet identified)",
                        ("str.requirement.min_mw", "str.requirement.normal_range_mw")),
    "str_post_deployment": ("sub-regional and local STR post-deployment constraint quantities", "not public",
                            ("str.post_deployment.original_price",)),
    "up_ramp_requirement": ("Up Ramp requirement: net-load uncertainty plus the forecast net-load ramp",
                            "uncertainty from the tables, ramp from the filed load forecast",
                            ("up_ramp.requirement.uncertainty_mw", "up_ramp.requirement.forecast_ramp_floor_mw")),
    "down_ramp_requirement": ("Down Ramp requirement", "no value in the tables (the curve price disables it)",
                              ("down_ramp.demand_curve.price",)),
    "ramp_post_deployment": ("ramp post-deployment (deliverability) constraint quantities", "not public",
                             ("ramp_deliverability.demand_curve.price",)),
    "m2m_monitoring_rto_shadow_price": ("the monitoring RTO's shadow price on an M2M flowgate",
                                        "not modelled here (market-to-market coordination with the neighbouring RTO)",
                                        ("tcdc.applies_to_m2m",)),
})
REGISTRIES = MappingProxyType({
    "hub_members": ("EPNode members of each trading hub",
                    "a node registry a person supplies in <archive>/nodes/ (inferred; MISO publishes no bus list)"),
    "load_zone_members": ("EPNode members of each load zone", "a node registry a person supplies in <archive>/nodes/"),
    "arr_zone_members": ("EPNode members of each ARR-zone 'hub'", "a node registry a person supplies in <archive>/nodes/"),
    "interface_generators": ("non-nuclear generator EPNodes of each external BA",
                             "a node registry a person supplies in <archive>/nodes/ (from public fleet data)"),
    "mheb_capacity_weights": ("Manitoba interface members with capacity weights",
                              "a node registry a person supplies in <archive>/nodes/"),
    "pjm_common_interface": ("the ten generator locations of the PJM common interface",
                             "a node registry a person supplies in <archive>/nodes/"),
    "reserve_zone_membership": ("CPNode to reserve zone, by quarter",
                                "MISO's CP Node to Reserve Zone file, saved by hand (no reader yet)"),
    "region_membership": ("CPNode to North, Central or South",
                          "a node registry a person supplies in <archive>/nodes/ (masked offers carry the region)"),
})

# Transforms a run names -> the parameter keys that configure them (the shared run framework reads these).
TRANSFORMS = MappingProxyType({
    "average_price_steps": ("offer.scuc_linearization", "offer.energy_pairs_max"),
    "loss_penalty_factors": ("loss.scuc_penalty_factor",),
    "emergency_mode_rerun": ("emergency_offer_floor.tier1_min", "emergency_offer_floor.tier2_min"),
    "pwl_steps": ("offer.sced_linearization_step", "offer.sced_linearization_max_steps", "offer.curve_flag"),
    "lossy_dc_pricing": ("lmp.mlc_formula", "lmp.mec_formula", "loss.da_modeled_losses",
                         "loss.rt_loss_offset_factor", "loss.rt_system_loss_rate"),
    "loop_flow_injections": ("external.loop_flow_modeled",),
    "tca_delta_constraints": ("sced.da_runs_per_hour",),
    "relax_and_resolve": ("relaxation.over_relax_fraction", "relaxation.da_transmission"),
    "fixed_demand_scale_factor": ("price.scale_factor.fixed_demand_max",),
    "voll_cap": ("voll.pricing",),
    "single_interval": ("rt.dispatch_interval_minutes",),
    "look_ahead_commitment": ("lac.horizon",),
    "elmp_fast_start_relaxation": ("fast_start.online.max_notify_minutes", "fast_start.max_min_run_hours",
                                   "fast_start.offline.price_setting"),
    "amortized_commitment_cost": ("fast_start.startup_allocation_hours", "fast_start.rt_offline_allocation_intervals"),
    "proxy_offers_in_shortage": ("elmp.emergency_pricing.available", "emergency_offer_floor.tier1_min",
                                 "emergency_offer_floor.tier1_max", "emergency_offer_floor.tier2_min",
                                 "emergency_offer_floor.tier2_max"),
})

MITIGATION = runs.MITIGATION  # Pass.mitigation: ex-ante conduct and impact (rules not reproducible publicly)
MITIGATION_KEYS = ("mitigation.bca.energy_conduct_pct", "mitigation.bca.energy_conduct_usd",
                   "mitigation.bca.impact_pct", "mitigation.bca.impact_usd", "mitigation.nca.constrained_hours_cap")

# ---- components: source name -> (price column, energy, loss, congestion) ----------------------------------------
# MISO publishes LMP, MLC and MCC; MEC is derived by the adapter (rules/decompose.DERIVED_MEC). Every sign is +1.
# The hourly files are long: one row per (node, value) with Value in {LMP, MCC, MLC} and HE 1..24 columns (the MISO
# Pricing Reports Readers' Guide, section 4.4), which the adapter pivots to these columns. The five-minute file is read
# through your column mapping (data/mapped.py) into the same three columns. Layouts: data/lmp.py.
PRICE_SOURCES = MappingProxyType({
    "da_expost_lmp": ("LMP", decompose.DERIVED_MEC, "MLC", "MCC"),
    "da_exante_lmp": ("LMP", decompose.DERIVED_MEC, "MLC", "MCC"),
    "rt_lmp_prelim": ("LMP", decompose.DERIVED_MEC, "MLC", "MCC"),
    "rt_lmp_final": ("LMP", decompose.DERIVED_MEC, "MLC", "MCC"),
    "rt_5min_expost_lmp": ("LMP", decompose.DERIVED_MEC, "MLC", "MCC"),
})


def _components() -> tuple[Component, ...]:
    out = []
    for i, cid in enumerate(("energy", "loss", "congestion"), start=1):
        derived = {s: "remainder" for s in PRICE_SOURCES} if cid == "energy" else {}  # MISO publishes no MEC
        out.append(Component(cid, source_names={s: cols[i] for s, cols in PRICE_SOURCES.items()},
                             sign={s: 1 for s in PRICE_SOURCES}, derived=derived))
    return tuple(out)


# ---- timeline ----------------------------------------------------------------------------------------------------
def _time_base(day: date) -> str:
    """The chatlmp_markets timeline base for MISO's files, from `time.base`."""
    text = value("time.base", day)
    if not str(text).startswith("EST_fixed_offset_UTC-5"):
        raise ValueError(f"time.base {text!r} on {day} has no timeline base mapping")
    return "EST"


def _clock() -> tuple[ProcessClock, ...]:
    """Hour-ending EST all year (HE 1..24, `Market.time_base`). The DA deadlines are quoted in prevailing Eastern
    time and `rt.market_open` in EST; each key's unit says which."""
    return (
        ProcessClock("da", "settlement.da.interval_minutes",
                     deadlines={"bid_close": "da.close", "results_ex_ante": "da.results_ex_ante_posted",
                                "results_ex_post": "da.results_ex_post_posted_by", "rebid_start": "da.rac_rebid_start",
                                "rebid_end": "da.rac_rebid_end", "rac_end": "rac.next_day_analysis_end"}),
        ProcessClock("rt", "rt.dispatch_interval_minutes", deadlines={"market_open": "rt.market_open"}),
    )


# ---- the market --------------------------------------------------------------------------------------------------
def _weight_rule(text: str) -> str:
    rules = {"equal": "equal", "fixed": "fixed", "load_zone_logic": "load_lagged"}
    if text not in rules:
        raise ValueError(f"weight rule {text!r} has no chatlmp_markets WeightSet rule")
    return rules[text]


def _weight_sets(day: date) -> tuple[WeightSet, ...]:
    lag = f"OD-{value('load_zone.weight_lag_days', day)}"
    if not str(value("lmp.reference_bus.da", day)).startswith("fixed_demand_bid"):
        raise ValueError("lmp.reference_bus.da no longer names the fixed-demand-bid reference")
    if not str(value("lmp.reference_bus.rt", day)).startswith("short_term_load_forecast"):
        raise ValueError("lmp.reference_bus.rt no longer names the STLF reference")
    if not str(value("interface.price_rule", day)).startswith("simple_average"):
        raise ValueError("interface.price_rule is no longer a simple average")
    if not str(value("interface.mheb_rule", day)).startswith("capacity_weighted"):
        raise ValueError("interface.mheb_rule is no longer capacity-weighted")
    return (
        WeightSet("ref_da", "fixed", "series:da_fixed_demand_bids"),
        WeightSet("ref_rt", "fixed", "series:rt_stlf_by_lba"),
        WeightSet("hub_trading", _weight_rule(value("hub.trading.weight_rule", day)), "registry:hub_members"),
        WeightSet("load_zone", "load_lagged", "registry:load_zone_members", lag=lag),
        WeightSet("arr_zone", _weight_rule(value("hub.arr_zone.weight_rule", day)), "registry:arr_zone_members",
                  lag=lag),
        WeightSet("interface_external", "equal", "registry:interface_generators"),
        WeightSet("interface_mheb", "fixed", "registry:mheb_capacity_weights"),
        WeightSet("interface_pjm_common", "equal", "registry:pjm_common_interface"),
    )


def _locations() -> tuple[Location, ...]:
    """None named here: the package ships no node, hub or interface names. The hubs and their members come from the
    node registry a person supplies (`<archive>/nodes/`, `backcast/data.MisoData.aggregates`), and every other
    location from the price files the person filed."""
    return ()


def _location_sets() -> tuple[LocationSet, ...]:
    return (
        LocationSet("reserve_zones", within=(AREA,), members="registry:reserve_zone_membership",
                    title="Reserve zones (quarterly Reserve Zone Configuration Study; count in reserve.zone.count)"),
        LocationSet("north_central", within=(AREA,), members="registry:region_membership",
                    title="North and Central: the RDT's northern side"),
        LocationSet("north", within=("north_central",), members="registry:region_membership", title="North region"),
        LocationSet("central", within=("north_central",), members="registry:region_membership",
                    title="Central region"),
        LocationSet("south", within=(AREA,), members="registry:region_membership",
                    title="South region: the RDT's southern side"),
    )


def _products(day: date) -> tuple[Product, ...]:
    if value("reserve.hierarchy", day) != "regulating>spinning>supplemental":
        raise ValueError("reserve.hierarchy changed: the requirement sets must be rebuilt")
    contingency = "reserve.contingency.deploy_minutes"
    return (
        Product("reg", "symmetric", None, online=True, offline=False, mileage=True,
                response_key="reserve.regulating.response_minutes"),
        Product("spin", "up", None, online=True, offline=False, response_key=contingency),
        Product("supp", "up", None, online=True, offline=True, response_key=contingency),  # offline: Quick Start only
        Product("str", "up", None, online=True, offline=True, response_key="str.deploy_minutes"),
        Product("ramp_up", "up", None, online=True, offline=False, response_key="up_ramp.deploy_window_minutes_rt"),
        Product("ramp_down", "down", None, online=True, offline=False,
                response_key="down_ramp.deploy_window_minutes_rt"),
    )


def _requirements() -> tuple[Requirement, ...]:
    # The cascade Reg ⊂ Reg+Spin ⊂ OR: an MCP is the sum of the duals of every requirement holding the product
    # (reserve.mcp.* in the tables). The generation-based rows (GOR, GRS) bind only generation; that split of
    # spin and supp into demand and generation prices is the shared reserve builder's.
    return (
        Requirement("reg", {"reg"}, AREA, "min", "series:reg_requirement", "regulating"),
        Requirement("reg_spin", {"reg", "spin"}, AREA, "min", "series:reg_spin_requirement", "regulating_spinning"),
        Requirement("operating_reserve", {"reg", "spin", "supp"}, AREA, "min", "series:or_requirement", "ordc"),
        Requirement("gen_reg_spin", {"reg", "spin"}, AREA, "min", "series:largest_unit_contingency", None),
        Requirement("gen_operating_reserve", {"reg", "spin", "supp"}, AREA, "min", "series:largest_unit_contingency",
                    None),
        Requirement("zonal_operating_reserve", {"reg", "spin", "supp"}, "reserve_zones", "min",
                    "series:zonal_or_minimum", None, kind="zonal"),
        Requirement("str", {"str"}, AREA, "min", "series:str_requirement", "str"),
        Requirement("str_post_deployment", {"str"}, "reserve_zones", "min", "series:str_post_deployment",
                    "str_post_deployment", kind="deliverability"),
        Requirement("ramp_up", {"ramp_up"}, AREA, "min", "series:up_ramp_requirement", "up_ramp"),
        Requirement("ramp_down", {"ramp_down"}, AREA, "min", "series:down_ramp_requirement", "down_ramp"),
        Requirement("ramp_post_deployment", {"ramp_up"}, AREA, "min", "series:ramp_post_deployment",
                    "ramp_deliverability", kind="deliverability"),
    )


def _runs(day: date) -> tuple[Run, ...]:
    seq = value("da.engine_sequence", day).split(";")
    if [s for s in seq if s in ("scuc", "sced", "sced_pricing")] != ["scuc", "sced", "sced_pricing"]:
        raise ValueError(f"da.engine_sequence {seq} no longer runs SCUC, SCED, SCED-Pricing in that order")
    if value("elmp.available", day) is not True:
        raise ValueError(f"no ELMP pricing pass on {day}")
    pen = schedules.PENALTY_TABLE
    prices = {"lmp", "energy", "loss", "congestion", "reg", "spin", "supp", "str", "ramp_up", "ramp_down"}
    lossy = ("lossy_dc_pricing", "loop_flow_injections", "relax_and_resolve", "fixed_demand_scale_factor",
             "voll_cap")
    elmp = ("elmp_fast_start_relaxation", "amortized_commitment_cost", "proxy_offers_in_shortage")
    return (
        Run("da_scuc", "dispatch", ("average_price_steps", "loss_penalty_factors", "emergency_mode_rerun"), pen,
            "free", None, frozenset()),
        Run("da_sced", "dispatch", ("pwl_steps", "tca_delta_constraints", *lossy), pen, "fixed", "da_scuc",
            frozenset(prices)),  # ex-ante prices
        Run("da_sced_pricing", "pricing", ("pwl_steps", *lossy, *elmp), pen, "relaxed", "da_sced",
            frozenset(prices)),  # ex-post (ELMP) prices: these settle
        Run("rac_scuc", "dispatch", ("average_price_steps", "loss_penalty_factors"), pen, "free", None, frozenset()),
        Run("lac_scuc", "dispatch", ("look_ahead_commitment", "loss_penalty_factors"), pen, "free", None,
            frozenset(), horizon=Horizon("lac.horizon", "h")),  # the key's value is a text range (OH-4 to DI-15)
        # LAC's commitments reach rt_sced through the rt pass's carry (a chain holds only its own pass's runs)
        Run("rt_sced", "dispatch", ("single_interval", *lossy), pen, "fixed", None, frozenset(prices)),
        Run("rt_sced_pricing", "pricing", ("single_interval", *lossy, *elmp), pen, "relaxed", "rt_sced",
            frozenset(prices)),
    )


def _passes() -> tuple[tuple[Pass, ...], tuple[Pass, ...]]:
    da = (
        Pass("da_market", "bids", "free", None, ("da_scuc", "da_sced", "da_sced_pricing"), MITIGATION, True),
        Pass("da_rac", "forecast_avg", "carry", "da_market", ("rac_scuc",), None, False),
    )
    rt = (
        Pass("lac", "forecast_avg", "free", None, ("lac_scuc",), None, False, carry_da=("da_market", "da_rac")),
        Pass("rt", "forecast_avg", "carry", "lac", ("rt_sced", "rt_sced_pricing"), MITIGATION, True),
    )
    return da, rt


def build(as_of: date | None = None) -> Market:
    """The MISO `Market` as of `as_of` (default: `tables.newest_rule_day()`): its structure and the keys of its dated
    numbers. The keys are filled on a day by `chatlmp_markets.model.dated.resolve`. The tables start at 2024-09-30 for
    most rules, so earlier days refuse (`Unresolved`)."""
    day = as_of or newest_rule_day()
    da, rt = _passes()
    return Market(
        id=ID, title=TITLE, display_tz=BASES[_time_base(day)].zone,
        areas=(Area(AREA, "east", Reference("weights", weights="ref_da"), Reference("weights", weights="ref_rt"),
                    "MEC"),),
        links=(),  # one area: the North/Central-South RDT is an aggregate-injection row (injection_rows)
        locations=_locations(),
        weight_sets=_weight_sets(day),
        products=_products(day),
        requirements=_requirements(),
        penalty_classes=schedules.keyed_penalty_classes(day),
        runs=_runs(day),
        da_passes=da,
        rt_chain=rt,
        components=_components(),
        sources=("miso-files",),  # files a person saved by hand and filed (files.py); nothing is downloaded
        ladder=ladder(day),
        docs=("params/KEYS.md",),
        location_sets=_location_sets(),
        injection_rows=(rdt.injection_row(),),
        clock=_clock(),
        time_base=_time_base(day),
    )


AS_OF = newest_rule_day()
MARKET = build(AS_OF)
RULE_START = starts("time.base")[0]  # the first day the rule tables answer for


def market_on(day: date) -> Market:
    """The plug-in's `MARKET_ON`: the structure as of `day`. A day before the tables start takes the first day's
    structure, so a day with prices but no rules gets a definition: reading its dated numbers then refuses with the
    missing key (`dated.resolve`), which an op reports for that day alone."""
    return build(max(day, RULE_START))


def _no_series(name: str):
    what, who, _keys = SERIES[name]

    def refuse(day: date, **_kw):
        raise Unresolved(f"series:{name} ({what}) has no data on {day}: {who}")

    return refuse


class _Catalogue:
    """`Resolver.registry` until a node registry is given: knows `REGISTRIES`' names and refuses to read them."""

    def has_aggregate(self, name: str) -> bool:
        return name in REGISTRIES

    def weights(self, name: str, day: date):
        raise Unresolved(f"registry:{name} ({REGISTRIES[name][0]}) has no data on {day}: {REGISTRIES[name][1]}")


def resolver(series=None, registry=None) -> Resolver:
    """The `Resolver` for this market's references: the tables, the catalogued series (`series` gives a name's data
    as {name: callable(day, **kw)}; any other refuses `Unresolved` saying what would supply it) and the registries (a
    `nodes.NodeRegistry`, or the catalogue that refuses the same way)."""
    given = dict(series or {})
    return Resolver(table(), series={n: given.get(n) or _no_series(n) for n in SERIES},
                    registry=registry if registry is not None else _Catalogue())
