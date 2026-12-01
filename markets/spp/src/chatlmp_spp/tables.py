"""SPP's parameter tables (`params/*.csv`), read through the shared reader (`chatlmp_markets.params`).

Everything the `Market` definition and the rule modules take from SPP's documents comes from here, by key:

    from chatlmp_spp import tables
    r = tables.Reader(date(2026, 11, 7))
    r.value("penalty.vrl.global_power_balance")      # 50000
    r.items("area.ids")                              # ("SWPP", "SWPW")
    r.pairs("area.interconnections")                 # (("SWPP", "east"), ("SWPW", "west"))
    r.read                                           # every key read so far (tests check each is in the tables)

A `Reader` is bound to one operating day. A key with no row on that day raises `MissingParam` naming the key and the
day: a missing earlier row means "unknown", never "same as later" (AGENTS.md, "Parameter conventions"), so nothing is
backdated here either.
"""
from __future__ import annotations

from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Any

from chatlmp_markets.params import MissingParam, ParamTable, load

MARKET_ID = "spp"
PARAMS = Path(__file__).resolve().parent / "params"
KEYS_MD = PARAMS / "KEYS.md"


@lru_cache(maxsize=1)
def table() -> ParamTable:
    """Every SPP parameter, validated (a `ParamError` lists every problem)."""
    return load(PARAMS, market=MARKET_ID)


def _split(value: Any, sep: str = ";") -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, tuple):
        return tuple(str(v) for v in value)
    return tuple(p.strip() for p in str(value).split(sep) if p.strip())


class Reader:
    """Typed reads of the tables on one operating day, recording each key read."""

    def __init__(self, day: date, source: ParamTable | None = None):
        self.day = day
        self.table = source if source is not None else table()
        self.read: set[str] = set()

    def param(self, key: str):
        self.read.add(key)
        return self.table.at(key, self.day)

    def value(self, key: str) -> Any:
        return self.param(key).value

    def has(self, key: str) -> bool:
        """Whether `key` has a row on this day. An optional key (one the tables may not define at all, such as a
        posted tie limit) is recorded as read only when the tables define it."""
        if key not in self.table:
            return False
        self.read.add(key)
        try:
            self.table.at(key, self.day)
        except MissingParam:
            return False
        return True

    def number(self, key: str) -> float:
        v = self.value(key)
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise TypeError(f"spp parameter {key!r} on {self.day}: {v!r} is not a number")
        return v

    def flag(self, key: str) -> bool:
        v = self.value(key)
        if not isinstance(v, bool):
            raise TypeError(f"spp parameter {key!r} on {self.day}: {v!r} is not true or false")
        return v

    def text(self, key: str) -> str:
        return str(self.value(key))

    def items(self, key: str) -> tuple[str, ...]:
        """A semicolon list, as text items."""
        return _split(self.value(key))

    def numbers(self, key: str) -> tuple[float, ...]:
        """A semicolon list of numbers; fractions such as `1/6` are allowed."""
        out = []
        for item in self.items(key):
            if "/" in item:
                num, den = item.split("/", 1)
                out.append(float(num) / float(den))
            else:
                out.append(float(item))
        return tuple(out)

    def pairs(self, key: str) -> tuple[tuple[str, str], ...]:
        """A semicolon list of `name:value` pairs."""
        out = []
        for item in self.items(key):
            name, sep, val = item.partition(":")
            if not sep:
                raise ValueError(f"spp parameter {key!r} on {self.day}: {item!r} is not name:value")
            out.append((name.strip(), val.strip()))
        return tuple(out)


__all__ = ["KEYS_MD", "MARKET_ID", "MissingParam", "PARAMS", "Reader", "table"]
