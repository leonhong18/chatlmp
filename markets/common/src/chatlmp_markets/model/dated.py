"""One market definition for every day (interface version 2).

In version 1 a few record fields held numbers where the market's rule changes by date (`PenaltyClass.bands`,
`Product.response_min` and `duration_h`), so every market package built its `Market` per day and served the newest.
Version 2 adds a parameter key beside each such number; one `Market` then names the keys, and `resolve` fills the
numbers in force on a day:

    m = market_package.MARKET                      # names penalty and product keys
    day_m = resolve(m, table, date(2023, 5, 1))    # the same market with that day's bands and response times

`Market.currency_key` is the same idea for the market's currency: `resolve` fills `Market.currency` from it, and
`currency_on` reads it alone. `dated_keys(market)` lists every key those fields name (for a market package's "every key exists" test);
`active_areas` reads `Area.active` (CAISO's WEIM and EDAM members by day); `clock_on` reads `Market.clock`.
A market whose structure changes by date (SPP's second area from 2026-04-01) still builds per day, and serves the
registry `MARKET_ON(day)` beside `MARKET` (`registry.on`).
"""
from __future__ import annotations

import dataclasses
import math
from datetime import date
from typing import TYPE_CHECKING, Any

from ._frozen import ModelError

if TYPE_CHECKING:
    from .records import Market


def _num(table, key: str, day: date, owner: str) -> float:
    v = table.value(key, day)
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise ModelError(f"{owner}: key {key!r} on {day} is {v!r}, not a number")
    if not math.isfinite(float(v)):
        raise ModelError(f"{owner}: key {key!r} on {day} is {v!r}, not a finite number")
    return float(v)


def resolve(market: "Market", table, day: date) -> "Market":
    """`market` with every keyed number filled as in force on `day`: `PenaltyClass.bands` from `band_keys`,
    `Product.response_min` from `response_key`, `duration_h` from `duration_key` and `durations` from
    `duration_keys` (keys in minutes, durations in hours), and `Market.currency` from `currency_key`. Records without
    keys are kept as they are. A key with no row on `day` raises `MissingParam`."""
    M = market.id
    classes = []
    for c in market.penalty_classes:
        if c.band_keys:
            bands = tuple((start, _num(table, k, day, f"market {M!r}: penalty class {c.id!r}"))
                          for start, k in c.band_keys)
            c = dataclasses.replace(c, bands=bands)
        classes.append(c)
    products = []
    for p in market.products:
        kw: dict[str, Any] = {}
        owner = f"market {M!r}: product {p.id!r}"
        if p.response_key:
            kw["response_min"] = _num(table, p.response_key, day, owner)
        if p.duration_key:
            kw["duration_h"] = _num(table, p.duration_key, day, owner) / 60.0
        if p.duration_keys:
            d = dict(p.durations)
            d.update({proc: _num(table, k, day, owner) / 60.0 for proc, k in p.duration_keys.items()})
            kw["durations"] = d
        products.append(dataclasses.replace(p, **kw) if kw else p)
    return dataclasses.replace(market, penalty_classes=tuple(classes), products=tuple(products),
                               currency=currency_on(market, table, day))


def currency_on(market: "Market", table, day: date) -> str:
    """The ISO 4217 code of `market`'s prices on `day`: its `currency_key`'s row in force that day, else `Market.currency`
    (`table` may be None then). A key with no row on `day` raises `MissingParam`."""
    if market.currency_key is None:
        return market.currency
    from .validate import check_currency

    return check_currency(table.value(market.currency_key, day), f"market {market.id!r}: {market.currency_key} on {day}")


def dated_keys(market: "Market") -> frozenset[str]:
    """Every parameter key the dated fields name (`band_keys`, product keys, `Area.active`, `Market.clock`,
    `Market.currency_key`)."""
    keys: set[str] = {market.currency_key} if market.currency_key else set()
    for c in market.penalty_classes:
        keys |= {k for _, k in c.band_keys}
    for p in market.products:
        keys |= {k for k in (p.response_key, p.duration_key) if k}
        keys |= set(p.duration_keys.values())
    keys |= {a.active for a in market.areas if a.active}
    for c in market.clock:
        keys |= {k for k in (c.interval, c.cadence) if k} | set(c.deadlines.values())
    return frozenset(keys)


def active_areas(market: "Market", table, day: date, process: str | None = None) -> tuple[str, ...]:
    """The ids of the areas in the market on `day` (and in `process`, when given), in market order. An area without
    `active` is always in. Its key's value is true or false, or a list of the processes it clears in; a day with no
    row means the area is out (membership starts and ends by date). A key the table does not hold at all is an
    error, so a typo never drops an area silently."""
    from ..params.table import MissingParam

    out = []
    for a in market.areas:
        if a.active is None:
            out.append(a.id)
            continue
        if a.active not in table:
            raise ModelError(f"market {market.id!r}: area {a.id!r} is active by key {a.active!r}, which the table "
                             "does not hold")
        try:
            v = table.value(a.active, day)
        except MissingParam:
            continue
        if isinstance(v, bool):
            on = v
        elif isinstance(v, (list, tuple)):
            on = bool(v) if process is None else process in v
        elif isinstance(v, str):
            names = [x.strip() for x in v.replace("|", ";").split(";") if x.strip()]
            on = bool(names) if process is None else process in names
        else:
            raise ModelError(f"market {market.id!r}: area {a.id!r}'s key {a.active!r} on {day} is {v!r}; expected "
                             "true, false or a list of processes")
        if on:
            out.append(a.id)
    return tuple(out)


def clock_on(market: "Market", table, day: date) -> dict[str, dict[str, Any]]:
    """{process: {"interval_min", "cadence_min", "deadlines"}} from `Market.clock` on `day`."""
    out: dict[str, dict[str, Any]] = {}
    for c in market.clock:
        out[c.process] = {
            "interval_min": _num(table, c.interval, day, f"market {market.id!r}: clock {c.process!r}"),
            "cadence_min": (_num(table, c.cadence, day, f"market {market.id!r}: clock {c.process!r}")
                            if c.cadence else None),
            "deadlines": {n: table.value(k, day) for n, k in c.deadlines.items()},
        }
    return out


__all__ = ["active_areas", "clock_on", "dated_keys", "resolve"]
