"""`fx_full` whose package says which stored columns E3 scores, as a package that adds E3 would (synthetic). The shared
harness has no E3 model, so `markets backcast --rung E3` must refuse rather than score E2's rows under an E3 label."""
from chatlmp.plugins import Plugin

PLUGIN = Plugin(name="fx_e3", requires=("markets",))


def MARKET():
    from dataclasses import replace

    from markets_world import full_market

    return replace(full_market(), id="fx_e3", title="Synthetic market whose package scores E3")


def DATA():
    from markets_world import FullData

    class E3Data(FullData):
        def scored(self, rung):
            return {"price": ("price", "published")} if rung in ("E2", "E3") else None

    return E3Data()
