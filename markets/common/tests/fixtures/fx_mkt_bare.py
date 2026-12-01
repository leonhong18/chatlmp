"""A market plug-in with a definition and no data: every data op refuses it with the reason (markets_world.py)."""
from chatlmp.plugins import Plugin

PLUGIN = Plugin(name="fx_bare", requires=("markets",))


def MARKET():
    from markets_world import bare_market

    return bare_market()
