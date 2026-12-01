"""Build a network for any region from OpenStreetMap (docs/osm-region.md).

Every market's real network model is restricted, so each one's network is rebuilt from the public map: a seed polygon,
voltage classes and cut rules (`region`), a read-only source (`source`), topology cleaning and collapse (`network`) and
typical parameters (`params`), to a studio case (`case`). Market packages supply their own evidence as config and hooks.
"""
from .case import ATTRIBUTION, dc_check, summary, ties, to_case, write_case
from .network import Net, build_network
from .params import Parameters, TypicalParameters
from .region import (AreaRow, AreaTable, BuildState, Cut, Extract, Hooks, RegionConfig, WayView, default_cuts, load_config,
                     non_ac_cut, operator_cut, outside_polygon_cut, seam_cut, voltage_cut)
from .source import GeoPackageSource, OsmFileSource, extract, open_source

__all__ = ["ATTRIBUTION", "AreaRow", "AreaTable", "BuildState", "Cut", "Extract", "GeoPackageSource", "Hooks", "Net", "OsmFileSource",
           "Parameters", "RegionConfig", "TypicalParameters", "WayView", "build_network", "dc_check", "default_cuts", "extract",
           "load_config", "non_ac_cut", "open_source", "operator_cut", "outside_polygon_cut", "seam_cut", "summary", "ties",
           "to_case", "voltage_cut", "write_case"]
