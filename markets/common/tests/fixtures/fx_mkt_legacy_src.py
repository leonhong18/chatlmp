"""A market that lists a second source but whose `constraints` takes no source (hooks_world.py; synthetic)."""
from chatlmp.plugins import Plugin

PLUGIN = Plugin(name="fx_legacy_src", requires=("markets",))


def MARKET():
    from hooks_world import legacy_market

    return legacy_market()


def DATA():
    from hooks_world import LegacyData

    return LegacyData()
