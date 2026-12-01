"""Ex-ante market power mitigation: what-if only (feature F15).

Source: MR Ch.7 App. 7.5 s.10-16 (DAM Pass 1: constrained-area conditions, conduct test, reference-level runs,
price impact test, mitigated runs), App. 7.5A s.10-14 (PD), App. 7.6 s.8.1.1 (RT inherits PD's reference levels);
thresholds in App. 7.5 s.4.3.8; MM 14.1, MM 14.2. Rows `mitigation.*`.

Mitigation cannot be replayed: reference levels are confidential (`mitigation.reference_levels`) and offers are
never published. Only the published flags (global market power, constrained areas) are observable. These thresholds
serve what-if studies on assumed offers and reference levels.

The shared engine must provide: the conduct-and-impact interface (F15) that runs a pass as offered, with reference
levels, and mitigated (M3).
"""
from __future__ import annotations

from datetime import date

from . import NotYet

AREA_CLASSES = ("nca", "dca", "bca", "gmp")  # narrow, dynamic, broad constrained areas; global market power


def conduct_threshold(table, day: date, item: str, area: str) -> tuple[float, float | None]:
    """(percent, $ amount or None) of a conduct threshold: `item` is energy, startup, snl, or, energy_to_mlp;
    `area` is nca, dca, bca, gmp, local, global or global_or (as in the `mitigation.conduct.*` keys)."""
    base = f"mitigation.conduct.{item}.{area}"
    dollars = table.value(f"{base}.dollars", day) if f"{base}.dollars" in table else None
    return float(table.value(f"{base}.pct", day)), (None if dollars is None else float(dollars))


def impact_threshold(table, day: date, item: str, area: str) -> tuple[float, float]:
    base = f"mitigation.impact.{item}.{area}"
    return float(table.value(f"{base}.pct", day)), float(table.value(f"{base}.dollars", day))


def conduct_test(*_, **__) -> bool:
    raise NotYet("the conduct and impact tests need reference levels (confidential: never available) and the "
                 "shared mitigation interface (F15); use the thresholds for what-if studies only")
