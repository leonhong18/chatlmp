"""`fx_full` whose package states one fact about `markets.decompose` (synthetic): with another noted market loaded, an
op's help can be checked for showing only the market asked for."""
from chatlmp.plugins import Plugin

PLUGIN = Plugin(name="fx_noted", requires=("markets",))
NOTE = "This market's zone prices are posted with a one-hour lag."


def MARKET():
    from dataclasses import replace

    from markets_world import full_market

    return replace(full_market(), id="fx_noted", title="Synthetic market with one statement")


def DATA():
    from markets_world import FullData

    class Noted(FullData):
        def notes(self, op):
            return (NOTE,) if op == "markets.decompose" else ()

    return Noted()
