"""A market plug-in for the E2 rung through the op (masked_world.py; synthetic)."""
from chatlmp.plugins import Plugin

PLUGIN = Plugin(name="fx_masked", requires=("markets",))


def MARKET():
    from masked_world import masked_market

    return masked_market()


def DATA():
    from masked_world import MaskedData

    return MaskedData()
