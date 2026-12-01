"""The `caiso` plug-in: CAISO, the WEIM and EDAM as Chat LMP sees them (chatlmp-markets docs/interfaces.md, "Plug-in
and registry").

    CHATLMP_PLUGINS=chatlmp_markets.plugin,chatlmp_caiso.plugin chatlmp doctor   # lists the plug-in and caiso.market

`PLUGIN` requires `markets`; `MARKET` is a function, so the registry builds the Market on its first use and this module
stays cheap to import. Two inputs (`caiso_params`, the parameter tables; `caiso_files`, the folder of OASIS files you
downloaded yourself) and two features (`caiso.market`, the market definition; `caiso.network`, the network cases) show
in doctor. Two cases from the data release (`cases.py`: `caiso-osm`, `caiso-ac-osm`, each with its notice), five ops of
its own (`commands/caiso.py`: `caiso.files`, `caiso.import`, `caiso.footprint`, `caiso.ghg`, `caiso.ir`) and the route
the Markets view reads them through (`api.py`). Nothing is ever fetched from CAISO.
"""
from __future__ import annotations

from chatlmp.plugins import Plugin

from .cases import PROVIDERS

# doctor prints `<GUIDE>#<anchor>`: the agent guide, from the repository root (the wheel carries it too, at
# chatlmp_caiso/docs/guide/caiso.md)
GUIDE = "markets/caiso/docs/guide/caiso.md"

def _from_release() -> str:
    """How the cases' asset is had, as the pins stand: fetched once its pin is filled in (`release.cases.released`)."""
    from chatlmp_markets.release.cases import released

    return "`chatlmp markets fetch caiso`" if released("caiso") else "not published yet"


FEATURES = {
    "caiso.market": "the CAISO market definition (CAISO, WEIM and EDAM on the shared data model), built from the "
                    "dated parameter tables",
    "caiso.network": f"the CAISO network cases from the data release, {_from_release()} (caiso-osm; caiso-ac-osm, "
                     "physical branches only, on which AC does not converge yet): public reconstructions from "
                     "OpenStreetMap with a placeholder load, not CAISO's model",
}


def _needs():
    from chatlmp.inputs import Need

    from . import files, tables

    return [
        Need("caiso_params", "CAISO parameter tables (dated, cited CSVs shipped with the package)", "local",
             tables.params_dir, tables.missing,
             "reinstall chatlmp-caiso, or check its params/*.csv with "
             "`python -m chatlmp_markets.params validate <package>/params`",
             "installing", ("caiso.market",), (),
             "without the tables there is no CAISO market definition", guide=GUIDE),
        Need("caiso_files", "CAISO OASIS files you downloaded yourself (nothing is fetched)", "local",
             files.files_root, _files_missing,
             f"download OASIS reports by hand from {files.DOWNLOAD_PAGE} under CAISO's terms, then "
             f"`chatlmp caiso import --files PATH` (folder ${files.FILES_ENV}, else <data>/caiso/files)",
             "getting-data", (), (),
             "without them the generic markets ops and the caiso ops that read prices have no data; the tables still "
             "answer", guide=GUIDE),
    ]


def _files_missing() -> list[str]:
    from . import files

    root = files.files_root()
    return [] if root.is_dir() else [f"{root} (no OASIS files imported yet)"]


def _routers():
    from .api import router

    return [router]


PLUGIN = Plugin(
    name="caiso",
    title="CAISO: California ISO day-ahead and real-time markets, with the WEIM and EDAM",
    requires=("markets",),
    needs=_needs,
    features=FEATURES,
    cases=PROVIDERS,
    built={"caiso.network": lambda: any(p.available()[0] for p in PROVIDERS)},
    commands=("chatlmp_caiso.commands.caiso",),
    routers=_routers,
)


def MARKET():
    from .market import MARKET

    return MARKET


def MARKET_ON(day):
    """The definition on an operating day (interface v2): the dated keys that have a row that day."""
    from .market import build_on

    return build_on(day)


def DATA():
    """What the generic `markets.*` ops read for CAISO (`chatlmp_markets.data`): the OASIS files you downloaded, in the
    folder `$CHATLMP_CAISO_FILES` (else <data>/caiso/files); nothing is fetched, and a day with no files is "no data"."""
    from .backcast.provider import provider

    return provider()
