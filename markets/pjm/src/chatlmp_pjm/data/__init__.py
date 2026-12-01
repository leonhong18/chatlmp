"""PJM's data adapters: one per product family of the files a person saves from PJM's public pages (`files.py`), each
parsing PJM's exact file format and returning typed records with canonical UTC interval ends.

| Family | Module | Products (Data Miner feed or pjm.com file) | Record |
|---|---|---|---|
| LMPs with components | `prices` | `da_hrl_lmps`, `rt_hrl_lmps`, `rt_fivemin_hrl_lmps`, `rt_unverified_fivemin_lmps` | `LmpRecord` |
| Binding constraints | `constraints` | `da_marginal_value`, `rt_marginal_value`, `da_transconstraints`, `rt_transn_constraints`, `rt_default_mv_override` | `ShadowPrice`, `ConstraintEvent`, `PenaltyOverride` |
| Reserves | `reserves` | `da_reserve_market_results`, `reserve_market_results` | `ReserveResult` |
| Masked offers | `offers` | `energy_market_offers` | `MaskedOffer` |
| Bids, load, forecasts, flows, regulation, M2M | `series` | `hrl_dmd_bids`, `hrl_da_demand_bids`, `hrl_da_incs_decs`, `day_inc_dec_utc`, `hrl_load_metered`, `load_frcstd_7_day`, `load_frcstd_hist`, `hourly_wind_power_forecast`, `hourly_solar_power_forecast`, `five_min_tie_flows`, `transfer_limits_and_flows`, `da_interface_flows_and_limits`, `reg_market_results`, `m2m_rt_ffe` | `Series`, `DailyTotal` |
| Model files | `model_files` | `lmp-bus-model.xlsx`, `lmp-hub-definitions.xlsx`, `lmp-aggregate-definitions.xlsx`, `lmp-interface-definitions.xlsx`, `<date>-network-model-update.xlsx`, the long-term FTR contingencies-modeled CSV; Data Miner `pnode`, `agg_definitions` | `BusRow`, `MemberRow`, `ModelChange`, `FtrContingency`, `PnodeRow` |
| Contingency list | `contingencies` | `pjm-contingency-list.xml` | `Contingency` (+ `station_edges`) |

    from chatlmp_pjm import data
    p = data.parse("da_hrl_lmps", path)        # Parsed(product, records, meta, issues)

Shared rules (common.py): EPT is the time base; the canonical time is the UTC interval end; headers are found by
name; truncated rows, bad numbers, disagreeing UTC/EPT pairs and conflicting duplicates are refused with
`AdapterError`; gaps and dropped duplicates are reported in `Parsed.issues`.

No adapter fetches anything. Files are the ones a person saved and filed (`chatlmp pjm import`).
"""
from __future__ import annotations

from collections.abc import Callable
from functools import partial

import csv
import xml.etree.ElementTree as ET
import zipfile
import zlib

from . import constraints, contingencies, model_files, offers, prices, reserves, series
from .common import AdapterError, Parsed
from .dataminer import FEEDS, FeedSpec

ADAPTERS: dict[str, Callable] = {}
for _feed, _spec in FEEDS.items():
    ADAPTERS[_feed] = {
        "lmp": partial(prices.parse, _feed),
        "shadow": partial(constraints.parse_shadow, _feed),
        "binding": partial(constraints.parse_events, _feed),
        "override": constraints.parse_overrides,
        "reserve": partial(reserves.parse, _feed),
        "offer": offers.parse,
        "series": partial(series.parse, _feed),
        "daily": partial(series.parse, _feed),
        "aggdef": model_files.parse_agg_definitions,
        "pnode": model_files.parse_pnodes,
    }[_spec.family]
ADAPTERS.update({
    "lmp-bus-model.xlsx": model_files.parse_bus_model,
    "lmp-hub-definitions.xlsx": partial(model_files.parse_definitions, "hub_definitions"),
    "lmp-aggregate-definitions.xlsx": partial(model_files.parse_definitions, "aggregate_definitions"),
    "lmp-interface-definitions.xlsx": partial(model_files.parse_definitions, "interface_definitions"),
    "network-model-update.xlsx": model_files.parse_model_update,
    "long-term-ftr-auction-contingencies-modeled.csv": model_files.parse_ftr_contingencies,
    "pjm-contingency-list.xml": contingencies.parse,
})


# What a corrupt download raises while being decoded, unzipped or parsed as XML or CSV (a named XML encoding that does not
# exist is a LookupError; a truncated deflate stream an EOFError or zlib.error).
UNREADABLE = (UnicodeError, zlib.error, zipfile.BadZipFile, ET.ParseError, csv.Error, LookupError, EOFError)


def _read(adapter: Callable, name: str, src) -> Parsed:
    """Run one adapter. A file that is not even readable as its format (bad bytes, a corrupt workbook or XML) is refused
    as `AdapterError` like any other bad file (tests/test_hardening_adapter_fuzz.py). Only those errors: a bug in an
    adapter stays what it is."""
    try:
        return adapter(src)
    except UNREADABLE as e:
        raise AdapterError(name, f"not a readable file ({type(e).__name__}: {e})") from e


def parse(name: str, src) -> Parsed:
    """Parse a file of product `name` (a Data Miner feed name or a pjm.com file name, as in `ADAPTERS`)."""
    if name not in ADAPTERS:
        raise AdapterError(name, f"no adapter; known: {', '.join(sorted(ADAPTERS))}")
    return _read(ADAPTERS[name], name, src)


__all__ = ["ADAPTERS", "AdapterError", "FEEDS", "FeedSpec", "Parsed", "constraints", "contingencies",
           "model_files", "offers", "parse", "prices", "reserves", "series"]
