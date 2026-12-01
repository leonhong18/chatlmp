"""A market that says its constraint list is not complete (one hour has congestion and no row), with a row that has no
canonical sign, as NYISO's DNI rows have none (synthetic)."""
from chatlmp.plugins import Plugin

PLUGIN = Plugin(name="fx_gapped", requires=("markets",))
UNSIGNED = "DNI_LIMIT"


def MARKET():
    from dataclasses import replace

    from chatlmp_markets.model import Rung
    from markets_world import full_market

    m = full_market()
    ladder = tuple(Rung(r.id, r.metric, r.bar, config={**r.config, "constraints_complete": False}) if r.id == "E0" else r
                   for r in m.ladder)
    return replace(m, id="fx_gapped", title="Synthetic market with an incomplete constraint list", ladder=ladder)


def DATA():
    import pandas as pd
    from markets_world import FullData

    class Gapped(FullData):
        def constraints(self, day):
            got = super().constraints(day)
            hour = sorted(got["interval_end"].unique())[3]
            kept = got[got["interval_end"] != hour].assign(sign_bearing=True)
            first = kept.iloc[0]
            odd = {**first.to_dict(), "constraint": UNSIGNED, "shadow_price": -abs(float(first["shadow_price"])) - 7.0,
                   "sign_bearing": False}
            return pd.concat([kept, pd.DataFrame([odd])], ignore_index=True)

    return Gapped()
