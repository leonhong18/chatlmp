"""How a money figure is written: from the currency of the market it belongs to (`Market.currency`), so two markets side
by side never read as one unit. Labels only: no figure is ever converted.

    money("USD", 12.5)            # "$12.50"
    money("CAD", -12.5)           # "-C$12.50"
    money("EUR", 0.01, ".4f")     # "EUR 0.0100"
    per_mwh("CAD")                # "C$/MWh"
"""
from __future__ import annotations

import math

SYMBOLS = {"USD": "$", "CAD": "C$"}


def symbol(currency: str) -> str:
    """What stands before an amount: the currency's sign, or its code and a space when it has none here."""
    return SYMBOLS.get(currency, f"{currency} ")


def money(currency: str, value: float, spec: str = ".2f") -> str:
    """`value` as an amount in `currency`; `spec` is a format spec for the magnitude."""
    return f"{'-' if value < 0 else ''}{symbol(currency)}{abs(value):{spec}}"


def per_mwh(currency: str) -> str:
    """The unit of a price: `$/MWh`, `C$/MWh`, `EUR/MWh`."""
    return f"{symbol(currency).strip()}/MWh"


def places(tolerance: float | None, least: int = 4, most: int = 10) -> int:
    """The decimals that show `tolerance` (a bar, a tolerance) to two significant digits, and never fewer than `least`:
    4 for a cent-scale tolerance, 6 for CAISO's $0.00002, so a bar or a residual beside it never prints as 0."""
    if tolerance is None or not math.isfinite(tolerance) or tolerance <= 0:
        return least
    return max(least, min(most, math.ceil(-math.log10(tolerance)) + 1))


__all__ = ["SYMBOLS", "money", "per_mwh", "symbol"]
