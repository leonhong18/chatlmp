"""Pricing VOLL and the price circuit breakers (Tariff Schedule 28 as amended by ER25-579, effective 2025-09-30;
BPM-002 r26 sections 5.2.1-5.2.2.1).

Pricing VOLL caps every LMP and MCP and is the administrative price in EEA-3. In a long EEA-3 load-shed event the
circuit breakers lower it: real time drops to `voll.circuit_breaker.rt_pricing_voll` after
`voll.circuit_breaker.rt_trigger_hours` of load shedding; a shortage still in force at the DA close sets
`voll.circuit_breaker.da_close_pricing_voll` for the next operating day; each further DA close in the same
emergency sets `voll.circuit_breaker.extended_pricing_voll`. Before 2025-09-30 there were no circuit breakers.

Implemented: `pricing_voll(day, state)`, the cap in force given the emergency's state, which the caller supplies;
`rules/runs.graph` and `chain` (`state=`) cap every MCP at it (`runs.mcp_caps`).
The shared engine must provide (not here): the run framework's cap and regime switch per interval, and a
record of EEA-3 events (no public MISO series is in the tables; an agent supplies the state, or the rung flags the
interval). The exact reset rule after an emergency ends is not in the tables: `pricing_voll` refuses a state it
cannot place.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from ..tables import Unresolved, starts, value

KEYS = ("voll.pricing", "voll.circuit_breaker.rt_pricing_voll", "voll.circuit_breaker.rt_trigger_hours",
        "voll.circuit_breaker.da_close_pricing_voll", "voll.circuit_breaker.extended_pricing_voll")


@dataclass(frozen=True)
class EmergencyState:
    """Where an EEA-3 load-shed emergency stands at the interval being priced.

    `rt_shed_hours`: hours of real-time EEA-3 load shedding so far in the event. `da_closes_in_shortage`: how many
    DA closes (10:30 EPT) the shortage has persisted through before this operating day."""

    rt_shed_hours: float = 0.0
    da_closes_in_shortage: int = 0

    def __post_init__(self):
        if self.rt_shed_hours < 0 or self.da_closes_in_shortage < 0:
            raise ValueError("EmergencyState counts cannot be negative")


NONE = EmergencyState()


def has_circuit_breakers(day: date) -> bool:
    return day >= starts("voll.circuit_breaker.rt_pricing_voll")[0]


def pricing_voll(day: date, state: EmergencyState = NONE, process: str = "rt") -> float:
    """The Pricing VOLL in force on `day` for `process` ("da" or "rt") given the emergency `state`."""
    if process not in ("da", "rt"):
        raise ValueError(f"process must be 'da' or 'rt', not {process!r}")
    base = value("voll.pricing", day)
    if state == NONE:
        return float(base)
    if not has_circuit_breakers(day):
        raise Unresolved(f"no circuit breakers before {starts('voll.circuit_breaker.rt_pricing_voll')[0]}: an "
                         f"emergency state on {day} has no rule in the tables")
    if state.da_closes_in_shortage >= 2:
        return float(value("voll.circuit_breaker.extended_pricing_voll", day))
    if state.da_closes_in_shortage == 1:
        return float(value("voll.circuit_breaker.da_close_pricing_voll", day))
    if process == "rt" and state.rt_shed_hours >= value("voll.circuit_breaker.rt_trigger_hours", day):
        return float(value("voll.circuit_breaker.rt_pricing_voll", day))
    return float(base)
