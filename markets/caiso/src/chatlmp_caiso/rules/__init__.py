"""CAISO's rule modules (what CAISO adds to the shared engine). Each module's docstring names its source
sections and what the shared engine (chatlmp-markets) must provide. Functions that the frozen interfaces
already support are implemented, reading every value from the parameter tables by key; the rest raise
`NeedsEngine`, naming the shared feature they wait for.

| Module | CAISO specific |
|---|---|
| `interchange` | per-BAA balance with TSR-pair links; WEIM and EDAM footprint by date |
| `ghg` | GHG regulation areas and the allocation constraint |
| `imbalance` | imbalance reserves (IR) and reliability capacity (RC) with deployment-scenario rows |
| `reserves` | AS by region with cascading; percent-of-cap scarcity curves; flexible ramp |
| `penalties` | scheduling and pricing runs; the soft/hard regime |
| `mitigation` | DCPA and default energy bids |
| `aggregates` | in-optimization aggregates with the effectiveness threshold |
| `rt_chain` | HASP → STUC → FMM → RTD |
| `settlement` | settlement intervals, the hourly real-time LAP price, virtual-bid legs |
| `components` | the four-component price identity (E0) and loss factors |
| `caps`, `fast_start` | template modules: bid caps and floors; fast-start pricing (none in CAISO) |
"""
from __future__ import annotations

from datetime import date

from ..tables import Reader, table


class NeedsEngine(NotImplementedError):
    """A CAISO rule that needs a shared-engine feature not yet built, named by its id (F1 to F22, params/KEYS.md)."""

    def __init__(self, rule: str, feature: str, what: str):
        self.rule, self.feature = rule, feature
        super().__init__(f"{rule}: needs {feature} in chatlmp-markets ({what})")


def reader(day: date | None = None) -> Reader:
    """A Reader over CAISO's table, at `day` (None: each key's newest row)."""
    return Reader(table(), day)
