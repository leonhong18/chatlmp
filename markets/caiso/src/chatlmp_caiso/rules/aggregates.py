"""Aggregate pricing locations priced inside the optimization (aggregate pricing and pricing-node matching).

**Sources.** Tariff 27.2.2 and 27.3 (DLAPs and trading hubs priced from the optimization), 27.4.3.5 (effectiveness
thresholds: `aggregate.effectiveness_threshold.hub_and_dlap` for hubs and DLAPs, `.other_nodes` otherwise; for IR
the test uses shift factor × deployment factor), BPM-MO 3.1.5 (hub weights: prior-year output by season and peak
period). The ids themselves are CAISO's registry: they come from your own ATL_APNODE file, never from the tables.
Keys: `aggregate.*`.

**What the shared engine must provide:** an aggregate's price formed inside the clearing problem from its
members' weights, with a constraint entering an aggregate's congestion only when its effectiveness on the aggregate
reaches the threshold; E0's aggregate recompute (the back-cast harness) with the published weights.

**Implemented here:** the threshold by aggregate kind, the effectiveness filter, and the OASIS node id of an
aggregate location.
"""
from __future__ import annotations

from collections.abc import Mapping
from datetime import date

from . import reader

HUB_AND_DLAP = ("hub", "dlap")


def threshold(kind: str, day: date) -> float:
    """The effectiveness threshold as a fraction (0.002 for 0.2 %): hubs and DLAPs, else every other location."""
    r = reader(day)
    key = ("aggregate.effectiveness_threshold.hub_and_dlap" if kind in HUB_AND_DLAP
           else "aggregate.effectiveness_threshold.other_nodes")
    return r.number(key) / 100


def effective(effectiveness: Mapping[str, float], kind: str, day: date, ir_deployment: bool = False) -> set[str]:
    """The constraints whose effectiveness on an aggregate (|shift factor|, × the deployment factor in the IR
    deployment scenarios) reaches the threshold."""
    t = threshold(kind, day)
    scale = reader(day).number("ir.deployment_factor") if ir_deployment else 1.0
    return {k for k, v in effectiveness.items() if abs(v) * scale >= t}


def oasis_node_id(location_id: str) -> str:
    """The OASIS NODE id of an aggregate location (TH_SYN_GEN → TH_SYN_GEN-APND)."""
    from ..data.lmp import APND as suffix  # the published file format

    return location_id if location_id.endswith(suffix) else location_id + suffix
