"""Market-level checks: invariants 2–4 (docs/interfaces.md "Invariants") and every cross-reference between a market's records.

`Market.__post_init__` calls `check_market`, so a market that breaks one cannot be built: the market package fails at
import, and the registry never sees it. Each failure names the market, the record and the rule. Invariant 1
(parameters) is the parameter table's (params/table.py), and invariant 5 (price outputs) is `PriceOutput`'s.

Interface version 2 checks its new fields only: a market that uses none of them is checked exactly as in version 1.
"""
from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ._frozen import ModelError
from .components import Component

if TYPE_CHECKING:
    from .records import Market


def _unique(market: str, what: str, ids: Iterable[str]) -> set[str]:
    seen: set[str] = set()
    for i in ids:
        if i in seen:
            raise ModelError(f"market {market!r}: two {what} are named {i!r}")
        seen.add(i)
    return seen


def check_currency(code: object, owner: str) -> str:
    """`code` when it is a three-letter ISO 4217 code."""
    if not (isinstance(code, str) and len(code) == 3 and code.isascii() and code.isalpha() and code.isupper()):
        raise ModelError(f"{owner} {code!r} is not a three-letter ISO 4217 code (USD, CAD, ...)")
    return code


def check_market(m: "Market") -> None:
    from .records import (Area, InjectionRow, Link, Location, LocationSet, Pass, PenaltyClass, ProcessClock, Product,
                          Requirement, Rung, Run, WeightSet)

    M = m.id
    if not m.title.strip():
        raise ModelError(f"market {M!r}: empty title")
    try:
        ZoneInfo(m.display_tz)
    except (ZoneInfoNotFoundError, ValueError) as e:
        raise ModelError(f"market {M!r}: display_tz {m.display_tz!r} is not an IANA time zone") from e
    check_currency(m.currency, f"market {M!r}: currency")
    if m.currency_key is not None and not (isinstance(m.currency_key, str) and m.currency_key.strip()):
        raise ModelError(f"market {M!r}: currency_key must be a parameter key, not {m.currency_key!r}")

    typed = (("areas", Area), ("links", Link), ("locations", Location), ("weight_sets", WeightSet),
             ("products", Product), ("requirements", Requirement), ("penalty_classes", PenaltyClass), ("runs", Run),
             ("da_passes", Pass), ("rt_chain", Pass), ("components", Component), ("ladder", Rung),
             ("location_sets", LocationSet), ("injection_rows", InjectionRow), ("clock", ProcessClock))
    for name, cls in typed:
        for x in getattr(m, name):
            if not isinstance(x, cls):
                raise ModelError(f"market {M!r}: {name} holds {x!r}, not a {cls.__name__}")
    for name in ("sources", "docs"):
        for x in getattr(m, name):
            if not isinstance(x, str) or not x:
                raise ModelError(f"market {M!r}: {name} holds {x!r}, not a non-empty string")

    areas = _unique(M, "areas", (a.id for a in m.areas))
    weights = _unique(M, "weight sets", (w.id for w in m.weight_sets))
    _unique(M, "links", (x.id for x in m.links))
    _unique(M, "locations", (x.id for x in m.locations))
    products = _unique(M, "products", (x.id for x in m.products))
    _unique(M, "requirements", (x.id for x in m.requirements))
    _unique(M, "penalty classes", (x.id for x in m.penalty_classes))
    runs = {r.id: r for r in m.runs}
    _unique(M, "runs", (r.id for r in m.runs))
    _unique(M, "passes", (p.id for p in (*m.da_passes, *m.rt_chain)))
    _unique(M, "components", (c.id for c in m.components))
    _unique(M, "ladder rungs", (r.id for r in m.ladder))
    _unique(M, "sources", m.sources)
    sets = {s.id: s for s in m.location_sets}
    _unique(M, "location sets", (s.id for s in m.location_sets))

    # areas, links, locations
    for a in m.areas:
        for ref in (a.reference_da, a.reference_rt):
            if ref.kind == "weights" and ref.weights not in weights:
                raise ModelError(f"market {M!r}: area {a.id!r}'s reference names weight set {ref.weights!r}, "
                                 "which the market does not define")
    for link in m.links:
        for end in (link.a, link.b):
            if end not in areas:
                raise ModelError(f"market {M!r}: link {link.id!r} names area {end!r}, which the market does not "
                                 "define")
    for loc in m.locations:
        if loc.area not in areas:
            raise ModelError(f"market {M!r}: location {loc.id!r} is in area {loc.area!r}, which the market does not "
                             "define")
        if loc.weights is not None and loc.weights not in weights:
            raise ModelError(f"market {M!r}: location {loc.id!r} names weight set {loc.weights!r}, which the market "
                             "does not define")

    # invariant 3: reserve sets and the location hierarchy
    clash = areas & set(sets)
    if clash:
        raise ModelError(f"market {M!r}: {sorted(clash)} name both an area and a location set")
    roots = areas | set(sets)
    for s in m.location_sets:
        for parent in s.within:
            if parent not in roots:
                raise ModelError(f"market {M!r}: location set {s.id!r} sits within {parent!r}, which is neither a "
                                 "location set nor an area")
    _acyclic(M, {s.id: s.within for s in m.location_sets})
    covered: set[str] = set()
    for r in m.requirements:
        unknown = r.products - products
        if unknown:
            raise ModelError(f"market {M!r}: requirement {r.id!r} names products {sorted(unknown)}, which the market "
                             "does not define")
        if r.locations not in roots:
            raise ModelError(f"market {M!r}: requirement {r.id!r} is over {r.locations!r}, which is not in the "
                             "location hierarchy (a location set or an area)")
        covered |= r.products
    orphans = products - covered
    if orphans:
        raise ModelError(f"market {M!r}: products {sorted(orphans)} sit in no requirement set (invariant 3)")

    # invariant 4: runs and passes
    for r in m.runs:
        if r.from_run is not None:
            src = runs.get(r.from_run)
            if src is None:
                raise ModelError(f"market {M!r}: run {r.id!r} takes commitments from run {r.from_run!r}, which the "
                                 "market does not define")
            if r.role == "pricing" and src.role != "dispatch":
                raise ModelError(f"market {M!r}: pricing run {r.id!r} names {r.from_run!r}, a {src.role} run; a "
                                 "pricing run names its dispatch run (invariant 4)")
    _acyclic(M, {r.id: (r.from_run,) if r.from_run else () for r in m.runs}, what="runs' from_run")
    for chain_name, chain in (("da_passes", m.da_passes), ("rt_chain", m.rt_chain)):
        ids = {p.id for p in chain}
        for p in chain:
            for rid in p.runs:
                if rid not in runs:
                    raise ModelError(f"market {M!r}: pass {p.id!r} runs {rid!r}, which the market does not define")
            if p.carry_from is not None and p.carry_from not in ids:
                raise ModelError(f"market {M!r}: pass {p.id!r} carries commitments from {p.carry_from!r}, which is "
                                 f"not a pass of {chain_name}")
    for process, passes in m.processes().items():
        setters = [p.id for p in passes if p.sets_prices]
        if len(setters) != 1:
            raise ModelError(f"market {M!r}: process {process!r} has {len(setters)} price-setting passes "
                             f"({setters or 'none'}); exactly one must set prices (invariant 4)")

    _check_v2(m, areas, sets, products)

    # invariant 2, structure: every component reads a column in each source it names, with a sign (Component checks
    # that), and no source reads one column for two components. The numeric identity is PriceSchema.check.
    by_source: dict[str, dict[str, str]] = {}
    for c in m.components:
        for s, col in c.source_names.items():
            seen = by_source.setdefault(s, {})
            if col in seen:
                raise ModelError(f"market {M!r}: source {s!r} reads column {col!r} for both components "
                                 f"{seen[col]!r} and {c.id!r}")
            seen[col] = c.id
    for r in m.runs:
        unknown = r.publishes - {c.id for c in m.components} - products - {"lmp"}
        if m.components and unknown:
            raise ModelError(f"market {M!r}: run {r.id!r} publishes {sorted(unknown)}, which are neither components "
                             "nor reserve products of the market")


def _check_v2(m: "Market", areas: set[str], sets: dict, products: set[str]) -> None:
    """The cross-references of the version-2 fields (docs/interface-gaps.md)."""
    M = m.id
    if m.time_base is not None:
        from ..timeline.bases import BASES

        if m.time_base not in BASES:
            raise ModelError(f"market {M!r}: time_base {m.time_base!r} is not a timeline base "
                             f"({', '.join(BASES)})")
    no_balance = {a.id for a in m.areas if not a.balance}
    for link in m.links:
        for end in (link.a, link.b):
            if end in no_balance and link.kind not in ("proxy", "radial_intertie"):
                raise ModelError(f"market {M!r}: link {link.id!r} ({link.kind}) joins area {end!r}, which has no "
                                 "balance row; only proxy and radial_intertie links may")
    da = {p.id for p in m.da_passes}
    for p in m.da_passes:
        if p.carry_da:
            raise ModelError(f"market {M!r}: day-ahead pass {p.id!r} sets carry_da; a day-ahead pass carries from its "
                             "own chain (carry_from)")
    for p in m.rt_chain:
        for d in p.carry_da:
            if d not in da:
                raise ModelError(f"market {M!r}: pass {p.id!r} carries day-ahead commitments from {d!r}, which is not "
                                 "a pass of da_passes")
    processes = set(m.processes())
    for prod in m.products:
        for proc in (*prod.durations, *prod.duration_keys):
            if processes and proc not in processes:
                raise ModelError(f"market {M!r}: product {prod.id!r} gives a duration for process {proc!r}, which the "
                                 f"market does not have ({', '.join(sorted(processes))})")
    locations = {x.id for x in m.locations}
    remainder: dict[str, str] = {}
    for c in m.components:
        for s, d in c.derived.items():
            if d == "remainder":
                if s in remainder:
                    raise ModelError(f"market {M!r}: source {s!r} derives both {remainder[s]!r} and {c.id!r} as the "
                                     "remainder; at most one component per source")
                remainder[s] = c.id
            elif d[len("row:"):] not in locations:
                raise ModelError(f"market {M!r}: component {c.id!r} is derived in {s!r} from location "
                                 f"{d[len('row:'):]!r}, which the market does not define")
    roots = areas | set(sets)
    links = {x.id for x in m.links}
    classes = {x.id for x in m.penalty_classes}
    _unique(M, "injection rows", (g.id for g in m.injection_rows))
    for g in m.injection_rows:
        for k in g.sets:
            if k not in roots:
                raise ModelError(f"market {M!r}: injection row {g.id!r} names {k!r}, which is neither a location set "
                                 "nor an area")
        for k in g.links:
            if k not in links:
                raise ModelError(f"market {M!r}: injection row {g.id!r} names link {k!r}, which the market does not "
                                 "define")
        if g.penalty is not None and g.penalty not in classes:
            raise ModelError(f"market {M!r}: injection row {g.id!r} names penalty class {g.penalty!r}, which the "
                             "market does not define")
    _unique(M, "clock processes", (c.process for c in m.clock))
    for c in m.clock:
        if processes and c.process not in processes:
            raise ModelError(f"market {M!r}: the clock names process {c.process!r}, which the market does not have "
                             f"({', '.join(sorted(processes))})")


def _acyclic(market: str, edges: dict[str, tuple[str, ...]], what: str = "location sets") -> None:
    state: dict[str, int] = {}

    def visit(n: str, path: list[str]) -> None:
        st = state.get(n, 0)
        if st == 1:
            cycle = path[path.index(n):] + [n]
            raise ModelError(f"market {market!r}: {what} form a cycle: {' -> '.join(cycle)} (invariant 3: "
                             "hierarchies may nest or add but never cycle)" if what == "location sets" else
                             f"market {market!r}: {what} form a cycle: {' -> '.join(cycle)}")
        if st == 2:
            return
        state[n] = 1
        for nxt in edges.get(n, ()):
            if nxt in edges:
                visit(nxt, path + [n])
        state[n] = 2

    for n in edges:
        visit(n, [])
