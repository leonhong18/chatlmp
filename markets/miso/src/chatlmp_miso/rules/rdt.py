"""The Regional Directional Transfer: MISO's North/Central-South Sub-Regional Power Balance Constraint (BPM-002 r26
Att. B 6.2.7.18 and section 8.2.7; Tariff Schedule 28B).

MISO is one area with one energy price (MEC). The RDT is not an inter-area link: it is an aggregate-injection row,
sum over nodes of InyC(i) x injection(i) <= limit, in each direction, whose dual enters every node's MCC through the
injection coefficients. It is priced by the Schedule 28B two-step curve (penalty class `rdt`,
`rules/schedules.penalty_classes`) and published as `RDT_MW_SO` (North-to-South) and `RDT_SO_MW` (South-to-North)
in the DA and RT binding sub-regional power balance reports.

Implemented: `injection_row` (the RDT as `Market.injection_rows`' `InjectionRow`, built into the clearing problem by
`clearing.injection_rows_from_market`), the limits and published constraint names in force on a day (`limits`), the
MCC term of one node (`mcc_term`), and `regional_prices`, each region's energy price from the published MEC, the
published RDT shadow prices and the reference's weights (what E2's regional copper plate is scored against).

Node coefficients come from `registry:region_membership` (the North/Central side, coefficient 1): inferred from
the published region, never from a network model. Per-node injection coefficients other than 1 would come through
`InjectionRow.members`.

The shared engine must provide (not here): nothing further; the row type is the aggregate-injection row (`Row(kind="aggregate")`).
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date

from chatlmp_markets import InjectionRow

from ..tables import value

KEYS = ("rdt.limit.north_to_south", "rdt.limit.south_to_north", "rdt.published_constraint_names", "rdt.modeled_as",
        "rdt.default_derate_fraction_min", "rdt.default_derate_fraction_max", "rdt.restore_minutes")
PENALTY_CLASS = "rdt"
FROM, TO = "north_central", "south"  # the market's location sets for the two sides
PUBLISHED = ("RDT_MW_SO", "RDT_SO_MW")  # the published constraint names: north-to-south, south-to-north


@dataclass(frozen=True)
class Limits:
    north_to_south_mw: float
    south_to_north_mw: float
    names: tuple[str, str]  # published constraint names: (north-to-south, south-to-north)
    modeled_as: str


def limits(day: date) -> Limits:
    """The RDT limits and published names in force on `day`. Operators may derate the limit (the derate fractions
    are in the tables as a range); the derated limit in force each interval is a published-constraint input."""
    names = tuple(value("rdt.published_constraint_names", day).split(";"))
    if len(names) != 2:
        raise ValueError(f"rdt.published_constraint_names should name two constraints, not {names}")
    return Limits(float(value("rdt.limit.north_to_south", day)), float(value("rdt.limit.south_to_north", day)),
                  names, value("rdt.modeled_as", day))  # type: ignore[arg-type]


def mcc_term(injection_coefficient: float, dual: float) -> float:
    """One node's MCC contribution from the RDT row: -InyC(i) x mu (lmp.mcc_terms, BPM-002 eq. 5-7)."""
    return -injection_coefficient * dual


def injection_row() -> InjectionRow:
    """The Sub-Regional Power Balance Constraint as an aggregate-injection row: net injection of North and Central,
    at most `rdt.limit.north_to_south` and at least -`rdt.limit.south_to_north`, priced by the `rdt` penalty class
    (Schedule 28B). The published names are the row's sides: north-to-south, south-to-north."""
    return InjectionRow("rdt", "transfer", limit="rdt.limit.north_to_south", reverse_limit="rdt.limit.south_to_north",
                        sets={FROM: 1.0}, penalty=PENALTY_CLASS, published=PUBLISHED,
                        title="MISO North/Central-South Regional Directional Transfer")


def regional_prices(mec: float, mu_north_to_south: float, mu_south_to_north: float, north_central_weight: float
                    ) -> dict[str, float]:
    """The energy price on each side of the RDT, given MEC and the canonical duals (mu >= 0). MEC is the
    load-weighted reference price, so with weight w on North/Central the two sides are MEC - (1 - w) mu and MEC + w mu
    when the north-to-south side binds, and the reverse when the south-to-north side binds. `north_central_weight` is
    the reference's share on that side (inferred for a real day from regional load: the reference's own weights are
    not published)."""
    if not 0.0 <= north_central_weight <= 1.0:
        raise ValueError(f"north_central_weight {north_central_weight} is not a share")
    if mu_north_to_south < 0 or mu_south_to_north < 0:
        raise ValueError("regional_prices takes canonical duals (mu >= 0); adapt the posted sign first")
    w = north_central_weight
    swing = mu_north_to_south - mu_south_to_north
    return {FROM: mec - (1.0 - w) * swing, TO: mec + w * swing}


def weights_of(demand: Mapping[str, float]) -> float:
    """The North/Central share of a {north, central, south: MW} demand: the published-load proxy for the reference's
    weight on that side."""
    total = sum(float(v) for v in demand.values())
    if not total > 0:
        raise ValueError(f"no demand to weight the regions: {dict(demand)}")
    return float(demand.get("north", 0.0) + demand.get("central", 0.0)) / total


__all__ = ["FROM", "Limits", "PENALTY_CLASS", "PUBLISHED", "TO", "injection_row", "limits", "mcc_term",
           "regional_prices", "weights_of"]
