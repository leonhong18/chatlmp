"""What the CAISO readers know about OASIS files you download yourself: the folder they live in, the report each file
name stands for and the adapter that reads it, and CAISO's terms. Standard library only.

**Nothing here downloads.** No code path of this package contacts OASIS or any CAISO API (CAISO's API terms bar its use
for benchmarking or competitive purposes):
a person downloads OASIS files by hand from CAISO's public OASIS site (`DOWNLOAD_PAGE`) and adds them with
`chatlmp caiso import --files PATH` (`commands/caiso.py`, op `caiso.import`), which copies them into the files folder.

**The folder.** `$CHATLMP_CAISO_FILES` if set, else `<data>/caiso/files`, `<data>` being `$CHATLMP_DATA` or, unset, the
core's data folder (never the working directory). Everything the package keeps sits under `<data>/caiso/` (`own_root`),
never under `<data>/markets/caiso/`, the release asset's folder, which a fetch or build of the asset replaces whole. The
readers take any tree under it and know each file by its own
OASIS name (`identify`): a download as OASIS serves it, a zip (`<start>_<end>_<report>_<run>_<generated>_v<N>.zip` or a
group's `<start>_<end>_<group>_N_N_v<N>_csv.zip`), or the CSV of a single report under its own name. A file covering
more than one operating day is not read: download each day on its own.

**Versions.** OASIS has no preliminary/final pair: the same report for the same day downloaded twice can differ (price
corrections, re-publication). Every file is kept; the newest generation stamp in the name wins, then the report version
(`data.oasis.latest`). The real-time all-node price reports (`HOURLY`) answer one hour per download, so every file of
such a product's day is read together; a repeated hour shows up as the adapter's `duplicate` issues.

**Terms.** OASIS is CAISO's (website Terms of Use, updated 2018-10-02, and API Terms of Use, last updated 2019-08-22;
read 2026-11-07, `TERMS_URL`): no copying, reproducing or republishing of its material except as authorized, and the
use the terms authorize keeps CAISO's notices intact and credits the California ISO (`CREDIT`); no use of the API for
monitoring, benchmarking or competitive purposes. Every result
that shows OASIS content carries `CREDIT`; the files and their rows are never redistributed.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

FILES_ENV = "CHATLMP_CAISO_FILES"
TERMS_CODE = "CAISO Terms of Use (website and API terms, read 2026-11-07)"  # what results built from OASIS cite
CREDIT = "Source: California ISO (OASIS)"
# The credit on every generic `markets.*` result on CAISO: such a result may show OASIS content from your files or only
# the parameter tables, which restate CAISO's tariff, business practice manuals and specification, not OASIS.
MARKET_CREDIT = "Source: California ISO"
TERMS_URL = "https://www.caiso.com/privacy-terms-of-use"
DOWNLOAD_PAGE = "https://oasis.caiso.com"
TERMS_READ_ON = date(2026, 11, 7)
TERMS_QUOTES = (
    "No material … may be copied, reproduced, republished … except (i) as authorized in these Terms of Use",
    "may be used by you provided that you keep intact all copyright, trademark and other proprietary notices and that "
    "you credit the California ISO when using such materials and/or information",
    "You may not use or access the CAISO API for purposes of monitoring the availability, performance or functionality "
    "of any of CAISO's systems or services or for any other benchmarking or competitive purposes.",
)
# The SLD_FCST label of the CAISO balancing authority area's TAC area: a layout fact of the report, like its headers.
CISO_TAC_LABEL = "CA ISO-TAC"


def data_root() -> Path:
    """`$CHATLMP_DATA`, else the core's data folder (`chatlmp.config.DATA`): never a folder of the working directory."""
    if os.environ.get("CHATLMP_DATA", "").strip():
        return Path(os.environ["CHATLMP_DATA"]).expanduser()
    from chatlmp import config

    return Path(config.DATA)


def own_root() -> Path:
    """`<data>/caiso`: where the package keeps what it writes (files, back-cast results, node registries), outside the
    release asset's folder `<data>/markets/caiso`, which a fetch replaces whole."""
    return data_root() / "caiso"


def files_root() -> Path:
    """The folder of the user's OASIS files (module docstring)."""
    if os.environ.get(FILES_ENV, "").strip():
        return Path(os.environ[FILES_ENV]).expanduser()
    return own_root() / "files"


# ---- products -----------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Product:
    """One OASIS report (and run) the readers know: `key`, the report (`report`, a queryname or a group id), single or
    group, the name's qualifier, the interval length, a title, the adapter module (`chatlmp_caiso.data.<adapter>`) and
    the leading header columns its first CSV has."""

    key: str
    report: str
    group: bool
    qualifier: str
    granularity: str
    title: str
    adapter: str
    header: tuple[str, ...] = ()

    @property
    def pattern(self) -> re.Pattern:
        if self.group:
            return re.compile(rf"(?P<start>\d{{8}})_(?P<end>\d{{8}})_{self.report}_N_N_v\d+_csv\.zip", re.IGNORECASE)
        return re.compile(rf"(?P<start>\d{{8}})_(?P<end>\d{{8}})_{self.report}_{self.qualifier}"
                          r"_\d{8}_\d{2}_\d{2}_\d{2}_v\d+\.(?:zip|csv)", re.IGNORECASE)

    @property
    def example(self) -> str:
        """An example file name, as OASIS writes it."""
        if self.group:
            return f"20261101_20261101_{self.report}_N_N_v1_csv.zip"
        return f"20261101_20261101_{self.report}_{self.qualifier}_20261102_01_00_00_v1.zip"


H_LMP = ("INTERVALSTARTTIME_GMT", "INTERVALENDTIME_GMT", "OPR_DT", "OPR_HR", "OPR_INTERVAL")
H_OPR = ("INTERVALSTARTTIME_GMT", "INTERVALENDTIME_GMT")
H_CAP = ("MKT_TYPE", "INTERVAL_START_GMT", "INTERVAL_END_GMT", "NODE", "PRODUCT")
H_BID = ("STARTTIME", "STOPTIME", "STARTTIME_GMT", "STOPTIME_GMT")
H_OUTAGE = ("TI_ID", "TI_DIRECTION", "EQUIPMENT_OUTAGE")
H_APNODE = ("APNODE_ID", "APNODE_TYPE")
H_SLD = ("INTERVALSTARTTIME_GMT", "INTERVALENDTIME_GMT", "LOAD_TYPE", "OPR_DT", "OPR_HR")


def _s(key, report, qual, gran, title, adapter, header=H_OPR) -> Product:
    return Product(key, report, False, qual, gran, title, adapter, header)


def _g(key, group, gran, title, adapter, header=H_OPR) -> Product:
    return Product(key, group, True, "N", gran, title, adapter, header)


PRODUCTS: tuple[Product, ...] = (
    # prices (data.lmp, data.capacity)
    _g("dam-lmp-grp", "DAM_LMP_GRP", "hourly", "Day-ahead LMP and its four components, all nodes", "lmp", H_LMP),
    _g("dam-cap-prc-grp", "DAM_CAP_PRC_GRP", "hourly",
       "Day-ahead imbalance reserve and reliability capacity prices with components, all nodes", "capacity", H_CAP),
    _s("fmm-lmp-apnodes", "PRC_RTPD_LMP", "RTPD", "15min", "Fifteen-minute market LMP and components", "lmp", H_LMP),
    _s("rtd-lmp-apnodes", "PRC_INTVL_LMP", "RTM", "5min", "Five-minute real-time dispatch LMP and components", "lmp",
       H_LMP),
    _s("hasp-lmp-apnodes", "PRC_HASP_LMP", "HASP", "15min", "HASP LMP and components", "lmp", H_LMP),
    # binding constraints (data.constraints)
    _s("dam-nomogram", "PRC_NOMOGRAM", "DAM", "hourly", "Day-ahead binding constraint shadow prices", "constraints",
       H_LMP),
    _s("hasp-nomogram", "PRC_NOMOGRAM", "HASP", "15min", "HASP binding constraint shadow prices", "constraints"),
    _s("rtm-nomogram", "PRC_RTM_NOMOGRAM", "RTM", "5min", "Real-time nomogram shadow prices", "constraints"),
    _s("rtm-flowgate", "PRC_RTM_FLOWGATE", "RTM", "5min", "Real-time flowgate shadow prices", "constraints"),
    # reserves and ramp (data.reserves)
    _s("dam-as-prices", "PRC_AS", "DAM", "hourly", "Day-ahead ancillary service prices", "reserves", H_LMP),
    _s("rtm-as-prices", "PRC_INTVL_AS", "RTM", "15min", "Real-time ancillary service prices", "reserves"),
    _s("dam-as-req", "AS_REQ", "DAM", "hourly", "Day-ahead ancillary service requirements", "reserves"),
    _s("dam-as-results", "AS_RESULTS", "DAM", "hourly", "Day-ahead ancillary service awards", "reserves"),
    _s("flex-ramp-prices", "PRC_FLEX_RAMP", "RTPD", "15min", "Flexible ramp prices", "reserves"),
    _s("flex-ramp-req", "ENE_FLEX_RAMP_REQT", "RTPD", "15min", "Flexible ramp requirements", "reserves"),
    _g("dam-cap-req-awrd", "DAM_CAP_REQ_AWRD_GRP", "hourly",
       "Day-ahead imbalance reserve and reliability capacity requirements and awards", "reserves"),
    # forecasts (data.forecasts): each vintage of the load forecast is its own product
    *(_s(f"load-forecast-{run.lower()}", "SLD_FCST", run, gran, f"Load forecast by TAC area, {title}", "forecasts",
         H_SLD)
      for run, gran, title in (("7DA", "hourly", "seven days ahead"), ("2DA", "hourly", "two days ahead"),
                               ("DAM", "hourly", "day-ahead"), ("RTPD", "15min", "fifteen-minute market"),
                               ("RTM", "5min", "real-time dispatch"), ("ACTUAL", "hourly", "actual load"))),
    _s("renewable-forecast-dam", "SLD_REN_FCST", "DAM", "hourly", "Wind and solar forecasts, day-ahead", "forecasts"),
    _g("edam-wind-solar-forecast", "EDAM_WND_SLR_FORECAST_GRP", "hourly", "EDAM wind and solar forecasts",
       "forecasts"),
    # interchange (data.interchange)
    _s("eim-transfer", "ENE_EIM_TRANSFER", "RTD", "5min", "WEIM transfers between balancing authority areas",
       "interchange"),
    _s("eim-transfer-limits", "ENE_EIM_TRANSFER_LIMITS", "RTPD", "15min", "WEIM transfer limits", "interchange"),
    _g("dam-tie-schedules", "DAM_ENE_SCH_BY_TIE_GRP", "hourly", "Day-ahead energy schedules by tie", "interchange"),
    _s("dam-slrs", "ENE_SLRS", "DAM", "hourly", "Day-ahead system load and resource schedules", "interchange"),
    # outages (data.outages)
    _s("trns-outage", "TRNS_OUTAGE", "N", "daily", "Transmission outages with curtailed OTC", "outages", H_OUTAGE),
    _g("aggr-outage", "AGGR_OUTAGE_SCH_GRP", "daily", "Aggregated generation outages", "outages"),
    # masked public bids (data.bids): posted at T+90 days, masked, never attributed to a unit or location
    _g("pub-bid-dam", "PUB_DAM_GRP", "hourly", "Masked day-ahead public bids (no location, no awards)", "bids", H_BID),
    _g("pub-bid-rtm", "PUB_RTM_GRP", "15min", "Masked real-time public bids (no location, no awards)", "bids", H_BID),
    # reference lists (data.registry)
    _s("atl-apnode", "ATL_APNODE", "N", "daily", "Aggregate pricing nodes with types and effective dates", "registry",
       H_APNODE),
    _s("atl-pnode", "ATL_PNODE", "N", "daily", "Pricing nodes with effective dates", "registry", ()),
    _s("atl-resource", "ATL_RESOURCE", "N", "daily", "Resources", "registry", ()),
    _s("ghg-allowance", "PRC_GHG_ALLOWANCE", "N", "daily", "GHG allowance price index", "registry"),
    _s("fuel-prices", "PRC_FUEL", "N", "daily", "Fuel prices by fuel region", "registry"),
    _g("price-corrections", "PRC_CORR_GRP", "daily", "Price corrections", "registry"),
)
BY_KEY = {p.key: p for p in PRODUCTS}
# the adapter module (chatlmp_caiso.data.<module>) that reads each product's files
ADAPTER = {p.key: p.adapter for p in PRODUCTS}
# the real-time all-node price reports: OASIS answers one hour per download (module docstring, "Versions")
HOURLY = ("fmm-lmp-apnodes", "rtd-lmp-apnodes", "hasp-lmp-apnodes")
# products whose layout the adapters were written against; the rest follow the OASIS Interface Specification and keep
# every column they find (each adapter's docstring says what is assumed)
SAMPLED = frozenset({"dam-lmp-grp", "dam-cap-prc-grp", "dam-nomogram", "dam-as-prices", "load-forecast-dam",
                     "trns-outage", "pub-bid-dam", "atl-apnode"})


@dataclass(frozen=True)
class Identified:
    """A file name the readers know: its product and the operating day it covers."""

    product: str
    day: date


def identify(name: str) -> Identified | None:
    """The product and operating day of an OASIS file name, or None when no product's name pattern matches it."""
    base = Path(name).name
    for p in PRODUCTS:
        m = p.pattern.fullmatch(base)
        if m is None:
            continue
        try:
            start, end = (datetime.strptime(m[k], "%Y%m%d").date() for k in ("start", "end"))
        except ValueError:
            return None
        return Identified(p.key, start) if start == end else None
    return None


def why_unknown(name: str) -> str:
    """Why `identify` gives None for `name`, in words."""
    base = Path(name).name
    for p in PRODUCTS:
        m = p.pattern.fullmatch(base)
        if m is not None:
            try:
                start, end = (datetime.strptime(m[k], "%Y%m%d").date() for k in ("start", "end"))
            except ValueError:
                return f"{base!r} has a date that does not exist"
            if start != end:
                return (f"{base!r} covers {start} to {end}: the readers take one operating day per file, so download "
                        "each day on its own")
    return (f"{base!r} is not the name of an OASIS download this package reads (e.g. "
            f"{BY_KEY['dam-lmp-grp'].example}); keep the name OASIS gave the file")


__all__ = ["ADAPTER", "BY_KEY", "CISO_TAC_LABEL", "CREDIT", "DOWNLOAD_PAGE", "FILES_ENV", "HOURLY",
           "Identified", "MARKET_CREDIT", "PRODUCTS", "Product", "SAMPLED", "TERMS_CODE", "TERMS_QUOTES",
           "TERMS_READ_ON", "TERMS_URL", "data_root", "files_root", "identify", "own_root", "why_unknown"]
