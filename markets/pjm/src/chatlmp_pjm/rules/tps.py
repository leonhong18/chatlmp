"""Market power mitigation: the three-pivotal-supplier (TPS) test and the schedule choice. What-if runs only.

Source: OA Sch.1 §6.4.1(e)-(f) (page eff 2026-05-26, ER26-527-001), §6.4.2; M11 §2.3.6.1, §2.5.1-2.5.2. Rows:
`params/mitigation.csv`. The market definition names it on the passes where it runs (`mitigation.where_run`):
`pjm.tps:DA_stage2`, `pjm.tps:IT_SCED`, `pjm.tps:ASO_regulation`.

The rules:
- per binding constraint, the relevant supply is incremental supply with |dfax| at or above PJM's threshold and an
  effective cost up to 150% of the cost-based clearing price; in the DA, price-sensitive demand, INCs and DECs count;
- a supplier fails when it and the two largest other suppliers are jointly pivotal (affiliates aggregated);
- a failing unit is capped at the lesser of its cost-based and price-based schedules (start-up and no-load included)
  for the committed period, and still sets the LMP.

Replays read published prices and never re-mitigate (`FORWARD_USE_ONLY`: a choice of this package, not a market rule,
so it is a constant here and not a row in `params/`). **Not wired into any run**: PJM's pass graph
installs a no-op for every mitigation stage, replay and what-if alike (`backcast/runs.py` `_no_mitigation`), so no
offer is ever capped after a failed test; `failing_suppliers` and `mitigated_schedule` have only test callers. A
what-if that needs mitigation must wire them into the pass graph first.

What the shared engine must provide: each constraint's dfax per resource and the cost-based clearing price,
for `relevant_supply`; the mitigation hook on a pass (`Pass.mitigation`). The pivotal test itself needs neither.
"""
from __future__ import annotations

from collections.abc import Mapping
from datetime import date

from . import NeedsEngine, get

READS = ("mitigation.test", "mitigation.supply_cost_threshold", "mitigation.cap_rule")

# This package's choice: mitigation serves what-if runs; a replay reads the published prices.
FORWARD_USE_ONLY = True


def applies_to_replays(t, day: date) -> bool:
    return not FORWARD_USE_ONLY


def failing_suppliers(t, day: date, supply: Mapping[str, float], required_mw: float) -> set[str]:
    """Suppliers that fail the test: each one with the two largest other suppliers removed leaves no more relevant
    supply than the relief required, a residual supply index at or below 1.0. `supply` is relevant supply MW per
    supplier, affiliates already aggregated.

    A tie (what is left exactly meets the requirement) fails. The tariff's energy test (OA Sch.1 §6.4.1(e)) asks
    whether the suppliers are "jointly pivotal", and its regulation test defines that as an index "less than or equal
    to 1.0" (§3.2.2A.1(b)(iii); M11 §3.4 likewise for ASO regulation); the market monitor's technical reference states
    the energy test for constraint relief the same way ("less than, or equal to, 1.0", IMM 2010 Technical Reference,
    p.46)."""
    if get(t, "mitigation.test", day) != "three_pivotal_supplier":
        raise ValueError("the mitigation test changed; review rules/tps.py")
    total = sum(supply.values())
    failing = set()
    for s, mw in supply.items():
        others = sorted((v for k, v in supply.items() if k != s), reverse=True)[:2]
        if total - mw - sum(others) <= required_mw + 1e-9:
            failing.add(s)
    return failing


def relevant_supply(t, day: date, constraint: str, offers) -> dict[str, float]:
    """Relevant supply per supplier for one constraint (|dfax| threshold, 150% of the cost-based clearing price)."""
    get(t, "mitigation.supply_cost_threshold", day)
    raise NeedsEngine("pjm TPS relevant supply", "per-resource dfax and the cost-based clearing price")


def mitigated_schedule(t, day: date, cost_based_total: float, price_based_total: float) -> str:
    """Which schedule a failing unit runs on for the committed period: "cost" or "price", the cheaper."""
    if get(t, "mitigation.cap_rule", day) != "lesser_of_cost_and_price_schedule_incl_startup_noload":
        raise ValueError("the mitigation cap rule changed; review rules/tps.py")
    return "cost" if cost_based_total <= price_based_total else "price"
