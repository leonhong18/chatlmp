"""Reserve requirements, demand curves and clearing prices.

Source: M11 §4.3 (requirements, locations), §4.3.3 (two-step curves), §4.4.1 and §4.4.5 (clearing-price formulas and
caps); M13 §2.2; OA Sch.1 §3.2.3A; PJM's notice "Increased Reserve Requirements" (the dated adder) and IMM 2026 Q2 SOM
§10. Rows: `params/reserves.csv`, `params/demand_curves.csv`.

The rules, as the market definition names them (`Requirement.quantity` = "builder:pjm.reserves.<family>",
`Requirement.curve` = "builder:pjm.reserves.two_step"; `BUILDERS` feeds `chatlmp_markets.model.Resolver`):
- synchronized = multiplier x the most severe single contingency (1.0; 1.3 from 2023-05-19; 1.2 from 2026-01-09);
- primary = 1.5 x synchronized;
- 30-minute = max(primary, the largest gas-pipeline contingency, 3,000 MW);
- in the active sub-zone (`<family>_subzone`), the multiplier does not apply (IMM 2026 Q2 SOM §10): synchronized =
  the sub-zone's contingency, primary = 1.5 x that; a sub-zone 30-minute requirement has no cited quantity;
- each curve: step 1 at $850 up to the requirement, step 2 at $300 for 190 MW more plus any extended MW;
- a product's clearing price is the sum of the shadow prices of every requirement it counts toward (the cascade keys),
  RTO and active sub-zone alike, capped per product ($1,700 / $1,275 / $850).

The MSSC, the gas contingency and the extended MW are per-interval inputs, passed in here (the shared `Resolver`'s
keyword arguments). The shared engine caps each published MCP after the solve (`PassGraph(mcp_caps=)`, interface v3),
which `backcast/runs.py`'s pass graph uses. What the shared engine must provide (still open for the LMP): a cap on
the LMP built on the summed duals; until it does, that pass graph refuses a clear in which a capped product's price
reaches an LMP through a unit whose capacity energy and reserve share.

The caps are the tariff's (OA Sch.1 §3.2.3A(d), §3.2.3A.001(c), §3.2.3A.01(d)): synchronized "less than or equal to
the sum of no more than two" penalty factors, non-synchronized at most 1.5 x the primary factor, secondary at most the
30-minute factor. M11 §4.4.5.1 adds that a price "will not exceed the greater of the price cap ... or the sum of the
penalty factor and the prices for the lower quality reserve products"; the tariff has no such alternative bound and
governs, so it is not applied.
"""
from __future__ import annotations

from collections.abc import Mapping
from datetime import date

from ..tables import text_list
from . import get

READS = ("reserve.sync_reliability_multiplier", "reserve.primary_multiplier_of_sync_reliability",
         "reserve.thirty_minute_floor", "reserve.thirty_minute_includes_gas_contingency",
         "reserve_curve.step1_penalty_factor", "reserve_curve.step2_penalty_factor", "reserve_curve.step2_extension_mw",
         "reserve_price_cap.synchronized", "reserve_price_cap.nonsynchronized", "reserve_price_cap.secondary",
         "reserve.cascade_synchronized_counts_toward", "reserve.cascade_nonsynchronized_counts_toward",
         "reserve.cascade_secondary_counts_toward")

PREFIX = "builder:pjm.reserves."


def synchronized(t, day: date, mssc_mw: float, **_) -> float:
    """Synchronized reliability requirement from the most severe single contingency (MW)."""
    return get(t, "reserve.sync_reliability_multiplier", day) * mssc_mw


def primary(t, day: date, mssc_mw: float, **_) -> float:
    return get(t, "reserve.primary_multiplier_of_sync_reliability", day) * synchronized(t, day, mssc_mw)


def thirty_minute(t, day: date, mssc_mw: float, gas_contingency_mw: float = 0.0, **_) -> float:
    parts = [primary(t, day, mssc_mw), float(get(t, "reserve.thirty_minute_floor", day))]
    if get(t, "reserve.thirty_minute_includes_gas_contingency", day):
        parts.append(gas_contingency_mw)
    return max(parts)


def synchronized_subzone(t, day: date, mssc_mw: float, **_) -> float:
    """The active sub-zone's synchronized requirement (MW): its own most severe single contingency, with no reliability
    multiplier. The increase in effect since mid-May 2023 "does not apply to the MAD Reserve Subzone, only to the RTO
    Reserve Zone" (IMM 2026 Q2 SOM §10)."""
    return float(mssc_mw)


def primary_subzone(t, day: date, mssc_mw: float, **_) -> float:
    return get(t, "reserve.primary_multiplier_of_sync_reliability", day) * synchronized_subzone(t, day, mssc_mw)


def thirty_minute_subzone(t, day: date, **_) -> float:
    """A sub-zone 30-minute requirement is not modelled by default (`reserve.subzone_30min_default`), and no source
    read gives its quantity when it is; refused rather than given the RTO's floor (params/KEYS.md, Gaps)."""
    raise LookupError("pjm: no cited rule gives a reserve sub-zone's 30-minute requirement (params/KEYS.md, Gaps)")


QUANTITY = {"synchronized": synchronized, "primary": primary, "30min": thirty_minute,
            "synchronized_subzone": synchronized_subzone, "primary_subzone": primary_subzone,
            "30min_subzone": thirty_minute_subzone}


def quantity(name: str, t, day: date, **inputs) -> float:
    """A requirement's MW from its reference ("builder:pjm.reserves.primary") and the interval's inputs."""
    return QUANTITY[name.removeprefix(PREFIX)](t, day, **inputs)


def two_step(t, day: date, requirement_mw: float, extended_mw: float = 0.0) -> tuple[tuple[float, float], ...]:
    """The demand curve as (width MW, $/MWh) steps: the requirement at step 1, then 190 MW plus the extended MW at
    step 2."""
    return ((float(requirement_mw), float(get(t, "reserve_curve.step1_penalty_factor", day))),
            (float(get(t, "reserve_curve.step2_extension_mw", day)) + extended_mw,
             float(get(t, "reserve_curve.step2_penalty_factor", day))))


def demand_curve(t, day: date, requirement_mw: float, extended_mw: float = 0.0):
    """The two-step curve as the clearing core's `DemandCurve`: a shortfall of the requirement costs step 1, and
    reserve held above it (up to step 2's width) is worth step 2."""
    from chatlmp_markets.clearing.reserves import DemandCurve

    (first, second) = two_step(t, day, requirement_mw, extended_mw)
    return DemandCurve(violation=(first,), beyond=(second,))


CURVES = {"two_step": two_step}
BUILDERS = {**{f"pjm.reserves.{name}": fn for name, fn in QUANTITY.items()},
            **{f"pjm.reserves.{name}": fn for name, fn in CURVES.items()}}  # `Resolver(table, builders=BUILDERS)`


def mssc_from_published(t, day: date, synchronized_requirement_mw: float) -> float:
    """The most severe single contingency implied by the published synchronized requirement (`as_req_mw` of the
    reserve results), the inverse of `synchronized`. PJM does not publish the MSSC itself."""
    return synchronized_requirement_mw / float(get(t, "reserve.sync_reliability_multiplier", day))


def counts_toward(t, day: date) -> dict[str, set[str]]:
    """product -> the requirement families it counts toward, its own included (synchronized -> its own family)."""
    own = {"synchronized": "synchronized", "nonsynchronized": "primary", "secondary": "30min"}
    return {p: {fam} | set(text_list(get(t, f"reserve.cascade_{p}_counts_toward", day))) for p, fam in own.items()}


def clearing_prices(t, day: date, shadow: Mapping[str, float]) -> dict[str, float]:
    """Product clearing prices from requirement shadow prices keyed by requirement id ("primary.rto",
    "synchronized.subzone", ...). Pass the RTO rows, plus the sub-zone rows for a location inside the active
    sub-zone. Each sum is capped at the product's cap."""
    by_family: dict[str, float] = {}
    for rid, sp in shadow.items():
        fam = rid.split(".", 1)[0]
        by_family[fam] = by_family.get(fam, 0.0) + sp
    out = {}
    for product, fams in counts_toward(t, day).items():
        total = sum(by_family.get(f, 0.0) for f in fams)
        out[product] = min(total, float(get(t, f"reserve_price_cap.{product}", day)))
    return out
