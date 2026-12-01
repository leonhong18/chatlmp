"""The `spp` plug-in: chatlmp-spp as the core sees it (chatlmp/plugins.py; chatlmp-markets docs/interfaces.md,
"Plug-in and registry").

`PLUGIN` requires the `markets` plug-in, adds three doctor inputs (`spp_params`, the parameter tables; `spp_files`, the
SPP files you downloaded and imported yourself; `spp_network`, the release asset the network cases are read from), one
feature
(`spp.market`, the market definition), SPP's own ops (`commands/spp.py`: `spp.areas`, `spp.dc-ties`, `spp.curves`;
`commands/import_files.py`: `spp.import`, which copies SPP files you downloaded into your files folder), the
route the Markets view reads them through (`api.py`), and the four network cases of the data release (`cases.py`,
feature `spp.network`), so `chatlmp doctor` lists the market and its cases. `MARKET` is a function the
market registry calls once, on first use; it builds the market on today's date (`market.current()`), and `MARKET_ON(day)`
builds it on a day. `DATA` is the back-cast's data provider (`backcast.data.SppData`) for the generic `markets.*` ops.

This module stays cheap to import: nothing reads a table until doctor or the registry asks.
"""
from __future__ import annotations

from chatlmp.plugins import Plugin

from .cases import PROVIDERS, any_available

# Doctor prints `<guide>#<section>`: a path from the repository root, so the link resolves where a reader stands.
GUIDE = "markets/spp/AGENTS.md"
FEATURES = {
    "spp.market": "the SPP market definition (two balancing areas, West DC Ties, seven reserve families, VRLs, "
                  "dispatch and pricing runs), built from the dated SPP parameter tables",
    "spp.network": "the SPP network cases from the data release (spp-osm, spp-ac-osm, spp-west-osm, spp-west-ac-osm: "
                   "public reconstructions from OpenStreetMap, with EIA-861 and Census for the footprint; not SPP's "
                   "model; AC does not converge on the -ac-osm cases yet)",
}


def _params_problems() -> list[str]:
    """What is wrong with the parameter tables (empty when they load and the market builds today)."""
    from .tables import PARAMS

    if not any(PARAMS.glob("*.csv")):
        return [f"{PARAMS.name}/*.csv"]
    try:
        from .market import current

        current()
    except Exception as e:  # doctor reports it instead of failing
        return [f"the SPP market does not build: {type(e).__name__}: {e}"]
    return []


def _needs():
    from chatlmp.inputs import Need

    from .tables import PARAMS

    return [
        Need("spp_params", "SPP parameter tables (dated, cited market parameters)", "local", lambda: PARAMS,
             _params_problems, "they ship with the chatlmp-spp package; reinstall it, or fix the tables it names",
             "parameter-conventions", ("spp.market",), (),
             "no SPP market: the markets.* features have no SPP to work on", guide=GUIDE),
        Need("spp_files", "SPP files you downloaded yourself from SPP's public portal (nothing is fetched)", "local",
             _files_path, _files_missing,
             f"download them by hand from SPP's Integrated Marketplace portal ({_host()}) under SPP's terms, then "
             f"`chatlmp spp import --files PATH` (folder ${_files_env()}, else <data>/spp/files)",
             "your-spp-files", (), (),
             "without them the generic markets ops and the spp ops that read prices have no SPP data; the tables still "
             "answer", guide=GUIDE),
        Need("spp_network", "SPP network cases (the data release's `spp` asset, or a build of it on your machine)",
             "build", _network_path, _network_missing, _network_get(),
             "layout", ("spp.network",), (),
             "no SPP network case to solve; the market ops still answer", guide=GUIDE),
    ]


def _network_get() -> str:
    """How to get the asset, as the pins stand: fetch it while its pin is filled in (`release.cases.released`), else
    say the release is not published; the local build either way."""
    from chatlmp_markets.release.cases import released
    from chatlmp_markets.release.layout import command

    from .cases import ASSET

    build = f"build the asset with `{_build_command()}` (docs/markets/data.md names the inputs)"
    if released(ASSET):
        return f"`{command(f'markets fetch {ASSET}')}` (the published data release); or {build}"
    return f"the data release is not published yet; {build}"


def _build_command() -> str:
    from chatlmp_markets.release.layout import build_command

    from .cases import ASSET

    return build_command(ASSET)


def _network_path():
    from chatlmp_markets.release.layout import asset_dir

    from .cases import ASSET

    return asset_dir(ASSET)


def _network_missing() -> list[str]:
    from .cases import PROVIDERS, any_available

    if any_available():
        return []
    return [f"{p.id} (not in place)" for p in PROVIDERS]


def _host() -> str:
    from .files import HOST

    return HOST


def _files_env() -> str:
    from .files import FILES_ENV

    return FILES_ENV


def _files_path():
    from .files import folder

    return folder()


def _files_missing() -> list[str]:
    root = _files_path()
    try:
        has = root.is_dir() and any(p.is_file() and not p.name.startswith(".") for p in root.rglob("*"))
    except OSError:
        has = False
    return [] if has else [f"{root} (no SPP files imported yet)"]


def _routers():
    from .api import router

    return [router]


PLUGIN = Plugin(
    name="spp",
    title="SPP: the Southwest Power Pool Integrated Marketplace (East SWPP and West SWPW)",
    requires=("markets",),
    needs=_needs,
    features=FEATURES,
    built={"spp.network": any_available},
    cases=PROVIDERS,
    commands=("chatlmp_spp.commands.spp", "chatlmp_spp.commands.import_files"),
    routers=_routers,
)


def MARKET():
    from .market import current

    return current()


def MARKET_ON(day):
    """The market's structure on an operating day (`chatlmp_markets.registry.on`): SWPW and the product set are dated.

    A day the tables cannot build (before `market.FIRST_BUILT`: many rules are dated at the document that was read) gets
    the first buildable structure, so `markets.params --at <early day>` still lists every parameter in force then (the
    graduated VRL before 2023-06-01, say). The reserve requirements it lists on such a day are that structure's, not
    the day's, so read only the parameters. No price op reaches here on such a day, because `SppData.price_days()` leaves
    those days out."""
    from .market import FIRST_BUILT, build
    from .tables import MissingParam

    try:
        return build(day)
    except (MissingParam, ValueError):
        return build(FIRST_BUILT)


def DATA():
    from .backcast.data import SppData

    return SppData()
