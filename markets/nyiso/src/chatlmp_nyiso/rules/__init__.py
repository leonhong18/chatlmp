"""NYISO's rule modules: what NYISO adds to the shared market model, one rule per module.

Each module states its source section and what the shared engine (chatlmp-markets) must provide. What the frozen
interfaces (interface version 2) support is implemented; the rest are named stubs that raise `EngineNeeded`, so a
caller learns which engine package to wait for instead of getting a silent approximation.

| Module | What | State |
|---|---|---|
| `components` | price components, the posted-sign adapter, the E0 `PriceSchema` per source | implemented |
| `losses` | delivery factors from published components (exogenous losses) | implemented; computed losses stub |
| `reserves_nested` | the five nested reserve regions, the cascade, requirement quantities | implemented; clearing stub |
| `reserve_curves` | the dated operating-reserve demand curves (2019, 2021 and 2026 shapes) | implemented |
| `regulation` | the symmetric regulation product, its requirement and demand curve, the movement multiplier | implemented |
| `tsc_graduated` | the transmission shortage cost: six-step, Identified Facility, zero-margin, legacy, as dated keys | implemented |
| `fast_start_pricing` | fast-start eligibility, the dates, and the passes' 0-to-UOL transform | implemented; composite cost adjustment stub |
| `mitigation` | automated mitigation (day-ahead Pass 1, RT-AMP) and its thresholds | thresholds and as-bid hook implemented; AMP stub |
| `dam_passes` | the day-ahead pass graph (Passes 1, 2, 4, 5, 6) on `clearing.PassGraph` | implemented |
| `proxy_external` | proxy buses, external areas (no balance row), proxy limit rows, non-competitive pricing, CTS | implemented; DNI rows stub until sourced |
| `rtc_rtd` | RTC / RTD / RTD-CAM clocks, horizons and carry-over | implemented; multi-interval replay stub |

**Builders.** A `Market` field that the frozen interface leaves to the market package holds `builder:nyiso.<...>`
(`Requirement.curve`, `Requirement.quantity` when it combines keys, interface v2's `model.refs`); `Run.penalties` and
`Pass.mitigation` name a table or hook of the same ids. `BUILDERS` maps each id to the module function that resolves
it and to the parameter keys it reads, so the tests can check every id the market names and every key behind it.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field


class EngineNeeded(NotImplementedError):
    """A NYISO rule that needs a feature not built yet (named in the message), from the shared market engine unless
    `package` names another source."""

    def __init__(self, rule: str, feature: str, package: str = "the shared market engine (chatlmp-markets)"):
        super().__init__(f"{rule}: needs {feature} from {package}, which is not built yet")
        self.rule, self.feature, self.package = rule, feature, package


@dataclass(frozen=True)
class Builder:
    """A builder id the market names: the function that resolves it, the keys it reads (exact keys; one ending in `*`
    stands for every key with that prefix), and whether it is implemented or a stub."""

    id: str
    fn: Callable
    reads: tuple[str, ...]
    implemented: bool = True
    doc: str = ""
    optional: tuple[str, ...] = field(default=())  # keys read only when present (dated shapes)


def builders() -> dict[str, Builder]:
    """Every builder id of every rule module."""
    from . import (dam_passes, fast_start_pricing, mitigation, proxy_external, regulation, reserve_curves,
                   reserves_nested, rtc_rtd, tsc_graduated)

    out: dict[str, Builder] = {}
    for mod in (reserve_curves, regulation, reserves_nested, tsc_graduated, dam_passes, fast_start_pricing, mitigation,
                proxy_external, rtc_rtd):
        for b in mod.BUILDERS:
            if b.id in out:
                raise ValueError(f"builder id {b.id!r} is defined twice")
            out[b.id] = b
    return out


def expand(reads: Iterable[str], keys: Iterable[str]) -> set[str]:
    """`reads` with every `prefix*` replaced by the table keys that start with `prefix`."""
    keys = list(keys)
    out: set[str] = set()
    for r in reads:
        if r.endswith("*"):
            out |= {k for k in keys if k.startswith(r[:-1])}
        else:
            out.add(r)
    return out
