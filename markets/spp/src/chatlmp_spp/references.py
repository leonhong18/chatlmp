"""What every reference in SPP's `Market` resolves to (interface v2: `chatlmp_markets.Resolver`), replacing the
"Referenced keys" list that `params/KEYS.md` kept.

The market names a reference (`registry:` or `series:`) wherever a value comes from dated membership data or a published
series rather than a parameter row. `DECLARED` states, per pattern, where each comes from and whether anything supplies
it yet. `resolver(...)` builds the `Resolver` for a day's data; `Resolver.unresolved(market)` is then exactly the
references the package cannot supply, which the tests hold equal to the `gap` declarations.

Series the portal publishes are supplied by `backcast.data.SppData.series`. Three stay unsupplied because SPP does not
publish them: Distributed Load Bus weights, Reserve Zone minimums and maximums, and the Instantaneous Load Capacity
requirement. The M2M shadow price (MISO's) is not supplied here either: nothing in this repository supplies it.
"""
from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Literal

from chatlmp_markets import Market
from chatlmp_markets.model.refs import RefUse, Resolver, references

from . import tables


@dataclass(frozen=True)
class Declared:
    """One family of references: `pattern` over the name (after the scheme), `kind` published (the data layer supplies
    it), registry (the node registry) or gap (nothing can supply it yet), and where it comes from."""

    scheme: Literal["registry", "series"]
    pattern: str
    kind: Literal["published", "registry", "gap"]
    source: str

    def matches(self, use: RefUse) -> bool:
        return use.ref.scheme == self.scheme and re.fullmatch(self.pattern, use.ref.name) is not None


DECLARED: tuple[Declared, ...] = (
    Declared("registry", r"[A-Za-z0-9_]+_HUB", "registry",
             "a hub of the user's own Hub_Definitions.csv through data.registry.to_registry: members and weights"),
    Declared("registry", r"reserve_zone\.[0-9a-z_]+", "registry",
             "a Reserve Zone of the user's own settlement-location registry (its RESZONE column) through "
             "data.registry.to_registry (dated)"),
    Declared("registry", r"load_distribution\.[a-z0-9_]+", "gap",
             "the Distributed Load Bus weights of an area's reference: not published (IMP §4.1.2.1.6), inferred later"),
    Declared("series", r"requirement\.(regup|uncertainty)\.(swpp|swpw)", "published",
             "RequirementMW of the REGUP and UNCUP scarcity curves (data.curves), per BAA"),
    Declared("series", r"requirement\.(or|regup_spin|regdn|ramp_up|ramp_dn)\.(swpp|swpw)", "gap",
             "not posted as a requirement: only cleared MW per product in the market-clearing summaries"),
    Declared("series", r"requirement\.[a-z_]+\.zone_[0-9a-z_]+", "gap",
             "Reserve Zone minimums: not found published, inferred later"),
    Declared("series", r"requirement\.or\.zone_[0-9a-z_]+\.max", "gap",
             "Reserve Zone maximums (deliverable export): not found published, inferred later"),
    Declared("series", r"ilc\.requirement\.(swpp|swpw)", "gap",
             "Instantaneous Load Capacity: not found published"),
    Declared("series", r"m2m\.miso_shadow_price", "gap",
             "MISO's shadow price on a coordinated flowgate: MISO's series, which nothing in this repository supplies"),
)


def declared_for(use: RefUse) -> Declared | None:
    return next((d for d in DECLARED if d.matches(use)), None)


def undeclared(market: Market) -> list[RefUse]:
    """References of `market` no declaration covers: always empty, or the market names data nobody has thought about."""
    return [u for u in references(market) if u.ref.scheme in ("registry", "series") and declared_for(u) is None]


def gaps(market: Market) -> list[RefUse]:
    """The references nothing can supply yet: what `Resolver.unresolved` lists once the data layer is bound."""
    return [u for u in references(market) if (d := declared_for(u)) is not None and d.kind == "gap"]


def resolver(*, registry=None, series: Mapping[str, Callable[..., object]] | None = None) -> Resolver:
    """A `Resolver` over SPP's parameter table: `registry` a `nodes.NodeRegistry` (`data.registry.to_registry`) and
    `series` {name: callable(day, **kw)} from the data layer."""
    return Resolver(tables.table(), registry=registry, series=dict(series or {}))


__all__ = ["DECLARED", "Declared", "declared_for", "gaps", "resolver", "undeclared"]
