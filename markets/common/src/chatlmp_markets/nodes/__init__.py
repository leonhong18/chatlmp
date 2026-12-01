"""Pricing-node matching (docs/interfaces.md "Node matching").

- `registry`: the node and aggregate registry by date (nodes, hubs, zones, interfaces, weights, memberships).
- `lexicon`: name and abbreviation lexicons per owner; the name tiers.
- `graph`: the market's station graph and the physical line graph, and the adjacency walk.
- `matcher`: targets, sites and anchors; evidence, scoring, the grade and the auto-accept rule; the anchor and
  research-located steps; the blind holdout and its gate. Masked offer codes are refused.
- `areas`: area assignment (records, then OSM operator tags, then polygons) and tie detection.
- `curation`: the generic curation store and queue, one data root per market.

Nothing here reads market data or the network: a market package supplies its targets, sites, anchors and graphs.
"""
from __future__ import annotations

from . import areas, curation, graph, lexicon, matcher, registry
from .areas import AreaRecord, Assignment, Branch, Tie, TieReport, assign, compare_counts, tie_counts, ties
from .curation import CurationStore, curation_root, effective, market_root, orphans, queue
from .graph import SiteGraph, StationGraph, kv_class
from .lexicon import FilingNames, Lexicon, Lexicons, code_side_names, name_tier
from .matcher import (ACCEPT, MIN_SAMPLE, PRECISION, Anchor, MaskedCodeError, MatchConfig, Matcher, Placement, Site,
                      Target, auto_accept, gate, grade, guard, place_anchored, policy_ok)
from .registry import Aggregate, Membership, Node, NodeRegistry, RegistryError, load

__all__ = ["areas", "curation", "graph", "lexicon", "matcher", "registry",
           "AreaRecord", "Assignment", "Branch", "Tie", "TieReport", "assign", "compare_counts", "tie_counts", "ties",
           "CurationStore", "curation_root", "effective", "market_root", "orphans", "queue",
           "SiteGraph", "StationGraph", "kv_class",
           "FilingNames", "Lexicon", "Lexicons", "code_side_names", "name_tier",
           "ACCEPT", "MIN_SAMPLE", "PRECISION", "Anchor", "MaskedCodeError", "MatchConfig", "Matcher", "Placement",
           "Site", "Target", "auto_accept", "gate", "grade", "guard", "place_anchored", "policy_ok",
           "Aggregate", "Membership", "Node", "NodeRegistry", "RegistryError", "load"]
