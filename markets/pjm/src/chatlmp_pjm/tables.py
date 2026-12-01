"""PJM's parameter tables (`params/*.csv`, documented in `params/KEYS.md`), loaded with the shared loader.

    from chatlmp_pjm.tables import table
    t = table()                                  # chatlmp_markets.params.ParamTable, cached
    t.value("tcpf.da_pricing_run", date(2026, 11, 7))

Everything in this package that needs a number reads it here, by key, at a day. `Reads` wraps a table and records
every key read, so the tests can prove that the market definition and the rule modules read only keys the tables
hold, and never a `pending_*` key.
"""
from __future__ import annotations

from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Any

from chatlmp_markets.params import ParamTable, load

MARKET_ID = "pjm"
PARAMS_DIR = Path(__file__).resolve().parent / "params"


@lru_cache(maxsize=1)
def table() -> ParamTable:
    """The package's parameter table (raises `ParamError` listing every error)."""
    return load(PARAMS_DIR, market=MARKET_ID)


class Reads:
    """A read-only view of a `ParamTable` that records the keys read (`.keys_read`)."""

    def __init__(self, base: ParamTable | None = None):
        self.base = base if base is not None else table()
        self.keys_read: set[str] = set()
        self.backfilled: set[str] = set()

    def value(self, key: str, day: date) -> Any:
        self.keys_read.add(key)
        return self.base.value(key, day)

    def at(self, key: str, day: date):
        self.keys_read.add(key)
        return self.base.at(key, day)

    def covers(self, key: str, day: date) -> bool:
        """Whether a row of `key` is in force on `day`."""
        return any(p.covers(day) for p in self.base.history(key))

    def structure(self, key: str, day: date) -> Any:
        """A structural key on `day` (the list of hubs, a reference kind, the runs' rule keys): the row in force, or,
        before the key's first row, that first row. Many rows are dated by the document read, and a replay of an
        earlier day needs the market's structure on that day; `backfilled` records the keys read this way, so a
        caller can say so. Prices and quantities never use this: they are read by key on the day (`model.dated`), and
        a missing row refuses the day."""
        hist = self.base.history(key)
        first = hist[0].effective_from
        if day >= first:
            return self.value(key, day)
        self.backfilled.add(key)
        return self.value(key, first)

    def has(self, key: str) -> bool:
        return key in self.base

    def keys(self, prefix: str = "", suffix: str = "") -> list[str]:
        """The table's keys with that prefix and suffix (the structure of the table, not a value)."""
        return [k for k in self.base.keys() if k.startswith(prefix) and k.endswith(suffix)]

    def ref(self, key: str) -> str:
        """A key the definition stores (not resolves): it must exist in the table."""
        if key not in self.base:
            raise KeyError(f"market {MARKET_ID!r} has no parameter {key!r} (add a cited row to params/, or record "
                           "the gap in params/KEYS.md)")
        self.keys_read.add(key)
        return key


def as_reads(t: ParamTable | Reads | None) -> Reads:
    if isinstance(t, Reads):
        return t
    return Reads(t)


def text_list(value: Any) -> tuple[str, ...]:
    """A comma-separated text value ("primary,30min") or a JSON array, as a tuple of stripped items."""
    if isinstance(value, (list, tuple)):
        return tuple(str(v).strip() for v in value)
    return tuple(s.strip() for s in str(value).split(",") if s.strip())


__all__ = ["MARKET_ID", "PARAMS_DIR", "Reads", "as_reads", "table", "text_list"]
