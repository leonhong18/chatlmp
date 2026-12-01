"""A masked market plug-in whose aggregates miss one area's figures for one hour (inputs_world.py; synthetic)."""
from chatlmp.plugins import Plugin

PLUGIN = Plugin(name="fx_holes_masked", requires=("markets",))


def MARKET():
    from inputs_world import holes_masked_market

    return holes_masked_market()


def DATA():
    from inputs_world import HolesMaskedData

    return HolesMaskedData()
