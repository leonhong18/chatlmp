"""A market plug-in for the E2 rung through the op (masked_world.py; synthetic)."""
from chatlmp.plugins import Plugin

PLUGIN = Plugin(name="fx_located", requires=("markets",))


def MARKET():
    from masked_world import located_market

    return located_market()


def DATA():
    from masked_world import LocatedData

    return LocatedData()
