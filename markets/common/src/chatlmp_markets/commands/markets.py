"""The generic market ops, `markets.*` (docs/interfaces.md), registered with the core's op registry.

Each takes `--market <id>` (a loaded market plug-in's name; `markets list` names them) and reads what the market's
package gives through `chatlmp_markets.data.MarketData`. A market without that data is refused with the reason
(`unavailable`, exit 4): no op invents data, and none contacts a host.

| Op | Reads | Answers |
|---|---|---|
| `markets.list` | the registry | every loaded market, its structure, and which data it has |
| `markets.decompose` | prices | E0 on one day: the identity, the energy price per area, aggregates; components per location |
| `markets.constraints` | binding constraints | shadow prices per constraint, flagged where a penalty price set them |
| `markets.losses` | prices (+ node registry) | loss factors ℓ per location (ℓ = −loss/energy), placed where the registry has coordinates |
| `markets.sf` | prices, constraints | E1: shift factors at the point, identifiability, held-out residuals |
| `markets.nodes` | node registry | nodes, aggregates and memberships on a day |
| `markets.backcast` | prices, constraints, the harness | the scoreboard of one rung (E0 to E3) over days, against the ladder's bars (a job) |
| `markets.params` | parameter tables | every parameter in force on a day, the reserve requirements resolved, a diff |
| `markets.mitigation` | the package's what-if cases | a forward what-if of the mitigation step (`commands/mitigation.py`); replays read published prices |

Every op declares `side_effects` (only `markets.backcast` writes beyond its result: E2/E3 hours go into the market's
stamped result store, unless `--stored`, so it is never swept), gives `hash_extra` (a stamp of every file and data
vintage it read), and carries a `provenance` block naming the market, what it read, the terms codes of what it read
(`MarketData.terms`) and what it inferred. `markets.backcast` checks for cancellation between days and returns `partial`
with the days it finished.
"""
from __future__ import annotations

import datetime as dt
import json
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any, Literal

import numpy as np
import pandas as pd
from pydantic import Field, field_validator

from chatlmp.agent.errors import AgentError
from chatlmp.agent.ops import Input, register

from .. import registry
from ..model import Market, money
from ..model.money import places
from . import common as K
from .common import num

GROUP = "markets"
MARKET_HELP = "the market: a loaded market plug-in's name (`chatlmp markets list` names them)"
DAY_HELP = "the operating day, YYYY-MM-DD (default: the market's last day with prices)"
PENALTY_TOL = 0.005  # $/MW: a shadow price within half a cent of a penalty band's price was set by that band


class MarketIn(Input):
    market: str = Field(min_length=1, max_length=64, description=MARKET_HELP)


SOURCE_HELP = "the price source (a key of the E0 rung's config; `markets list` names them; default: the market's default source)"


class DayIn(MarketIn):
    day: dt.date | None = Field(None, description=DAY_HELP)
    source: str | None = Field(None, max_length=128, description=SOURCE_HELP)
    limit: int = Field(20, ge=1, le=100000, description="rows of each ranked list")


# ---- shared readers --------------------------------------------------------------------------------------------------
def _e0_rung(m: Market):
    return next((r for r in m.ladder if r.id == "E0"), None)


def _e0_sources(m: Market) -> list[str]:
    from ..backcast.e0 import source_entries

    r = _e0_rung(m)
    return [s["source"] for s in source_entries(r)] if r is not None else []


def _default_source(m: Market) -> str | None:
    from ..backcast.e0 import default_source

    r = _e0_rung(m)
    return default_source(r) if r is not None else None


def _spec(m: Market, source: str | None):
    from ..backcast import e0_spec

    if not any(r.id == "E0" for r in m.ladder):
        raise K.refuse(m, "reading of its prices", "the E0 rung of Market.ladder",
                       "its ladder has no E0 rung saying which columns and signs its prices use")
    try:
        return e0_spec(m, source)
    except KeyError:
        raise AgentError("invalid_input", f"market {m.id!r} has no price source {source!r}",
                         f"its sources: {', '.join(_e0_sources(m)) or 'none'} (--source)") from None
    except ValueError as e:
        if "several sources" in str(e):
            raise AgentError("invalid_input", f"market {m.id!r} has several price sources: name one",
                             f"--source with one of {', '.join(_e0_sources(m))}") from None
        raise K.refuse(m, "reading of its prices", "the E0 rung of Market.ladder", str(e)) from None


def _table(m: Market, d):
    """The market's parameter table, or None when its package gives no parameter folder."""
    from ..params import ParamError, load

    pdir = d.params_dir()
    if pdir is None:
        return None
    try:
        return load(pdir, market=m.id)
    except ParamError as e:
        raise AgentError("unavailable", f"market {m.id!r}: its parameter tables do not load ({len(e.issues)} error(s))", f"`uv run python -m chatlmp_markets.params validate {Path(pdir).name}` in its "
                         "package lists them", {"errors": [str(i) for i in e.issues[:20]]}) from None


def _defined_on(m: Market, day: dt.date) -> Market:
    """The market's definition for `day` (interface v2): its `MARKET_ON(day)` when it has one, else `m`."""
    try:
        return registry.on(m.id, day)
    except registry.NotDefinedOn as e:
        days = " ".join(f"{w} {x.isoformat()}" for w, x in (("from", e.since), ("up to", e.until)) if x is not None)
        raise AgentError("unavailable", f"market {m.id!r} is not defined on {day}: {e}",
                         f"ask for a day {days}" if days else "ask for a day the market's definition covers",
                         {"market": m.id, "since": e.since.isoformat() if e.since else None,
                          "until": e.until.isoformat() if e.until else None}) from None
    except registry.MarketRegistryError as e:
        raise AgentError("internal", str(e), "report it against the market's package") from None


def _on_day(m: Market, d, day: dt.date) -> Market:
    """The market as in force on `day` (interface v2): `_defined_on`, then the dated penalty and product numbers and the
    currency its keys name. A market with neither comes back unchanged."""
    from ..model import ModelError
    from ..model.dated import resolve
    from ..params import MissingParam

    m = _defined_on(m, day)
    if not (m.currency_key or any(c.band_keys for c in m.penalty_classes)
            or any(p.response_key or p.duration_key or p.duration_keys for p in m.products)):
        return m
    table = _table(m, d)
    if table is None:
        raise K.refuse(m, f"parameter tables for its dated keys on {day}", "params_dir()")
    try:
        return resolve(m, table, day)
    except (MissingParam, ModelError) as e:
        details: dict[str, Any] = {"market": m.id}
        fix = "add the key's row to the market's parameter tables"
        key = getattr(e, "key", None)
        if isinstance(e, MissingParam) and e.known and key in table:
            details["key"] = key
            first = table.history(key)[0].effective_from
            if day < first:  # before the tables start: a day the market's definition does not reach, not a gap
                details["since"] = first.isoformat()
                fix = (f"ask for a day from {first.isoformat()}, the first day the market's parameter tables give "
                       f"{key!r}: a market's tables may start later than its published data on purpose")
        raise AgentError("unavailable", f"market {m.id!r}: a dated penalty, product or currency value is missing on {day}: {e}",
                         fix, details) from None


def _prices(m: Market, d, day: dt.date, source: str | None, issues: list[str] | None = None):
    from ..data import unread

    spec = _spec(m, source)
    f, found = unread(d.prices(day, spec.source))
    if issues is not None:
        issues.extend(found)
    if f is None or not len(f):
        raise K.refuse(m, f"prices from {spec.source!r} on {day}", "prices(day, source)", day=day, source=spec.source)
    return spec, f


def _reads_as_default(m: Market, source: str | None) -> bool:
    """Whether a `constraints(day)` with no source answers for `source`: a market with no default source never told one
    source from another, and keeps reading as it always did."""
    default = _default_source(m)
    return source is None or default is None or source == default


def _constraints_member(m: Market, d, source: str | None) -> str:
    """The `MarketData` member a refusal for constraints names."""
    return "constraints(day)" if K.takes(d, "constraints", "price_source") or _reads_as_default(m, source) else "constraints(day, price_source)"


def _constraints(m: Market, d, day: dt.date, required: bool, source: str | None = None, issues: list[str] | None = None):
    """The binding constraints read with `source`. A provider whose `constraints` takes no source can only answer for
    the default one: another process's rows would be scored against the wrong binding intervals."""
    from ..data import unread

    if K.takes(d, "constraints", "price_source"):
        c, found = unread(d.constraints(day, price_source=source))
    elif _reads_as_default(m, source):
        c, found = unread(d.constraints(day))
    else:
        if required:
            raise K.refuse(m, f"binding constraints for the source {source!r} on {day}", "constraints(day, price_source)",
                           "its constraints member reads no source", day=day, source=source)
        return None
    if issues is not None:
        issues.extend(found)
    if c is None and required:
        raise K.refuse(m, f"binding constraints on {day}", "constraints(day)", day=day, source=source)
    if c is not None:
        missing = [x for x in ("interval_end", "constraint", "shadow_price") if x not in c]
        if missing:
            raise AgentError("internal", f"market {m.id!r}: its constraint table for {day} lacks {missing}",
                             "MarketData.constraints(day) gives interval_end, constraint and shadow_price (posted "
                             "sign); report it against the market's package")
        keys = c[["interval_end", "constraint"]].astype(str).agg("|".join, axis=1)
        price = pd.to_numeric(c["shadow_price"], errors="coerce")
        if keys.duplicated().any() or price.isna().any():
            what = "posted more than once" if keys.duplicated().any() else "with a missing or non-numeric shadow price"
            where = c.loc[keys.duplicated(keep=False)] if keys.duplicated().any() else c.loc[price.isna()]
            first = where.iloc[0]
            raise AgentError("unavailable", f"market {m.id!r}: its constraint table for {day} has rows {what}, first "
                             f"{first['constraint']} at {first['interval_end']}: no shadow price is reported from it",
                             "fix the market's constraint adapter (one row per constraint-interval, numeric shadow "
                             "price)", {"market": m.id, "day": day.isoformat()})
    return c


def _aggregates(m: Market, d, day: dt.date, problems: list[str]) -> list:
    """The market's aggregates that day. A market that declares weighted aggregates and cannot recompute them is an E0
    failure, named in `problems`, never a note beside a passing rung."""
    from ..backcast import aggregates_from_params

    a = d.aggregates(day)
    if a is not None:
        return list(a)
    if not any(loc.weights for loc in m.locations if loc.kind != "node"):
        return []
    table = _table(m, d)
    if table is None:
        problems.append("aggregates not recomputed: the market's package gives no parameter tables with their weights")
        return []
    try:
        return aggregates_from_params(m, table, day)
    except Exception as e:  # a missing weight row: say so, keep the rest of E0
        problems.append(f"aggregates not recomputed: {e}")
        return []


def _run_e0(m: Market, d, day: dt.date, source: str | None):
    """(spec, frame, E0 report, constraints or None, notes, reasons E0 failed beyond the report, the adapter's findings)
    for one day."""
    from ..backcast import check_e0

    issues: list[str] = []
    spec, frame = _prices(m, d, day, source, issues)
    notes: list[str] = []
    problems: list[str] = []
    aggs = _aggregates(m, d, day, problems)
    cons = _constraints(m, d, day, required=False, source=spec.source, issues=issues)
    if cons is None and not K.takes(d, "constraints", "price_source") and not _reads_as_default(m, spec.source):
        notes.append(f"binding constraints not read for {spec.source!r}: this market's constraints member reads no source")
    unc = None
    if cons is not None and spec.constraints_complete:
        bound = set(cons["interval_end"])
        unc = [t for t in pd.unique(frame[spec.interval]) if t not in bound]
    elif cons is not None:
        notes.append(INCOMPLETE_LIST)
    rep = check_e0(m, spec, frame, aggregates=aggs, unconstrained=unc, day=day)
    return spec, frame, rep, cons, notes, problems, issues


def _day_extra(inp, *what: str, today: bool = False) -> dict:
    """hash_extra of a one-day op: the market's definition, the day resolved, and the vintage of what it reads.
    `today`: the op's day defaults to today, so the clock is part of what it depends on."""
    m = K.market(inp.market)
    d = K.data(m)
    out: dict[str, Any] = {"market": K.market_stamp(m)}
    asked = getattr(inp, "day", None) or getattr(inp, "at", None)
    source = getattr(inp, "source", None)
    if source is not None:
        _spec(m, source)  # a source the market does not list is refused before any provider is asked about it
    try:
        day = K.price_day(m, d, asked, source) if "prices" in what or "constraints" in what else asked
    except AgentError:
        day = asked  # the op itself refuses with the reason
    if day is None and today:
        day = dt.datetime.now(dt.timezone.utc).date()
    out["day"] = day.isoformat() if day else None
    out["synthetic"] = K.synthetic_state(m, *what)  # the warning is part of the answer: a new mark is a new run
    if day is not None:
        try:
            if registry.dated(m.id):
                out["market"] = K.market_stamp(registry.on(m.id, day))
        except registry.MarketRegistryError:
            pass  # the op itself refuses with the reason
    for w in what:
        if w == "params":
            out["params"] = K.file_stamp(d.params_dir())
        elif w == "nodes":
            out["nodes"] = K.file_stamp(d.nodes_dir())
        elif w == "terms":
            out["terms"] = _terms_stamp(m, d, [x for x in what if x != "terms"], source)
        else:
            out[w] = K.plain(K.vintage(d, w, day, source))
    return out


def _terms_stamp(m: Market, d, kinds: Sequence[str], source: str | None = None) -> dict:
    """What `hash_extra` stamps of the terms codes a result names (`K.terms_codes`): the codes of each kind of data the
    op reads, and of everything (`data`), with no source, with `source`, and when none is asked with each price source the
    market lists and with all of them, which covers every call an op makes. A package that changes a code changes the
    run hash."""
    if source is not None:
        choices: list[tuple[str, ...]] = [(), (source,)]
    else:
        listed = tuple(_e0_sources(m))
        choices = [(), *((s,) for s in listed), *((listed,) if len(listed) > 1 else ())]
    return {k: [K.terms_codes(d, c, what=k) for c in choices] for k in dict.fromkeys([*kinds, "data"])}


E0_READ = ("prices", "aggregates", "constraints", "params", "terms")  # what `_run_e0` and the provenance read
INCOMPLETE_LIST = ("this market's published constraint list is not complete, so an interval with no row is not read as "
                   "unconstrained and the unconstrained check does not run")


def _day_of(m: Market, d, inp) -> dt.date:
    """The op's day. A source the market does not list is refused here, as `_day_extra` refuses it for the run's hash.
    Asked with no `--source`, a refusal for want of the default source's prices names the market's other sources that
    have prices on file (for that day, when one is asked), so a reader is not left thinking the market has none."""
    if inp.source is not None:
        _spec(m, inp.source)
    try:
        return K.price_day(m, d, inp.day, inp.source)
    except AgentError as e:
        if inp.source is not None or not K.takes(d, "price_days", "price_source"):
            raise
        default = _default_source(m)
        others = []
        for s in _e0_sources(m):
            if s == default:
                continue
            try:
                days = K.days_of(d, s)
            except Exception:  # noqa: BLE001 - a source that cannot be listed is left out of the hint, never raised
                continue
            if days and (inp.day is None or inp.day in set(days)):
                others.append((s, days))
        if not others:
            raise
        named = "; ".join(f"`--source {s}` ({days[0]} to {days[-1]}, {len(days)} days)" for s, days in others)
        raise AgentError(e.code, e.message, f"{e.fix}; prices of another source are on file: {named}",
                         {**e.details, "sources_on_file": [s for s, _ in others]}) from None


def _intervals(frame: pd.DataFrame, col: str) -> list:
    return sorted(pd.unique(frame[col]))


INTERVAL_HELP = ("one interval: its end (ISO, UTC; a time without an offset is read as UTC, whatever the machine's zone) "
                 "or its index in the day, counted from 0 at the first interval of the "
                 "market's operating day (`--help` names each market's clock; `markets decompose` lists the day's ends "
                 "under `intervals`)")


def _pick_interval(asked: str, ivs: list, day: dt.date) -> Any:
    """The one of the day's interval ends `--interval` names: an index counted from 0, or an end in ISO (UTC). An end
    with no offset is UTC, as the help says, never the machine's zone (`astimezone` on a naive time reads it as local)."""
    if asked.strip().lstrip("-").isdigit():
        i = int(asked)
        if not 0 <= i < len(ivs):  # a negative index would wrap to the day's end, which the help never says
            raise AgentError("invalid_input", f"interval index {i} is outside the day's {len(ivs)} intervals, counted from 0",
                             f"use 0 to {len(ivs) - 1}, or an interval end such as {K.iso(ivs[0])}")
        return ivs[i]
    by = {K.iso(t): t for t in ivs}
    want = asked.strip().replace("Z", "+00:00")
    try:
        t = dt.datetime.fromisoformat(want)
        key = K.iso((t.replace(tzinfo=dt.timezone.utc) if t.tzinfo is None else t).astimezone(dt.timezone.utc))
    except ValueError:
        key = want
    if key not in by:
        raise AgentError("not_found", f"no interval ending {asked} on {day}",
                         f"the day's intervals end from {K.iso(ivs[0])} to {K.iso(ivs[-1])}; or give an index")
    return by[key]


def _utc_stamp(t: Any) -> pd.Timestamp:
    """An interval end, comparable whichever frame it came from."""
    s = pd.Timestamp(t)
    return s.tz_localize("UTC") if s.tzinfo is None else s.tz_convert("UTC")


# ---- markets.list --------------------------------------------------------------------------------------------------
class ListIn(Input):
    market: str | None = Field(None, max_length=64, description="one market, described in full (default: every loaded "
                                                                "market, one short row each)")
    full: bool = Field(False, description="every market in full: areas, components, products, requirements, penalty "
                                          "classes, ladder, sources, docs and terms (a few to tens of KB per market)")


# What a short listing row keeps (`markets list` without --full or --market): which market, what data it has and from
# when, and the fields the market packages read from the listing.
SHORT_ROW = ("id", "title", "plugin", "currency", "display_tz", "display_tz_label", "price_sources", "default_source",
             "has", "gives", "price_days", "synthetic", "data_error")


class ListOut(K.Out):
    markets: list[dict] = Field(description="per market: id, title, plug-in, currency (ISO 4217, the one every money "
                                            "figure of that market is in), time zone and its label, its price sources and "
                                            "default, `synthetic` (why its archive is invented test data, or null), "
                                            "`gives` (which members its package has), `has` (which of them hold data, so "
                                            "which ops answer), its price days, and its area ids; with --market or --full, "
                                            "also the areas in full, components, products, requirements, penalty classes, "
                                            "ladder rungs, sources, docs and terms")
    notes: list[str] = Field(default_factory=list, description="how to get the full rows when these are short")


def _gives(d, member: str) -> bool:
    """Whether a market's provider overrides a `MarketData` member (cheap: nothing is read)."""
    from ..data import MarketData

    return getattr(type(getattr(d, "inner", d)), member, None) is not getattr(MarketData, member)


def _has(m: Market) -> dict:
    """Which data the market's package gives, read cheaply (no day's prices or constraints are loaded). A provider
    that fails here is reported on its row; its ops refuse with the reason, and the listing still answers."""
    def safe(f):
        try:
            return f()
        except Exception:
            return None

    try:
        d = K.data(m)
    except Exception as e:  # its DATA() failed: every op on it says so too
        empty = {k: False for k in ("params", "prices", "constraints", "nodes", "archive", "backcast", "mitigation")}
        return {"has": empty, "gives": dict(empty),
                "price_days": {"n": 0, "first": None, "last": None}, "data_error": f"{type(e).__name__}: {e}"}
    days = sorted(safe(d.price_days) or ())
    has = {"params": safe(d.params_dir) is not None, "prices": bool(days) and bool(_e0_sources(m)),
           "constraints": bool(days) and _gives(d, "constraints"),
           "nodes": safe(d.nodes_dir) is not None, "archive": safe(d.archive) is not None,
           "backcast": _gives(d, "hour_model") and safe(d.results_root) is not None,
           "mitigation": _gives(d, "mitigation_cases")}
    gives = {"params": _gives(d, "params_dir"), "prices": _gives(d, "price_days") and _gives(d, "prices"),
             "constraints": _gives(d, "constraints"), "nodes": _gives(d, "nodes_dir"), "archive": _gives(d, "archive"),
             "backcast": _gives(d, "hour_model") and _gives(d, "results_root"), "mitigation": _gives(d, "mitigation_cases")}
    return {"has": has, "gives": gives, "price_days": {"n": len(days), "first": days[0].isoformat() if days else None,
                                       "last": days[-1].isoformat() if days else None}}


def _terms_of(m: Market) -> list[str]:
    """Every terms code of a market's data (`MarketData.terms("data")`); empty when its package states none or its
    provider fails (the listing still answers, and that market's row says so through `data_error`)."""
    try:
        return K.terms_codes(K.data(m))
    except AgentError:
        return []


def describe(m: Market) -> dict:
    default_source = _default_source(m)
    out = {"id": m.id, "title": m.title, "plugin": registry.owners().get(m.id), "display_tz": m.display_tz,
           "display_tz_label": K.tz_label(m.display_tz), "currency_key": m.currency_key,
           "areas": [{"id": a.id, "interconnection": a.interconnection, "energy_name": a.energy_name,
                      "reference_da": {"kind": a.reference_da.kind, "bus": a.reference_da.bus,
                                       "weights": a.reference_da.weights},
                      "reference_rt": {"kind": a.reference_rt.kind, "bus": a.reference_rt.bus,
                                       "weights": a.reference_rt.weights}} for a in m.areas],
           "time_base": m.time_base,
           "links": [{"id": x.id, "kind": x.kind, "a": x.a, "b": x.b} for x in m.links],
           "components": [{"id": c.id, "sources": dict(c.source_names), "sign": dict(c.sign)} for c in m.components],
           "products": [{"id": p.id, "direction": p.direction, "response_min": p.response_min} for p in m.products],
           "requirements": [{"id": r.id, "products": sorted(r.products), "locations": r.locations, "sense": r.sense,
                             "quantity": r.quantity, "curve": r.curve, "kind": r.kind} for r in m.requirements],
           "penalty_classes": [{"id": p.id, "basis": p.basis, "bands": [list(b) for b in p.bands],
                                "band_keys": [list(b) for b in p.band_keys], "external": p.external} for p in m.penalty_classes],
           "ladder": [{"id": r.id, "metric": r.metric, "bar": r.bar} for r in m.ladder],
           "price_sources": _e0_sources(m), "default_source": default_source, "sources": list(m.sources),
           "docs": list(m.docs), "terms": _terms_of(m)}
    out.update(_has(m))
    last = out["price_days"]["last"]
    out["currency"] = K.market_currency(m, dt.date.fromisoformat(last) if last else None)
    out["synthetic"] = K.synthetic_state(m, "prices")[1]
    return out


def run_list(inp: ListIn, ctx) -> dict:
    ms = [K.market(inp.market)] if inp.market else list(registry.markets().values())
    terms = sorted({c for m in ms for c in _terms_of(m)})
    prov = K.provenance(ctx, ms[0] if inp.market else None, {"registry": [K.market_stamp(m) for m in ms]}, terms, reads=())
    prov.update(K.synthetic_across([(m.id, K.synthetic_state(m, "prices")) for m in ms]))
    prov["basis"] = K.basis_of(prov["inferred"], prov["synthetic"])
    rows = [describe(m) for m in ms]
    notes = []
    if not (inp.full or inp.market):
        rows = [{**{k: r[k] for k in SHORT_ROW if k in r}, "areas": [a["id"] for a in r["areas"]]} for r in rows]
        notes.append(f"one short row per market: `{K.C} markets list --market <id>` describes one market in full (areas, "
                     "components and signs, products, requirements, penalty classes, ladder, sources, terms), and "
                     "`--full` every one")
    return {"markets": K.plain(rows), "notes": notes, "provenance": prov}


def _list_extra(inp: ListIn) -> dict:
    return {"markets": [K.market_stamp(m) for m in registry.markets().values()],
            "has": [_has(m) for m in registry.markets().values()],
            "terms": [_terms_of(m) for m in registry.markets().values()],
            "synthetic": [[m.id, K.synthetic_state(m, "prices")] for m in registry.markets().values()]}


register(K.MarketOp("markets.list", "The loaded markets: one short row each (which data its package gives, so which "
            "markets.* ops answer, its price sources and days); `--market <id>` describes one in full (areas, components "
            "and signs, products, requirements, ladder) and `--full` every one. " + K.ALL_NOTES, ListIn, run_list, output=ListOut, group=GROUP,
            side_effects=False, hash_extra=_list_extra,
            narrow=("market",),  # a listing cut by a server's size cap: its fix names `--market` (the core's Op.narrow)
            examples=["chatlmp markets list  # one short row per market", "chatlmp markets list --market pjm  # one in full",
                      "chatlmp markets list --full"],
            next=["chatlmp markets guide --market <id>", "chatlmp markets decompose --market <id>",
                  "chatlmp markets params --market <id>"]))


# ---- markets.decompose ---------------------------------------------------------------------------------------------
class DecomposeIn(DayIn):
    interval: str | None = Field(None, max_length=40, description=INTERVAL_HELP + " (default: the interval with the widest "
                                                                                 "congestion spread)")
    location: str | None = Field(None, max_length=128, description="only locations whose id contains this text, in any case (hub matches hub.WESTERN)")


CURRENCY_HELP = "ISO 4217 code every price and money figure in this result is in: the market's own, never converted"


class DecomposeOut(K.Out):
    market: str
    day: str
    source: str
    currency: str = Field(description=CURRENCY_HELP)
    ok: bool = Field(description="E0 passes: the identity, one energy price per area-interval, the aggregates")
    reasons: list[str] = Field(description="what failed and where, in words (empty when E0 passes)")
    notes: list[str]
    issues: list[str] = Field(default_factory=list, description="what the market's adapter found odd in the files")
    rows: int = Field(description="location-intervals read")
    components: list[str] = Field(description="the canonical components, in the market's order")
    identity: dict | None = Field(description="rows scored, failures, the largest |residual| and the tolerance; "
                                              "None when a component is implied")
    energy: dict = Field(description="one energy price per area-interval: groups, failures, the largest spread")
    aggregates: list[dict] = Field(description="each aggregate recomputed from its members: status and residual; "
                                               "`present` (fewest members with a price) against `members` (defined), "
                                               "and `unchecked` intervals, left out because members were missing")
    intervals: list[str] = Field(description="the day's interval ends (UTC)")
    energy_series: list[dict] = Field(description="per area: the energy price at each of `intervals`")
    interval: str = Field(description="the interval `locations` shows")
    locations: list[dict] = Field(description="per location at `interval`: area, LMP and each component in canonical "
                                              "sign, largest |congestion| first")
    day_range: dict = Field(description="per component: the day's min, mean and max over every location-interval of the "
                                        "market, whichever --location was asked")


def run_decompose(inp: DecomposeIn, ctx) -> dict:
    m = K.market(inp.market)
    d = K.data(m)
    day = _day_of(m, d, inp)
    m = _on_day(m, d, day)
    spec, frame, rep, cons, notes, problems, issues = _run_e0(m, d, day, inp.source)
    can = rep.canonical
    comps = [c.id for c in m.components if c.id in can]
    ivs = _intervals(can, "interval_end")
    if inp.interval is None:
        spread = can.groupby("interval_end")["congestion"].agg(lambda s: s.max() - s.min()) if "congestion" in can \
            else pd.Series(dtype=float)
        pick = spread.idxmax() if len(spread) and spread.max() > 0 else ivs[-1]
    else:
        pick = _pick_interval(inp.interval, ivs, day)
    at = can[can["interval_end"] == pick]
    if inp.location:
        at = at[at["location"].astype(str).str.contains(inp.location, regex=False, case=False)]
        if not len(at):
            notes.append(f"no location id contains {inp.location!r} at this interval: --location matches part of the id, in any case, "
                         "and a location with no price row in this source is not listed")
    order = at["congestion"].abs().sort_values(ascending=False).index if "congestion" in at else at.index
    rows = []
    for _, r in at.loc[order].head(inp.limit).iterrows():
        rows.append({"location": str(r["location"]), "area": str(r["area"]), "lmp": num(r["lmp"]),
                     **{c: num(r[c]) for c in comps}})
    es = rep.energy_series
    series = []
    if len(es):
        for area, g in es.groupby("area", sort=True):
            v = g.set_index("interval_end")["energy"].reindex(ivs)
            series.append({"area": str(area), "energy": [num(x) for x in v]})
    rng = {c: {"min": num(can[c].min()), "mean": num(can[c].mean()), "max": num(can[c].max())} for c in ["lmp", *comps]}
    ident = rep.identity
    out = {"market": m.id, "day": day.isoformat(), "source": spec.source, "currency": m.currency, "ok": rep.ok and not problems,
           "reasons": [*rep.reasons, *problems],
           "notes": [*notes, *rep.notes], "issues": issues[:50], "rows": rep.rows, "components": comps,
           "identity": None if ident is None else {"rows": ident.rows, "failures": ident.failures,
                                                   "max_abs": num(ident.max_abs, 4),
                                                   "tolerance": num(ident.tolerance, 6), "skipped": ident.skipped},
           "energy": {"groups": rep.energy.groups, "failures": rep.energy.failures,
                      "max_spread": num(rep.energy.max_spread, 4), "allowed": num(rep.energy.allowed, 6)},
           "aggregates": [{"id": a.id, "members": a.members, "present": a.present, "intervals": a.intervals,
                           "unchecked": a.unchecked, "status": a.status, "max_abs": num(a.max_abs, 4), "reason": a.reason}
                          for a in rep.aggregates],
           "intervals": [K.iso(t) for t in ivs], "energy_series": series, "interval": K.iso(pick),
           "locations": rows, "day_range": rng}
    out["provenance"] = K.provenance(ctx, m, {"day": day, "source": spec.source,
                                              "prices": K.vintage(d, "prices", day, spec.source)},
                                     K.terms_codes(d, [spec.source], ("prices", "constraints")), reads=("prices", "constraints"))
    return K.plain(out)


register(K.MarketOp("markets.decompose", "E0 on one day of a market's published prices: the component identity, one energy "
            "price per area, the aggregates, and every location's components. Nothing here is inferred. " +
            K.ALL_NOTES, DecomposeIn, run_decompose,
            output=DecomposeOut, group=GROUP, side_effects=False, more=K.interval_counts,
            hash_extra=lambda inp: _day_extra(inp, *E0_READ),
            examples=["chatlmp markets decompose --market pjm", "chatlmp markets decompose --market pjm --day 2026-01-05 "
                      "--interval 17 --limit 50", "chatlmp markets decompose --market nyiso --location ZONE",
                      "chatlmp markets decompose --market caiso --source rtd_lmp  # another of the sources `markets list` names"],
            next=["chatlmp markets sf --market <id> --day <day>", "chatlmp markets losses --market <id> --day <day>",
                  "chatlmp markets backcast --market <id> --rung E0"]))


# ---- markets.constraints -------------------------------------------------------------------------------------------
class ConstraintsIn(MarketIn):
    day: dt.date | None = Field(None, description=DAY_HELP)
    source: str | None = Field(None, max_length=128, description=SOURCE_HELP)
    constraint: str | None = Field(None, max_length=200, description="only constraints whose id contains this text")
    interval: str | None = Field(None, max_length=40, description=INTERVAL_HELP + "; adds `at_interval`, what bound in it")
    limit: int = Field(20, ge=1, le=100000, description="constraints shown, largest shadow-price mass first")


class ConstraintsOut(K.Out):
    market: str
    day: str
    currency: str = Field(description=CURRENCY_HELP)
    shadow_sign: int = Field(description="posted × shadow_sign = canonical μ ≥ 0 (NYISO posts −μ: −1)")
    intervals: int = Field(description="intervals of the day with at least one binding constraint")
    binding_rows: int = Field(description="rows of the day's table, one per constraint per interval: a constraint that bound "
                                          "in 6 intervals counts 6")
    penalty_priced_rows: int = Field(description="binding rows whose shadow price a penalty band set")
    m2m_rows: int | None = Field(None, description="binding rows the market marks as market-to-market; null when its "
                                                   "constraint table has no `m2m` column")
    interval: str | None = Field(None, description="with --interval: the interval end shown in `at_interval` (ISO, UTC)")
    interval_index: int | None = Field(None, description="with --interval: its index in the day, counted from 0")
    intervals_in_day: int | None = Field(None, description="with --interval: how many intervals the source's day has")
    at_interval: list[dict] | None = Field(None, description="with --interval: what bound in that interval, largest |μ| first: "
                                                             "constraint, μ (the shadow price per MWh in `currency`, canonical "
                                                             "sign), the posted shadow price, limit, penalty class if a band set "
                                                             "it, and m2m; empty when nothing bound")
    issues: list[str] = Field(default_factory=list, description="what the market's adapter found odd in the files")
    penalty_prices: list[dict] = Field(description="the market's penalty classes and their band prices (per MW, in `currency`)")
    penalty_flag_basis: str = Field(description="`posted` (the market publishes the flag) or `price_match` (a shadow "
                                                "price within the rung's tolerance of a band price)")
    notes: list[str]
    constraints: list[dict] = Field(description="per constraint over the whole day: intervals bound, shadow-price mass Σμ, max "
                                                "and mean μ (μ is the shadow price per MWh in `currency`), "
                                                "penalty-priced intervals and the class whose band set them, limits, "
                                                "m2m (intervals marked market-to-market; null when the table has no such "
                                                "column)")
    total: int = Field(description="constraints that bound on the day (before --constraint and --limit)")


def _penalty(m: Market, mu: float, cls: str | None, tol: float) -> str | None:
    """The penalty class whose band price set |μ| (within `tol`), or None. An external or collective class has no band
    price to match; such a class needs the market to post the flag (`penalty_priced`)."""
    classes = [p for p in m.penalty_classes if (cls is None or p.id == cls) and not p.external and not p.collective] or \
        [p for p in m.penalty_classes if not p.external and not p.collective]
    for p in classes:
        for _, price in p.bands:
            if abs(abs(mu) - abs(price)) <= tol:
                return p.id
    return None


def _is_true(v: Any) -> bool:
    """A flag cell: true only when the table says so (a blank is not a yes, and neither is the text "N")."""
    if isinstance(v, str):
        return v.strip().lower() in ("1", "true", "t", "y", "yes")
    return False if v is None or pd.isna(v) else bool(v)


def run_constraints(inp: ConstraintsIn, ctx) -> dict:
    from ..backcast import e1_spec
    from ..backcast.e1 import SIGN_BEARING, _says_no

    m = K.market(inp.market)
    d = K.data(m)
    day = _day_of(m, d, inp)
    m = _on_day(m, d, day)
    issues: list[str] = []
    cons = _constraints(m, d, day, required=True, source=inp.source or _default_source(m), issues=issues)
    e1 = e1_spec(m, inp.source or _default_source(m))
    sign = e1.shadow_sign
    has_m2m = "m2m" in cons
    rows = []
    flagged_rows = 0
    posted = "penalty_priced" in cons and cons["penalty_priced"].notna().any()
    by: dict[str, dict] = {}
    pick = ivs = spec = want = None  # with --interval: what the index counts, the same day's intervals as `markets decompose`
    at_interval: list[dict] = []
    if inp.interval is not None:
        spec, frame = _prices(m, d, day, inp.source, issues)
        ivs = _intervals(frame, spec.interval)
        pick = _pick_interval(inp.interval, ivs, day)
        want = _utc_stamp(pick)
    for r in cons.to_dict("records"):
        mu = sign * float(r["shadow_price"])
        if "penalty_priced" in r and r["penalty_priced"] is not None and not pd.isna(r["penalty_priced"]):
            cls = r.get("penalty_class") if isinstance(r.get("penalty_class"), str) else None
            hit = (cls or "published") if _is_true(r["penalty_priced"]) else None  # text "N" or "False" is a no
        else:
            hit = _penalty(m, mu, r.get("penalty_class") if isinstance(r.get("penalty_class"), str) else None,
                           e1.penalty_tolerance)
        flagged_rows += hit is not None
        if want is not None and _utc_stamp(r["interval_end"]) == want and (not inp.constraint or inp.constraint in str(r["constraint"])):
            at_interval.append({"constraint": str(r["constraint"]), "mu": num(mu), "shadow_price": num(r["shadow_price"]),
                                "limit": num(r["limit"]) if "limit" in r else None, "penalty_class": hit,
                                "m2m": _is_true(r["m2m"]) if has_m2m else None})
        e = by.setdefault(str(r["constraint"]), {"constraint": str(r["constraint"]), "intervals": 0, "mass": 0.0,
                                                 "max_mu": 0.0, "penalty_priced": 0, "penalty_class": None,
                                                 "limits": [], "m2m": 0 if has_m2m else None})
        if has_m2m and _is_true(r["m2m"]):
            e["m2m"] += 1
        e["intervals"] += 1
        e["mass"] += abs(mu)
        e["max_mu"] = max(e["max_mu"], abs(mu))
        if hit is not None:
            e["penalty_priced"] += 1
            e["penalty_class"] = e["penalty_class"] or hit
        if "limit" in r and num(r["limit"]) is not None:
            e["limits"].append(float(r["limit"]))
        rows.append(r)
    total = len(by)
    unsigned: list[str] = []
    if SIGN_BEARING in cons:
        n = int(cons[SIGN_BEARING].map(_says_no).sum())
        if n:
            unsigned.append(f"{n} binding row(s) are marked as having no canonical sign: shown here, left out of E1")
    items = sorted(by.values(), key=lambda e: -e["mass"])
    if inp.constraint:
        items = [e for e in items if inp.constraint in e["constraint"]]
    shown = []
    for e in items[: inp.limit]:
        lim = e.pop("limits")
        shown.append({**e, "mass": num(e["mass"]), "max_mu": num(e["max_mu"]),
                      "mean_mu": num(e["mass"] / e["intervals"]) if e["intervals"] else None,
                      "limit_min": num(min(lim)) if lim else None, "limit_max": num(max(lim)) if lim else None})
    at_interval.sort(key=lambda a: -abs(a["mu"] or 0.0))
    shown_at = {} if pick is None else {"interval": K.iso(pick), "interval_index": ivs.index(pick), "intervals_in_day": len(ivs),
                                        "at_interval": at_interval[: inp.limit]}  # before the day's list: it is what was asked
    out = {"market": m.id, "day": day.isoformat(), "currency": m.currency, "shadow_sign": sign,
           "intervals": int(cons["interval_end"].nunique()) if len(cons) else 0, "binding_rows": len(rows),
           "penalty_priced_rows": int(flagged_rows),
           "m2m_rows": sum(_is_true(r["m2m"]) for r in rows) if has_m2m else None, **shown_at, "issues": issues[:50],
           "penalty_prices": [{"class": p.id, "basis": p.basis, "prices": [num(b[1]) for b in p.bands],
                               "external": p.external} for p in m.penalty_classes],
           "penalty_flag_basis": "posted" if posted else "price_match",
           "notes": unsigned + ([] if posted or not m.penalty_classes else [
               f"penalty-priced flags are a match within {money(m.currency, e1.penalty_tolerance, 'g')} of a band price: a market that "
               "relaxes a limit to the flow prices just inside it, and an external or collective class has no band "
               "price to match, so post `penalty_priced` where that happens"]),
           "constraints": shown, "total": total}
    if pick is not None and not at_interval:
        out["notes"] = [*out["notes"], (f"nothing bound in the interval ending {K.iso(pick)}" if spec.constraints_complete else
                        f"no row for the interval ending {K.iso(pick)}, but this market's published list is not complete: an "
                        "interval with no row is not read as unconstrained")]
    prov_read = {"day": day, "source": inp.source, "constraints": K.vintage(d, "constraints", day, inp.source)}
    if pick is not None:
        prov_read["prices"] = K.vintage(d, "prices", day, spec.source)
    read = ("constraints", *(("prices",) if pick is not None else ()))
    out["provenance"] = K.provenance(ctx, m, prov_read, K.terms_codes(d, [inp.source] if inp.source else (), read), reads=read)
    return K.plain(out)


register(K.MarketOp("markets.constraints", "A day's binding constraints of a market: shadow prices per constraint over the "
            "whole day, flagged where a penalty band (not redispatch) set the price. `--interval` adds `at_interval`, what "
            "bound in that one interval. " + K.ALL_NOTES, ConstraintsIn,
            run_constraints,
            output=ConstraintsOut, group=GROUP, side_effects=False, more=K.interval_counts,
            hash_extra=lambda inp: _day_extra(inp, "constraints", "params", "terms", *(("prices",) if inp.interval is not None else ())),
            examples=["chatlmp markets constraints --market spp", "chatlmp markets constraints --market spp --day "
                      "2026-01-05 --constraint FG --limit 50", "chatlmp markets constraints --market nyiso --source realtime_gen",
                      "chatlmp markets constraints --market spp --day 2026-01-05 --interval 17"],
            next=["chatlmp markets sf --market <id> --day <day>", "chatlmp markets params --market <id> --prefix penalty."]))


# ---- markets.losses ------------------------------------------------------------------------------------------------
class LossesOut(K.Out):
    market: str
    day: str
    source: str
    currency: str = Field(description=CURRENCY_HELP)
    references: list[dict] = Field(description="each area's day-ahead reference (a bus or a weight set): ℓ is against it")
    locations: list[dict] = Field(description="per location: ℓ (median over the training intervals), its spread "
                                              "(IQR), identified values n, area and, where the node registry places "
                                              "it, lon and lat; largest |ℓ| first")
    total: int
    placed: int = Field(description="locations with coordinates (the map layer)")
    heldout: dict = Field(description="|published − reproduced loss| on held-out intervals: n, median, p99, max (in `currency`)")
    ok: bool = Field(description="E0 passed on this day's prices; false means these factors come from data that failed it")
    reasons: list[str] = Field(description="why E0 failed on this day, in words (empty when `ok`)")
    notes: list[str]
    issues: list[str] = Field(default_factory=list, description="what the market's adapter found odd in the files")


def _coords(m: Market, d, day: dt.date) -> dict[str, tuple[float, float]]:
    nd = d.nodes_dir()
    if nd is None:
        return {}
    from ..nodes.registry import load

    try:
        reg = load(nd, market=m.id)
    except Exception:
        return {}
    return {n.id: (n.lon, n.lat) for n in reg.nodes_on(day) if n.lon is not None and n.lat is not None}


def run_losses(inp: DayIn, ctx) -> dict:
    from ..backcast import e1_spec
    from ..infer import fit_losses, pivot

    m = K.market(inp.market)
    d = K.data(m)
    if not any(c.id == "loss" for c in m.components):
        raise K.refuse(m, "loss component", "Market.components",
                       "its prices carry no marginal-loss component, so ℓ is 0 everywhere (ERCOT's are lossless)")
    day = _day_of(m, d, inp)
    m = _on_day(m, d, day)
    spec, frame, rep, cons, notes, problems, issues = _run_e0(m, d, day, inp.source)
    can = rep.canonical
    if "loss" not in can or "energy" not in can:
        raise K.refuse(m, "loss and energy components in its canonical prices", "the E0 rung of Market.ladder")
    e1 = e1_spec(m, spec.source)
    ivs = _intervals(can, "interval_end")
    L = pivot(can, "loss", intervals=ivs)
    E = pivot(can, "energy", intervals=ivs, locations=L.locations)
    ex = None
    if bool(np.any(rep.clipped)):
        ex = pivot(can.assign(_x=np.asarray(rep.clipped, dtype=float)), "_x", intervals=ivs,
                   locations=L.locations).values > 0.5
        notes.append(f"{int(ex.sum())} clipped location-intervals left out (their loss was re-split)")
    f = fit_losses(L.values, E.values, L.locations, min_energy=e1.min_energy, exclude=ex)
    area = can.drop_duplicates("location").set_index("location")["area"].astype(str).to_dict()
    xy = _coords(m, d, day)
    rows = []
    for i, loc in enumerate(f.locations):
        lon, lat = xy.get(loc, (None, None))
        rows.append({"location": loc, "area": area.get(loc), "ell": num(f.ell[i], 6), "iqr": num(f.spread[i], 6),
                     "n": int(f.n[i]), "lon": num(lon, 5), "lat": num(lat, 5)})
    rows.sort(key=lambda r: -abs(r["ell"]) if r["ell"] is not None else 1.0)
    if f.unidentified:
        notes.append(f"{len(f.unidentified)} location(s) have no identified ℓ (energy price below {money(m.currency, e1.min_energy, 'g')})")
    if not xy:
        notes.append("no coordinates: the market's package gives no node registry with lon/lat (MarketData.nodes_dir)")
    out = {"market": m.id, "day": day.isoformat(), "source": spec.source, "currency": m.currency,
           "references": [{"area": a.id, "kind": a.reference_da.kind, "bus": a.reference_da.bus,
                           "weights": a.reference_da.weights,
                           "real_time": {"kind": a.reference_rt.kind, "bus": a.reference_rt.bus,
                                         "weights": a.reference_rt.weights}} for a in m.areas],
           "locations": rows[: inp.limit], "total": len(rows), "placed": sum(r["lon"] is not None for r in rows),
           "heldout": K.stats(f.heldout), "ok": rep.ok and not problems, "reasons": [*rep.reasons, *problems],
           "notes": notes, "issues": issues[:50]}
    out["provenance"] = K.provenance(ctx, m, {"day": day, "source": spec.source, "prices": K.vintage(d, "prices", day, spec.source),
                                              "nodes": K.file_stamp(d.nodes_dir()) is not None},
                                     K.terms_codes(d, [spec.source], ("prices", "constraints", "nodes")),
                                     reads=("prices", "constraints"),
                                     inferred=["loss factors ℓ, from the published loss and energy components"])
    return K.plain(out)


register(K.MarketOp("markets.losses", "Marginal-loss factors ℓ per location on one day, from the published loss components "
            "(ℓ = −loss/energy), with coordinates for the map where the node registry has them. " +
            K.ALL_NOTES, DayIn, run_losses,
            output=LossesOut, group=GROUP, side_effects=False,
            hash_extra=lambda inp: _day_extra(inp, *E0_READ, "nodes"),
            examples=["chatlmp markets losses --market miso", "chatlmp markets losses --market miso --day 2026-01-05 "
                      "--limit 500"],
            next=["chatlmp markets sf --market <id> --day <day>", "chatlmp markets nodes --market <id>"]))


# ---- markets.sf ----------------------------------------------------------------------------------------------------
class SfIn(DayIn):
    constraint: str | None = Field(None, max_length=200, description="one constraint: every location's shift factor")


class SfOut(K.Out):
    market: str
    day: str
    source: str
    currency: str = Field(description=CURRENCY_HELP)
    ok: bool | None = Field(description="E1 passes: held-out congestion (and loss) residuals within the bars, identified; "
                                        "null: NOT CHECKED, the congestion check had nothing to test (no constraint "
                                        "bound, none could be held out, or it is report-only)")
    reasons: list[str]
    notes: list[str]
    method: str = Field(description="regress (fit on training intervals, score held-out) or projection")
    intervals: int
    locations: int
    congestion: dict = Field(description="|residual| of the congestion component: scope, n, median, p99, max")
    loss: dict | None
    identifiability: dict = Field(description="rank, condition, never-binding, unidentified and collinear constraints")
    constraints: list[dict] = Field(description="per constraint: shadow-price mass, intervals bound, identified, "
                                                "unidentified_at (locations with no value where it binds: their sf is "
                                                "null, never 0), and the locations with the largest |SF| (all with "
                                                "--constraint)")
    issues: list[str] = Field(default_factory=list, description="what the market's adapter found odd in the files")


def run_sf(inp: SfIn, ctx) -> dict:
    from ..backcast import check_e1, e1_spec

    m = K.market(inp.market)
    d = K.data(m)
    day = _day_of(m, d, inp)
    m = _on_day(m, d, day)
    spec, frame, rep, cons, notes, problems, issues = _run_e0(m, d, day, inp.source)
    if cons is None:
        raise K.refuse(m, f"binding constraints on {day}", _constraints_member(m, d, spec.source), day=day, source=spec.source)
    base = {"market": m.id, "day": day.isoformat(), "source": spec.source, "currency": m.currency, "issues": issues[:50]}
    prov = K.provenance(ctx, m, {"day": day, "source": spec.source, "prices": K.vintage(d, "prices", day, spec.source),
                                 "constraints": K.vintage(d, "constraints", day, spec.source)},
                        K.terms_codes(d, [spec.source], ("prices", "constraints")), reads=("prices", "constraints"),
                        inferred=["shift factors, from the published congestion components and shadow prices"])
    e1spec = e1_spec(m, spec.source)
    e0_reasons = [*(f"E0 failed on these prices: {x}" for x in rep.reasons), *problems]
    if not len(cons):
        congestion = float(rep.canonical["congestion"].abs().max()) if "congestion" in rep.canonical else 0.0
        reasons = list(e0_reasons)
        if congestion > e1spec.congestion_p99:
            found = f"no constraint bound on {day}, but its prices carry congestion up to {money(m.currency, congestion)}"
            if spec.constraints_complete:
                reasons.append(f"{found}: the market's binding-constraint table is incomplete")
            else:
                notes.append(found)
        return K.plain({**base, "ok": False if reasons else None, "reasons": reasons,
                        "notes": [*notes, f"congestion: not checked: no constraint bound on {day}, so there is no shift "
                                          "factor to test"],
                        "method": e1spec.method, "intervals": 0, "locations": 0, "congestion": {"scope": "none", "n": 0},
                        "loss": None, "identifiability": {}, "constraints": [], "provenance": prov})
    before, pooled = _e1_before(K.market(inp.market), d, day, spec.source, e1spec.pool_days)
    notes.extend(pooled)
    if before:
        prov["read"]["pooled"] = _pooled_read(d, _pool_days(d, day, spec.source, e1spec.pool_days), spec.source)
    try:
        e1 = check_e1(m, e1spec, rep, cons, before=before)
    except ValueError as e:
        raise K.refuse(m, "E1 configuration it needs", "the E1 rung of Market.ladder", str(e)) from None
    sign = e1spec.shadow_sign
    mass = cons.assign(_mu=sign * cons["shadow_price"].astype(float)).groupby("constraint")["_mu"]
    ident = e1.identifiability
    sf = e1.fit.sf
    locs = e1.fit.locations
    unpinned_at: dict[str, list[str]] = {}  # a regression's factors a location's own values do not identify: null
    for loc, k in getattr(e1.fit, "unidentified_at", ()):
        unpinned_at.setdefault(k, []).append(loc)
    items = []
    for j, k in enumerate(e1.fit.keys):
        if inp.constraint and inp.constraint not in k:
            continue
        col = sf[:, j]
        order = np.argsort(-np.abs(np.nan_to_num(col)))
        top = order if inp.constraint else order[: min(inp.limit, len(order))]
        items.append({"constraint": k, "mass": num(mass.sum().get(k, 0.0)), "intervals": int(mass.size().get(k, 0)),
                      "identified": k not in ident.unidentified, "unidentified_at": sorted(unpinned_at.get(k, [])),
                      "sf": [{"location": locs[i], "sf": num(col[i], 4)} for i in top]})
    items.sort(key=lambda e: -(e["mass"] or 0.0))
    out = {**base, "ok": False if e0_reasons else e1.ok, "reasons": [*e0_reasons, *e1.reasons], "notes": [*notes, *e1.notes],
           "method": e1.method,
           "intervals": e1.intervals, "locations": e1.locations, "congestion": K.rounded(dict(e1.congestion)),
           "loss": K.rounded(dict(e1.loss)) if e1.loss else None,
           "identifiability": {"rank": ident.rank, "constraints": ident.constraints,
                               "condition": num(ident.condition, 3), "never_binding": list(ident.never_binding),
                               "unidentified": list(ident.unidentified),
                               "collinear": [[a, b, num(r, 4)] for a, b, r in ident.collinear]},
           "constraints": items if inp.constraint else items[: inp.limit], "provenance": prov}
    return K.plain(out)


def _pool_days(d, day: dt.date, source: str | None, k: int) -> list[dt.date]:
    """The k − 1 price days before `day` that E1 fits with it (`E1Spec.pool_days`)."""
    return [x for x in K.days_of(d, source) if x < day][-(k - 1):] if k > 1 else []


def _pooled_read(d, days: Sequence[dt.date], source: str | None) -> list[dict]:
    """What a pooled E1 read of its earlier days, as their vintages: part of the result's provenance and job key. The
    aggregates count too: they decide whether a day's E0 passed, and so whether it is pooled."""
    return [{"day": x.isoformat(), **{w: K.plain(K.vintage(d, w, x, source)) for w in ("prices", "aggregates", "constraints")}}
            for x in days]


def _e1_before(base: Market, d, day: dt.date, source: str | None, k: int,
               ran: dict | None = None) -> tuple[list[tuple], list[str]]:
    """The (E0 report, binding constraints) of the earlier days E1 pools with `day` (`E1Spec.pool_days` = k), and notes
    naming the days pooled and any it could not use. `ran` holds `_run_e0` results already read, by day."""
    pairs, used, skipped = [], [], []
    for x in _pool_days(d, day, source, k):
        got = (ran or {}).get(x)
        if got is None:
            try:
                got = _run_e0(_on_day(base, d, x), d, x, source)
            except AgentError as e:
                skipped.append(f"{x} ({e.message})")
                continue
            if ran is not None:
                ran[x] = got
        rep, cons, problems = got[2], got[3], got[5]
        if rep.reasons or problems:  # as the ops judge the day itself: its E0 failed
            skipped.append(f"{x} (its E0 failed: {(list(rep.reasons) or list(problems))[0]})")
        elif cons is None:
            skipped.append(f"{x} (no binding-constraint table)")
        else:
            pairs.append((rep, cons))
            used.append(x)
    notes = []
    if used:
        notes.append(f"E1 pooled the price day(s) {', '.join(map(str, used))} before this one (E1Spec.pool_days={k}): "
                     "their intervals train the shift factors and are not scored")
    if skipped:
        notes.append(f"E1 could not pool {'; '.join(skipped)}")
    return pairs, notes


def _sf_extra(inp) -> dict:
    """`markets.sf`'s job key: the day's reads, and with `pool_days` the earlier days' vintages too."""
    out = _day_extra(inp, *E0_READ)
    try:
        from ..backcast import e1_spec

        m = K.market(inp.market)
        d = K.data(m)
        source = _spec(m, inp.source).source
        k = e1_spec(m, source).pool_days
        if k > 1 and out.get("day"):
            out["pooled"] = _pooled_read(d, _pool_days(d, dt.date.fromisoformat(out["day"]), source, k), source)
    except (AgentError, ValueError):
        pass  # the op itself refuses with the reason
    return out


register(K.MarketOp("markets.sf", "E1 on one day: shift factors at the point from the published congestion components and "
            "shadow prices, identifiability, and held-out residuals. " +
            K.ALL_NOTES, SfIn, run_sf, output=SfOut, group=GROUP,
            side_effects=False, hash_extra=_sf_extra,
            examples=["chatlmp markets sf --market pjm", "chatlmp markets sf --market pjm --day 2026-01-05 "
                      "--constraint C1"],
            next=["chatlmp markets constraints --market <id> --day <day>",
                  "chatlmp markets backcast --market <id> --rung E1"]))


# ---- markets.nodes -------------------------------------------------------------------------------------------------
class NodesIn(MarketIn):
    day: dt.date | None = Field(None, description="the day the registry is read on (default: today, UTC)")
    q: str | None = Field(None, max_length=128, description="only nodes whose id, name or station contains this text")
    kind: str | None = Field(None, max_length=32, description="only nodes of this kind (pnode, bus, gen, …)")
    limit: int = Field(20, ge=1, le=100000, description="nodes and aggregates shown")


class NodesOut(K.Out):
    market: str
    day: str
    nodes: int
    by_kind: dict
    placed: int = Field(description="nodes with coordinates")
    matches: list[dict] = Field(description="the nodes shown: id, kind, name, station, kV, area, lon, lat")
    aggregates: list[dict] = Field(description="aggregates on the day: id, kind, rule, title, members")
    notes: list[str] = Field(default_factory=list, description="a fixed aggregate whose weights do not sum to 1 on the "
                                                               "day (a member ended or joined without new weights)")


def run_nodes(inp: NodesIn, ctx) -> dict:
    from ..nodes.registry import WEIGHT_TOL, RegistryError, load

    m = K.market(inp.market)
    d = K.data(m)
    nd = d.nodes_dir()
    if nd is None:
        raise K.refuse(m, "node registry", "nodes_dir()")
    try:
        reg = load(nd, market=m.id)
    except RegistryError as e:
        raise AgentError("unavailable", f"market {m.id!r}: its node registry does not load ({len(e.errors)} "
                         "error(s))", "fix the rows its package ships (chatlmp_markets.nodes.registry.load lists "
                         "them)", {"errors": e.errors[:20]}) from None
    except FileNotFoundError as e:
        raise K.refuse(m, "node registry files", "nodes_dir()", str(e)) from None
    day = inp.day or dt.datetime.now(dt.timezone.utc).date()
    nodes = reg.nodes_on(day)
    by_kind: dict[str, int] = {}
    for n in nodes:
        by_kind[n.kind] = by_kind.get(n.kind, 0) + 1
    sel = [n for n in nodes if (inp.kind is None or n.kind == inp.kind) and
           (inp.q is None or any(inp.q.lower() in (x or "").lower() for x in (n.id, n.name, n.station)))]
    aggs = reg.aggregates_on(day)
    out = {"market": m.id, "day": day.isoformat(), "nodes": len(nodes), "by_kind": by_kind,
           "placed": sum(n.lon is not None and n.lat is not None for n in nodes),
           "matches": [{"id": n.id, "kind": n.kind, "name": n.name, "station": n.station, "kv": num(n.kv, 1),
                        "area": n.area, "lon": num(n.lon, 5), "lat": num(n.lat, 5)} for n in sel[: inp.limit]],
           "aggregates": [{"id": a.id, "kind": a.kind, "rule": a.rule, "title": a.title,
                           "members": len(reg.members(a.id, day))} for a in aggs[: inp.limit]]}
    notes = []
    for a in (x for x in aggs if x.rule == "fixed"):
        w = reg.weights(a.id, day)
        if w and abs(sum(w.values()) - 1.0) > WEIGHT_TOL:
            notes.append(f"aggregate {a.id}: its fixed weights sum to {sum(w.values()):.6g} on {day}, not 1, so "
                         "Σ weight · LMP over its members is not its price (a member ended or joined without new "
                         "weights?); the registry gives them as published")
    if notes:
        out["notes"] = notes
    out["provenance"] = K.provenance(ctx, m, {"day": day, "nodes": K.file_stamp(nd) is not None},
                                     K.terms_codes(d, what="nodes"), reads=("nodes",))
    return K.plain(out)


register(K.MarketOp("markets.nodes", "A market's pricing nodes and aggregates on a day, from its node registry. " + K.ALL_NOTES, NodesIn,
            run_nodes, output=NodesOut, group=GROUP, side_effects=False,
            hash_extra=lambda inp: _day_extra(inp, "nodes", "terms", today=True),
            examples=["chatlmp markets nodes --market pjm", "chatlmp markets nodes --market pjm --q HUB --limit 50"],
            next=["chatlmp markets losses --market <id>", "chatlmp markets decompose --market <id> --location <node>"]))


# ---- markets.params ------------------------------------------------------------------------------------------------
class ParamsIn(MarketIn):
    at: dt.date | None = Field(None, description="the day (default: today, UTC)")
    prefix: str = Field("", max_length=128, description="only keys starting with this, e.g. reserves.")
    since: dt.date | None = Field(None, description="also list what changed between this day and --at")
    limit: int = Field(50, ge=1, le=100000, description="parameters and changes shown")


class ParamsOut(K.Out):
    market: str
    at: str
    currency: str | None = Field(None, description="ISO 4217 code the money parameters are in: the market's own, never "
                                                   "converted")
    keys: int = Field(description="keys in force on the day (after --prefix)")
    notices: list[str] = Field(default_factory=list,
                               description="the notices the market's parameter tables carry (a rights holder's notice "
                                           "that must travel with its content, from a table's `notice:` header): repeat "
                                           "them with any value you reproduce")
    params: list[dict] = Field(description="key, value, unit, effective dates, citation and confidence")
    requirements: list[dict] = Field(description="the reserve requirements, their quantity resolved on the day where "
                                                 "it is a parameter key (else a published series)")
    changes: list[dict] | None = Field(None, description="with --since: added, removed, changed and re-cited keys")
    warnings: list[str] = Field(description="the tables' warnings (gaps, empty values, units)")


def _param(p) -> dict:
    return {"key": p.key, "value": K.plain(p.value), "unit": p.unit, "effective_from": p.effective_from.isoformat(),
            "effective_to": p.effective_to.isoformat() if p.effective_to else None,
            "cite": {"doc": p.cite.doc, "version": p.cite.version, "section": p.cite.section, "url": p.cite.url},
            "confidence": p.confidence, "note": p.note}


REFERENCE_SOURCE = {"builder": "a market rule (builder)", "registry": "the node registry"}


def run_params(inp: ParamsIn, ctx) -> dict:
    from ..model.refs import parse_ref

    m = K.market(inp.market)
    d = K.data(m)
    table = _table(m, d)
    if table is None:
        raise K.refuse(m, "parameter tables", "params_dir()")
    at = inp.at or dt.datetime.now(dt.timezone.utc).date()
    m = _defined_on(m, at)  # a band or product key with no row on the day must not hide the rest of the parameters
    snap = table.snapshot(at, inp.prefix)
    every = table.snapshot(at)
    reqs = []
    for r in m.requirements:
        ref = parse_ref(r.quantity)
        p = every.get(ref.name) if ref.scheme == "key" else None
        reqs.append({"id": r.id, "products": sorted(r.products), "locations": r.locations, "sense": r.sense,
                     "kind": r.kind, "curve": r.curve, "quantity_key": r.quantity,
                     "quantity": K.plain(p.value) if p else None, "unit": p.unit if p else None,
                     "source": "parameter" if p else ("parameter (not in force on the day)"
                                                      if ref.scheme == "key" and ref.name in table
                                                      else REFERENCE_SOURCE.get(ref.scheme, "published series")),
                     "cite": _param(p)["cite"] if p else None})
    out = {"market": m.id, "at": at.isoformat(), "keys": len(snap),
           "currency": K.market_currency(m, at), "notices": list(table.notices),
           "params": [_param(snap[k]) for k in sorted(snap)][: inp.limit], "requirements": reqs,
           "warnings": [str(w) for w in table.warnings][:50]}
    if inp.since is not None:
        out["changes"] = [{"key": c.key, "kind": c.kind, "before": _param(c.before) if c.before else None,
                           "after": _param(c.after) if c.after else None}
                          for c in table.diff(inp.since, at, inp.prefix)][: inp.limit]
    out["provenance"] = K.provenance(ctx, m, {"at": at, "params": K.file_stamp(d.params_dir()) is not None},
                                     K.terms_codes(d, what="params"), reads=("params",))
    return K.plain(out)


register(K.MarketOp("markets.params", "A market's dated parameters in force on a day, each with its citation, the reserve "
            "requirements resolved, and what changed since another day. " + K.ALL_NOTES, ParamsIn, run_params, output=ParamsOut,
            group=GROUP, side_effects=False, hash_extra=lambda inp: _day_extra(inp, "params", "terms", today=True),
            examples=["chatlmp markets params --market pjm --at 2026-01-09",
                      "chatlmp markets params --market pjm --prefix reserves. --since 2025-12-01"],
            next=["chatlmp markets constraints --market <id>", "chatlmp markets list --market <id>"]))


# ---- markets.backcast ----------------------------------------------------------------------------------------------
class BackcastIn(MarketIn):
    rung: Literal["E0", "E1", "E2", "E3"] = Field("E0", description="E0 decomposition, E1 network at the point (both "
                                                                    "over published prices), E2 the market's hour model "
                                                                    "(a copper-plate re-clear in most markets; `markets "
                                                                    "guide --market <id>` says what it is); E3 is not "
                                                                    "built: it is refused")
    source: str | None = Field(None, max_length=128, description="E0/E1: " + SOURCE_HELP)
    start: dt.date | None = Field(None, description="a DATE, YYYY-MM-DD: the first day of the window (a count goes in --days; "
                                                    "default: the newest --days days with data)")
    days: int = Field(7, ge=1, le=3660, description="a COUNT of days, such as 7: with --start, that many calendar days from it "
                                                    "(each one without data is listed in `days_without_data`); without, "
                                                    "the newest that many days with data (a date goes in --start)")
    variant: str | None = Field(None, max_length=64, description="E2/E3: the hour model's variant (default its own)")
    stored: bool = Field(False, description="E2/E3: score only the stored current rows; re-clear nothing")
    limit: int = Field(200, ge=1, le=100000, description="score rows shown")
    wait_s: float | None = Field(None, ge=0, description="MCP and --wait: return the job handle after this long")

    @field_validator("start", mode="before")
    @classmethod
    def _start_is_a_date(cls, v: Any) -> Any:
        if isinstance(v, int) or (isinstance(v, str) and v.strip().lstrip("-").isdigit()):
            raise ValueError(f"--start takes a date, YYYY-MM-DD, not {v!r}: a count of days goes in --days")
        return v


class BackcastOut(K.Out):
    market: str
    rung: str
    variant: str | None
    source: str | None = Field(None, description="E0/E1: the price source scored")
    days: list[str] = Field(description="the days scored")
    days_without_data: list[dict] = Field(description="days asked but not scored, each with the reason; any is a reason")
    ok: bool | None = Field(description="true: the rung's checks had something to test and every one passed (every bar, "
                                        "every day's own checks, every asked day scored); false: one failed, see "
                                        "`reasons`; null: NOT CHECKED, nothing gated this rung (E2/E3 with no bar; E1 "
                                        "with no held-out binding interval on any day), so the scores are report-only, "
                                        "never a pass")
    reasons: list[str] = Field(description="why not `ok`, in words: per day, and each failed bar (\"bar failed: ...\", "
                                           "its statistic against the bar; empty when `ok`)")
    checked: list[str] = Field(default_factory=list, description="what was enforced with something to test: the rung's "
                                                                 "own checks (\"E1 congestion\") and its bars (\"bar E2 "
                                                                 "lambda:* median\"). E1 is null when its congestion check "
                                                                 "tested nothing, even beside a bar that passed")
    ungated: list[str] = Field(default_factory=list, description="the scored metrics no check or bar enforces: "
                                                                 "report-only, never a pass (\"<rung> <metric>\")")
    bars: list[dict] = Field(description="each bar of the rung: statistic, value, bar, n, pass and the reason")
    currency: str = Field(description=CURRENCY_HELP + ". Errors are per MWh in it; ℓ and SF metrics are in their own units")
    scores: list[dict] = Field(description="per metric and hour class: n, median, MAE, p90, p99, max, bias, the share "
                                           "within 0.01 of the currency; "
                                           "--limit cuts what is shown, never what the job stores")
    scores_total: int = Field(0, description="score rows before --limit")
    notes: list[str]
    issues: list[str] = Field(default_factory=list, description="what the market's adapter found odd in the files, per day")
    partial: bool | None = Field(None, description="cancelled: the days finished so far")


def _asked(start: dt.date, n: int) -> list[dt.date]:
    """The calendar days `--start D --days N` asks for: D and the N - 1 days after it, with data or not."""
    return [start + dt.timedelta(days=i) for i in range(n)]


def _window(all_days: Iterable[dt.date], start: dt.date | None, n: int) -> list[dt.date]:
    """The days with data the window scores. Without --start, the newest `n` days with data (the help's words); with it,
    the `n` calendar days from --start, so a hole in the archive never pulls a later day in (`_asked` lists the rest)."""
    days = sorted(set(all_days))
    if start is None:
        return days[-n:]
    asked = set(_asked(start, n))
    return [x for x in days if x in asked]


E3_NOT_BUILT = ("rung E3 (the nodal re-clear against a congestion-frozen control) is not built for any market: the shared "
                "harness has no E3 model, so it would score the market's E2 rows under an E3 label")


def _in_window(m: Market, inp: BackcastIn, all_days: Sequence[dt.date]) -> list[dt.date]:
    """The window's days with data (`_window`). A window that holds none of `all_days` is `not_found`, with the range, as
    `--day` is on the other ops (never `ok: false` with exit 0). A window holding at least one is scored, and each of its
    calendar days without data is listed in `days_without_data`, never replaced by a later day."""
    window = _window(all_days, inp.start, inp.days)
    if window or not all_days:
        return window
    what = "price days" if inp.rung in ("E0", "E1") else "hour-model days"
    first, last = min(all_days), max(all_days)
    raise AgentError("not_found", f"market {m.id!r} has no {what} from {inp.start} for {inp.days} day(s)",
                     f"its {what} run from {first} to {last} ({len(all_days)} days); give a --start in that range, or "
                     "omit --start for the newest days",
                     {"market": m.id, "first": first.isoformat(), "last": last.isoformat(), "start": inp.start.isoformat()})


def _bc_all_days(m: Market, d, inp: BackcastIn) -> list[dt.date]:
    """Every day the rung has data for, after the refusals that make the op unavailable."""
    if inp.rung in ("E0", "E1"):
        if inp.source is not None:
            _spec(m, inp.source)  # refuses a source the market does not list
        K.price_day(m, d, None, inp.source)  # refuses when the market has no prices
        return sorted(set(K.days_of(d, inp.source)))
    if inp.rung == "E3":
        raise AgentError("unavailable", E3_NOT_BUILT, f"`{K.C} markets backcast --market {m.id} --rung E2` scores E2, "
                         f"the highest rung built: the market's own hour model (`{K.C} markets guide --market {m.id}` "
                         "says what E2 is there); E3 waits for an E3 model in chatlmp-markets",
                         {"market": m.id, "needs": "an E3 model in the shared harness", "rung": "E3"})
    model = d.hour_model()
    if model is None:
        raise K.refuse(m, f"{inp.rung} back-cast", "hour_model()", "its package gives no hour model to re-clear with")
    if d.results_root() is None:
        raise K.refuse(m, f"{inp.rung} result store", "results_root()")
    if not d.scored(inp.rung):
        raise K.refuse(m, f"{inp.rung} scoring", "scored(rung)", f"its package does not say which stored columns "
                       f"{inp.rung} scores")
    model_days = sorted(set(model.days()))
    if not model_days:  # as E0/E1 refuse a market with no prices: nothing to score is not an answer
        raise K.refuse(m, f"day for its {inp.rung} hour model", "hour_model()", "its hour model has no day with inputs")
    return model_days


def _calendar_gaps(m: Market, inp: BackcastIn, have: list[dt.date], source: str | None) -> list[dict]:
    """`--start D --days N`: each asked calendar day with no data, with the reason, for `days_without_data`."""
    if inp.start is None:
        return []
    got = set(have)
    member = "prices" if inp.rung in ("E0", "E1") else "hour_model"
    what = "published prices" if member == "prices" else "inputs for the hour model"
    out = []
    for day in _asked(inp.start, inp.days):
        if day in got:
            continue
        own = K.no_data_reason(m, member, day, source if member == "prices" else None)
        if have and day > have[-1]:
            why = f"after the newest day with {what} ({have[-1]})"
        elif have and day < have[0]:
            why = f"before the first day with {what} ({have[0]})"
        else:
            why = f"no {what} for this day"
        out.append({"day": day.isoformat(), "reason": why + (f": {own}" if own else "")})
    return out


def _harness(m: Market, d):
    from ..backcast import Harness, ResultStore

    return Harness(d.hour_model(), ResultStore(d.results_root(), **dict(d.store_layout())))


def _variant(m: Market, model, v: str | None) -> str:
    v = v or model.default_variant
    if v not in model.variants:
        raise AgentError("invalid_input", f"market {m.id!r} has no back-cast variant {v!r}",
                         f"its variants: {', '.join(sorted(model.variants))}")
    return v


def _for_source(m: Market, rung: str, source: str | None) -> dict:
    """What one price source overrides of a rung: its E0 source entry, or the E1 rung's `by_source` entry."""
    from ..backcast.e0 import source_entries

    r = next((x for x in m.ladder if x.id == rung), None)
    if r is None or source is None:
        return {}
    if rung == "E0":
        return next((s for s in source_entries(r) if s.get("source") == source), {})
    return dict(dict(r.config.get("by_source") or {}).get(source) or {})


def _classifier(m: Market, rung: str, source: str | None = None):
    from ..backcast import HourClassifier

    own = _for_source(m, rung, source).get("classifier")
    if own is not None:
        return HourClassifier.from_config(own)
    for r in m.ladder:
        if r.id == rung and r.config.get("classifier") is not None:
            return HourClassifier.from_config(r.config["classifier"])
    return None


def _bars(m: Market, rung: str, source: str | None) -> list:
    """The rung's bars: a source's own when it states them (real time's are often wider), else the rung's."""
    from ..backcast import bars_from_ladder
    from ..model import Rung

    own = _for_source(m, rung, source).get("bars")
    if own is not None:
        return bars_from_ladder([Rung(rung, "", "", config={"bars": own})])
    return [b for b in bars_from_ladder(m) if b.rung == rung]


def _rung_inferred(rung: str, d) -> list[str]:
    """What this rung's numbers infer rather than read (`provenance.inferred`)."""
    if rung == "E0":
        return []
    if rung == "E1":
        return ["shift factors and loss factors, from the published components and shadow prices"]
    model = d.hour_model()
    declared = getattr(model, "inferred_inputs", None)
    if declared is None:
        return ["the hour model's inputs: its package does not say which are inferred (HourModel.inferred_inputs)"]
    return [str(x) for x in (declared() if callable(declared) else declared)]


# The scoreboard metrics a rung's own check enforces (`BackcastOut.checked` names the check), so they are not `ungated`.
_OWN_METRICS = {"E0 identity": ("identity",), "E0 energy": ("energy",), "E0 unconstrained": ("unconstrained",),
                "E0 aggregates": ("aggregate:*",), "E1 congestion": ("congestion_heldout",), "E1 losses": ("loss_*",)}


def _rung_reads(rung: str) -> tuple[str, ...]:
    """What a rung reads, as `synthetic_mark` names it."""
    return ("prices", "constraints") if rung in ("E0", "E1") else ("results", "prices", "constraints")


def run_backcast(inp: BackcastIn, ctx) -> dict:
    from dataclasses import replace

    from ..backcast import check_e1, e1_spec, from_rows, score
    from ..backcast.e2 import MISSING_INPUT
    from ..backcast.scoreboard import _metric_match

    m = K.market(inp.market)
    d = K.data(m)
    have = _bc_all_days(m, d, inp)
    days = _in_window(m, inp, have)  # a window with no day with data is not_found; else its gaps are listed
    source = (inp.source or _default_source(m)) if inp.rung in ("E0", "E1") else None
    frames, scored, without, notes, reasons, issues = [], [], [], [], [], []
    gaps = _calendar_gaps(m, inp, have, source)  # asked calendar days with no data: listed, never replaced by later ones
    asked = len(days) + len(gaps)
    checked: list[str] = []  # what was enforced with something to test (`BackcastOut.checked`)
    tested = 0               # days whose own checks had something to test (E0: scored; E1: its congestion check)
    if inp.start is not None and (not days or days[0] > inp.start):
        if inp.rung in ("E0", "E1"):
            own = K.no_data_reason(m, "prices", inp.start, source)
            first = f"the first day with prices in the window is {days[0]}" if days else "no day in the window has prices"
        else:  # E2/E3 move the window to the hour model's days just as silently, so say it the same way
            own = K.no_data_reason(m, "hour_model", inp.start, None)
            first = (f"the first day the hour model has in the window is {days[0]}" if days else
                     "the hour model has no day in the window")
        notes.append(f"from {inp.start}: {first}{': ' + own if own else ''}")
    cancelled = False
    variant = None
    total = len(days)
    codes: list[str] = []
    fitted: list[str] = []
    balanced: list[str] = []  # metrics an identity of the hour model's inputs (`HourModel.balance_metrics`)

    def tick(i: int) -> None:
        if ctx.progress:
            ctx.progress(i, total)

    if inp.rung in ("E0", "E1"):
        clf = _classifier(m, inp.rung, source)
        ran: dict[dt.date, tuple] = {}  # each day's E0, read once: E1 pools it into the days after (pool_days)
        for i, day in enumerate(days):
            if ctx.cancelled():
                cancelled = True
                break
            try:
                dm = _on_day(m, d, day)
                codes.append(dm.currency)
                ran[day] = got = _run_e0(dm, d, day, inp.source)
                spec, frame, rep, cons, n, problems, found = got
                # an incomplete list cannot say an hour is uncongested: the hour classes read the prices instead
                binding = cons.groupby("interval_end").size().to_dict() if cons is not None and len(cons) and spec.constraints_complete else None
                day_reasons = [*rep.reasons, *problems]
                if INCOMPLETE_LIST in n and INCOMPLETE_LIST not in notes:
                    notes.append(INCOMPLETE_LIST)
                # the report's own notes too: what it did not check (an unpublished aggregate) is said, not dropped
                notes.extend(f"{day}: {x}" for x in (*n, *rep.notes) if x != INCOMPLETE_LIST)
                issues.extend(f"{day}: {x}" for x in found)
                if inp.rung == "E0":
                    rows = rep.rows_for_scoreboard(clf, binding)
                    checked.extend(f"E0 {x}" for x in rep.checked)
                    tested += 1
                else:
                    if cons is None:
                        raise K.refuse(m, f"binding constraints on {day}", _constraints_member(m, d, spec.source), day=day, source=spec.source)
                    e1s = e1_spec(dm, spec.source)
                    before, pooled = _e1_before(m, d, day, spec.source, e1s.pool_days, ran)
                    e1 = check_e1(dm, e1s, rep, cons, before=before)
                    rows = e1.rows_for_scoreboard(clf, binding)
                    day_reasons.extend(e1.reasons)
                    notes.extend(f"{day}: {x}" for x in (*pooled, *e1.notes))
                    checked.extend(f"E1 {x}" for x in e1.checked)
                    tested += "congestion" in e1.checked  # E1's defining check had something to test that day
                reasons.extend(f"{day}: {x}" for x in day_reasons)
                frames.append(rows)
                scored.append(day)
            except AgentError as e:
                if e.code not in ("unavailable", "not_found"):
                    raise
                without.append({"day": day.isoformat(), "reason": e.message})
            tick(i + 1)
    else:
        h = _harness(m, d)
        model = h.model
        variant = _variant(m, model, inp.variant)
        metrics = dict(d.scored(inp.rung))
        done: list[dt.date] = []
        for i, day in enumerate(days):
            if ctx.cancelled():
                cancelled = True
                break
            if not inp.stored:
                h.run({day: list(model.hours(day))}, variant)
            done.append(day)
            codes.append(K.market_currency(m, day))
            tick(i + 1)
        rows = h.load(variant, done) if done else pd.DataFrame()
        day_col = h.store.day_col
        have = {dt.date.fromisoformat(str(x)[:10]) for x in rows[day_col]} if len(rows) and day_col in rows else set()
        for day in done:
            if day in have:
                scored.append(day)
            else:
                own = None if inp.stored else K.no_data_reason(m, "hour_model", day, None)
                without.append({"day": day.isoformat(), "reason": "no stored current rows" + (
                    " (--stored: run without it to re-clear)" if inp.stored else
                    f" (the day has no inputs{': ' + own if own else ''})")})
        if len(rows):
            hc: Any = "hour_class" if "hour_class" in rows else (model.hour_class if hasattr(model, "hour_class")
                                                                 else (lambda r: "normal"))
            part = from_rows(rows, inp.rung, metrics, hc)
            # an identity of the model's own inputs (`balance:`), then a figure the commitment was fitted to
            # (`fitted:`): neither error tests the model, and an identity says so whatever the variant
            for label, member, into in (("balance:", "balance_metrics", balanced), ("fitted:", "fitted_metrics", fitted)):
                of = getattr(model, member, None)
                pats = tuple(of(variant)) if callable(of) else ()
                if pats and len(part):
                    hit = part["metric"].map(lambda x: not x.startswith(("balance:", "fitted:")) and
                                             any(_metric_match(p, x) for p in pats))
                    into[:] = sorted(set(into) | set(part.loc[hit, "metric"]))
                    part = part.assign(metric=np.where(hit, label + part["metric"], part["metric"]))
            frames.append(part)
            if "solve_status" in rows:
                lacking = rows["solve_status"].astype(str) == MISSING_INPUT
                if lacking.any():
                    reasons.append(_missing_reason(rows[lacking], len(rows), day_col, h.store.key))
                failed = rows[(rows["solve_status"].astype(str) != "Optimal") & ~lacking]
                if len(failed):
                    worst = failed["solve_status"].astype(str).value_counts().head(3).to_dict()
                    reasons.append(f"{len(failed)} of {len(rows)} hours did not solve (their prices are left out of the "
                                   f"scores): {worst}")
            if "commitment_status" in rows:
                cst = rows["commitment_status"].fillna("").astype(str)
                stopped = rows[~cst.isin(("", "Optimal"))]
                if len(stopped):
                    worst = stopped["commitment_status"].astype(str).value_counts().head(3).to_dict()
                    # not `gaps`: that name holds the window's calendar days without data (`_calendar_gaps`)
                    mip_gaps = pd.to_numeric(stopped.get("commitment_gap", pd.Series(dtype=float)), errors="coerce")
                    gap = (f"; relative MIP gap up to {float(mip_gaps.max()):.2%}, so a run with more time can commit "
                           "differently") if mip_gaps.notna().any() else ""
                    reasons.append(f"{len(stopped)} of {len(rows)} hours were priced on a commitment that did not solve to "
                                   f"optimality (scored, but their prices rest on the solver's last incumbent): {worst}"
                                   f"{gap}")
            for col in (c for c in rows.columns if str(c).startswith("at_cap:")):
                area = str(col).split(":", 1)[1]
                ok_rows = rows[rows["solve_status"].astype(str) == "Optimal"] if "solve_status" in rows else rows
                k = int(pd.to_numeric(ok_rows[col], errors="coerce").fillna(0).astype(bool).sum())
                if k:
                    notes.append(f"lambda:{area}: the model priced {k} of {len(ok_rows)} hours at the area's price cap (short "
                                 "of supply): those errors measure the shortage, not the price, and a median can hide "
                                 "them; read the MAE and bias beside it")
    cols = ["rung", "metric", "hour_class", "error"]
    frame = pd.concat([f[cols] for f in frames if len(f)], ignore_index=True) if any(len(f) for f in frames) \
        else pd.DataFrame(columns=cols)
    if not len(frame):
        notes.append("nothing scored: no day in the window had what this rung needs")
        reasons.append("nothing scored in the window")
    without = sorted([*gaps, *without], key=lambda x: x["day"])
    if without:
        reasons.append(f"{len(without)} of {asked} days in the window were not scored (see `days_without_data`): the "
                       f"verdict covers only the {len(scored)} day(s) in `days`")
    if cancelled:
        reasons.append(f"cancelled after {len(scored) + len(without) - len(gaps)} of {total} days: the verdict covers only the days "
                       "finished")
    if balanced:
        notes.append(f"balance: {', '.join(balanced)} are scored as balance:<metric>: the hour model's own inputs fix "
                     "them whatever the commitment (as generation is where demand and net interchange are the published "
                     "row's), so their errors show the gap in the published inputs, never the model")
    if fitted:
        notes.append(f"fitted: {', '.join(fitted)} are scored as fitted:<metric>: the commitment inference was fitted to "
                     "these published figures, so their errors measure the fit, not the model")
    code = codes[-1] if codes else K.market_currency(m)
    if len(set(codes)) > 1:
        notes.append(f"the window spans more than one currency ({', '.join(dict.fromkeys(codes))}); its errors are not "
                     f"converted and `currency` names the last day's")
    bars = _bars(m, inp.rung, source)
    for label, named in (("balance:", balanced), ("fitted:", fitted)):
        if named:  # a bar the ladder wrote on such a metric's own name scores it under its labelled name
            bars = [replace(b, metric=label + b.metric)
                    if not b.metric.startswith(("balance:", "fitted:")) and any(_metric_match(b.metric, x) for x in named)
                    else b for b in bars]
    sb = score(frame, m.id, bars, currency=code)
    reasons.extend(f"bar failed: {r}" for r in sb.reasons)  # `ok` is false for it, so `reasons` names it (what, by how much)
    js = sb.to_json()
    checked.extend(f"bar {b.bar.rung} {b.bar.metric} {b.bar.stat}" for b in sb.bars)
    checked = list(dict.fromkeys(checked))
    if inp.rung in ("E2", "E3"):
        tested = len(sb.bars)  # a re-clear has no check of its own: only its bars test it
    if reasons or sb.ok is False:
        ok: bool | None = False
    else:
        ok = True if tested else None
    if ok is None:
        if inp.rung in ("E2", "E3"):
            notes.insert(0, f"not checked: no bar of rung {inp.rung} applies for market {m.id} (its ladder states none), "
                            "so these scores are report-only, never a pass")
        else:
            barred = (f"; its bars passed ({', '.join(f'{b.bar.metric} {b.bar.stat}' for b in sb.bars)}), but they do not "
                      f"stand in for {inp.rung}'s own check") if sb.bars else ", and no bar applies"
            notes.insert(0, f"not checked: on no day in the window did {inp.rung}'s own checks have anything to test (each "
                            f"day's note says why){barred}, so these scores are report-only, never a pass")
    elif inp.rung == "E1" and tested < len(scored):  # a window partly tested says how much of it was
        notes.insert(0, f"E1's congestion check had something to test on {tested} of the {len(scored)} days scored; "
                        "on the others it did not (each day's note says why), so the verdict rests on those "
                        f"{tested} day(s)")
    covered = [pat for x in checked for pat in _OWN_METRICS.get(x, ())]
    ungated = [x for x in sb.ungated if not any(_metric_match(p, x.split(" ", 1)[1]) for p in covered)]
    # A job stores every row; its reader cuts them (`_backcast_shown`), so a later, higher --limit sees them all.
    # rounded where the finest bar still shows (CAISO's identity bar is $0.00002), so neither a bar nor a score reads 0
    dp = places(min((b.bar.le for b in sb.bars if b.bar.le > 0), default=None))
    every = K.rounded(js["scores"], dp)
    out = {"market": m.id, "rung": inp.rung, "variant": variant, "source": source, "currency": code, "days": [x.isoformat() for x in scored],
           "days_without_data": without, "ok": ok, "reasons": reasons, "checked": checked, "ungated": ungated,
           "bars": K.rounded(js["bars"], dp),
           "scores": every if ctx.run_dir is not None else every[: inp.limit], "scores_total": len(every),
           "notes": [*notes, *js["notes"]], "issues": issues[:50]}
    if cancelled:
        out["partial"] = True
    out = K.plain(out)
    inferred = _rung_inferred(inp.rung, d)
    state = K.synthetic_state(m, *_rung_reads(inp.rung))
    out["_prov"] = K.plain({"market": {"id": m.id, "plugin": registry.owners().get(m.id), "title": m.title},
                            "read": {"rung": inp.rung, "source": source, "days": [x.isoformat() for x in days]},
                            "terms": K.terms_codes(d, [source] if source else _e0_sources(m), _rung_reads(inp.rung)),
                            "inferred": inferred,
                            **K.synthetic_fields(state), "basis": K.basis_of(inferred, state[0])})
    return out


def _missing_reason(rows: pd.DataFrame, total: int, day_col: str, key: str) -> str:
    """The hours an hour model did not clear because an input was missing (`backcast/e2.py`, "Missing inputs"): how
    many, what each lacked (most frequent first), and the first one."""
    from collections import Counter

    told = rows["missing"].astype(str) if "missing" in rows else pd.Series("", index=rows.index)
    what = Counter(x for v in told for x in v.split("; ") if x)
    top = "; ".join(f"{x} ({n} h)" for x, n in what.most_common(3)) or "the hour model did not say which"
    more = f"; and {len(what) - 3} more" if len(what) > 3 else ""
    first = rows.iloc[0]
    at = f"{first[day_col]} hour {first[key]}" if day_col in rows and key in rows else ""
    return (f"{len(rows)} of {total} hours have a missing input, so they were not cleared and are left out of the "
            f"scores: {top}{more}{' (first: ' + at + ')' if at else ''}")


def _asked_limit(job_dir: Path | None) -> int:
    """The --limit a job was submitted with (its default when none was given)."""
    default = BackcastIn.model_fields["limit"].default
    if job_dir is None:
        return default
    try:
        return int(json.loads((Path(job_dir) / "job.json").read_text()).get("inputs", {}).get("limit", default))
    except (OSError, ValueError, TypeError):
        return default


JOBS_RESULTS_DEFAULT = 10  # `jobs results` always sends its own --limit: this one means none was given


def _backcast_shown(out: dict, inp: BackcastIn, job_dir) -> dict:
    """The stored board as this call shows it: this call's --limit (`jobs results` with no --limit shows what the job was
    asked for, so re-reading a job does not shrink it), and the market's statements as they stand now."""
    limit = inp.limit
    if limit == JOBS_RESULTS_DEFAULT:
        limit = max(limit, _asked_limit(job_dir))
    return K.read_first({**out, "scores": list(out.get("scores") or [])[: limit],
                         "market_notes": K.market_notes(inp.market, "markets.backcast")})


def _backcast_extra(inp: BackcastIn) -> dict:
    m = K.market(inp.market)
    d = K.data(m)
    out: dict[str, Any] = {"market": K.market_stamp(m), "synthetic": K.synthetic_state(m, *_rung_reads(inp.rung))}
    try:
        have = _bc_all_days(m, d, inp)
    except AgentError:
        return out  # the op refuses with the reason
    # a window with no day is refused here, before a job exists, so its details (first, last) reach the caller
    days = _in_window(m, inp, have)
    out["days"] = [x.isoformat() for x in days]
    if inp.start is not None and have:  # the reasons of the window's days without data name these two days
        out["data_span"] = [have[0].isoformat(), have[-1].isoformat()]
    if registry.dated(m.id):
        try:
            out["definitions"] = [K.market_stamp(registry.on(m.id, x)) for x in days]
        except registry.MarketRegistryError:
            pass  # the op itself refuses with the reason
    if inp.source is not None:
        _spec(m, inp.source)  # a source the market does not list is refused, whatever the rung
    out["terms"] = _terms_stamp(m, d, _rung_reads(inp.rung), inp.source if inp.rung in ("E0", "E1") else None)
    if inp.rung in ("E0", "E1"):
        for what in ("prices", "aggregates", "constraints"):
            out[what] = [K.plain(K.vintage(d, what, x, inp.source)) for x in days]
        out["params"] = K.file_stamp(d.params_dir())
        if inp.rung == "E1" and days:
            from ..backcast import e1_spec

            try:
                source = _spec(m, inp.source).source
                k = e1_spec(m, source).pool_days
            except (AgentError, ValueError):
                k = 1  # the op itself refuses with the reason
            if k > 1:  # the window's first day pools the days before it, so their files are part of the answer
                out["pooled"] = _pooled_read(d, _pool_days(d, days[0], source, k), source)
    else:
        h = _harness(m, d)
        v = inp.variant or h.model.default_variant
        out["stamps"] = [h.stamp(v, x) if v in h.model.variants else None for x in days]
        if inp.stored:
            out["store"] = K.file_stamp(Path(d.results_root()) / v)
    return out


register(K.MarketOp("markets.backcast", "The back-cast scoreboard of one rung over days: E0/E1 from published prices, E2 "
            "re-cleared through the market's hour model, scored by hour class against the ladder's bars (a job). E2 "
            "writes re-cleared hours to the market's result store. E3 is not built: it is refused. With --start the "
            "window is the --days calendar days from it: each without data is listed in `days_without_data` with the "
            "reason (so the run is not ok), never replaced by a later day, and a window with no day with data at all is "
            "not_found (exit 3), with the range. `--days` is a count (7) and `--start` a date (2026-01-05): `--days 7` "
            "alone is the newest 7 days with data, and `--start` with `--days 7` is the 7 calendar days from it. " +
            K.ALL_NOTES,
            BackcastIn, run_backcast, output=BackcastOut, group=GROUP, long=True, job_prefix="mbc",
            side_effects=True,  # E2 and E3 write re-cleared hours into the market's result store
            hash_extra=_backcast_extra, reshow=_backcast_shown,
            examples=["chatlmp markets backcast --market pjm --rung E0 --days 30",
                      "chatlmp markets backcast --market pjm --rung E1 --start 2026-01-05 --days 7",
                      "chatlmp markets backcast --market spp --rung E2 --stored --detach",
                      "chatlmp markets backcast --market caiso --rung E0 --source dam_lmp"],
            next=["chatlmp jobs results <job>", "chatlmp markets decompose --market <id> --day <day>"]))
