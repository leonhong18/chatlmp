"""What a market package gives the generic `markets.*` ops and the Markets view (docs/interfaces.md).

A market's plug-in module may define `DATA` beside `MARKET`: a `MarketData`, or a function of no arguments that
returns one (called once, on first use, so the module stays cheap to import). Every member is optional. The default
says the market has none of that data, and an op that needs it refuses with that reason (exit 4, `unavailable`), so a
market package can ship its `Market` first and its data adapters later:

    # chatlmp_pjm/plugin.py
    PLUGIN = Plugin(name="pjm", requires=("markets",))
    def MARKET(): ...
    def DATA():
        from .data import PjmData            # a MarketData subclass
        return PjmData()

    from chatlmp_markets.data import data_for
    data_for("pjm").params_dir()

What each member gives, and which op reads it:

| Member | Gives | Read by |
|---|---|---|
| `params_dir()` | the folder of the market's parameter CSVs (`params.load`) | `markets.params`, aggregates for E0 |
| `archive()` | the folder of the market's files (the ones you download yourself), read here and never written | the `<id>_archive` doctor input, the default `synthetic_mark` |
| `terms(what, sources)` | the terms codes of the data a result read: `what` names it (`prices`, `constraints`, `nodes`, `params`, `mitigation_cases`, or `data` for everything the market reads), `sources` the price sources it came from when the op knows them (default: none) | every result's `provenance.terms`, `markets list`, `markets guide` |
| `price_days(price_source)` | the operating days with published prices, oldest first (`price_source`: of that price source) | every price op (the default day is the last) |
| `prices(day, source)` | one source's published rows on a day, in the source's own columns, `interval_end` canonical UTC | `markets.decompose`, `markets.losses`, `markets.sf`, `markets.backcast` E0/E1 |
| `constraints(day, price_source)` | binding constraints: `interval_end`, `constraint`, `shadow_price` (posted sign), optional `limit`, `penalty_class`, `penalty_priced`, `m2m` (true, 1 or Y on a market-to-market row), `sign_bearing` (false on a row with no canonical sign: E1 leaves it out, `markets.constraints` still shows it), `either_sign` (true on a row type that posts either sign: E1 keeps it in the fit and skips only its sign test) | `markets.constraints`, `markets.sf`, `markets.backcast` E1 |
| `aggregates(day)` | the aggregates E0 recomputes (`backcast.Aggregate`); default: from the parameter table's weight sets | `markets.decompose` |
| `nodes_dir()` | the node registry folder (`nodes.registry.load`) | `markets.nodes`, the losses map |
| `hour_model()`, `results_root()`, `store_layout()` | the back-cast `HourModel`, its `ResultStore` root and layout | `markets.backcast` E2/E3 |
| `scored(rung)` | `{metric: error column or (model, published) columns}` of the stored rows (`backcast.from_rows`) | `markets.backcast` E2/E3 |
| `mitigation_cases()` | `{case id: clearing.mitigation.WhatIfCase}`: forward what-ifs only, never a replayed day | `markets.mitigation` |
| `offer_disclosure()` | the offer-disclosure lag, whether offers are masked, a note | `markets.guide` |
| `vintage(what, day, price_source)` | a stamp of what `prices`, `constraints` or `aggregates` read that day (file sizes and times, a package id) | every op's `hash_extra` |
| `no_data_reason(what, day, source)` | the market's own words for why a member has nothing (a build floor, a data decision), or None for the shared wording | every refusal naming that member |
| `notes(op)` | short statements about this market for one generic op | that op's help, MCP description, `schema`, and its result's `market_notes` |
| `credit()` | the one line the market's data terms require on whatever shows its data (a copyright notice, a "Source: ..." credit), or None | every result on that market's top-level `credit`, which `--format table` prints whole |
| `next_steps(op)` | lines to add to that op's `next` for this market | that op's `--help` and `schema` |
| `synthetic_mark(what)` | why what an op reads is invented test data, or None when it is real (default: the `SYNTHETIC` file at the archive's root) | every op's `provenance.synthetic` and the `synthetic` field that leads its result |

**Several sources.** `price_days`, `constraints` and `vintage` take an optional `price_source`, read by that name (a
package's own `source` or `process` argument means something else). A subclass may leave it out and still loads; a market
that lists a second price source (`Rung.config["extra_sources"]`, or several `sources` with a
`default_source`) gives it, or the ops read that source's prices but refuse its binding constraints: another process's
constraints must not be scored against them.

**A list that is not complete.** A market whose published constraints do not name everything that binds sets
`constraints_complete: False` in its E0 rung (`backcast.E0Spec`), so an interval with no row is not read as unconstrained.

**Findings.** `prices` and `constraints` may return a `Read`, a frame with what the adapter noticed in its file; the ops
report those in `issues`.

**Terms codes.** A terms code is a short, stable string naming the terms the data was obtained under, so a result says
what may be done with it. A market whose data is the files you download yourself returns one code for them, whatever
`what` and `sources` ask (`def terms(self, what="data", sources=()): return ["pjm-user-files"]`); a package with several
sources under different terms answers per dataset and source. `terms("data")` is every code the market's data may carry.
Keep it cheap and free of I/O: every result and its run hash ask it. Interface v5, additive.

**Invented data.** Nothing in a file of invented prices looks invented, so a world built for tests or a benchmark says so:
it writes a file named `SYNTHETIC` at the archive's root (`SYNTHETIC_FILE`; real files never carry one), whose first line
is the reason. A provider with no archive overrides `synthetic_mark`. `what` names the data an op read (`prices`,
`constraints`, `nodes`, `archive`, ...): dated parameter tables (`TABLES`) are cited real documents even beside an
invented archive, so the default leaves them unmarked and a caveat never lands on a real parameter.

Synthetic, file-free providers are fine (tests use them). Returned frames are read, never written back.
"""
from __future__ import annotations

import datetime as dt
import importlib
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ATTR = "DATA"
SYNTHETIC_FILE = "SYNTHETIC"  # a file of this name at an archive's root: the archive is invented test data
TABLES = frozenset({"params", "terms"})  # what an op reads that an invented archive does not make invented


def archive_mark(root: Any, what: str = "data") -> str | None:
    """Why the archive at `root` is invented (the first line of its `SYNTHETIC_FILE`), or None when it carries no mark or
    `what` is one of the `TABLES`. A market's default `synthetic_mark`."""
    if root is None or what in TABLES:
        return None
    mark = Path(root) / SYNTHETIC_FILE
    try:
        if not mark.is_file():
            return None
        lines = mark.read_text(encoding="utf-8", errors="replace").strip().splitlines()
    except OSError:
        return None
    return (lines[0].strip()[:200] if lines else "") or f"a {SYNTHETIC_FILE} file sits at the archive's root"


@dataclass(frozen=True)
class Read:
    """A frame, and what the adapter noticed reading its file: a provider's member may return this in place of the
    frame (`MarketData.prices`, `constraints`). It travels with the answer, so a provider keeps no state between
    calls."""

    frame: Any
    issues: tuple[str, ...] = ()


def unread(value: Any) -> tuple[Any, list[str]]:
    """(the frame or None, the adapter's findings) of what a member returned."""
    return (value.frame, [str(i) for i in value.issues]) if isinstance(value, Read) else (value, [])


class MarketData:
    """The data a market package gives the generic ops. Subclass it and override what the market has."""

    def params_dir(self) -> Path | None:
        return None

    def archive(self) -> Path | None:
        return None

    def terms(self, what: str = "data", sources: Sequence[str] = ()) -> Sequence[str]:
        """The terms codes of the data `what` names (`prices`, `constraints`, `nodes`, `params`, `mitigation_cases`, or
        `data` for all of it), from the price `sources` named when the op knows them: they go in the result's
        `provenance.terms` (module docstring, "Terms codes"). None by default: a result then names no terms. Interface
        v5, additive."""
        return ()

    def price_days(self, price_source: str | None = None) -> Sequence[dt.date]:
        return ()

    def prices(self, day: dt.date, source: str | None = None):
        """A pandas DataFrame, or None when the source has nothing that day."""
        return None

    def constraints(self, day: dt.date, price_source: str | None = None):
        """A pandas DataFrame (possibly empty: nothing bound), or None when the market publishes none. `price_source`: the
        price source these constraints will be read with (None: the default one)."""
        return None

    def aggregates(self, day: dt.date) -> Sequence[Any] | None:
        """`backcast.Aggregate`s, or None for the default (the parameter table's weight sets)."""
        return None

    def nodes_dir(self) -> Path | None:
        return None

    def hour_model(self) -> Any | None:
        return None

    def results_root(self) -> Path | None:
        return None

    def store_layout(self) -> Mapping[str, str]:
        """`ResultStore` keyword arguments: `day_col` and `key` (ERCOT's are "date" and "he")."""
        return {"day_col": "day", "key": "hour"}

    def scored(self, rung: str) -> Mapping[str, str | tuple[str, str]] | None:
        return None

    def mitigation_cases(self) -> Mapping[str, Any] | None:
        """`{case id: clearing.mitigation.WhatIfCase}`: forward what-ifs only; replays read published prices."""
        return None

    def offer_disclosure(self) -> Mapping[str, Any] | None:
        """What `markets guide --market <id>` tells an agent about offers, or None when the package states nothing:
        `{"lag": "60 days", "masked": True, "note": "..."}`. Interface v2, additive."""
        return None

    def vintage(self, what: str, day: dt.date | None = None, price_source: str | None = None) -> Any:
        return None

    def no_data_reason(self, what: str, day: dt.date | None = None, source: str | None = None) -> str | None:
        """The market's own reason that `what` ("prices" for prices or their days, "constraints", "nodes_dir", ...) has
        nothing on `day`, in words: a build floor, a pending data decision. None keeps the shared wording. Interface v2,
        additive."""
        return None

    def notes(self, op: str) -> Sequence[str]:
        """Short statements about this market for one generic op (`markets.decompose`, ...): what an agent must know
        to read its numbers. They go in that op's help and in its result's `market_notes`, so keep each one short; help
        shows them up to a budget per market and points at `markets guide --market <id>`. Interface v2, additive."""
        return ()

    def credit(self) -> str | None:
        """The one line this market's data terms require on whatever shows its data (a copyright notice, a "Source:
        ..." credit), verbatim, or None when they require none. Every generic op's result on this market carries it as
        its top-level `credit`, which table output prints whole (a statement in `notes` is cut there). Keep it short
        and free of I/O. Interface v5, additive."""
        return None

    def next_steps(self, op: str) -> Sequence[str]:
        """Lines to add to one generic op's `next` for this market (`for <id>: ...` in the op's help). Interface v2,
        additive."""
        return ()

    def synthetic_mark(self, what: str = "data") -> str | None:
        """Why the data `what` names is invented test data, in words, or None when it is real (module docstring,
        "Invented data"). Interface v2, additive."""
        return archive_mark(self.archive(), what)


NONE = MarketData()  # a market that defines no DATA: it has nothing yet

_LOCK = threading.RLock()
_CACHE: dict[str, tuple[Any, MarketData]] = {}  # market id -> (its plug-in list, provider)


def data_for(market_id: str) -> MarketData:
    """The `MarketData` of a loaded market (`NONE` when its plug-in module defines no `DATA`). A `KeyError` names the
    loaded markets when `market_id` is not one."""
    from chatlmp import plugins

    from . import registry
    from .registry import MarketRegistryError

    registry.get(market_id)  # the KeyError for an unknown market
    loaded = plugins.loaded()
    hit = _CACHE.get(market_id)
    if hit is not None and hit[0] is loaded:
        return hit[1]
    with _LOCK:
        hit = _CACHE.get(market_id)
        if hit is not None and hit[0] is loaded:
            return hit[1]
        owner = registry.owners()[market_id]
        p = next(x for x in loaded if x.name == owner)
        value = getattr(importlib.import_module(p.module), ATTR, None)
        if value is None:
            value = NONE
        elif callable(value) and not isinstance(value, MarketData):
            try:
                value = value()
            except Exception as e:
                raise MarketRegistryError(f"plug-in {p.name!r} ({p.module}): its {ATTR}() failed: "
                                          f"{type(e).__name__}: {e}") from e
        if not isinstance(value, MarketData):
            raise MarketRegistryError(f"plug-in {p.name!r} ({p.module}): {ATTR} is a {type(value).__name__}, not a "
                                      "chatlmp_markets.data.MarketData")
        _CACHE[market_id] = (loaded, value)
        return value


def reset() -> None:
    with _LOCK:
        _CACHE.clear()


__all__ = ["ATTR", "MarketData", "NONE", "Read", "SYNTHETIC_FILE", "TABLES", "archive_mark", "data_for", "reset", "unread"]
