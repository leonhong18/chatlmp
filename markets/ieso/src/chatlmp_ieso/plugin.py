"""The `ieso` plug-in: IESO (Ontario) as the core and chatlmp-markets see it (chatlmp-markets docs/interfaces.md,
"Plug-in and registry").

`PLUGIN` requires `markets`; `MARKET` is a function the market registry calls once, on its first use, so importing
this module stays cheap. `MARKET_ON(day)` is the Market in force on a day, and `DATA` gives the shared ops IESO's
files (`data.market_data`). The plug-in adds two doctor inputs (`ieso_params`, the parameter tables; `ieso_archive`,
the files folder every data op reads, `$CHATLMP_IESO_FILES` or `$CHATLMP_DATA/ieso/files/`, in place of
chatlmp-markets' generic one) and one feature (`ieso.market`, ready once the Market builds from the tables), so
`chatlmp doctor` lists the market. `commands` registers the ops of `commands.ieso` (`ieso interties`, `ieso oemp`,
`ieso import`), and `routers` serves the read ops to the Markets view's IESO sections (`api.py`).
"""
from __future__ import annotations

from pathlib import Path

from chatlmp.plugins import Plugin

from . import MARKET_ID, PARAMS

# Doctor's doc links, as paths from the repository root so they resolve there; an installed tool prints the same guide
# with `python -m chatlmp_ieso.guide` (the wheel ships it).
GUIDE = "markets/ieso/docs/guide/ieso.md"
KEYS = "markets/ieso/src/chatlmp_ieso/params/KEYS.md"
FEATURES = {
    "ieso.market": "the IESO (Ontario) market definition, built from its dated, cited parameter tables "
                   "(chatlmp_ieso.market)",
    "ieso.network": "the IESO network cases from the data release (ieso-osm, ieso-ac-osm; chatlmp_ieso.cases)",
}


def _cases():
    from .cases import PROVIDERS

    return PROVIDERS


def _network_built() -> bool:
    from .cases import network_built

    return network_built()


def MARKET():
    from .market import build

    return build()


def MARKET_ON(day):
    from .data.market_data import market_on

    return market_on(day)


def DATA():
    from .data.market_data import IesoData

    return IesoData()


def _param_problems() -> list[str]:
    from chatlmp_markets.params import validate

    errors = [str(i) for i in validate(PARAMS, market=MARKET_ID) if i.level == "error"]
    return errors[:5] + ([f"... and {len(errors) - 5} more"] if len(errors) > 5 else [])


def _market_builds() -> bool:
    try:
        MARKET()
    except Exception:  # doctor reports readiness; it must not fail on a broken table
        return False
    return True


def _routers():
    from .api import router

    return [router]


def _files_folder() -> Path:
    from .data.imports import files_root

    return files_root()


def _files_problems() -> list[str]:
    """What keeps IESO's data ops from reading files: no folder yet, or no price file in it."""
    from .data.imports import files_root
    from .data.market_data import PRICE_REPORTS, IesoData

    root = files_root()
    if not root.is_dir():
        return [f"no files folder yet at {root}: import IESO reports with `chatlmp ieso import --files PATH`"]
    data = IesoData(root)
    if not any(data.price_days(source) for source in PRICE_REPORTS):
        return [f"{root} holds no IESO price file ({', '.join(sorted(set(PRICE_REPORTS.values())))})"]
    return []


def _needs():
    from chatlmp.inputs import Need

    from .reports import DOWNLOAD_URL, FILES_ENV

    return [
        Need("ieso_params", "IESO parameter tables (params/*.csv in the chatlmp-ieso package)", "local",
             lambda: PARAMS, _param_problems,
             "reinstall chatlmp-ieso; `python -m chatlmp_markets.params validate <that folder>` lists the errors",
             "ieso-parameter-keys", ("ieso.market",), (),
             "the IESO market cannot be built: no IESO feature works", guide=KEYS),
        # IESO's own files input (chatlmp-markets gives way to it): the folder every IESO data op reads is
        # $CHATLMP_IESO_FILES, else $CHATLMP_DATA/ieso/files; you fill it with reports you download yourself
        Need("ieso_archive", "IESO's report files (the folder every IESO data op reads)", "local", _files_folder,
             _files_problems,
             f"download IESO's public reports yourself from {DOWNLOAD_URL} (no key, no login) and run `chatlmp ieso "
             f"import --files PATH` (repeat --files for each file or folder); ${FILES_ENV} moves the folder",
             "installing-and-pointing-at-data", (), (),
             "every IESO data op (the markets ops on ieso, `ieso interties`, `ieso oemp`) refuses with the reason; "
             "the parameter ops still answer", guide=GUIDE),
    ]


PLUGIN = Plugin(
    name=MARKET_ID,
    title="IESO (Ontario): the renewed market's Market definition and rule modules",
    requires=("markets",),
    needs=_needs,
    features=FEATURES,
    built={"ieso.market": _market_builds, "ieso.network": _network_built},
    cases=_cases,
    commands=("chatlmp_ieso.commands.ieso",),
    routers=_routers,
)
