"""A market plug-in with more binding constraints than one day's hours can pin (integration_world.py; synthetic)."""
from chatlmp.plugins import Plugin

PLUGIN = Plugin(name="fx_congested", requires=("markets",))


def MARKET():
    from integration_world import congested_market

    return congested_market()


def DATA():
    from integration_world import CongestedData

    return CongestedData()
