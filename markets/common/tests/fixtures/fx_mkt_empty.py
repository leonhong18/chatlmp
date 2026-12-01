"""A market whose package has the price members, and nothing filed: `no_data`, in the market's own words (synthetic)."""
from chatlmp.plugins import Plugin

from chatlmp_markets.data import MarketData

PLUGIN = Plugin(name="fx_empty", requires=("markets",))
REASON = "no file is in $FX_EMPTY_FILES: file a day through the inbox"


class Empty(MarketData):
    def price_days(self, price_source=None):
        return ()

    def prices(self, day, source=None):
        return None

    def constraints(self, day, price_source=None):
        return None

    def no_data_reason(self, what, day=None, source=None):
        return REASON if what == "prices" else None


def MARKET():
    from dataclasses import replace

    from markets_world import full_market

    return replace(full_market(), id="fx_empty", title="Synthetic market with nothing filed")


def DATA():
    return Empty()
