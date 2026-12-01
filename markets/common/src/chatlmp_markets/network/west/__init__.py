"""The Western Interconnection OSM core: region, area assignment, ties and per-market slices.

`build.py`'s docstring is the usage note (the public inputs, the local enrichment). `python -m chatlmp_markets.network.west
build` runs it end to end.
"""
from .assign import Resolved, propagate, resolve
from .build import ENRICH_KEYS, INPUT_KEYS, Sources, build, load_enrich, load_inputs
from .evidence import Stations, constraint_buses, eia860_records, operator_area, transfer_pairs, utility_records
from .region import DC_LINKS, EDAM, MARKET_AREA, SPP_WEST, WEIM, DcLink, WestParameters, west_config, west_polygon
from .slices import SLICES, Ring, SliceSpec, exactness, reduce_dc, slice_case, solve_dc
from .ties import check, pair_table, published_pairs, interchange

__all__ = ["Resolved", "resolve", "propagate", "Sources", "build", "load_inputs", "load_enrich", "INPUT_KEYS", "ENRICH_KEYS", "Stations",
           "constraint_buses", "eia860_records", "operator_area", "transfer_pairs", "utility_records", "DC_LINKS", "DcLink", "EDAM", "WEIM",
           "MARKET_AREA", "SPP_WEST", "WestParameters", "west_config", "west_polygon", "SLICES", "Ring", "SliceSpec", "reduce_dc", "slice_case",
           "solve_dc", "exactness", "check", "pair_table", "published_pairs", "interchange"]
