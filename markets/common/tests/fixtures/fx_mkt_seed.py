"""`fx_full` with a requirement over several products: a frozenset whose order changes with the process's hash seed, so a
digest of the market that is not canonical gives each process another run id (test_hardening_markets.py; synthetic)."""
from chatlmp.plugins import Plugin

PLUGIN = Plugin(name="fx_seed", requires=("markets",))


def MARKET():
    from dataclasses import replace

    from chatlmp_markets.model import Product, Requirement
    from markets_world import full_market

    ids = ("spin", "nonspin", "reg_up", "op30", "res60")
    return replace(full_market(), id="fx_seed", title="Synthetic market with multi-product requirements",
                   products=tuple(Product(i, "up", 10, True, i != "spin") for i in ids),
                   requirements=(Requirement("all_up", frozenset(ids), "PJM", "min", "reserves.spin.requirement_mw", None),))


def DATA():
    from markets_world import FullData

    return FullData()
