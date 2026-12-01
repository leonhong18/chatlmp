"""Fast-start pricing (template module): CAISO has none.

**Sources.** Tariff 27, 29 to 31, 33, 34 and 39, Appendices A and C, BPM-MO V107 as read: no fast-start, convex-hull
or extended-LMP provision; Price Formation Enhancements lists fast-start pricing as out of scope. Commitment costs
are recovered through bid cost recovery uplift (Tariff 11.8). Keys: `settlement.fast_start_pricing`,
`settlement.commitment_cost_recovery`.

**What the shared engine must provide:** nothing; fast-start pricing stays off for CAISO.
"""
from __future__ import annotations

from datetime import date

from . import reader


def enabled(day: date) -> bool:
    """Whether fast-start pricing applies (False: `settlement.fast_start_pricing` is 0)."""
    r = reader(day)
    r.key("settlement.commitment_cost_recovery")
    return bool(r.value("settlement.fast_start_pricing"))
