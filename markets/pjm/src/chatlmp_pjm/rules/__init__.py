"""PJM's rule modules: what PJM adds to the shared method, one module per rule.

Each module states its source section and what the shared engine (chatlmp-markets) must provide for it, reads every
number from the parameter tables by key (its `READS`), and implements what the shared interface version 2 supports.
What needs an engine feature that does not exist yet is a clearly named stub that raises `NotImplementedError`
naming the missing feature.

| Module | PJM rule | State |
|---|---|---|
| `caps` | offer caps, verified-cost price-setting limit, demand and virtual limits | implemented |
| `reserves` | requirement builders, two-step curve, cascading clearing prices with caps | implemented |
| `subzones` | reserve sub-zone membership from the posted bus lists | `Resolver.members`; waits for the list's adapter |
| `penalties` | DA dispatch/pricing penalty pair, RT and M2M factors, revised-factor formula | implemented |
| `stability` | stability limits as generator caps outside the LMP | dual published; the unit-cap row waits for the shared engine |
| `fast_start` | eligibility and composite offers | implemented |
| `tps` | three-pivotal-supplier test and schedule choice (what-if only) | core test implemented; supply stub; not wired: no run calls it, what-if or replay |
| `virtuals` | INC/DEC limits and up-to-congestion spread clearing | implemented |
| `settlement` | intervals, the LPC price interval, loss surplus, loss de-ration | implemented |
| `interchange` | CTS common clearing and the net interchange cap | implemented |
"""
from __future__ import annotations

from datetime import date
from typing import Any

from ..tables import as_reads

MODULES = ("caps", "reserves", "subzones", "penalties", "stability", "fast_start", "tps", "virtuals", "settlement",
           "interchange")


def get(t, key: str, day: date) -> Any:
    """One parameter value (t: a ParamTable, a Reads, or None for the package's tables)."""
    return as_reads(t).value(key, day)


class NeedsEngine(NotImplementedError):
    """A PJM rule that needs a shared-engine feature chatlmp-markets does not provide yet."""

    def __init__(self, rule: str, feature: str):
        super().__init__(f"{rule}: needs {feature} from chatlmp-markets, which interface version 2 does not provide "
                         "yet")
