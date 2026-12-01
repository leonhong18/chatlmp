"""A market plug-in whose structure changes by date (v2's MARKET_ON): a second area from 2026-04-01, as SPP's West."""
from datetime import date

from chatlmp.plugins import Plugin

from chatlmp_markets.model import Area, Location, Market, Pass, Product, Reference, Requirement, Run

PLUGIN = Plugin(name="dated_like", requires=("markets",))
CALLS: list[date] = []
WEST_FROM = date(2026, 4, 1)
BUS = Reference("bus", bus="B1")


def build(day: date) -> Market:
    if day < date(2020, 1, 1):
        raise ValueError(f"no market before 2020 ({day})")
    areas = (Area("EAST", "east", BUS, BUS, "MEC"),) + ((Area("WEST", "west", BUS, BUS, "MEC"),)
                                                          if day >= WEST_FROM else ())
    return Market(
        id="dated_like", title="a market that gains an area", display_tz="America/Chicago", areas=areas,
        locations=(Location("B1", "node", "EAST"),), products=(Product("spin", "up", 10, True, False),),
        requirements=(Requirement("r", {"spin"}, "EAST", "min", "req.spin", None),),
        runs=(Run("d", "dispatch", (), "pen", "free", None, frozenset()),),
        da_passes=(Pass("da", "bids", "free", None, ("d",), None, True),))


def MARKET():
    return build(WEST_FROM)


def MARKET_ON(day: date) -> Market:
    CALLS.append(day)
    return build(day)
