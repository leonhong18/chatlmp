"""A market whose E2 rung has no bar, with an hour model off by 100 (verdict_world.py; synthetic)."""
from chatlmp.plugins import Plugin

PLUGIN = Plugin(name="fx_vnobar", requires=("markets",))


def MARKET():
    from verdict_world import nobar_market

    return nobar_market()


def DATA():
    from verdict_world import NobarData

    return NobarData()
