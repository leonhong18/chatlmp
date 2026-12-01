"""The `pjm` plug-in: PJM as the core and the `markets` registry see it (chatlmp-markets docs/interfaces.md,
"Plug-in and registry").

It requires `markets`, adds the doctor inputs (the parameter tables, the files folder), PJM's features, the public
network cases `pjm-osm` and `pjm-ac-osm` from the data release (`cases.py`), its ops (`commands/pjm.py`) and the route
its Markets-view sections read (`api.py`), and exposes `MARKET`, `MARKET_ON` and `DATA` lazily, so importing this
module loads neither the tables nor the definition.
"""
from __future__ import annotations

from pathlib import Path

from chatlmp.plugins import Plugin

from .cases import CASES, built as built_cases
from .files import ARCHIVE_ENV, files_root

GUIDE = "markets/pjm/docs/guide/pjm.md"  # from the repository root; the wheel ships it as chatlmp_pjm/docs/guide/pjm.md
FEATURES = {
    "pjm.market": "the PJM market definition on the shared data model (chatlmp_pjm.market, served by markets.registry)",
    "pjm.data": "the PJM files you saved and filed: the markets.* data ops, pjm.reserves and pjm.contingency-graph",
}


def MARKET():
    from .market import MARKET

    return MARKET


def MARKET_ON(day):
    """The definition in force on one operating day (interface v2, `registry.on`). Before PJM's dispatch and pricing
    split (`milestone.fast_start_pricing_live`) the definition does not describe the market: it raises
    `registry.NotDefinedOn` with that day as `since`, so every op answers `unavailable`, "ask for a day from <date>"
    (interface v3), never an internal error."""
    from datetime import date

    from chatlmp_markets.registry import NotDefinedOn

    from .market import MARKET_ID, build
    from .tables import Reads

    split = date.fromisoformat(str(Reads().structure("milestone.fast_start_pricing_live", day)))
    if day < split:
        raise NotDefinedOn(f"market {MARKET_ID!r}: before {split} PJM had no dispatch/pricing split, so this definition "
                           "does not describe the market on that day", since=split)
    return build(as_of=day)


def DATA():
    """The back-cast's market data, read from the PJM files folder (`files.files_root()`, `backcast/provider.py`)."""
    from .backcast.provider import PjmData

    return PjmData()


def _params_missing() -> list[str]:
    from chatlmp_markets.params import validate

    from .tables import PARAMS_DIR

    if not any(PARAMS_DIR.glob("*.csv")):
        return [f"{PARAMS_DIR.name}/*.csv"]
    return [str(i) for i in validate(PARAMS_DIR, market="pjm") if i.level == "error"]


def _market_builds() -> bool:
    try:
        MARKET()
    except Exception:
        return False
    return True


def _archive() -> Path:
    return files_root()


def _archive_missing() -> list[str]:
    root = files_root()
    return [] if root.is_dir() else [f"{root} (the PJM files folder: ${ARCHIVE_ENV}, else <CHATLMP_DATA>/pjm/files)"]


def _archive_present() -> bool:
    return not _archive_missing()


def _routers():
    from .api import router

    return [router]


def _needs():
    from chatlmp.inputs import Need

    from .tables import PARAMS_DIR

    return [
        Need("pjm_params", "PJM parameter tables: dated, cited market rules (params/*.csv)", "local",
             lambda: PARAMS_DIR, _params_missing,
             "reinstall chatlmp-pjm; check with `python -m chatlmp_markets.params validate <that folder>`",
             "parameter-tables", ("pjm.market",), (),
             "no PJM market definition: the markets.* features cannot use PJM", guide=GUIDE),
        Need("pjm_archive", "PJM files you saved yourself: Data Miner 2 exports and the pjm.com model files", "local",
             _archive, _archive_missing,
             "download the files yourself from PJM's public pages under PJM's terms, then "
             "`chatlmp pjm import --files <folder>`; or point "
             f"${ARCHIVE_ENV} at a folder of `<feed>.csv` exports",
             "where-the-files-live-and-how-to-fill-them", ("pjm.data",), (),
             "every data op on PJM refuses with the reason; the parameter ops still answer", guide=GUIDE),
    ]


def _from_release() -> str:
    """How the cases' asset is had, as the pins stand: fetched once its pin is filled in (`release.cases.released`)."""
    from chatlmp_markets.release.cases import released

    return "`chatlmp markets fetch pjm`" if released("pjm") else "not published yet"


PLUGIN = Plugin(
    name="pjm",
    title="PJM: market rules, parameters and the market definition",
    requires=("markets",),
    needs=_needs,
    cases=CASES,
    features={**FEATURES, **{c.id: f"{c.title}: from the network data release ({_from_release()})" for c in CASES}},
    built={"pjm.market": _market_builds, "pjm.data": _archive_present, **built_cases()},
    commands=("chatlmp_pjm.commands.pjm",),
    routers=_routers,
)
