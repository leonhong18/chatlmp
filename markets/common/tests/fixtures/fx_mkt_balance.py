"""A masked market whose generation is an identity of the hour model's inputs, as SPP's plate's is: its hour model names
it in `balance_metrics`, so `markets.backcast` scores it as `balance:<metric>` (masked_world.py; synthetic)."""
from chatlmp.plugins import Plugin

PLUGIN = Plugin(name="fx_balance", requires=("markets",))


def MARKET():
    from dataclasses import replace

    from masked_world import masked_market

    from chatlmp_markets.model import Rung

    # a bar on the metric's bare name: markets.backcast scores it under the metric's balance: name
    bars = {"lambda:*": {"stat": "median", "le": 2.0, "min_n": 24}, "generation:*": {"stat": "max", "le": 500.0, "min_n": 1}}
    return replace(masked_market(), id="fx_balance", title="Masked synthetic market (generation an identity)",
                   ladder=(Rung("E2", "copper-plate energy price", "median |Δλ| $2", config={"bars": bars}),))


def DATA():
    from masked_world import MaskedData, MaskedSource, masked_case

    from chatlmp_markets.backcast.e2 import E2Model

    class Source(MaskedSource):
        market = "fx_balance"

    class Balanced(E2Model):
        def balance_metrics(self, variant):
            return ("generation:*",)

    class Data(MaskedData):
        mid = "fx_balance"

        def hour_model(self):
            return Balanced(Source(masked_case()))

    return Data()
