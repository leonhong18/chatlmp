"""A market with several price sources and every hook a package can use (hooks_world.py; synthetic)."""
from chatlmp.plugins import Plugin

PLUGIN = Plugin(name="fx_multi", requires=("markets",))


def MARKET():
    from hooks_world import multi_market

    return multi_market()


def DATA():
    from hooks_world import MultiData

    return MultiData()
