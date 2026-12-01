"""SPP's files as the package reads them: which portal products it knows, by file name and leading header columns, where
you download each one yourself, and where your copies live. Standard library only.

**Nothing here fetches.** The package ships no downloader and reads only files you saved yourself from SPP's public
Integrated Marketplace portal (`HOST`), under SPP's terms (`TERMS_QUOTE`, `TERMS_URL`). Each product's human-facing
portal page is `page(family)`.

**Your files folder** (`folder()`): `$CHATLMP_SPP_FILES` when set, else `<data>/spp/files`. Any tree under it is read by
the files' own SPP names (`data.names.identify`); `chatlmp spp import --files PATH` copies files there
(`commands/import_files.py`). Everything else the package keeps (back-cast results, a copied node registry, curated
decisions) is under `<data>/spp/` too (`data_home`), never under `<data>/markets/spp/`, which a data-release fetch
replaces whole.

**What is not verified.** `UNVERIFIED` names each product whose file name, header or time base was inferred rather
than seen; check it on your first download before relying on it.

Standard library only, except `data_home()`, which asks the core for its data root.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

FILES_ENV = "CHATLMP_SPP_FILES"
HOST = "portal.spp.org"
PAGE = "https://portal.spp.org/pages/{fs}"
TERMS_URL = "https://www.spp.org/terms-conditions/"
# The citation SPP's terms ask for ("with appropriate citation"): the top-level `credit` of every `spp.*` and `markets.*`
# result on SPP, `provenance.credit` on `spp.*` results, the last market note on `markets.*` results (`commands/facts.py`).
CREDIT = "Source: Southwest Power Pool (SPP), Integrated Marketplace portal (portal.spp.org)"
# SPP's terms and conditions page (TERMS_URL), quoted from that one page only.
TERMS_QUOTE = ("Permission is implicitly granted to copy and distribute (via computer network or printed form) in whole or "
               "in part (with appropriate citation) EXCEPT when such materials will be used, in whole or in part, within a "
               "commercial publication (printed or otherwise) or when the author(s) or SPP will be quoted in commercial "
               "materials, forums or publications. Any commercial use of these materials requires prior, express written "
               "authorization from the author(s) or a duly authorized officer of SPP.")
TERMS_READ_ON = "2026-11-07"  # the day the terms page was read
TERMS_CODE = f"user_supplied.noncommercial.permission@{TERMS_READ_ON}"


@dataclass(frozen=True)
class Family:
    """One portal product: its key, portal folder (`fsName`), file-name pattern (a `day` group YYYYMMDD gives the
    operating or delivery day), granularity, title and kind (`archive`: dated day files; `snapshot`: a file SPP
    rewrites in place)."""

    key: str
    fs: str
    name: str
    granularity: str
    title: str
    kind: str = "archive"  # archive | snapshot


FAMILIES: tuple[Family, ...] = (
    # prices
    Family("spp.da-lmp-sl", "da-lmp-by-settlement-location", r"DA-LMP-SL-(?P<day>\d{8})0100\.csv", "hourly",
           "DA LMP by settlement location"),
    Family("spp.da-lmp-bus", "da-lmp-by-bus", r"DA-LMP-B-(?P<day>\d{8})0100\.csv", "hourly", "DA LMP by bus"),
    Family("spp.rtbm-lmp-sl", "rtbm-lmp-by-location", r"RTBM-LMP-DAILY-SL-(?P<day>\d{8})\.csv", "5min",
           "RTBM LMP by settlement location (daily roll-up)"),
    Family("spp.rtbm-lmp-bus", "rtbm-lmp-by-bus", r"RTBM-LMP-DAILY-BUS-(?P<day>\d{8})\.csv", "5min",
           "RTBM LMP by bus (daily roll-up; large)"),
    Family("spp.da-mcp", "da-mcp", r"DA-MCP-(?P<day>\d{8})0100\.csv", "hourly", "DA reserve MCPs by Reserve Zone"),
    Family("spp.rtbm-mcp", "rtbm-mcp", r"RTBM-MCP-DAILY-(?P<day>\d{8})\.csv", "5min",
           "RTBM reserve MCPs by Reserve Zone (daily roll-up)"),
    Family("spp.rtbm-or-cleared", "operating-reserves", r"RTBM-OR-DAILY-(?P<day>\d{8})\.csv", "5min",
           "RTBM operating reserves cleared by Reserve Zone (daily roll-up)"),
    # constraints
    Family("spp.da-bc", "da-binding-constraints", r"DA-BC-(?P<day>\d{8})0100\.csv", "hourly", "DA binding constraints"),
    Family("spp.rtbm-bc", "rtbm-binding-constraints", r"RTBM-DAILY-BC-(?P<day>\d{8})\.csv", "5min",
           "RTBM binding constraints with their limit columns (daily roll-up)"),
    Family("spp.effective-limits", "effective-limits", r"RTBM-EFFLIMIT-(?P<day>\d{8})\.csv", "5min",
           "RTBM effective limits (listing ends 2026-03-31)"),
    # masked offers (published 90 days after the operating day)
    Family("spp.da-energy-offers", "historical-offers", r"DA-ENERGY-OFFERS-(?P<day>\d{8})0100\.csv", "hourly",
           "DA energy offers and bids, masked"),
    Family("spp.da-or-offers", "historical-offers", r"DA-OR-OFFERS-(?P<day>\d{8})0100\.csv", "hourly",
           "DA operating-reserve offers, masked"),
    Family("spp.rtbm-energy-offers", "historical-offers", r"RTBM-ENERGY-OFFERS-(?P<day>\d{8})0005\.csv", "5min",
           "RTBM energy offers, masked"),
    Family("spp.rtbm-or-offers", "historical-offers", r"RTBM-OR-OFFERS-(?P<day>\d{8})0100\.csv", "hourly",
           "RTBM operating-reserve offers, masked"),
    # market clearing summaries
    Family("spp.da-market-clearing", "market-clearing", r"DA-MC-(?P<day>\d{8})0100\.csv", "hourly",
           "DA market clearing summary per BAA"),
    Family("spp.rtbm-market-clearing", "market-clearing-rtbm", r"RTBM-MC-DAILY-(?P<day>\d{8})\.csv", "5min",
           "RTBM market clearing summary per BAA (from 2023-09-13)"),
    # scarcity demand curves
    Family("spp.curve-or", "or", r"SCARCITY-DEMAND-OR-(?P<day>\d{8})\.csv", "hourly",
           "Operating-reserve scarcity demand curve per BAA"),
    Family("spp.curve-regup", "regup", r"SCARCITY-DEMAND-REGUP-(?P<day>\d{8})\.csv", "hourly",
           "Regulation-up scarcity demand curve per BAA"),
    Family("spp.curve-regdn", "regdn", r"SCARCITY-DEMAND-REGDN-(?P<day>\d{8})\.csv", "hourly",
           "Regulation-down scarcity demand curve per BAA"),
    Family("spp.curve-ramp", "ramp", r"SCARCITY-DEMAND-RAMPUP-RAMPDN-(?P<day>\d{8})\.csv", "hourly",
           "Ramp-up and ramp-down demand curves per BAA (from 2022)"),
    Family("spp.curve-uncup", "uncup", r"SCARCITY-DEMAND-UNCUP-(?P<day>\d{8})\.csv", "hourly",
           "Uncertainty-up demand curve per BAA (from 2023-07)"),
    # load and resource forecasts (one file per issue)
    Family("spp.mtlf", "mtlf-vs-actual", r"OP-MTLF-(?P<day>\d{8})\d{2}00\.csv", "hourly",
           "Mid-term load forecast vs actual, per issue"),
    Family("spp.mtrf", "midterm-resource-forecast", r"OP-MTRF-(?P<day>\d{8})\d{2}00\.csv", "hourly",
           "Mid-term wind and solar forecast, per issue"),
    Family("spp.rf-reserve-zone", "resource-forecast-by-reserve-zone", r"RF_RESERVE_ZONE-(?P<day>\d{8})\d{2}00\.csv",
           "hourly", "Wind and solar forecast by Reserve Zone, per issue"),
    Family("spp.stlf", "stlf-vs-actual", r"OP-STLF-(?P<day>\d{8})\d{4}\.csv", "5min",
           "Short-term load forecast vs actual (5-minute issues)"),
    Family("spp.strf", "shortterm-resource-forecast", r"OP-STRF-(?P<day>\d{8})\d{4}\.csv", "5min",
           "Short-term wind and solar forecast (5-minute issues)"),
    Family("spp.hourly-load", "hourly-load", r"DAILY_HOURLY_LOAD-(?P<day>\d{8})\.csv", "hourly",
           "Actual hourly load by control zone"),
    # generation mix (rolling files rewritten in place)
    Family("spp.genmix-365", "generation-mix-historical", r"GenMix365\.csv", "5min",
           "Generation mix, rolling 365 days (East)", kind="snapshot"),
    Family("spp.genmix-365-swpw", "generation-mix-historical", r"GenMix365_SWPW\.csv", "5min",
           "Generation mix, rolling 365 days (West)", kind="snapshot"),
    # interchange
    Family("spp.tie-flows", "historical-tie-flow",
           r"TieFlows_(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\d{4}\.csv", "monthly",
           "Tie flows by interface, monthly roll-up (listing ends 2025-09)"),
    Family("spp.dc-tie-da", "dc-tie-flow-da", r"DA-DC-TIEFLOW-(?P<day>\d{8})\.csv", "hourly",
           "West DC tie flows and shadow prices, DA"),
    Family("spp.dc-tie-rt", "dc-tie-flow-rtbm", r"RT-DC-TIEFLOW-(?P<day>\d{8})\.csv", "5min",
           "West DC tie flows and shadow prices, RTBM"),
    # commitments
    Family("spp.operator-commitments", "operator-initiated-commitments",
           r"OPERATOR-INITIATED-COMMITMENTS-(?P<day>\d{8})\.csv", "daily",
           "Operator-initiated commitments (manual and RUC); the name's date is the posting day"),
    # files SPP rewrites in place
    Family("spp.flowgates", "permanent-flowgates", r"Flowgates\.csv", "static",
           "Permanent flowgates with seasonal ratings", kind="snapshot"),
    Family("spp.temp-flowgates", "temporary-flowgates", r"Temp_Flowgate\.csv", "static",
           "Temporary flowgates with seasonal ratings", kind="snapshot"),
    Family("spp.m2m-flowgates", "m2m-flowgate-list", r"M2M-Current-Flowgate-List-(?P<day>\d{8})\.csv", "daily",
           "Market-to-market flowgate list"),
    Family("spp.ttc", "ttc-updates", r"TTC_Updates\.csv", "static", "Total transfer capability updates (West paths)",
           kind="snapshot"),
    Family("spp.sl-pnode-registry", "modeling-reports", r"SL_to_Pnode_to_Zone_with_Area\.csv", "static",
           "Settlement location to pnode, zone and area, dated", kind="snapshot"),
    Family("spp.hub-definitions", "modeling-reports", r"Hub_Definitions\.csv", "static",
           "Hub definitions with weighting factors (not dated)", kind="snapshot"),
    Family("spp.interface-definitions", "modeling-reports", r"Interface_Definitions\.csv", "static",
           "Interface definitions with weighting factors (not dated)", kind="snapshot"),
    Family("spp.outage-margin-spp", "available-outage-maintenance-margin", r"AvailableOutageMaintenanceMargin_SPP\.csv",
           "static", "Available outage maintenance margin, East", kind="snapshot"),
    Family("spp.outage-margin-swpw", "available-outage-maintenance-margin",
           r"AvailableOutageMaintenanceMargin_SWPW\.csv", "static", "Available outage maintenance margin, West",
           kind="snapshot"),
)

# File names, headers or time bases inferred rather than seen. Check each on your first download before relying on it.
UNVERIFIED: dict[str, str] = {
    "spp.rtbm-mcp": "the daily roll-up's file name",
    "spp.rtbm-or-cleared": "whether a daily roll-up exists, and its name",
    "spp.da-market-clearing": "the portal folder the file sits in",
    "spp.rtbm-market-clearing": "the portal folder, the file name and the header beyond the DA columns",
    "spp.curve-regdn": "the header (assumed like REGUP's); the file name follows the other curves",
    "spp.tie-flows": "the portal folder (year folders assumed)",
    "spp.genmix-365": "the header (assumed like GenMix_YYYY.csv's)",
    "spp.genmix-365-swpw": "that the rolling West file sits beside the two-hour West file",
    "spp.hourly-load": "the time base of `Market Hour` (GMT hour ending, inferred)",
    "spp.outage-margin-spp": "the East file name and the time base (CPT inferred)",
    "spp.outage-margin-swpw": "the time base of MKTHOUR (CPT, inferred)",
    "spp.operator-commitments": "the time base of `Start Time` (CPT assumed)",
}

# The leading header columns each product's file starts with (stray spaces stripped). The DA price files gained `BAA`
# with SPP West on 2026-04-01 (third column), so an older DA day file does not carry it; the RT files carry `BAA` last.
HEADERS: dict[str, tuple[str, ...]] = {k: tuple(v.split(",")) for k, v in {
    "spp.da-lmp-sl": "Interval,GMTIntervalEnd,BAA,Settlement Location,Pnode,LMP",
    "spp.da-lmp-bus": "Interval,GMTIntervalEnd,BAA,Pnode,LMP,MLC",
    "spp.rtbm-lmp-sl": "Interval,GMTIntervalEnd,Settlement Location,Pnode,LMP,MLC",
    "spp.rtbm-lmp-bus": "Interval,GMTIntervalEnd,Pnode,LMP,MLC,MCC",
    "spp.da-mcp": "Interval,GMTIntervalEnd,Reserve Zone,RegUP,RegDN,Spin",
    "spp.rtbm-mcp": "Interval,GMTIntervalEnd,Reserve Zone,RegUPService,RegDNService,RegUpMile",
    "spp.rtbm-or-cleared": "Interval,GMTIntervalEnd,Reserve Zone,RegUP_Clr,RegDN_Clr",
    "spp.da-bc": "Interval,GMTIntervalEnd,Constraint Name,Constraint Type,NERCID,State,Shadow Price",
    "spp.rtbm-bc": "Interval,GMTIntervalEnd,Constraint Name,Constraint Type,NERCID,TLR Level,State,Shadow Price",
    "spp.effective-limits": "Interval,GMTIntervalEnd,Constraint Name,Constraint Type,NERCID,TLR Level,State,"
                            "Shadow Price",
    "spp.da-energy-offers": "CPTHourEnd,GMTHourEnd,RCode,MW1,Price1",
    "spp.da-or-offers": "CPTHourEnd,GMTHourEnd,RCode,ASProduct,Price",
    "spp.rtbm-energy-offers": "CPTINTVEND,GMTINTVEND,RCode,MW1,Price1",
    "spp.rtbm-or-offers": "CPTHourEnd,GMTHourEnd,RCode,ASProduct,Price",
    "spp.da-market-clearing": "Interval,GMTIntervalEnd,BAA,Generation",
    "spp.rtbm-market-clearing": "Interval,GMTIntervalEnd,BAA,Generation",
    "spp.curve-or": "LocalOperatingHourEnd,GMTOperatingHourEnd,BAA,BreakPointMW1,Price1",
    "spp.curve-regup": "LocalOperatingHourEnd,GMTOperatingHourEnd,BAA,RequirementMW,Factor1,BreakPointMW1",
    "spp.curve-regdn": "LocalOperatingHourEnd,GMTOperatingHourEnd,BAA,RequirementMW",
    "spp.curve-ramp": "Effective Time,Termination Time,Product,Period Number,Breakpoint MW,Price",
    "spp.curve-uncup": "LocalOperatingHourEnd,GMTOperatingHourEnd,BAA,RequirementMW,Factor1,BreakPointMW1",
    "spp.mtlf": "Interval,GMTIntervalEnd,MTLF,Averaged Actual",
    "spp.mtrf": "Interval,GMTIntervalEnd,Wind Forecast MW,Solar Forecast MW",
    "spp.rf-reserve-zone": "IntervalEnd,GMTIntervalEnd,BAA,ReserveZone,WindForecastMW",
    "spp.stlf": "Interval,GMTInterval,STLF,Actual",
    "spp.strf": "Interval,GMTInterval,Wind Forecast MW,Actual Wind MW",
    "spp.hourly-load": "Market Hour,Balancing Area Name,Control Zone Name,Forecast Area Type,Load MW",
    "spp.genmix-365": "GMTTime,Coal",
    "spp.genmix-365-swpw": "GMT MKT Interval,BAA,Coal Market",
    "spp.tie-flows": "GMTTIME,SPP_NSI",
    "spp.dc-tie-da": "DC TIE NAME,HOUR END,MW,SHADOW PRICE,DIRECTION",
    "spp.dc-tie-rt": "DC TIE NAME,INTERVAL END,MW,SHADOW PRICE,DIRECTION",
    "spp.operator-commitments": "Location,Size,Start Time,Commitment Reason",
    "spp.flowgates": "IDC,Flowgate,Owner,Type,Number of Elements",
    "spp.temp-flowgates": "IDC,Flowgate,Owner,Type,Number of Elements",
    "spp.m2m-flowgates": "NERCID,Constraint Name,Monitoring RTO,NON Monitoring RTO",
    "spp.ttc": "Path,Status,Required Outages",
    "spp.sl-pnode-registry": "EFFECTIVEDATE,TERMINATIONDATE,SETLOCNAME,SETLOCTYPE,ASSET_TYPE,PARENTPNODE,CHILDPNODE",
    "spp.hub-definitions": "Settlement Location Name,Parent PNode,Child PNode,Weighting Factor",
    "spp.interface-definitions": "Settlement Location Name,Parent PNode,Child PNode,Weighting Factor",
    "spp.outage-margin-spp": "MKTDAY,MKTHOUR,Additional MWs of Available Maintenance",
    "spp.outage-margin-swpw": "MKTDAY,MKTHOUR,Additional MWs of Available Maintenance",
}.items()}

# The published file format the readers rely on (each file you supply is checked against it when read; not parameters).
PRICE_COLUMNS = ("LMP", "MEC", "MLC", "MCC")  # every LMP file's price columns: the total, then its three components
PRICE_DECIMALS = 4  # prices and components are written to four decimals (the E0 rounding step is 10**-4)
TIME_COLUMN = "GMTIntervalEnd"  # the canonical interval end (UTC); the local-time columns are for display only

FAMILY: dict[str, Family] = {f.key: f for f in FAMILIES}
_SUFFIXED = re.compile(r"^(?P<stem>[^.]*?)__(?P<sha>[0-9a-f]{12})(?P<ext>\..*)?$")


def page(family: Family | str) -> str:
    """The product's public portal page, where you download its files yourself."""
    f = FAMILY[family] if isinstance(family, str) else family
    return PAGE.format(fs=f.fs)


def terms_code(product: str) -> str | None:
    """The provenance code of a product's terms, `spp-portal.<fsName>:<what they allow>@<day read>`: files you supply,
    redistribution non-commercial with citation, commercial use only with SPP's written permission. None for a key the
    package does not know."""
    f = FAMILY.get(product)
    return None if f is None else f"spp-portal.{f.fs}:{TERMS_CODE}"


def original_name(name: str) -> str:
    """A file kept beside an earlier version of itself as `<stem>__<sha12>.<ext>` reads as its original name
    (unchanged when it has no such suffix), so both versions are the same product and day; the newest wins."""
    m = _SUFFIXED.match(name)
    return f"{m.group('stem')}{m.group('ext') or ''}" if m else name


def matching(name: str) -> list[Family]:
    """The products whose file-name pattern matches `name` exactly."""
    return [f for f in FAMILIES if re.fullmatch(f.name, name)]


def data_home() -> Path:
    """Everything the package keeps by default: `<data>/spp/` (the core's data root, read when called). Never
    `<data>/markets/spp/`: that folder is the data release's asset, which `chatlmp markets fetch spp` replaces whole."""
    from chatlmp import config

    return Path(config.DATA) / "spp"


def folder(env: dict[str, str] | None = None) -> Path:
    """Your SPP files folder: `$CHATLMP_SPP_FILES` when set (and not blank), else `<data>/spp/files` (`data_home`). It
    need not exist yet."""
    env = os.environ if env is None else env
    v = (env.get(FILES_ENV) or "").strip()
    if v:
        return Path(v).expanduser()
    return data_home() / "files"


def results_dir() -> Path:
    """The back-cast's result store: `<data>/spp/backcast`."""
    return data_home() / "backcast"


def nodes_folder() -> Path:
    """Where a built node registry is copied for the ops to read: `<data>/spp/nodes`."""
    return data_home() / "nodes"


def curation_dir() -> Path:
    """SPP's curated node decisions: `$CHATLMP_MARKETS_CURATION/spp` when that variable is set, else
    `<data>/spp/curation` (never the shared default inside the release's asset folder)."""
    own = os.environ.get("CHATLMP_MARKETS_CURATION", "").strip()
    return Path(own) / "spp" if own else data_home() / "curation"


__all__ = ["CREDIT", "FAMILIES", "FAMILY", "FILES_ENV", "Family", "HEADERS", "HOST", "PRICE_COLUMNS", "PRICE_DECIMALS",
           "TERMS_QUOTE", "TERMS_URL", "TIME_COLUMN", "UNVERIFIED", "curation_dir", "data_home", "folder", "matching",
           "nodes_folder", "original_name", "page", "results_dir"]
