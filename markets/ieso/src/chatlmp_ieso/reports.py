"""IESO's public reports as this package knows them: file names, the adapter of each report, CSV headers, the terms and
the copyright notice. Standard library only, so anything may import it cheaply.

**Nothing here downloads.** You download IESO's public reports yourself from `DOWNLOAD_URL` (plain HTTPS, no key, no
login) and copy them into the files folder with `chatlmp ieso import --files PATH` (`data.imports`). The readers then read
every file under that folder by IESO's own file names.

**Terms** (ieso.ca Terms of Use, `TERMS_URL`, notice checked 2026-11-30; `params/data_terms.csv`): a limited,
non-exclusive, non-sublicensable, non-transferrable licence to use and reproduce the content, provided the copyright
notice is included. Every op result that shows IESO report content carries `ATTRIBUTION`, verbatim.

**Reports.** `SPECS` lists the reports the file-name identifier accepts: report directory, file type, stamp (day,
delivery hour, month, year or none), the adapter in `chatlmp_ieso.data` that parses it (None: accepted by name and
shape only, since no parser is claimed for a format not read here), the CSV column header when it is known, and a title.
`identify(name)` names the one report a file name belongs to, or None.

**Versions** (`data/files.py` explains IESO's `_vN`): each version is its own file name; the readers take the highest
version of a delivery day or hour, except `RealtimeConstrShadowPrices`, whose versions each hold one hour of the day.
The unversioned file is a copy of the latest version. The life-to-date and yearly reports (`HourlyUpliftSettlChargesLTD`,
`Demand`, `DemandZonal`, ...) are one file per year, rewritten in place by IESO; their unstamped file is the current year.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

HOST = "reports-public.ieso.ca"
DOWNLOAD_URL = f"https://{HOST}/public/"  # where a person downloads the reports by hand
SOURCE_KEY = "ieso-reports-public"  # the source id `market.SOURCES` names
TERMS_URL = "https://www.ieso.ca/en/Terms-of-Use"
TERMS_QUOTE = ("a limited, non-exclusive, non-sublicensable, non-transferrable licence to use and reproduce the Content "
               "... provided that the copyright notice is included")
ATTRIBUTION = ("Copyright © 2004-2026 Independent Electricity System Operator, all rights reserved. This information "
               "is subject to the Terms of Use set out in the IESO’s website (www.ieso.ca)")
FILES_ENV = "CHATLMP_IESO_FILES"
# The terms code results carry in `provenance.terms`: <source>:<access>.<redistribution>.<commercial>@<terms read on>.
# `manual`: the files are downloaded by a person, never by this package; `attribution`: reproduction only with the notice.
TERMS_CODE = f"{SOURCE_KEY}:manual.attribution.unclear@2026-11-30"

# ---- file names -----------------------------------------------------------------------------------------------------
NAME = re.compile(r"^PUB_(?P<report>[A-Za-z0-9-]+?)(?:_(?P<stamp>\d{4}|\d{6}|\d{8}|\d{10}))?(?:_v(?P<version>\d+))?"
                  r"\.(?P<ext>csv|xml)$")
# A second copy of one name kept beside the first (`data.imports`): `<stem>__<sha12>.<ext>`.
COPY = re.compile(r"^(?P<stem>.+)__(?P<sha>[0-9a-f]{12})\.(?P<ext>[A-Za-z0-9]+)$")

Stamp = Literal["day", "hour", "month", "year", "none"]


def original_name(name: str) -> str:
    """The IESO name of a file kept as a second copy (`<stem>__<sha12>.<ext>` -> `<stem>.<ext>`); any other name as is."""
    m = COPY.match(name)
    return f"{m.group('stem')}.{m.group('ext')}" if m else name


@dataclass(frozen=True)
class Spec:
    """One IESO public report the identifier accepts (module docstring)."""

    key: str
    report: str
    ext: Literal["csv", "xml"]
    stamp: Stamp
    adapter: str | None = None  # "<module>.<function>" in chatlmp_ieso.data
    header: tuple[str, ...] = ()  # CSV column header (line 2) checked on import, when known
    title: str = ""
    shape: Literal["ieso", "text"] = "ieso"  # "text": a CSV with its own preamble, checked as non-empty text only


_ENERGY = ("Delivery Hour", "Pricing Location", "LMP", "Energy Loss Price", "Energy Congestion Price")
_ENERGY_RT = ("Delivery Hour", "Interval", "Pricing Location", "LMP", "Energy Loss Price", "Energy Congestion Price")
_OR = ("Delivery Hour", "Pricing Location", "LMP 10S", "Congestion Price 10S", "LMP 10N", "Congestion Price 10N",
       "LMP 30R", "Congestion Price 30R")

SPECS: tuple[Spec, ...] = (
    # ---- day-ahead market ------------------------------------------------------------------------------------------
    Spec("da-energy-lmp", "DAHourlyEnergyLMP", "csv", "day", "prices.energy_lmp", _ENERGY,
         "DA hourly energy LMP, loss and congestion at every pricing location"),
    Spec("da-or-lmp", "DAHourlyORLMP", "csv", "day", "prices.reserve_lmp", _OR,
         "DA hourly operating-reserve LMPs (10S, 10N, 30R)"),
    Spec("da-intertie-lmp", "DAHourlyIntertieLMP", "xml", "day", "prices.intertie_lmp",
         title="DA hourly intertie LMP and its five components"),
    Spec("da-intertie-or-lmp", "DAHourlyIntertieORLMP", "xml", "day"),
    Spec("da-intertie-pass1-lmp", "DAHourlyIntertiePass1LMP", "xml", "day",
         title="DA Pass 1 intertie LMPs (published, not settled)"),
    Spec("da-intertie-pass1-or-lmp", "DAHourlyIntertiePass1ORLMP", "xml", "day"),
    Spec("da-ozp", "DAHourlyOntarioZonalPrice", "xml", "day", "prices.zonal_price", title="DA Ontario Zonal Price"),
    Spec("da-virtual-zonal-price", "DAHourlyZonal", "xml", "day", title="DA virtual zonal (hub) energy prices"),
    Spec("da-totals", "DATotals", "xml", "day", "system.totals"),
    Spec("da-security-constraints", "DASecurityConstraints2", "xml", "day", "constraints.security_constraints",
         title="DA binding security constraints by name"),
    Spec("da-shadow-prices", "DAConstrShadowPrices", "xml", "day", "constraints.shadow_prices",
         title="DA constraint shadow prices (published at least five days after the trading day)"),
    Spec("da-area-reserve-constraints", "DAAreaReserveConst2", "xml", "day"),
    Spec("da-area-or-shortfall", "DAAreaOpResShortfall2", "xml", "day"),
    Spec("preda-area-reserve-constraints", "PreDAAreaReserveConstraint", "xml", "day"),
    Spec("da-intertie-limits", "DAIntertieSchedLimits2", "xml", "day", "system.intertie_limits"),
    Spec("preda-intertie-limits", "PreDAIntertieSchedLimits", "xml", "day"),
    Spec("da-virtual-transactions", "DAVirtualTransactions", "xml", "day", "system.virtual_transactions"),
    Spec("da-gmpc", "DAGMPCSum", "xml", "day", title="DA global market power conditions"),
    Spec("da-dynamic-constrained-areas", "DADynamicConstrainedAreas", "xml", "day"),
    Spec("narrow-constrained-areas", "NarrowConstrainedAreas", "xml", "day"),
    # ---- pre-dispatch ------------------------------------------------------------------------------------------------
    Spec("pd-energy-lmp", "PredispHourlyEnergyLMP", "csv", "day"),
    Spec("pd-or-lmp", "PredispHourlyORLMP", "csv", "day"),
    Spec("pd-intertie-lmp", "PredispHourlyIntertieLMP", "xml", "day"),
    Spec("pd-intertie-or-lmp", "PredispHourlyIntertieORLMP", "xml", "day"),
    Spec("pd-ozp", "PredispHourlyOntarioZonalPrice", "xml", "day"),
    Spec("pd-virtual-zonal-price", "PredispHourlyZonal", "xml", "day"),
    Spec("pd-totals", "PredispTotals", "xml", "day"),
    Spec("pd-security-constraints", "PredispSecurityConstraints2", "xml", "day"),
    Spec("pd-area-reserve-constraints", "PredispAreaReserveConst", "xml", "day"),
    Spec("pd-area-or-shortfalls", "PredispAreaOpResShortfalls", "xml", "day"),
    Spec("pd-intertie-limits", "PredispIntertieSchedLimits", "xml", "day"),
    # ---- real time (one file per delivery hour unless noted) ---------------------------------------------------------
    Spec("rt-energy-lmp", "RealtimeEnergyLMP", "csv", "hour", "prices.energy_lmp", _ENERGY_RT,
         "RT 5-minute energy LMP, loss and congestion; a file per delivery hour, versions v1..v12 add an interval each"),
    Spec("rt-or-lmp", "RealtimeORLMP", "csv", "hour", "prices.reserve_lmp",
         title="RT 5-minute operating-reserve LMPs (the Interval column is inferred by analogy with the energy file)"),
    Spec("rt-intertie-lmp", "RealTimeIntertieLMP", "xml", "hour"),
    Spec("rt-intertie-or-lmp", "RealTimeIntertieORLMP", "xml", "hour"),
    Spec("rt-ozp", "RealtimeOntarioZonalPrice", "xml", "hour"),
    Spec("rt-zonal-energy-prices", "RealtimeZonalEnergyPrices", "xml", "hour"),
    Spec("rt-shadow-prices", "RealtimeConstrShadowPrices", "xml", "day", "constraints.shadow_prices",
         title="RT constraint shadow prices: one file per day, each version v1..v24 holds one delivery hour"),
    Spec("rt-security-constraints", "DispSecurityConstraints2", "xml", "hour", title="RT binding security constraints"),
    Spec("rt-constrained-areas", "RealtimeConstrainedAreas", "xml", "day"),
    Spec("rt-totals", "RealtimeTotals", "xml", "hour"),
    Spec("rt-area-reserve-constraints", "RealtimeAreaReserveConst", "xml", "hour"),
    Spec("rt-area-or-shortfalls", "DispAreaOpResShortfalls", "xml", "hour"),
    Spec("rt-area-or-energy-called", "DispAreaOpResAndEnergyCalled", "xml", "hour"),
    Spec("rt-intertie-limits", "RealtimeIntertieSchedLimits", "xml", "hour"),
    Spec("rt-gmpc", "RealtimeGMPCSum", "xml", "day"),
    # ---- supply, demand, interchange, forecasts, transmission --------------------------------------------------------
    Spec("gen-output-capability", "GenOutputCapability", "xml", "day", "system.generator_output",
         title="Generator Output and Capability: output, capability and available capacity by unit, daily"),
    Spec("demand", "Demand", "csv", "year", title="Hourly Ontario demand: one file per year, the unstamped file is the "
         "current year", shape="text"),
    Spec("demand-zonal", "DemandZonal", "csv", "year", title="Hourly demand by IESO zone: one file per year, the "
         "unstamped file is the current year", shape="text"),
    Spec("intertie-schedule-flow", "IntertieScheduleFlow", "xml", "day"),
    Spec("adequacy", "Adequacy3", "xml", "day", title="Adequacy report"),
    Spec("vg-forecast", "VGForecastSummary", "xml", "day", title="Variable generation forecast summary"),
    Spec("tx-outages-today", "TxOutagesTodayAll", "xml", "day"),
    Spec("tx-outages-1to30", "TxOutages1to30DaysPlanned", "xml", "day"),
    Spec("tx-outages-31to90", "TxOutages31to90DaysPlanned", "xml", "day"),
    Spec("tx-outages-91to180", "TxOutages91to180DaysPlanned", "xml", "day"),
    Spec("tx-outages-181to730", "TxOutages181to730DaysPlanned", "xml", "day"),
    Spec("tx-limits-all-in-service", "TxLimitsAllInService0to34Days", "xml", "day", "system.interface_limits"),
    Spec("tx-limits-outage-0to2", "TxLimitsOutage0to2Days", "xml", "day"),
    Spec("tx-limits-outage-3to34", "TxLimitsOutage3to34Days", "xml", "day"),
    # ---- monthly and life-to-date ------------------------------------------------------------------------------------
    Spec("global-adjustment", "GlobalAdjustment", "xml", "month", "system.global_adjustment",
         title="Global Adjustment Class B rates (outside the market and every LMP)"),
    Spec("monthly-lfda", "MonthlyLFDA", "xml", "month"),
    Spec("hourly-lfda-ltd", "HourlyLFDALTD", "csv", "year"),
    Spec("hourly-uplift-ltd", "HourlyUpliftSettlChargesLTD", "csv", "year"),
    Spec("daily-uplift-ltd", "DailyUpliftSettlChargesLTD", "csv", "year"),
    Spec("monthly-uplift-ltd", "MonthlyUpliftSettlChargesLTD", "csv", "year"),
    Spec("hourly-iog-ltd", "HourlyIOGChargesLTD", "csv", "year"),
    Spec("econ-withholding", "EconWithHoldSum", "xml", "month"),
    Spec("physical-withholding", "MonthlyPhysicalWithholding", "xml", "month"),
    Spec("intertie-econ-withholding", "IntertieEconWithholdingSum", "xml", "month"),
    Spec("tra-monthly-financial", "TRAMonthlyFinancial", "xml", "month"),
    Spec("tra-post-auction-st", "TRAPostauctionMCPSTr1", "xml", "day"),
    Spec("tra-post-auction-lt-r1", "TRAPostauctionMCPLTr1", "xml", "day"),
    Spec("tra-post-auction-lt-r2", "TRAPostauctionMCPLTr2", "xml", "day"),
)

BY_KEY: dict[str, Spec] = {s.key: s for s in SPECS}
BY_REPORT: dict[str, Spec] = {s.report: s for s in SPECS}


def name_pattern(spec: Spec) -> re.Pattern[str]:
    """The file names of one report. A year file's stamp is optional: the unstamped file is the current year's copy."""
    stamp = {"day": r"_\d{8}", "hour": r"_\d{10}", "month": r"_\d{6}", "year": r"(?:_\d{4})?", "none": ""}[spec.stamp]
    return re.compile(rf"^PUB_{re.escape(spec.report)}{stamp}(?:_v\d+)?\.{spec.ext}$")


_PATTERNS = tuple((s, name_pattern(s)) for s in SPECS)


def identify(name: str) -> Spec | None:
    """The one report whose file names include `name` (a bare file name; a second copy `<stem>__<sha12>.<ext>` is read
    as its original name), or None when no report's, or more than one report's, pattern matches."""
    name = original_name(name)
    hits = [s for s, p in _PATTERNS if p.match(name)]
    return hits[0] if len(hits) == 1 else None
