"""MISO's parameter tables (`params/*.csv`) as one `chatlmp_markets.params.ParamTable`.

Every number the `Market` definition and the rule modules use is read here, by key. Two ways to read:

- `at(key, day)`: the row in force on an operating day, for a dated rule. A day before a key's first row has no
  answer (`MissingParam`); never extrapolate.
- `latest(key)`: the key's most recent row, for registry snapshots (one-day rows such as `hub.trading.names`) and
  for structure that the tables record but that does not switch by date in the `Market` (a rule's name).

Every key read through this module is recorded in `READ`, so a test can prove that each one exists in the tables
(they would fail to read otherwise) and that the rule modules read only keys they declare.
"""
from __future__ import annotations

from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Any

from chatlmp_markets import Param
from chatlmp_markets.params import MissingParam, ParamTable, load

MARKET_ID = "miso"
PARAMS = Path(__file__).resolve().parent / "params"

READ: set[str] = set()  # every key read through at(), value() or latest(), in this process


class Unresolved(LookupError):
    """A rule needs a value the tables do not hold for that day (an `unconfirmed` value, an open item, or a day
    before the key's first row). Callers refuse with this message; they never substitute a default."""


@lru_cache(maxsize=1)
def table() -> ParamTable:
    """The tables, loaded and validated once (`ParamError` lists every error)."""
    return load(PARAMS, market=MARKET_ID)


def at(key: str, day: date, t: ParamTable | None = None) -> Param:
    READ.add(key)
    return (t or table()).at(key, day)


def value(key: str, day: date, t: ParamTable | None = None) -> Any:
    """The value in force on `day`; `Unresolved` when there is none or it is `unconfirmed`."""
    try:
        p = at(key, day, t)
    except MissingParam as e:
        raise Unresolved(str(e)) from None
    if p.value == "unconfirmed":
        raise Unresolved(f"miso parameter {key!r} is unconfirmed on {day}: {p.note}")
    return p.value


def latest(key: str, t: ParamTable | None = None) -> Param:
    """The key's most recent row (by effective_from)."""
    READ.add(key)
    return (t or table()).history(key)[-1]


def starts(key: str, t: ParamTable | None = None) -> tuple[date, ...]:
    """The days a key's value changes (each row's effective_from)."""
    READ.add(key)
    return tuple(p.effective_from for p in (t or table()).history(key))


def newest_rule_day(t: ParamTable | None = None) -> date:
    """The latest effective_from of any open-ended row: the day `MARKET` is built as of. Deterministic for a given
    set of tables."""
    return max(p.effective_from for p in (t or table()) if p.effective_to is None)


def pairs(text: str) -> tuple[tuple[float, float], ...]:
    """A curve string 'x:y;x:y;...' (the tables' curve convention) as number pairs, in the order written."""
    out = []
    for part in str(text).split(";"):
        x, y = part.split(":")
        out.append((float(x), float(y)))
    return tuple(out)
