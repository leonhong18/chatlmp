"""The `miso` plug-in: chatlmp-miso as the core sees it (chatlmp/plugins.py; chatlmp-markets docs/interfaces.md
"Plug-in and registry").

`PLUGIN` requires `markets`. `MARKET` is a function, so importing this module stays cheap: the market registry calls
it once, on first use, and gets the `chatlmp_markets.Market` built from the parameter tables (market.py). `MARKET_ON`
(interface v2) serves the market as of an operating day, and `DATA` gives the generic `markets.*` ops MISO's archive.

Doctor: one input, `miso_params` (the parameter tables, valid under chatlmp-markets' reader), needed for one
feature, `miso.market` (the MISO market definition in the registry). `commands` registers the MISO ops
(`commands/`, docs/guide/miso.md), `routers` the view's route (`api.py`). `cases` are the public network cases
`miso-osm` and `miso-ac-osm` from the network data release (`cases.py`), each a feature built once its files are
unpacked. No own session kind.
"""
from __future__ import annotations

from pathlib import Path

from chatlmp.plugins import Plugin

from .cases import CASES, built as built_cases

NAME = "miso"
PARAMS = Path(__file__).resolve().parent / "params"
GUIDE = "markets/miso/src/chatlmp_miso/params/KEYS.md"  # from the repository root, as doctor's links are read

FEATURES = {
    "miso.market": "the MISO market definition (areas, products, requirements, runs, passes, components) in the "
                   "markets registry",
}


def _param_problems() -> list[str]:
    from chatlmp_markets.params import validate

    if not PARAMS.is_dir():
        return [f"{PARAMS} (missing)"]
    errors = [i for i in validate(PARAMS, market=NAME) if i.level == "error"]
    return [str(i) for i in errors[:5]] + ([f"... and {len(errors) - 5} more"] if len(errors) > 5 else [])


def _needs():
    from chatlmp.inputs import Need

    return [
        Need("miso_params", "MISO parameter tables (dated, cited market-rule values)", "local", lambda: PARAMS,
             _param_problems, "they ship with chatlmp-miso; fix the listed rows and run "
             "`python -m chatlmp_markets.params validate` on the folder", "conventions", ("miso.market",), (),
             "the MISO market cannot be built", guide=GUIDE),
    ]


COMMANDS = ("chatlmp_miso.commands.rdt", "chatlmp_miso.commands.elmp", "chatlmp_miso.commands.files")


def _routers():
    from .api import router

    return [router]


def _from_release() -> str:
    """How the cases' asset is had, as the pins stand: fetched once its pin is filled in (`release.cases.released`)."""
    from chatlmp_markets.release.cases import released

    return "`chatlmp markets fetch miso`" if released("miso") else "not published yet"


PLUGIN = Plugin(name=NAME, title="MISO (Midcontinent ISO): market definition, ops and panels on chatlmp-markets",
                requires=("markets",), commands=COMMANDS, routers=_routers, needs=_needs, cases=CASES,
                features={**FEATURES, **{c.id: f"{c.title}: from the network data release ({_from_release()})"
                                         for c in CASES}},
                built=built_cases())


def MARKET():
    from .market import MARKET as market

    return market


def MARKET_ON(day):
    from .market import market_on

    return market_on(day)


def DATA():
    from .backcast.data import MisoData

    return MisoData()
