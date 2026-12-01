"""The references CAISO's `Market` writes in key fields (interface v2, `chatlmp_markets.model.refs`): every `series:` is
a family of `market.SERIES`, every `builder:` a rule here. `resolver()` declares them; `Resolver.unresolved(MARKET)`
then lists anything nothing supplies (empty: `tests/test_market.py`).

`series_values` gives a series its reader once a `backcast.provider.CaisoData` is at hand. Without one a series names
what would supply it and raises when read, so the catalogue can be checked with no data.
"""
from __future__ import annotations

from collections.abc import Callable
from datetime import date
from typing import Any

from chatlmp_markets.model.refs import Resolver, references

from ..tables import table
from . import reserves

SeriesReader = Callable[..., Any]


def _no_data(name: str) -> SeriesReader:
    def read(day: date, **kw):
        raise LookupError(f"series {name!r} on {day}: no CAISO archive is attached (give a CaisoData)")
    return read


def _builders() -> dict[str, Callable[..., Any]]:
    from ..market import MILEAGE_BUILDER

    return {f"{MILEAGE_BUILDER}.{p}": (lambda t, day, product=p, **kw: reserves.mileage_requirement(product, day))
            for p in ("reg_up", "reg_down")}


def series_names(market) -> list[str]:
    return sorted({u.ref.name for u in references(market) if u.ref.scheme == "series"})


def resolver(market=None, series_values: Callable[[str], SeriesReader] | None = None) -> Resolver:
    """A `Resolver` of CAISO's references over its parameter table. `series_values(name)` gives each series' reader."""
    if market is None:
        from ..market import MARKET as market
    make = series_values or _no_data
    return Resolver(table(), series={n: make(n) for n in series_names(market)}, builders=_builders())


__all__ = ["resolver", "series_names"]
