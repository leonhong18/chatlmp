"""A market plug-in whose MARKET is a function (lazy), counting its calls."""
from chatlmp.plugins import Plugin

CALLS = []

PLUGIN = Plugin(name="spp_like", requires=("markets",))


def MARKET():
    from samples import spp_like

    CALLS.append(1)
    return spp_like()
