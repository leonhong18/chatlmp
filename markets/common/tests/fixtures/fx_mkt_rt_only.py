"""A market whose default price source has no day on file while its second source has prices (hooks_world.py;
synthetic)."""
from chatlmp.plugins import Plugin

PLUGIN = Plugin(name="fx_rt_only", requires=("markets",))


def MARKET():
    from hooks_world import rt_only_market

    return rt_only_market()


def DATA():
    from hooks_world import RtOnlyData

    return RtOnlyData()
