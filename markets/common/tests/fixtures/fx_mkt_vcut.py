"""A market whose first day's price file is cut to one row (verdict_world.py; synthetic)."""
from chatlmp.plugins import Plugin

PLUGIN = Plugin(name="fx_vcut", requires=("markets",))


def MARKET():
    from verdict_world import cut_market

    return cut_market()


def DATA():
    from verdict_world import CutData

    return CutData()
