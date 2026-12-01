"""CAISO's parameter tables: where they are, loading them once, and reading them with a record of every key read.

The tables are the CSVs in the package's `params/` folder (`src/chatlmp_caiso/params`), which the wheel carries as
they are. Loading goes through the
shared reader (`chatlmp_markets.params.load`), so the CAISO tables obey the frozen CSV format and its invariant 1.

`Reader` is how the market definition (market.py) and the rule modules read values: every key it touches is recorded,
so a test can check that each key the definition reads exists in the tables (and nothing is read by a literal).
"""
from __future__ import annotations

import functools
from collections.abc import Iterable
from datetime import date
from pathlib import Path
from typing import Any

from chatlmp_markets.params import MissingParam, ParamTable, load

MARKET_ID = "caiso"
_HERE = Path(__file__).resolve().parent


def params_dir() -> Path:
    """The folder of CAISO's parameter CSVs, inside the package (`chatlmp_caiso/params`)."""
    return _HERE / "params"


@functools.lru_cache(maxsize=1)
def table() -> ParamTable:
    """CAISO's parameter table, loaded once per process (`ParamError` lists every error)."""
    return load(params_dir(), market=MARKET_ID)


def missing() -> list[str]:
    """What is wrong with the tables, for `chatlmp doctor` (empty when they load)."""
    d = params_dir()
    if not d.is_dir() or not any(d.glob("*.csv")):
        return ["params/*.csv (the CAISO parameter tables)"]
    try:
        load(d, market=MARKET_ID)
    except Exception as e:  # a broken table shows in doctor instead of failing it
        return [f"params/*.csv do not load: {str(e).splitlines()[0]}"]
    return []


def split(value: Any, sep: str = ";") -> tuple[str, ...]:
    """A `list` value ("a;b;c") as a tuple; the cascade order ("a>b>c") with `sep=">"`."""
    return tuple(s.strip() for s in str(value).split(sep) if s.strip())


class Reader:
    """Reads one table and records every key it touches.

    With `day` unset, a value is the key's newest row (the definition as the tables hold it now); with `day`, the row
    in force on that operating day (a missing row raises `MissingParam`: lookups never fall back).
    """

    def __init__(self, t: ParamTable, day: date | None = None):
        self.t, self.day = t, day
        self.read: set[str] = set()

    def value(self, key: str, day: date | None = None) -> Any:
        self.read.add(key)
        d = day or self.day
        if d is None:
            return self.t.history(key)[-1].value
        return self.t.at(key, d).value

    def text(self, key: str, day: date | None = None) -> str:
        return str(self.value(key, day))

    def number(self, key: str, day: date | None = None) -> float:
        v = self.value(key, day)
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise TypeError(f"parameter {key!r} is {v!r}, not a number")
        return float(v)

    def items(self, key: str, sep: str = ";", day: date | None = None) -> tuple[str, ...]:
        return split(self.value(key, day), sep)

    def key(self, key: str) -> str:
        """`key` itself, checked to exist: for a field of the Market that holds a parameter key (Link.limit_ab,
        Requirement.quantity, WeightSet.members)."""
        if key not in self.t:
            raise MissingParam(self.t.market, key, None, False)
        self.read.add(key)
        return key

    def under(self, prefix: str) -> list[str]:
        """The keys under `prefix` (any date), sorted; each is recorded."""
        ks = sorted(k for k in self.t.keys() if k.startswith(prefix))
        self.read.update(ks)
        return ks

    def suffixes(self, prefix: str) -> list[str]:
        """The last part of each key under `prefix` ("weim.member." gives the BAA ids)."""
        return [k[len(prefix):] for k in self.under(prefix)]

    def first_day(self, key: str) -> date:
        self.read.add(key)
        return self.t.history(key)[0].effective_from

    def on(self, keys: Iterable[str], day: date) -> list[str]:
        """The keys among `keys` with a truthy value on `day` (a missing row counts as false)."""
        out = []
        for k in keys:
            self.read.add(k)
            try:
                if self.t.at(k, day).value:
                    out.append(k)
            except MissingParam:
                pass
        return out
