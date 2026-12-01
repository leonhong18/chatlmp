"""NYISO's parameter tables (`params/*.csv`, dated and versioned) loaded through the shared reader, `chatlmp_markets.params`.

    from chatlmp_nyiso.tables import table
    t = table()                                   # one ParamTable, loaded once
    t.value("reserves.east.t10.mw", date(2026, 11, 7))

The CSVs live inside the package (`src/chatlmp_nyiso/params/`), so a checkout and an installed wheel read the same
folder (`params_dir()`).

`Reads` wraps a table and records every key read through it: the market builder uses it, so the tests can show that
every key the definition reads exists, and `market.build_with_reads()` reports them.
"""
from __future__ import annotations

import functools
from datetime import date
from pathlib import Path
from typing import Any

from chatlmp_markets.params import MissingParam, ParamTable, load, validate

MARKET_ID = "nyiso"

_HERE = Path(__file__).resolve().parent


def params_dir() -> Path:
    """The folder holding the parameter CSVs: the package's own `params/`."""
    return _HERE / "params"


@functools.cache
def table() -> ParamTable:
    """The NYISO parameter table, loaded once (ParamError lists every error)."""
    return load(params_dir(), market=MARKET_ID)


def problems() -> list[str]:
    """Errors in the parameter tables, one line each (empty when they load); for the doctor input."""
    d = params_dir()
    if not d.is_dir() or not any(d.glob("*.csv")):
        return [f"{d.name}/*.csv (no parameter tables found)"]
    return [str(i) for i in validate(d, market=MARKET_ID) if i.level == "error"]


def latest_day(t: ParamTable) -> date:
    """The latest `effective_from` in the table: the day on which the tables describe the market most completely, and
    the default day the market definition reads its structural values at."""
    return max(p.effective_from for p in t)


class Reads:
    """A table, the day structural values are read at (`as_of`), and the operating day the market is defined for
    (`day`, default `as_of`), recording every key read (`keys`)."""

    def __init__(self, t: ParamTable, as_of: date, day: date | None = None):
        self.table = t
        self.as_of = as_of
        self.day = day or as_of
        self.keys: set[str] = set()

    def v(self, key: str, day: date | None = None) -> Any:
        """The value of `key` on `day` (default: `as_of`)."""
        self.keys.add(key)
        return self.table.value(key, day or self.as_of)

    def has(self, key: str) -> bool:
        return key in self.table

    def has_row(self, key: str, day: date | None = None) -> bool:
        """Whether `key` has a row on `day` (default: the market's day)."""
        self.keys.add(key)
        try:
            self.table.at(key, day or self.day)
        except MissingParam:
            return False
        return True

    def first_day(self, key: str) -> date:
        self.keys.add(key)
        return self.table.history(key)[0].effective_from

    def last_day(self, key: str) -> date | None:
        """The last day `key` has a value (None while it is still in force)."""
        self.keys.add(key)
        return self.table.history(key)[-1].effective_to

    def note(self, key: str) -> None:
        """Record a key the definition names without reading its value (a field that holds the key itself)."""
        self.keys.add(key)
