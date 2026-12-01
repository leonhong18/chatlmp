"""IESO's data adapters: one per report family, each parsing IESO's exact file format into typed records with
canonical UTC interval ends (`chatlmp_markets.timeline`, base EST).

| Module | Adapters | Reports |
|---|---|---|
| `files` | `parse_name`, `read_csv`, `read_xml`, `hour_end`, `interval_end` | every report: names, headers, the time base |
| `prices` | `energy_lmp`, `reserve_lmp`, `intertie_lmp`, `zonal_price` | DA and RT energy and reserve LMPs, DA intertie LMPs, DA Ontario Zonal Price |
| `constraints` | `security_constraints`, `shadow_prices` | DA binding constraints, DA and RT shadow prices |
| `system` | `totals`, `virtual_transactions`, `generator_output`, `intertie_limits`, `interface_limits`, `global_adjustment` | DA totals, DA virtual transactions, generator output and capability, DA intertie limits, transmission limits, the Global Adjustment |

Which report each adapter reads is `chatlmp_ieso.reports.SPECS` (`adapter`); `ADAPTERS` maps report names to
adapters and `parse(path)` picks one by file name. Reports accepted without an adapter are listed by `unparsed()`: no
format is claimed for them, so `ieso import` checks their name and shape only.

Every adapter is strict by default: anything wrong (a missing hour, a repeated row, a missing reference row, a
column missing) raises `files.ParseError` naming the file and the place. `strict=False` returns what could be read
with `Parsed.issues` listing the rest. A file that is malformed beyond that (truncated XML, a row cut short, a
missing title line) always raises.
"""
from __future__ import annotations

import importlib
from collections.abc import Callable
from pathlib import Path

from .. import reports as RS
from .files import FileName, Header, ParseError, hour_end, interval_end, parse_name
from .result import Parsed


def _resolve(ref: str) -> Callable[..., Parsed]:
    mod, _, fn = ref.partition(".")
    return getattr(importlib.import_module(f"{__name__}.{mod}"), fn)


ADAPTERS: dict[str, Callable[..., Parsed]] = {s.report: _resolve(s.adapter) for s in RS.SPECS if s.adapter}
PRODUCT_ADAPTERS: dict[str, Callable[..., Parsed]] = {s.key: _resolve(s.adapter) for s in RS.SPECS if s.adapter}


def adapter_for(name: str) -> Callable[..., Parsed]:
    """The adapter of an IESO report file name. Raises `ParseError` for a report with no adapter."""
    fn = parse_name(Path(name).name)
    try:
        return ADAPTERS[fn.report]
    except KeyError:
        raise ParseError(f"{fn.name}: no adapter for report {fn.report!r} (accepted by name and shape only)") from None


def parse(path: Path | str, strict: bool = True) -> Parsed:
    """Parse any IESO report file that has an adapter, chosen by its file name."""
    return adapter_for(Path(path).name)(path, strict=strict)


def unparsed() -> list[str]:
    """The reports accepted without an adapter (no format is claimed for them)."""
    return [s.key for s in RS.SPECS if not s.adapter]


__all__ = ["ADAPTERS", "PRODUCT_ADAPTERS", "FileName", "Header", "ParseError", "Parsed", "adapter_for", "hour_end",
           "interval_end", "parse", "parse_name", "unparsed"]
