"""A market plug-in with every kind of data the markets.* ops read (markets_world.py; synthetic)."""
from chatlmp.plugins import Plugin

PLUGIN = Plugin(name="fx_full", requires=("markets",))


def MARKET():
    from markets_world import full_market

    return full_market()


def DATA():
    from markets_world import FullData

    return FullData()
