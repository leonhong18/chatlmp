"""A market with a day on which nothing binds and a day whose congestion lies off E1's fixed hold-out (verdict_world.py;
synthetic)."""
from chatlmp.plugins import Plugin

PLUGIN = Plugin(name="fx_vquiet", requires=("markets",))


def MARKET():
    from verdict_world import quiet_market

    return quiet_market()


def DATA():
    from verdict_world import QuietData

    return QuietData()
