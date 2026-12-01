"""The `nyiso` plug-in: chatlmp-nyiso as the core sees it (chatlmp/plugins.py), and its `MARKET` for chatlmp-markets'
registry (chatlmp-markets docs/interfaces.md "Plug-in and registry").

It requires `markets`, adds one doctor input (the parameter tables), the feature `nyiso.market` (the market
definition), the ops `nyiso.proxy`, `nyiso.cts` and `nyiso.import` (`commands/nyiso.py`) and the cases `nyiso-osm` and
`nyiso-ac-osm` from the market network release (`cases.py`, each a feature that is built once its folder is in place); it
registers no tool, route or session kind. `MARKET`, `MARKET_ON` and `DATA` are functions, so importing this module stays cheap: the market is
built from the tables on the registry's first use.

    CHATLMP_PLUGINS=chatlmp_markets.plugin,chatlmp_nyiso.plugin chatlmp doctor
"""
from __future__ import annotations

from chatlmp.plugins import Plugin

from .cases import PROVIDERS

GUIDE = "markets/nyiso/docs/guide/nyiso.md"  # from the repository root; the wheel ships it as chatlmp_nyiso/docs/guide
FEATURES = {
    "nyiso.market": "the NYISO market definition (areas, reserves, penalties, passes, components) built from its dated "
                    "parameter tables",
    "nyiso-osm": "NYISO public reconstruction, DC slice (the market network release)",
    "nyiso-ac-osm": "NYISO public reconstruction, physical branches only; AC does not converge yet (the market network "
                    "release)",
}


def _needs():
    from chatlmp.inputs import Need

    from . import tables

    return [
        Need("nyiso_params", "NYISO parameter tables (params/*.csv, dated and cited)", "local", tables.params_dir,
             tables.problems, "reinstall chatlmp-nyiso, or fix the errors listed (python -m chatlmp_markets.params "
             "validate <dir>)", "parameter-conventions", ("nyiso.market",), (),
             "the NYISO market cannot be built: nothing NYISO-specific runs", guide=GUIDE),
    ]


def MARKET():
    from .market import MARKET

    return MARKET


def MARKET_ON(day):
    from .market import on

    return on(day)


def DATA():
    from .backcast.provider import NyisoData

    return NyisoData()


PLUGIN = Plugin(
    name="nyiso",
    title="NYISO: the New York ISO market (parameters, market definition, ops)",
    requires=("markets",),
    needs=_needs,
    features=FEATURES,
    commands=("chatlmp_nyiso.commands.nyiso",),
    cases=PROVIDERS,
    built={p.id: (lambda p=p: p.available()[0]) for p in PROVIDERS},
)
