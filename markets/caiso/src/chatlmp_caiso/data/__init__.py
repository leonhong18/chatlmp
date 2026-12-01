"""CAISO's data adapters: one module per product family of the OASIS reports the package reads
(`chatlmp_caiso.files.PRODUCTS`, `ADAPTER` names the module for each product). Each parses OASIS's exact
file layout, takes the interval time from the GMT columns (canonical UTC interval ends, `chatlmp_markets.timeline`),
checks the Pacific labels against CAISO's clock (`clock`), and returns typed records in a `ParseResult` that carries
the issues it found and the OASIS terms code.

| Module | Reports | Records |
|---|---|---|
| `lmp` | `DAM_LMP_GRP`, `PRC_LMP`, `PRC_HASP_LMP`, `PRC_RTPD_LMP`, `PRC_INTVL_LMP`, `PRC_SPTIE_LMP` | `NodePrice` |
| `capacity` | `DAM_CAP_PRC_GRP` | `CapacityPrice` |
| `constraints` | `PRC_NOMOGRAM`, `PRC_RTM_NOMOGRAM`, `PRC_RTM_FLOWGATE`, `PRC_CNSTR` | `ShadowPrice` |
| `reserves` | `PRC_AS`, `PRC_INTVL_AS`, `AS_REQ`, `AS_RESULTS`, flexible ramp, `DAM_CAP_REQ_AWRD_GRP` | `ReserveValue` |
| `forecasts` | `SLD_FCST` (every vintage), `SLD_REN_FCST`, `EDAM_WND_SLR_FORECAST_GRP` | `Forecast` |
| `interchange` | `ENE_EIM_TRANSFER*`, tie schedules, `ENE_SLRS` | `Flow` |
| `outages` | `TRNS_OUTAGE`, `AGGR_OUTAGE_SCH_GRP` | `TransmissionOutage` |
| `bids` | `PUB_BID` (`PUB_DAM_GRP`, `PUB_RTM_GRP`), masked | `BidRow`, `BidCurve` |
| `registry` | `ATL_APNODE` (and the other lists), `PRC_GHG_ALLOWANCE`, `PRC_FUEL`, `PRC_CORR_GRP` | `ApNode`, `ListRow` |

`parse_product(key, paths)` reads a product's files with its adapter.
"""
from __future__ import annotations

from importlib import import_module

from .oasis import FormatError, Issue, IssuesError, NoData, OasisError, ParseResult

MODULES = ("lmp", "capacity", "constraints", "reserves", "forecasts", "interchange", "outages", "bids", "registry")

# Products whose adapter has more than one entry point.
_ENTRY = {"aggr-outage": "parse_aggregated", "atl-pnode": "parse_list", "atl-resource": "parse_list",
          "ghg-allowance": "parse_prices", "fuel-prices": "parse_prices", "price-corrections": "parse_prices"}


def adapter(product: str):
    """The parse function for a product key (`files.PRODUCTS`)."""
    from ..files import ADAPTER
    if product not in ADAPTER:
        raise KeyError(f"no CAISO product {product!r}")
    mod = import_module(f"{__name__}.{ADAPTER[product]}")
    return getattr(mod, _ENTRY.get(product, "parse"))


def parse_product(product: str, paths) -> ParseResult:
    return adapter(product)(paths)


__all__ = ["MODULES", "FormatError", "Issue", "IssuesError", "NoData", "OasisError", "ParseResult", "adapter",
           "parse_product"]
