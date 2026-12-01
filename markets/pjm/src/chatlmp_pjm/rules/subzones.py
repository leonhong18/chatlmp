"""Reserve sub-zone membership.

Source: M11 §4.3.1-4.3.2. The RTO reserve zone plus at most one active reserve sub-zone (`reserve.active_subzones_max`),
typically Mid-Atlantic/Dominion behind the reactive transfer interfaces. Its bus list is posted with each quarterly
network model build (`reserve.subzone_list_update`, `model_file.reserve_subzone_buses`); sub-zone MW count toward the
RTO (the market's `LocationSet("subzone", within=("PJM",), relation="nest")`).

Membership is the registry aggregate `reserve.subzone` read through the shared `Resolver` (`members` below; the
market's `LocationSet.members` is `registry:reserve.subzone`). What the shared engine must provide: nothing more, since
v2's `Resolver` reads a dated registry. The posted bus list has no adapter yet, so no registry holds it: `members`
refuses, saying so.
"""
from __future__ import annotations

from datetime import date

from chatlmp_markets.model import Resolver

from . import get

READS = ("reserve.active_subzones_max", "reserve.subzone_list_update")

MEMBERS = "registry:reserve.subzone"


def max_active(t, day: date) -> int:
    return int(get(t, "reserve.active_subzones_max", day))


def members(resolver: Resolver, day: date) -> frozenset[str]:
    """The pnodes of the active sub-zone on a day, from the node registry behind `resolver`."""
    if not resolver.known(MEMBERS):
        raise LookupError("pjm reserve sub-zone: no node registry holds the aggregate reserve.subzone (the posted "
                          "sub-zone bus list has no adapter yet)")
    return frozenset(resolver.members(MEMBERS, day))
