"""A market plug-in on interface version 2's dated forms (markets_world.py; synthetic): penalty bands named by a
parameter key, `MARKET_ON`, a product without a response window and requirements whose quantities are references."""
from chatlmp.plugins import Plugin

PLUGIN = Plugin(name="fx_dated", requires=("markets",))


def MARKET():
    from markets_world import dated_market

    return dated_market()


def MARKET_ON(day):
    from markets_world import dated_market_on

    return dated_market_on(day)


def DATA():
    from markets_world import DatedData

    return DatedData()
