"""What the `markets.*` ops share: the market and its data, refusals with the reason, stamps of what an op read, the
provenance block, and JSON-safe numbers.

**Refusals** (docs/agents.md "Output conventions"):
- an unknown market is `not_found` (exit 3), naming the loaded markets;
- a market without what an op needs is `unavailable` (exit 4), and `details.cause` says which of two things it is:
  `no_member`, the package has no such `MarketData` member (`chatlmp_markets.data`), and the fix is that developer's hint;
  or `no_data`, the member is there and found nothing, and `details.reason` gives the market's own words when it has them.
"""
from __future__ import annotations

import datetime as dt
import functools
import hashlib
import inspect
import json
import math
import re
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

import numpy as np
from pydantic import Field

from chatlmp import brand
from chatlmp.agent import ops as core_ops
from chatlmp.agent.errors import AgentError
from chatlmp.agent.ops import Op, Output

from .. import registry
from ..data import MarketData, data_for
from ..model import Market

C = brand.COMMAND
LIST = f"`{C} markets list` lists the loaded markets and what data each has"


# What an agent is told, in every relevant op's help (test_agent_docs.py asserts each). The per-market values are in
# `markets guide --market <id>`.
NOTE = {
    "signs": "Components and signs: posted columns map once to the canonical frame, where loss = −ℓ·energy and "
             "congestion = −Σ SF·μ with μ ≥ 0; this market's are in `markets list --market <id>`.",
    "reference": "Energy and ℓ are against the area's reference (one bus or load weights, one per area in some markets, "
                 "and per run); `markets list --market <id>` names it.",
    "time": "Time base: every interval here is its canonical UTC interval end, whatever the source's local columns.",
    "lag": "Offer-disclosure lag: offers are public only after each market's lag (`markets guide --market <id>`).",
    "masked": "Masked offers are never attributed to units.",
    "terms": "Each result names its sources' terms codes in `provenance.terms`; raw rows whose terms are `none` never "
             "leave this machine.",
    "network": "The network is reconstructed from OpenStreetMap and published outputs; the real network model is CEII "
               "and must never be requested.",
    "inferred": "`provenance.inferred` lists what was inferred rather than published; `provenance.basis` is "
                "`published` only when the list is empty.",
    "currency": "Every price and money figure is in the market's own currency (`currency` in the result and in `markets "
                "list`); nothing is converted, so never add or compare two markets' figures as one unit.",
    "synthetic": "`provenance.synthetic` is true, and a `synthetic` field leads the result, when what the op read is invented "
                 "test data: never present those numbers as real.",
}


def notes(*keys: str) -> str:
    return " ".join(NOTE[k] for k in keys)


ALL_NOTES = notes(*NOTE)  # every markets.* op's help carries all of them


# An inline example beside each MarketData member a refusal names: agents read this from outside the repository.
MEMBER_EXAMPLES = {
    "price_days": "def price_days(self): return [dt.date(2026, 1, 5)]",
    "prices": "def prices(self, day, source=None): return frame  # the columns its E0 rung names, interval_end in UTC",
    "constraints": "def constraints(self, day): return frame  # interval_end, constraint, shadow_price (posted sign)",
    "params_dir": "def params_dir(self): return Path(__file__).parent / 'params'  # dated CSVs",
    "nodes_dir": "def nodes_dir(self): return Path(__file__).parent / 'nodes'  # nodes.csv, aggregates.csv, memberships.csv",
    "terms": "def terms(self, what='data', sources=()): return ['pjm-user-files']  # the terms codes of what was read",
    "hour_model": "def hour_model(self): return MyHourModel()  # implements backcast.HourModel",
    "results_root": "def results_root(self): return config.DATA / 'pjm' / 'backcast'",
    "scored": "def scored(self, rung): return {'price': ('price', 'published')}",
    "mitigation_cases": "def mitigation_cases(self): return {'peak': WhatIfCase('peak', 'title', step, problem)}",
}


# ---- the market and its data -------------------------------------------------------------------------------------
def market(market_id: str) -> Market:
    from ..plugin import INSTALL_HINT

    try:
        return registry.get(market_id)
    except KeyError:
        loaded = registry.ids()
        raise AgentError("not_found", f"no market {market_id!r} is loaded (loaded: {', '.join(loaded) or 'none'})",
                         f"{LIST}; {INSTALL_HINT}") from None


class _Guarded:
    """A market's `MarketData`, with every member's failure turned into a refusal naming the member: an op whose
    provider breaks answers `unavailable` (exit 4) with the reason, never `internal` (exit 1)."""

    def __init__(self, kind: str, subject_id: str, inner: Any):
        self.inner = inner
        self._kind = kind
        self._id = subject_id

    def __getattr__(self, name: str) -> Any:
        member = getattr(self.inner, name)
        if not callable(member):
            return member

        def call(*a, **kw):
            try:
                return member(*a, **kw)
            except AgentError:
                raise
            except Exception as e:  # noqa: BLE001 - a package's bug is its own refusal, with the reason
                raise AgentError("unavailable", f"{self._kind} {self._id!r}: its {name}() failed: {type(e).__name__}: {e}",
                                 f"report it against the {self._kind}'s package; the other ops still answer",
                                 {self._kind: self._id, "member": name}) from None

        return call


def data(m: Market) -> _Guarded:
    """A market's `MarketData`, guarded."""
    try:
        return _Guarded("market", m.id, data_for(m.id))
    except AgentError:
        raise
    except Exception as e:  # noqa: BLE001 - its DATA() failed: every op on it says so
        raise AgentError("unavailable", f"market {m.id!r}: its data provider failed to start: {type(e).__name__}: {e}",
                         "report it against the market's package", {"market": m.id}) from None


def no_data_reason(m: Market, member: str, day: dt.date | None = None, source: str | None = None) -> str | None:
    """The market's own words for why `member` has nothing (`MarketData.no_data_reason`); a provider that cannot say
    keeps the shared wording."""
    try:
        what = "prices" if member.startswith("price_days") else member.split("(")[0]  # one reason for "no prices"
        found = data_for(m.id).no_data_reason(what, day, source)
    except Exception:  # noqa: BLE001 - a broken hook must not replace the refusal it was asked to explain
        return None
    return str(found) if found else None


NO_MEMBER, NO_DATA = "no_member", "no_data"  # `details.cause` of an `unavailable` refusal
# The fix of a `no_data` refusal whose market gives no reason of its own: where its inputs and their paths are named.
NO_DATA_FIX = (f"`{C} doctor` names each loaded market's data inputs and their paths; `{C} markets list` says which "
               "data each market has")
_MEMBER_NAME = re.compile(r"\b([a-z_]+)\(")


def package_gives(m: Any, member: str) -> bool:
    """Whether the package overrides every provider member that `member` names ("price_days() and prices(day, source)").
    Text naming no member ("the E0 rung of Market.ladder") is something the package's definition lacks, so False."""
    try:
        inner = data_for(m.id)
    except Exception:  # noqa: BLE001 - its DATA() failed: there is nothing to say it gives
        return False
    base = MarketData
    names = [n for n in _MEMBER_NAME.findall(member) if hasattr(base, n)]
    if not names:
        return False
    if "price_source" in member and not all(takes(inner, n, "price_source") for n in names):
        return False
    return all(getattr(type(inner), n, None) is not getattr(base, n) for n in names)


def refuse(m: Market, what: str, member: str, more: str = "", *, day: dt.date | None = None,
           source: str | None = None) -> AgentError:
    """`unavailable`: the market lacks `what`. Either its package has no `MarketData.<member>` (`details.cause` is
    `no_member`, and the fix is the developer's hint), or the member is there and found nothing (`no_data`, and the
    market's own reason when its package gives one)."""
    gives = package_gives(m, member)
    cause = NO_DATA if gives else NO_MEMBER
    example = next((v for k, v in MEMBER_EXAMPLES.items() if member.startswith(k)), None)
    how = f"its package gives it through `MarketData.{member}`" + (f", e.g. `{example}`" if example else "")
    fix = NO_DATA_FIX if gives else f"{how}; {LIST}"
    own = no_data_reason(m, member, day, source)
    if gives and own:  # the market's own words name the remedy (a variable to set, a build to run): that is the fix
        fix = own
    why = own or more
    message = f"market {m.id!r} has no {what}{'' if own else ' yet'}{': ' + why if why else ''}"
    return AgentError("unavailable", message, fix,
                      {"market": m.id, "needs": member, "cause": cause, **({"reason": own} if own else {})})


def takes(d: Any, member: str, name: str) -> bool:
    """Whether a provider's member accepts the argument `name` by that exact name (so a package's own `source` or
    `process` argument is never confused with it): a subclass written before `price_source` existed still loads."""
    inner = getattr(d, "inner", d)
    try:
        params = inspect.signature(getattr(inner, member)).parameters
    except (TypeError, ValueError, AttributeError):
        return False
    return name in params or any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())


def days_of(d: Any, source: str | None = None) -> list[dt.date]:
    """The operating days with prices, of `source` when the provider tells them apart."""
    days = d.price_days(price_source=source) if source is not None and takes(d, "price_days", "price_source") else d.price_days()
    return sorted(days or ())


def vintage(d: Any, what: str, day: dt.date | None, source: str | None = None) -> Any:
    """A stamp of what `what` read that day: of `source` too when the provider tells them apart."""
    return d.vintage(what, day, price_source=source) if source is not None and takes(d, "vintage", "price_source") else d.vintage(what, day)


def price_day(m: Market, d: MarketData, day: dt.date | None, source: str | None = None) -> dt.date:
    """The day asked, or the market's last day with prices; refused when it has none or not that one."""
    days = days_of(d, source)
    if not days:
        raise refuse(m, "published prices", "price_days() and prices(day, source)", day=day, source=source)
    if day is None:
        return days[-1]
    if day not in set(days):
        own = no_data_reason(m, "prices", day, source)
        raise AgentError("not_found", f"market {m.id!r} has no prices for {day}{': ' + own if own else ''}",
                         f"its price days run from {days[0]} to {days[-1]} ({len(days)} days); omit --day for the last",
                         {"market": m.id, "first": days[0].isoformat(), "last": days[-1].isoformat(),
                          **({"reason": own} if own else {})})
    return day


# ---- currency and the display time zone -------------------------------------------------------------------------
def market_currency(m: Market, day: dt.date | None = None) -> str:
    """The code a market's money is in on `day` (default: today, UTC), for what reads no dated market itself, such as the
    listing. A definition or table that cannot be read leaves the record's own code: the ops that read that day refuse
    with the reason."""
    from ..model.dated import currency_on
    from ..params import load

    on = day or dt.datetime.now(dt.timezone.utc).date()
    try:
        dm = registry.on(m.id, on) if registry.dated(m.id) else m
        return currency_on(dm, load(data_for(m.id).params_dir(), market=m.id) if dm.currency_key else None, on)
    except Exception:  # noqa: BLE001 - see the docstring
        return m.currency


_FIXED_ZONE = re.compile(r"^Etc/GMT([+-])(\d{1,2})$")
_FIXED_NAMES = {4: "AST", 5: "EST", 6: "CST", 7: "MST", 8: "PST"}


def tz_label(tz: str) -> str:
    """A time zone as people read it. The sign of an `Etc/GMT` name is the POSIX one: `Etc/GMT+5` is five hours behind UTC
    all year, so EST (never the daylight-saving Eastern). Any other zone name stands as it is."""
    found = _FIXED_ZONE.match(tz)
    if not found:
        return tz
    hours = int(found[2])
    if hours == 0:
        return "UTC"
    behind = found[1] == "+"
    offset = f"UTC{'−' if behind else '+'}{hours}, no daylight saving"
    name = _FIXED_NAMES.get(hours) if behind else None
    return f"{name} ({offset})" if name else offset


# ---- what a market adds to a generic op's help and result ---------------------------------------------------------
HELP_BUDGET = 400  # characters of one market's statements in an op's summary, which every MCP tool listing repeats
_COMMAND_WORD = re.compile(r"\bchatlmp\b(?!\.\w)")


def _market_lines(op: str, member: str) -> list[tuple[str, list[str]]]:
    """(market id, its lines) for each loaded market with something to say about `op`. Help reads this, so nothing a
    package does here may break it: a market that fails to answer simply adds nothing."""
    try:
        ids = registry.ids()
    except Exception:  # noqa: BLE001 - see the docstring
        return []
    out = []
    for mid in ids:
        try:
            lines = [str(x) for x in (getattr(data_for(mid), member)(op) or ())]
        except Exception:  # noqa: BLE001 - see the docstring
            continue
        if lines:
            out.append((mid, lines))
    return out


def _within_budget(market: str, lines: list[str]) -> list[str]:
    """Whole statements up to `HELP_BUDGET`, then a pointer; a statement is never cut in half."""
    shown: list[str] = []
    used = 0
    for text in lines:
        if shown and used + len(text) > HELP_BUDGET:
            return [*shown, f"More in `{C} markets guide --market {market}`."]
        shown.append(text)
        used += len(text)
    return shown


def asked_market(argv: list[str] | None = None) -> str | None:
    """The market a CLI help request names (`chatlmp markets <op> --market pjm --help`), or None: argparse prints help
    before it parses, so the command line is the only place that says which market the reader wants."""
    import sys

    args = list(sys.argv[1:] if argv is None else argv)
    if not any(a in ("-h", "--help") for a in args):
        return None
    for i, a in enumerate(args):
        if a == "--market" and i + 1 < len(args):
            return args[i + 1]
        if a.startswith("--market="):
            return a.split("=", 1)[1]
    return None


def market_summary(op: str) -> str:
    """The loaded markets' statements on `op`, as a sentence per market, for its summary. A help request that names a
    loaded market (`asked_market`) shows that market's statements only, and names the others."""
    lines = _market_lines(op, "notes")
    asked = asked_market()
    if asked is not None and any(mid == asked for mid, _ in lines):
        others = [mid for mid, _ in lines if mid != asked]
        lines = [(mid, x) for mid, x in lines if mid == asked]
        tail = (f" Statements of {', '.join(others)}: `{C} markets {op.split('.', 1)[1]} --market <id> --help`."
                if others else "")
    else:
        tail = ""
    text = " ".join(f"For {mid}: {' '.join(_within_budget(mid, x))}" for mid, x in lines) + tail
    return text.replace("%", " percent")  # the core hands a summary to argparse as `help`, where a bare % breaks every --help


def interval_counts() -> str:
    """What `--interval <n>` counts in each loaded market, for the help of the ops that take it."""
    text = ("`--interval <n>` counts the day's intervals from 0 in time order: 0 is the first interval of the market's "
            "operating day on its own clock, so a 23- or 25-hour day has 23 or 25 hours and a five-minute source has 12 per "
            "hour; `intervals` in `markets decompose` lists the UTC ends.")
    try:
        clocks = [f"{mid}: {tz_label(m.display_tz)}" for mid, m in registry.markets().items()]
    except Exception:  # noqa: BLE001 - help must not depend on a package that fails to load
        return text
    return f"{text} Operating-day clocks: {'; '.join(clocks)}." if clocks else text


def market_next(op: str) -> list[str]:
    """The loaded markets' additions to `op`'s `next`."""
    return [f"for {mid}: {_COMMAND_WORD.sub(C, line)}" for mid, lines in _market_lines(op, "next_steps") for line in lines]


def market_notes(market_id: str | None, op: str) -> list[str]:
    """One market's statements on `op`, in full, for a result. A package that fails here costs its statements, not the
    result, and the result says so."""
    if not market_id or market_id not in registry.ids():
        return []
    try:
        return [str(x) for x in (data_for(market_id).notes(op) or ())]
    except Exception as e:  # noqa: BLE001 - see the docstring
        return [f"market {market_id!r}: its notes() failed: {type(e).__name__}: {e}"]


def market_credit(market_id: str | None) -> tuple[str | None, list[str]]:
    """(the credit line one market's terms require on what shows its data, or None; what went wrong reading it), from
    `MarketData.credit`. A package that fails here costs the line, not the result, and the result says so in its
    `market_notes`."""
    if not market_id or market_id not in registry.ids():
        return None, []
    try:
        found = data_for(market_id).credit()
    except Exception as e:  # noqa: BLE001 - see the docstring
        return None, [f"market {market_id!r}: its credit() failed: {type(e).__name__}: {e}"]
    return (" ".join(str(found).split()) or None) if found else None, []


SYNTHETIC_HELP = "present when what this result read is invented test data: never quote its numbers as real"
CREDIT_HELP = ("the credit this market's data terms require (`MarketData.credit`), verbatim: keep it with anything you "
               "show or reproduce from this result; absent when the market requires none")


# ---- what must be read first ---------------------------------------------------------------------------------------
# Agents cut a result with `head -c` or a slice, so whatever sits after a bulky array goes unread (the agent-documentation
# tests measured it). A result leads with these, in this order, and every other field keeps its place. `partial` (a
# cancelled job: only the days finished) sits beside `ok`, since it changes what `ok` covers.
READ_FIRST = ("synthetic", "ok", "partial", "reasons", "issues", "notes", "market_notes", "credit")


def read_first(out: dict) -> dict:
    """`out` with the `READ_FIRST` fields ahead of everything but the core's envelope (`command` and `schema_version`, which
    a stored result being shown again already carries)."""
    head = {k: out[k] for k in ("command", "schema_version", *READ_FIRST) if k in out}
    return {**head, **{k: v for k, v in out.items() if k not in head}}


def _leading(fn):
    """`fn`, its dict result led by what must be read first and, when its provenance marks the data invented, by that."""
    @functools.wraps(fn)
    def run(inp, ctx):
        out = fn(inp, ctx)
        if not isinstance(out, dict):
            return out
        prov = out.get("provenance") or out.get("_prov") or {}
        if prov.get("synthetic", False) is not False and "synthetic" not in out:
            out = {"synthetic": synthetic_warning(prov["synthetic"], prov.get("synthetic_reason")), **out}
        return read_first(out)

    return run


class Out(Output):
    """What every `markets.*` result adds to the core's envelope."""

    synthetic: str | None = Field(None, description=SYNTHETIC_HELP)
    market_notes: list[str] = Field(default_factory=list, description="what this market's package says about this op "
                                                                      "(`MarketData.notes`)")
    credit: str | None = Field(None, description=CREDIT_HELP)


class ReadFirstOp(Op):
    """An op whose result leads with what must be read first (`READ_FIRST`), and adds no market's statements: a market
    package's own op, which states them itself (`MarketOp` would add them a second time)."""

    def __init__(self, *args, **kw):
        super().__init__(*args, **kw)
        self.fn = _leading(self.fn)



class MarketOp(Op):
    """A generic op: its help text and `next` also say what each loaded market's package adds (`MarketData.notes` and
    `next_steps`), read when the text is, and its result carries that market's statements and leads with what must be read
    first. So a market package never edits a generic op. Text assigned to an op still stands, for a package not yet moved
    to the hooks. `more` is help text built when it is read, from what is loaded."""

    def __init__(self, *args, more=None, **kw):
        super().__init__(*args, **kw)
        self.more = more
        self.fn = _leading(_noted(self.name, self.fn))

    @property
    def summary(self) -> str:
        """The op's own text and key facts, then the loaded markets' statements, then the long paragraph every op shares:
        agents cut help with `grep`, so the shared paragraph comes last."""
        own, shared = self._summary, ""
        if ALL_NOTES in own:
            own, shared = own.replace(ALL_NOTES, "").strip(), ALL_NOTES
        parts = [own]
        if _ready():
            if self.more is not None:
                parts.append(self.more())
            extra = market_summary(self.name)
            if extra and extra not in own:
                parts.append(extra)
        return " ".join(p for p in (*parts, shared) if p)

    @summary.setter
    def summary(self, value: str) -> None:
        self._summary = value

    @property
    def next(self) -> list[str]:
        return list(dict.fromkeys([*self._next, *(market_next(self.name) if _ready() else ())]))

    @next.setter
    def next(self, value: list[str]) -> None:
        self._next = list(value)


def _ready() -> bool:
    """Whether every command module has registered: market packages load after this one, and read their ops while they do."""
    return core_ops._LOADED


def _noted(op: str, fn):
    """`fn`, its dict result carrying the market's statements (`market_notes`) and the credit its terms require
    (`credit`, top level, so table output shows it whole)."""
    @functools.wraps(fn)
    def run(inp, ctx):
        out = fn(inp, ctx)
        if isinstance(out, dict):
            market_id = getattr(inp, "market", None)
            credit, failed = market_credit(market_id)
            out["market_notes"] = market_notes(market_id, op) + failed
            if credit:
                out["credit"] = credit
        return out

    return run


# ---- stamps of what was read (hash_extra) ------------------------------------------------------------------------
def file_stamp(p: Path | str | None) -> Any:
    """A file's [size, mtime_ns], or for a folder its files' (relative name, size, mtime_ns), so a changed file
    changes the run hash. None when it does not exist."""
    if p is None:
        return None
    p = Path(p)
    try:
        if p.is_file():
            st = p.stat()
            return [st.st_size, st.st_mtime_ns]
        if p.is_dir():
            out = []
            for f in sorted(p.rglob("*")):
                if f.is_file() and not f.name.startswith("."):
                    st = f.stat()
                    out.append([str(f.relative_to(p)), st.st_size, st.st_mtime_ns])
            return out
    except OSError:
        return None
    return None


def _stable(o: Any) -> Any:
    """A value JSON cannot hold, in a form that is the same in every process: a function by its name, an object by its
    type and fields, anything else by its `repr` without a memory address."""
    if callable(o):
        return f"{getattr(o, '__module__', '')}.{getattr(o, '__qualname__', type(o).__name__)}"
    if hasattr(o, "__dict__"):
        return {"type": type(o).__qualname__, **vars(o)}
    return re.sub(r" at 0x[0-9a-fA-F]+", "", repr(o))


def definition_digest(m: Any) -> str:
    """A digest of a market's record (or any record) that every process computes alike. Never `repr(market)`: a frozenset's
    order follows the process's hash seed, which would give the same request another run id and job id in each process.
    It uses the canonical form of the back-cast stamps (dataclasses as dicts, sets sorted, keys sorted)."""
    from ..backcast.stamps import canonical

    text = json.dumps(canonical(m), sort_keys=True, default=_stable, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def market_stamp(m: Market) -> dict:
    """Who defines the market and how: its plug-in and a digest of the record (a changed package re-hashes)."""
    return {"market": m.id, "plugin": registry.owners().get(m.id), "definition": definition_digest(m)}


# ---- invented data -------------------------------------------------------------------------------------------------
def synthetic_state(subject: Any, *what: str) -> tuple[bool | None, str | None]:
    """(marked, why) for a market (its `MarketData`), or a provider given directly, reading `what`: (False, None) when
    none of it is marked, (True, its words) when any is, and (None, why) when the provider's own check failed, so the
    result cannot say. Never raises: a broken check must not take a result down."""
    if subject is None:
        return False, None
    try:
        inner = data_for(subject.id) if isinstance(subject, Market) else subject
        for w in what:
            found = inner.synthetic_mark(w)
            if found:
                return True, str(found)
    except Exception as e:  # noqa: BLE001 - see the docstring
        return None, f"its synthetic_mark() failed: {type(e).__name__}: {e}"
    return False, None


def synthetic_fields(state: tuple[bool | None, str | None]) -> dict:
    """The provenance fields of a `synthetic_state`."""
    return {"synthetic": state[0], **({"synthetic_reason": state[1]} if state[1] else {})}


def synthetic_across(states: Iterable[tuple[str, tuple[bool | None, str | None]]]) -> dict:
    """The provenance fields of a result over several markets: (id, state) each. Marked if any one is."""
    marked = [(i, s) for i, s in states if s[0] is not False]
    if not marked:
        return {"synthetic": False}
    state = True if any(s[0] for _, s in marked) else None
    return synthetic_fields((state, "; ".join(f"{i}: {s[1]}" for i, s in marked)))


def synthetic_warning(state: bool | None, why: str | None) -> str:
    """What leads a result whose provenance marks its data invented, or could not tell."""
    if state is None:
        return f"UNKNOWN whether this data is real ({why}): do not present these numbers as real without checking."
    return f"SYNTHETIC: what this result read is invented test data ({why}). Never present these numbers as real."


def basis_of(inferred: Iterable[str], state: bool | None) -> str:
    """`synthetic` beats everything else; otherwise `inferred` or `published`, as it always was."""
    return "synthetic" if state else "inferred" if list(inferred) else "published"


# ---- provenance ----------------------------------------------------------------------------------------------------
def provenance(ctx, m: Market | None, read: Mapping[str, Any], terms: Iterable[str] = (),
               inferred: Iterable[str] = (), *, reads: Iterable[str] = ("data",)) -> dict:
    """The provenance block of a result that read market data (short ops carry their own: the core adds one only to
    targeted solves and jobs). `read` names what was read; `terms` the terms codes of the sources it came from;
    `inferred` what the result inferred rather than read (`basis` is "published" only when that is empty and nothing read
    is marked invented); `reads` the kinds of data read, which `synthetic_mark` is asked about."""
    from chatlmp.agent.hashing import engine_fingerprint, tool_version

    inferred = list(inferred)
    state = synthetic_state(m, *reads)
    out = {"tool": {"name": C, "version": tool_version(), "engine": engine_fingerprint()},
           "run": getattr(ctx, "run_hash", None), "cached": False,
           "created": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
           "read": plain(dict(read)), "terms": sorted(set(terms)), "inferred": inferred,
           **synthetic_fields(state), "basis": basis_of(inferred, state[0])}
    if m is not None:
        out["market"] = {"id": m.id, "plugin": registry.owners().get(m.id), "title": m.title}
    return out


def terms_codes(d: Any, sources: Iterable[str] = (), what: str | Iterable[str] = "data") -> list[str]:
    """The terms codes of what a result read, as its package states them (`MarketData.terms`; a provider written without
    the `sources` argument is asked without it): `what` is one kind of data or several (`prices`, `constraints`,
    `nodes`, ...; `data`, the default, is everything the market reads), `sources` the price sources it came from when
    the op knows them. Each code once, in the order given; empty when the package states none."""
    kinds = [what] if isinstance(what, str) else list(what) or ["data"]
    srcs = tuple(s for s in sources if s)
    out: list[str] = []
    for w in kinds:
        found = d.terms(w, sources=srcs) if takes(d, "terms", "sources") else d.terms(w)
        out += [str(c) for c in ([found] if isinstance(found, str) else found or ()) if c]
    return list(dict.fromkeys(out))


# ---- numbers -------------------------------------------------------------------------------------------------------
def num(v: Any, digits: int = 3) -> float | None:
    """A finite float rounded to `digits`, or None (NaN, infinity, missing)."""
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(f):
        return None
    return round(f, digits)


def rounded(o: Any, digits: int = 4) -> Any:
    """Every float inside `o` (dicts and lists) rounded to `digits`; NaN and infinity as None."""
    if isinstance(o, dict):
        return {k: rounded(v, digits) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [rounded(v, digits) for v in o]
    if isinstance(o, (float, np.floating)):
        return num(o, digits)
    return o


def iso(t: Any) -> str:
    if isinstance(t, (dt.datetime, dt.date)):
        return t.isoformat()
    if isinstance(t, np.datetime64):
        return str(np.datetime_as_string(t, unit="s")) + "Z"
    if hasattr(t, "isoformat"):
        return t.isoformat()
    return str(t)


def plain(o: Any) -> Any:
    """JSON-ready (the core's `agent.output.plain`, plus dates as ISO text)."""
    from chatlmp.agent.output import plain as core_plain

    def walk(x):
        if isinstance(x, dict):
            return {str(k): walk(v) for k, v in x.items()}
        if isinstance(x, (list, tuple, set, frozenset)):
            return [walk(v) for v in (sorted(x, key=str) if isinstance(x, (set, frozenset)) else x)]
        if isinstance(x, (dt.datetime, dt.date)):
            return x.isoformat()
        return x

    return core_plain(walk(o))


def stats(values: Iterable[float], digits: int = 4) -> dict:
    """n, median, p99 and max of |values| (the finite ones)."""
    a = np.abs(np.asarray([v for v in values], dtype=float))
    a = a[np.isfinite(a)]
    if not len(a):
        return {"n": 0, "median": None, "p99": None, "max": None}
    return {"n": int(len(a)), "median": num(np.median(a), digits), "p99": num(np.percentile(a, 99), digits),
            "max": num(a.max(), digits)}

