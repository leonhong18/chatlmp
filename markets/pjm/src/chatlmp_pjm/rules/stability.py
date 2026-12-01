"""Stability limits as generator output caps outside the LMP.

Source: M11 §2.18. PJM converts a stability limit into caps on the output of the generators it affects; the cap's
shadow price is not part of the LMP (`tcpf.stability_limit_in_lmp` = false). A back-cast that finds a binding
stability limit in the published constraints must therefore not attribute its shadow price to congestion.

A cap's dual is published as `Dual(kind="unit_cap", in_lmp=False)` (`cap_dual`). What the shared engine must provide
(still open): the unit-cap row itself.
"""
from __future__ import annotations

from datetime import date

from chatlmp_markets.model import Dual

from . import NeedsEngine, get

READS = ("tcpf.stability_limit_in_lmp",)


def in_lmp(t, day: date) -> bool:
    return bool(get(t, "tcpf.stability_limit_in_lmp", day))


def cap_dual(facility: str, value: float, penalty_priced: bool = False) -> Dual:
    """A stability cap's dual: kept with the run's duals, outside every LMP component."""
    return Dual(facility, "unit_cap", float(value), penalty_priced, in_lmp=False)


def generator_caps(limit_mw: float, units: dict[str, float]) -> dict[str, float]:
    """Per-unit output caps for a stability limit."""
    raise NeedsEngine("pjm stability limits", "the unit-cap row; its dual is `cap_dual`")
