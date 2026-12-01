"""A market plug-in whose prices miss an aggregate or a member (inputs_world.py, `FX_HOLES`; synthetic)."""
from chatlmp.plugins import Plugin

PLUGIN = Plugin(name="fx_holes", requires=("markets",))


def MARKET():
    from inputs_world import holes_market

    return holes_market()


def DATA():
    from inputs_world import HolesData

    return HolesData()
