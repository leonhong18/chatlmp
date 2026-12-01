"""`fx_full` priced in Canadian dollars: every money figure must say so, and none is converted (synthetic)."""
from chatlmp.plugins import Plugin

PLUGIN = Plugin(name="fx_cad", requires=("markets",))


def MARKET():
    from dataclasses import replace

    from markets_world import full_market

    return replace(full_market(), id="fx_cad", title="Synthetic market in Canadian dollars", currency="CAD")


def DATA():
    from markets_world import FullData

    return FullData()
