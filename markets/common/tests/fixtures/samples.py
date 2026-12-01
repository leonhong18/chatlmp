"""Synthetic market definitions shaped like the supported markets (structure only: no market's real data). Tests build
on them and break one thing at a time."""
from __future__ import annotations

from dataclasses import replace

from chatlmp_markets.model import (Area, Component, Link, Location, LocationSet, Market, Pass, PenaltyClass, Product,
                                   Reference, Requirement, Rung, Run, WeightSet)

MARCY = Reference("bus", bus="MARCY_345")


def nyiso_like(**over) -> Market:
    """One area with a single-bus reference, nested reserve regions, a dispatch and a pricing run, DA passes 1/2/4/5
    with Pass 5 setting prices, and NYISO's congestion sign."""
    m = Market(
        id="nyiso_like", title="NYISO-shaped toy", display_tz="America/New_York",
        areas=(Area("NYCA", "east", MARCY, MARCY, "LBMP_ref"),),
        locations=(Location("N1", "node", "NYCA"), Location("ZONE_J", "zone", "NYCA", weights="zone_j")),
        weight_sets=(WeightSet("zone_j", "load_lagged", "zones.j.members", lag="OD-1"),),
        location_sets=(LocationSet("EAST", within=("NYCA",)), LocationSet("SENY", within=("EAST",)),
                       LocationSet("NYC", within=("SENY",)), LocationSet("LI", within=("SENY",))),
        products=(Product("spin10", "up", 10, True, False), Product("nsr10", "up", 10, True, True),
                  Product("op30", "up", 30, True, True)),
        requirements=(Requirement("r10s_nyca", {"spin10"}, "NYCA", "min", "req.spin10.nyca", "curve.spin10"),
                      Requirement("r10t_east", {"spin10", "nsr10"}, "EAST", "min", "req.10t.east", "curve.10t"),
                      Requirement("r30_nyc", {"spin10", "nsr10", "op30"}, "NYC", "min", "req.30.nyc", "curve.30")),
        penalty_classes=(PenaltyClass("transmission", ((0, 200), (5, 350), (10, 600), (15, 1500), (18, 2500),
                                                       (20, 4000)), "margin_mw", collective=True),),
        runs=(Run("dispatch", "dispatch", (), "pen.dispatch", "free", None, {"energy", "loss", "congestion"}),
              Run("pricing", "pricing", ("fast_start_relax",), "pen.pricing", "relaxed", "dispatch",
                  {"energy", "loss", "congestion", "spin10"})),
        da_passes=(Pass("p1", "bids", "free", None, ("dispatch",), "ami_1a", False),
                   Pass("p2", "forecast_avg", "free", None, ("dispatch",), None, False),
                   Pass("p4", "forecast_avg", "carry", "p2", ("dispatch",), None, False),
                   Pass("p5", "bids", "carry", "p2", ("dispatch", "pricing"), None, True)),
        rt_chain=(Pass("rtc", "forecast_avg", "free", None, ("dispatch",), None, False),
                  Pass("rtd", "forecast_avg", "carry", "rtc", ("dispatch", "pricing"), None, True)),
        components=(Component("energy", {"da_lbmp": "energy"}, {"da_lbmp": 1}),
                    Component("loss", {"da_lbmp": "Marginal Cost Losses ($/MWHr)"}, {"da_lbmp": 1}),
                    Component("congestion", {"da_lbmp": "Marginal Cost Congestion ($/MWHr)"}, {"da_lbmp": -1})),
        sources=("nyiso-mis",),
        ladder=(Rung("E0", "|LBMP - Σ components|", "within the published rounding", ("da_lbmp",)),),
        docs=("docs/guide/nyiso_like.md",),
    )
    return replace(m, **over) if over else m


def spp_like() -> Market:
    """Two areas in two interconnections joined by a controllable DC link with a loss curve; balancing-area and
    zone requirement curves that add."""
    w = Reference("weights", weights="ref_w")
    e = Reference("weights", weights="ref_e")
    return Market(
        id="spp_like", title="SPP-shaped toy", display_tz="America/Chicago",
        areas=(Area("SWPP", "east", e, e, "MEC"), Area("SWPW", "west", w, w, "MEC")),
        links=(Link("west_dc", "dc", "SWPP", "SWPW", "dc.west.ab", "dc.west.ba", loss=((0, 0), (100, 2), (310, 9)),
                    ramp=("dc.west.ramp",)),),
        weight_sets=(WeightSet("ref_e", "fixed", "ref.e"), WeightSet("ref_w", "fixed", "ref.w"),
                     WeightSet("hub", "equal", "hub.north")),
        locations=(Location("NORTH_HUB", "hub", "SWPP", weights="hub"),),
        location_sets=(LocationSet("zone1", within=("SWPP",), relation="add"),),
        products=(Product("regup", "up", 5, True, False, mileage=True), Product("spin", "up", 10, True, False)),
        requirements=(Requirement("cr_ba", {"regup", "spin"}, "SWPP", "min", "req.cr.ba", "curve.cr"),
                      Requirement("cr_z1", {"spin"}, "zone1", "min", "req.cr.z1", "curve.cr.z1", kind="zonal")),
        runs=(Run("sced", "dispatch", (), "vrl", "fixed", None, {"energy", "loss", "congestion"}),
              Run("pricing", "pricing", ("composite_offers", "min_to_zero"), "vrl", "fixed", "sced",
                  {"energy", "loss", "congestion"})),
        da_passes=(Pass("da", "bids", "free", None, ("sced", "pricing"), "conduct_impact", True),),
        components=(Component("energy", {"da_lmp": "MEC"}, {"da_lmp": 1}),
                    Component("loss", {"da_lmp": "MLC"}, {"da_lmp": 1}),
                    Component("congestion", {"da_lmp": "MCC"}, {"da_lmp": 1})),
    )


def caiso_like() -> Market:
    """Several areas on AC transfer links, four components, and a real-time chain with two settling processes (FMM
    and RTD) grouped by `Pass.process`."""
    r = Reference("weights", weights="ref")
    return Market(
        id="caiso_like", title="CAISO-shaped toy", display_tz="America/Los_Angeles",
        areas=(Area("CISO", "west", r, r, "MEC"), Area("PACW", "west", r, r, "MEC")),
        links=(Link("ciso_pacw", "ac_transfer", "CISO", "PACW", "tsr.ab", "tsr.ba"),),
        weight_sets=(WeightSet("ref", "fixed", "ref.members"),),
        runs=(Run("sched", "dispatch", (), "sched", "free", None, {"energy", "loss", "congestion", "ghg"}),
              Run("price", "pricing", ("slack_retention",), "pricing", "fixed", "sched",
                  {"energy", "loss", "congestion", "ghg"})),
        rt_chain=(Pass("hasp", "forecast_avg", "free", None, ("sched", "price"), None, True, process="hasp"),
                  Pass("stuc", "forecast_avg", "free", None, ("sched",), None, False, process="fmm"),
                  Pass("fmm", "forecast_avg", "carry", "stuc", ("sched", "price"), None, True, process="fmm"),
                  Pass("rtd", "forecast_avg", "carry", "fmm", ("sched", "price"), None, True, process="rtd")),
        components=(Component("energy", {"rt": "MCE"}, {"rt": 1}), Component("loss", {"rt": "MCL"}, {"rt": 1}),
                    Component("congestion", {"rt": "MCC"}, {"rt": 1}), Component("ghg", {"rt": "MGHG"}, {"rt": 1})),
    )
