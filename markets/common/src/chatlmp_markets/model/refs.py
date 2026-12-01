"""References in the data model's key fields, and the lag grammar (interface version 2).

A field such as `Link.limit_ab`, `Requirement.quantity` or `WeightSet.members` holds something the engine resolves at
the interval it clears. Version 1 said "a parameter key", and the market packages needed three more kinds, which each
wrote its own way (`series:`, `series.`, `registry:`, `registry.`, `nodes.`, `pjm.reserves:`, `nyiso.`). The one form:

    <scheme>:<name>        scheme: key | series | registry | builder
    <name>                 a parameter key (no scheme, as in v1)

- `key:` a parameter key of the market's table (`chatlmp_markets.params`), read on the operating day;
- `series:` a published or fitted time series, supplied by the market's data adapters (an hourly requirement, a
  transfer limit, another market's shadow price);
- `registry:` a dated node-registry table (`chatlmp_markets.nodes.registry`: an aggregate's members and weights);
- `builder:` a rule function of the market package that combines keys and series (PJM's reserve requirement:
  a multiplier key × the most severe single contingency).

Text whose prefix before the first `:` is not a scheme is a bare parameter key, so every v1 value keeps its meaning.
`references(market)` lists every field that holds one; `Resolver` resolves them on a day, and `Resolver.unresolved`
says which a market names that nothing supplies (the check each market package wrote for itself).

**Lags** (`WeightSet.lag`): `OD-<n>` (the operating day n days earlier; MISO's zones use OD-7), `same_interval` (the
interval being priced: PJM's reference, NYISO's zones) and `latest` (the latest available before the run: SPP's
state-estimator load). `parse_lag` reads one; it returns None for text outside the grammar, which v2 still accepts
on construction (enforcing the grammar is a breaking change, docs/interface-gaps.md).
"""
from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from typing import TYPE_CHECKING, Any, Literal

from ._frozen import ModelError

if TYPE_CHECKING:
    from .records import Market

SCHEMES = ("key", "series", "registry", "builder")
Scheme = Literal["key", "series", "registry", "builder"]


@dataclass(frozen=True)
class Ref:
    """A parsed reference: its scheme and name. `str(ref)` is the canonical text (a bare name for a key)."""

    scheme: Scheme
    name: str

    def __str__(self) -> str:
        return self.name if self.scheme == "key" else f"{self.scheme}:{self.name}"


def parse_ref(text: str) -> Ref:
    """The reference a field's text names (module docstring)."""
    if not isinstance(text, str) or not text.strip():
        raise ModelError(f"reference {text!r}: must be a non-empty string")
    head, sep, rest = text.partition(":")
    if sep and head in SCHEMES:
        if not rest.strip() or rest != rest.strip():
            raise ModelError(f"reference {text!r}: {head}: needs a name")
        return Ref(head, rest)  # type: ignore[arg-type]
    return Ref("key", text)


def ref(scheme: Scheme, name: str) -> str:
    """The text of a reference: `ref("series", "or_requirement")` is "series:or_requirement"."""
    if scheme not in SCHEMES:
        raise ModelError(f"reference scheme {scheme!r}: must be one of {', '.join(SCHEMES)}")
    return str(parse_ref(f"{scheme}:{name}"))


@dataclass(frozen=True)
class RefUse:
    """One field of a market that holds a reference: the record kind, its id, the field, and the text."""

    record: str
    id: str
    field: str
    text: str

    @property
    def ref(self) -> Ref:
        return parse_ref(self.text)


def references(market: "Market") -> tuple[RefUse, ...]:
    """Every field of `market` that holds a reference, in record order. `Requirement.curve` is included only when it
    carries an explicit scheme (otherwise it is a curve id the reserve packages resolve)."""
    out: list[RefUse] = []

    def put(record: str, id: str, name: str, text: Any) -> None:
        if isinstance(text, str) and text:
            out.append(RefUse(record, id, name, text))

    for a in market.areas:
        put("Area", a.id, "active", a.active)
    for l in market.links:
        put("Link", l.id, "limit_ab", l.limit_ab)
        put("Link", l.id, "limit_ba", l.limit_ba)
        put("Link", l.id, "nisl", l.nisl)
        put("Link", l.id, "turnaround", l.turnaround)
        for i, k in enumerate(l.ramp or ()):
            put("Link", l.id, f"ramp[{i}]", k)
    for w in market.weight_sets:
        put("WeightSet", w.id, "members", w.members)
    for s in market.location_sets:
        put("LocationSet", s.id, "members", s.members)
    for p in market.products:
        put("Product", p.id, "response_key", p.response_key)
        put("Product", p.id, "duration_key", p.duration_key)
        for proc, k in p.duration_keys.items():
            put("Product", p.id, f"duration_keys[{proc}]", k)
    for r in market.requirements:
        put("Requirement", r.id, "quantity", r.quantity)
        if r.curve and parse_ref(r.curve).scheme != "key":
            put("Requirement", r.id, "curve", r.curve)
    for c in market.penalty_classes:
        put("PenaltyClass", c.id, "external", c.external)
        for i, (_, k) in enumerate(c.band_keys):
            put("PenaltyClass", c.id, f"band_keys[{i}]", k)
    for run in market.runs:
        if run.horizon is not None:
            put("Run", run.id, "horizon", run.horizon.key)
    for p in (*market.da_passes, *market.rt_chain):
        if p.horizon is not None:
            put("Pass", p.id, "horizon", p.horizon.key)
    for g in market.injection_rows:
        put("InjectionRow", g.id, "limit", g.limit)
        put("InjectionRow", g.id, "reverse_limit", g.reverse_limit)
        put("InjectionRow", g.id, "members", g.members)
        put("InjectionRow", g.id, "floor", g.floor)
    for c in market.clock:
        put("ProcessClock", c.process, "interval", c.interval)
        put("ProcessClock", c.process, "cadence", c.cadence)
        for n, k in c.deadlines.items():
            put("ProcessClock", c.process, f"deadlines[{n}]", k)
    return tuple(out)


class Resolver:
    """Resolves references on a day (module docstring).

    - `table`: the market's `ParamTable` (keys);
    - `series`: {name: callable(day, **kw) -> value}, the data adapters' series;
    - `registry`: a `nodes.NodeRegistry` (registry names are its aggregate ids);
    - `builders`: {name: callable(table, day, **kw) -> value}, the market package's rule functions.

    `value(text, day, **kw)` resolves one reference (`kw` reach series and builders, such as `region=` for a family
    of regions); `members(text, day)` gives a membership as {member: weight} (dated membership behind
    `WeightSet.members` and `LocationSet.members`); `unresolved(market)` lists the references nothing supplies."""

    def __init__(self, table=None, *, series: Mapping[str, Callable[..., Any]] | None = None, registry=None,
                 builders: Mapping[str, Callable[..., Any]] | None = None):
        self.table = table
        self.series = dict(series or {})
        self.registry = registry
        self.builders = dict(builders or {})

    def value(self, text: str, day: date, **kw) -> Any:
        r = parse_ref(text)
        if r.scheme == "key":
            if self.table is None:
                raise KeyError(f"reference {text!r}: no parameter table to read it from")
            return self.table.value(r.name, day)
        if r.scheme == "series":
            fn = self.series.get(r.name)
            if fn is None:
                raise KeyError(f"reference {text!r}: no series {r.name!r} is supplied; supplied: "
                               f"{', '.join(sorted(self.series)) or 'none'}")
            return fn(day, **kw)
        if r.scheme == "builder":
            fn = self.builders.get(r.name)
            if fn is None:
                raise KeyError(f"reference {text!r}: no builder {r.name!r}; known: "
                               f"{', '.join(sorted(self.builders)) or 'none'}")
            return fn(self.table, day, **kw)
        if self.registry is None:
            raise KeyError(f"reference {text!r}: no node registry to read it from")
        return self.registry.weights(r.name, day)

    def members(self, text: str, day: date, **kw) -> dict[str, float]:
        """A membership on `day` as {member: weight}: a list of members gets weight 1.0 each."""
        v = self.value(text, day, **kw)
        if isinstance(v, Mapping):
            return {str(k): float(x) for k, x in v.items()}
        if isinstance(v, (list, tuple, set, frozenset)):
            return {str(k): 1.0 for k in v}
        raise ValueError(f"reference {text!r} on {day} is {v!r}, not members or {{member: weight}}")

    def known(self, text: str) -> bool:
        """Whether this resolver can resolve `text` on some day (a key in the table, a supplied series or builder, an
        aggregate of the registry)."""
        r = parse_ref(text)
        if r.scheme == "key":
            return self.table is not None and r.name in self.table
        if r.scheme == "series":
            return r.name in self.series
        if r.scheme == "builder":
            return r.name in self.builders
        return self.registry is not None and self.registry.has_aggregate(r.name)

    def unresolved(self, market: "Market", schemes: tuple[str, ...] = SCHEMES) -> list[RefUse]:
        """The references of `market` (of the given schemes) this resolver cannot resolve."""
        return [u for u in references(market) if u.ref.scheme in schemes and not self.known(u.text)]


# ---- the lag grammar ---------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Lag:
    """A parsed lag: `kind` "operating_day" (with `days`), "same_interval" or "latest"."""

    kind: Literal["operating_day", "same_interval", "latest"]
    days: int = 0

    def day(self, day: date) -> date:
        """The operating day whose data the lag reads, for prices of `day`."""
        return day - timedelta(days=self.days) if self.kind == "operating_day" else day


_OD = re.compile(r"^OD\s*-\s*(\d+)$", re.IGNORECASE)
LAGS = ("OD-<n>", "same_interval", "latest")


def parse_lag(text: str | None) -> Lag | None:
    """The lag `text` names, or None when it is outside the grammar (module docstring)."""
    if not isinstance(text, str):
        return None
    t = text.strip()
    m = _OD.match(t)
    if m:
        return Lag("operating_day", int(m.group(1)))
    if t in ("same_interval", "latest"):
        return Lag(t)  # type: ignore[arg-type]
    return None


def unparsed_lags(market: "Market") -> list[tuple[str, str]]:
    """(weight set id, lag) of every lag outside the grammar: what a market package moves to `parse_lag`'s forms."""
    return [(w.id, w.lag) for w in market.weight_sets if w.lag is not None and parse_lag(w.lag) is None]


__all__ = ["LAGS", "Lag", "Ref", "RefUse", "Resolver", "SCHEMES", "parse_lag", "parse_ref", "ref", "references",
           "unparsed_lags"]
