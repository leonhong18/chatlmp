"""A market whose second day's prices fail in the provider (verdict_world.py; synthetic)."""
from chatlmp.plugins import Plugin

PLUGIN = Plugin(name="fx_vflaky", requires=("markets",))


def MARKET():
    from verdict_world import flaky_market

    return flaky_market()


def DATA():
    from verdict_world import FlakyData

    return FlakyData()
