"""The market registry: every `Market` the loaded plug-ins define, with no new core hook.

A market package is a core plug-in that requires `markets` and whose plug-in module has a `MARKET` attribute: a
`chatlmp_markets.Market`, or a function of no arguments that returns one (called once, on the registry's first use,
so the module stays cheap to import). The registry walks `chatlmp.plugins.loaded()` in load order and collects them:

    # chatlmp_pjm/plugin.py
    PLUGIN = Plugin(name="pjm", requires=("markets",), ...)
    def MARKET():
        from .market import MARKET
        return MARKET

    from chatlmp_markets import registry
    registry.markets()        # {"pjm": Market(...), ...}, in plug-in load order
    registry.get("pjm")

A market's id must equal its plug-in's name (ops take `--market <id>`). A plug-in that requires `markets` without a
`MARKET` is not a market (a package that adds only cases, say) and is left out. Because the registry reads the core's
plug-ins, `CHATLMP_PLUGINS=` (empty) leaves it empty, and `CHATLMP_PLUGINS=` with a list loads exactly those markets.

**Markets by day (interface version 2).** A market whose structure changes by date (SPP's second area, PJM before its
dispatch and pricing split) may also define `MARKET_ON`, a function of one operating day returning that day's
`Market`. `on(id, day)` calls it (once per day, cached) and checks the result as `MARKET` is checked; a market
without `MARKET_ON` is the same on every day, so `on` returns its `MARKET`.

    def MARKET_ON(day):
        from .market import build
        return build(day)
"""
from __future__ import annotations

import importlib
import threading
from datetime import date

from chatlmp import plugins

from .model import Market

NAME = "markets"  # this package's plug-in name; market packages put it in `requires`
ATTR = "MARKET"
ATTR_ON = "MARKET_ON"  # v2: optional, a function (day) -> Market


class MarketRegistryError(plugins.PluginError):
    """A market plug-in whose MARKET is missing its mark: wrong type, wrong id, or a second owner of one id."""


class NotDefinedOn(MarketRegistryError):
    """What a `MARKET_ON(day)` raises for a day its definition does not describe (a date before the market design it
    models): a refusal, not a fault. `since` is the first day it describes (None: not stated), `until` the last.
    `on` passes it through unchanged, and the `markets.*` ops answer `unavailable`, naming those days.

        raise NotDefinedOn(f"{day} is before the renewed market", since=date(2025, 5, 1))"""

    def __init__(self, message: str, *, since: date | None = None, until: date | None = None):
        super().__init__(message)
        self.since = since
        self.until = until


_LOCK = threading.RLock()
_CACHE: tuple[list, dict[str, Market], dict[str, str]] | None = None  # keyed by the loaded list itself
_ON: dict = {}  # (market id, day) -> (the loaded list it was built under, Market); cleared with the cache


def _collect() -> tuple[dict[str, Market], dict[str, str]]:
    global _CACHE
    loaded = plugins.loaded()
    hit = _CACHE
    if hit is not None and hit[0] is loaded:
        return hit[1], hit[2]
    with _LOCK:
        hit = _CACHE
        if hit is not None and hit[0] is loaded:
            return hit[1], hit[2]
        found: dict[str, Market] = {}
        owner: dict[str, str] = {}
        for p in loaded:
            if NAME not in p.requires:
                continue
            mod = importlib.import_module(p.module)
            value = getattr(mod, ATTR, None)
            if value is None:
                continue
            if callable(value) and not isinstance(value, Market):
                try:
                    value = value()
                except plugins.PluginError:
                    raise
                except Exception as e:
                    raise MarketRegistryError(f"plug-in {p.name!r} ({p.module}): its {ATTR}() failed: "
                                              f"{type(e).__name__}: {e}") from e
            if not isinstance(value, Market):
                raise MarketRegistryError(f"plug-in {p.name!r} ({p.module}): {ATTR} is a {type(value).__name__}, "
                                          "not a chatlmp_markets.Market")
            if value.id != p.name:
                raise MarketRegistryError(f"plug-in {p.name!r} ({p.module}): its market's id is {value.id!r}; a "
                                          "market's id is its plug-in's name")
            if value.id in found:
                raise MarketRegistryError(f"market {value.id!r} is defined by both plug-in {owner[value.id]!r} and "
                                          f"plug-in {p.name!r}")
            found[value.id] = value
            owner[value.id] = p.name
        _CACHE = (loaded, found, owner)
        return found, owner


def markets() -> dict[str, Market]:
    """{market id: Market} of every loaded market plug-in, in plug-in load order."""
    return dict(_collect()[0])


def ids() -> list[str]:
    return list(_collect()[0])


def get(market_id: str) -> Market:
    """One market by id; a KeyError names the markets there are."""
    found = _collect()[0]
    try:
        return found[market_id]
    except KeyError:
        raise KeyError(f"no market {market_id!r} is loaded; loaded: {', '.join(found) or 'none'} (install its "
                       f"package, or add its plug-in module to {plugins.ENV})") from None


def owners() -> dict[str, str]:
    """{market id: the plug-in that defines it}."""
    return dict(_collect()[1])


def dated(market_id: str) -> bool:
    """Whether a loaded market defines `MARKET_ON` (its structure changes by date)."""
    get(market_id)
    owner = _collect()[1][market_id]
    return callable(getattr(_module(owner), ATTR_ON, None))


def on(market_id: str, day: date) -> Market:
    """The market as defined on operating day `day`: its plug-in's `MARKET_ON(day)`, or its `MARKET` when it has
    none. A `MARKET_ON` that raises, returns something other than a `Market`, or a market of another id is a
    `MarketRegistryError`; a `NotDefinedOn` it raises (a day outside its definition) passes through as it is."""
    market = get(market_id)
    owner = _collect()[1][market_id]
    fn = getattr(_module(owner), ATTR_ON, None)
    if fn is None:
        return market
    if not callable(fn):
        raise MarketRegistryError(f"plug-in {owner!r}: its {ATTR_ON} is a {type(fn).__name__}, not a function of a day")
    loaded = plugins.loaded()
    key = (market_id, day)
    with _LOCK:
        hit = _ON.get(key)
        if hit is not None and hit[0] is loaded:
            return hit[1]
        try:
            value = fn(day)
        except plugins.PluginError:
            raise
        except Exception as e:
            raise MarketRegistryError(f"plug-in {owner!r}: its {ATTR_ON}({day}) failed: {type(e).__name__}: {e}") from e
        if not isinstance(value, Market):
            raise MarketRegistryError(f"plug-in {owner!r}: {ATTR_ON}({day}) is a {type(value).__name__}, not a "
                                      "chatlmp_markets.Market")
        if value.id != market_id:
            raise MarketRegistryError(f"plug-in {owner!r}: {ATTR_ON}({day}) has id {value.id!r}; a market's id is its "
                                      "plug-in's name")
        _ON[key] = (loaded, value)
        return value


def _module(plugin_name: str):
    for p in plugins.loaded():
        if p.name == plugin_name:
            return importlib.import_module(p.module)
    raise KeyError(plugin_name)


def reset() -> None:
    """Forget the collected markets (tests; `plugins.reset()` also invalidates them)."""
    global _CACHE
    with _LOCK:
        _CACHE = None
        _ON.clear()
