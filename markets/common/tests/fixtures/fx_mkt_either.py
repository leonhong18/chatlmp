"""A market plug-in one of whose row types posts either sign (integration_world.py; synthetic)."""
from chatlmp.plugins import Plugin

PLUGIN = Plugin(name="fx_either", requires=("markets",))


def MARKET():
    from integration_world import either_market

    return either_market()


def DATA():
    from integration_world import EitherData

    return EitherData()
