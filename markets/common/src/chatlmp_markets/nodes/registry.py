"""The node and aggregate registry by date.

What a market prices at, as it was on a day:

- **`Node`**: a pricing node (pnode, CPNode, settlement point, a bus), with the station it sits at, its kV, area and
  owner where the market publishes them;
- **`Aggregate`**: a hub, zone, interface or other aggregate, with its weighting rule (`fixed`, `equal`,
  `load_weighted`, `sensitivity`, `generation`);
- **`Membership`**: one node's weight in one aggregate.

Every row is dated like a parameter (docs/interfaces.md "Parameter tables"): `effective_from` and `effective_to` are
ISO days, `effective_to` the last day the row applies (inclusive, empty = still in force), and a row may end on the
day the next one of the same key starts (the later row takes that day). Any other overlap of one key is refused, with
every error listed. The keys are: a node's id; an aggregate's id; a membership's (aggregate, node).

    reg = load(package_dir / "nodes", market="pjm")   # nodes.csv, aggregates.csv, memberships.csv
    reg.nodes_on(date(2026, 1, 9), kind="pnode")
    reg.weights("WESTERN HUB", date(2026, 1, 9))       # {node id: weight}; `equal` gives 1/n each
    reg.diff(date(2025, 6, 1), date(2026, 6, 1))       # nodes and memberships added, removed, changed

A market's `WeightSet` (the data model) names its members by a parameter key; the members themselves, by date, live
here under the weight set's id.
"""
from __future__ import annotations

import csv
import io
import math
import numbers
from collections.abc import Iterable
from dataclasses import dataclass, fields, replace
from datetime import date, timedelta
from pathlib import Path
from typing import Literal

from ..model._frozen import ModelError, finish
from ..params.reader import parse_day

NodeKind = Literal["pnode", "bus", "gen", "load", "station", "settlement", "external", "other"]
AggregateKind = Literal["hub", "zone", "interface", "aggregate", "load_zone", "trading_hub"]
Rule = Literal["fixed", "equal", "load_weighted", "sensitivity", "generation"]
NODE_COLUMNS = ["id", "kind", "name", "station", "kv", "area", "owner", "lon", "lat", "effective_from", "effective_to",
                "source"]
AGGREGATE_COLUMNS = ["id", "kind", "rule", "title", "effective_from", "effective_to", "source"]
MEMBERSHIP_COLUMNS = ["aggregate", "node", "weight", "effective_from", "effective_to", "source"]
WEIGHT_TOL = 1e-6


class RegistryError(ValueError):
    """Rows the registry refuses, every one listed."""

    def __init__(self, errors: list[str]):
        self.errors = list(errors)
        super().__init__(f"{len(errors)} error(s) in the node registry:\n  " + "\n  ".join(errors[:50]))


def _dated(r) -> None:
    if not isinstance(r.effective_from, date):
        raise ModelError(f"{type(r).__name__}: effective_from must be a date, not {r.effective_from!r}")
    if r.effective_to is not None and (not isinstance(r.effective_to, date) or r.effective_to < r.effective_from):
        raise ModelError(f"{type(r).__name__}: effective_to {r.effective_to!r} is before effective_from {r.effective_from}")


def _covers(r, day: date) -> bool:
    return r.effective_from <= day and (r.effective_to is None or day <= r.effective_to)


@dataclass(frozen=True)
class Node:
    id: str
    kind: NodeKind
    effective_from: date
    effective_to: date | None = None
    name: str = ""
    station: str | None = None
    kv: float | None = None
    area: str | None = None
    owner: str | None = None
    lon: float | None = None
    lat: float | None = None
    source: str = ""

    def __post_init__(self):
        finish(self)
        _dated(self)
        for name in ("kv", "lon", "lat"):
            v = getattr(self, name)
            if v is not None and (isinstance(v, bool) or not isinstance(v, numbers.Real) or not math.isfinite(v)):
                raise ModelError(f"Node {self.id}: {name} {v!r} is not a finite number")


@dataclass(frozen=True)
class Aggregate:
    id: str
    kind: AggregateKind
    rule: Rule
    effective_from: date
    effective_to: date | None = None
    title: str = ""
    source: str = ""

    def __post_init__(self):
        finish(self)
        _dated(self)


@dataclass(frozen=True)
class Membership:
    aggregate: str
    node: str
    effective_from: date
    effective_to: date | None = None
    weight: float | None = None  # None for an `equal` aggregate
    source: str = ""

    def __post_init__(self):
        finish(self)
        _dated(self)
        if self.weight is not None and (not isinstance(self.weight, (int, float)) or not math.isfinite(self.weight)):
            raise ModelError(f"Membership {self.aggregate}/{self.node}: weight {self.weight!r} is not a number")


@dataclass(frozen=True)
class RegistryChange:
    """One difference between two days: `what` is node, aggregate or membership; `key` its id (a membership's is
    (aggregate, node)); `kind` added, removed or changed."""

    what: Literal["node", "aggregate", "membership"]
    key: str | tuple[str, str]
    kind: Literal["added", "removed", "changed"]
    before: object | None
    after: object | None


def _overlaps(label: str, rows: list) -> list[str]:
    """The dated-range rule of the parameter tables, for one key's rows."""
    errs = []
    rows = sorted(rows, key=lambda r: r.effective_from)
    for a, b in zip(rows, rows[1:]):
        if a.effective_from == b.effective_from:
            errs.append(f"{label}: two rows start {b.effective_from}")
        elif a.effective_to is None:
            errs.append(f"{label}: open-ended row from {a.effective_from} but a later one starts {b.effective_from}: set "
                        f"effective_to to {b.effective_from - timedelta(days=1)}")
        elif a.effective_to > b.effective_from:
            errs.append(f"{label}: {b.effective_from}..{b.effective_to or ''} overlaps {a.effective_from}..{a.effective_to}")
    return errs


def _on(rows: list, day: date):
    """The row in force on `day`: where one ends on the day the next starts, the later one."""
    best = None
    for r in rows:
        if _covers(r, day) and (best is None or r.effective_from > best.effective_from):
            best = r
    return best


class NodeRegistry:
    """One market's nodes, aggregates and memberships by date. It refuses overlapping ranges of one key, a
    membership of an unknown aggregate or node, a membership with no weight on any day its aggregate is `fixed` (one
    that turns fixed later included), and a membership outside its aggregate's or node's dates (every error listed).
    `warnings` keeps the rest: fixed weights that do not sum to 1 on a day an aggregate changes (it turns fixed, a
    member joins, or the day after a member ends)."""

    def __init__(self, market: str, nodes: Iterable[Node] = (), aggregates: Iterable[Aggregate] = (),
                 memberships: Iterable[Membership] = ()):
        self.market = market
        self._nodes: dict[str, list[Node]] = {}
        self._aggs: dict[str, list[Aggregate]] = {}
        self._mem: dict[tuple[str, str], list[Membership]] = {}
        for n in nodes:
            self._nodes.setdefault(n.id, []).append(n)
        for a in aggregates:
            self._aggs.setdefault(a.id, []).append(a)
        for m in memberships:
            self._mem.setdefault((m.aggregate, m.node), []).append(m)
        errs: list[str] = []
        for k, rs in self._nodes.items():
            errs += _overlaps(f"node {k}", rs)
        for k, rs in self._aggs.items():
            errs += _overlaps(f"aggregate {k}", rs)
        for (a, n), rs in self._mem.items():
            errs += _overlaps(f"membership {a}/{n}", rs)
            if a not in self._aggs:
                errs.append(f"membership {a}/{n}: no aggregate {a!r}")
            if n not in self._nodes and n not in self._aggs:
                errs.append(f"membership {a}/{n}: no node (or aggregate) {n!r}")
            for m in rs:
                for what, owner in (("aggregate", self._aggs.get(a)), ("node", self._nodes.get(n) or self._aggs.get(n))):
                    if owner and not _inside(m, owner):
                        errs.append(f"membership {a}/{n} from {m.effective_from}: outside its {what}'s dates")
                # every day the membership is in force, not only its first: an aggregate may turn fixed later
                fixed = [r for r in self._aggs.get(a, []) if r.rule == "fixed" and _overlap(m, r)]
                if fixed and m.weight is None:
                    since = min(r.effective_from for r in fixed)
                    when = f" (fixed from {since}, while the membership is in force)" if since > m.effective_from else ""
                    errs.append(f"membership {a}/{n} from {m.effective_from}: aggregate {a} is `fixed` and needs a "
                                f"weight{when}")
        if errs:
            raise RegistryError(errs)
        for rs in (*self._nodes.values(), *self._aggs.values(), *self._mem.values()):
            rs.sort(key=lambda r: r.effective_from)
        self._by_agg: dict[str, list[tuple[str, str]]] = {}
        for k in self._mem:
            self._by_agg.setdefault(k[0], []).append(k)
        self.warnings: list[str] = []
        for a, rs in self._aggs.items():
            mems = [m for k in self._by_agg.get(a, []) for m in self._mem[k]]
            # the days the members or their weights can change: a membership's first day and the day after its last
            change = {m.effective_from for m in mems} | {m.effective_to + timedelta(days=1) for m in mems
                                                          if m.effective_to is not None}
            for r in rs:
                if r.rule != "fixed":
                    continue
                for day in sorted(change | {r.effective_from}):
                    if _on(rs, day) is r:
                        w = self.weights(a, day)
                        if w and abs(sum(w.values()) - 1.0) > WEIGHT_TOL:
                            self.warnings.append(f"aggregate {a} on {day}: fixed weights sum to {sum(w.values()):.6g}, not 1")

    # ---- reading -------------------------------------------------------------------------------------------
    def node(self, id: str, day: date) -> Node:
        n = _on(self._nodes.get(id, []), day)
        if n is None:
            raise KeyError(f"market {self.market!r}: no node {id!r} on {day}" if id in self._nodes
                           else f"market {self.market!r} has no node {id!r}")
        return n

    def has_aggregate(self, id: str) -> bool:
        """Whether the registry holds aggregate `id` on any day (interface version 2)."""
        return id in self._aggs

    def aggregate(self, id: str, day: date) -> Aggregate:
        a = _on(self._aggs.get(id, []), day)
        if a is None:
            raise KeyError(f"market {self.market!r}: no aggregate {id!r} on {day}" if id in self._aggs
                           else f"market {self.market!r} has no aggregate {id!r}")
        return a

    def nodes_on(self, day: date, kind: str | None = None) -> list[Node]:
        out = [_on(rs, day) for rs in self._nodes.values()]
        return sorted((n for n in out if n is not None and (kind is None or n.kind == kind)), key=lambda n: n.id)

    def aggregates_on(self, day: date, kind: str | None = None) -> list[Aggregate]:
        out = [_on(rs, day) for rs in self._aggs.values()]
        return sorted((a for a in out if a is not None and (kind is None or a.kind == kind)), key=lambda a: a.id)

    def members(self, aggregate: str, day: date) -> list[Membership]:
        self.aggregate(aggregate, day)
        out = [_on(self._mem[k], day) for k in self._by_agg.get(aggregate, [])]
        return sorted((m for m in out if m is not None), key=lambda m: m.node)

    def weights(self, aggregate: str, day: date) -> dict[str, float]:
        """Node (or nested aggregate) → weight on `day`: `fixed` as published (every member of a fixed aggregate has
        a weight on every day, or the registry is refused; weights that do not sum to 1 are in `warnings` and are
        returned as published, never rescaled); `equal` 1/n each. The other rules
        (`load_weighted`, `sensitivity`, `generation`) are computed by the clearing packages from data; here they give
        the published weights when there are any, else equal shares as a placeholder the caller must not price on
        (`rule` says which)."""
        a = self.aggregate(aggregate, day)
        ms = self.members(aggregate, day)
        if not ms:
            return {}
        if a.rule == "equal" or all(m.weight is None for m in ms):
            return {m.node: 1.0 / len(ms) for m in ms}
        return {m.node: float(m.weight or 0.0) for m in ms}

    def containing(self, node: str, day: date) -> list[str]:
        """The aggregates a node belongs to on `day`."""
        return sorted(a for (a, n), rs in self._mem.items() if n == node and _on(rs, day) is not None
                      and _on(self._aggs[a], day) is not None)

    def at_station(self, station: str, day: date) -> list[Node]:
        return [n for n in self.nodes_on(day) if n.station == station]

    def stations_on(self, day: date) -> list[str]:
        return sorted({n.station for n in self.nodes_on(day) if n.station})

    def diff(self, before: date, after: date) -> list[RegistryChange]:
        """What differs between two days, by node, aggregate and membership (the row in force on each day)."""
        out: list[RegistryChange] = []
        for what, table in (("node", self._nodes), ("aggregate", self._aggs), ("membership", self._mem)):
            for k in sorted(table, key=str):
                a, b = _on(table[k], before), _on(table[k], after)
                if a is None and b is None:
                    continue
                if a is None:
                    out.append(RegistryChange(what, k, "added", None, b))
                elif b is None:
                    out.append(RegistryChange(what, k, "removed", a, None))
                elif _content(a) != _content(b):
                    out.append(RegistryChange(what, k, "changed", a, b))
        return out


def _content(r) -> tuple:
    return tuple(getattr(r, f.name) for f in fields(r) if f.name not in ("effective_from", "effective_to", "source"))


def _overlap(a, b) -> bool:
    """Whether two dated rows share a day."""
    return a.effective_from <= (b.effective_to or date.max) and b.effective_from <= (a.effective_to or date.max)


def _inside(m: Membership, owner: list) -> bool:
    """Every day of the membership falls in some row of its owner."""
    rows = sorted(owner, key=lambda r: r.effective_from)
    day = m.effective_from
    for r in rows:
        if r.effective_to is not None and r.effective_to < day:
            continue
        if r.effective_from > day:
            return False
        if r.effective_to is None:
            return True
        if m.effective_to is not None and r.effective_to >= m.effective_to:
            return True
        day = r.effective_to + timedelta(days=1)
    return False


# ---- CSV files --------------------------------------------------------------------------------------------------
def _cells(path: Path, columns: list[str], errs: list[str]) -> list[tuple[int, dict]]:
    text = path.read_text(encoding="utf-8-sig")
    rows = list(csv.reader(io.StringIO(text)))
    if not rows:
        errs.append(f"{path.name}: empty")
        return []
    head = [h.strip() for h in rows[0]]
    if head != columns:
        errs.append(f"{path.name}: columns must be exactly {', '.join(columns)} (got {', '.join(head)})")
        return []
    out = []
    for i, r in enumerate(rows[1:]):
        if not any(c.strip() for c in r):
            continue
        if len(r) != len(columns):  # a cell past the header, or one missing, is never dropped or guessed
            errs.append(f"{path.name}:{i + 2}: {len(r)} cells, but the header has {len(columns)} columns")
            continue
        out.append((i + 2, dict(zip(columns, (c.strip() for c in r)))))
    return out


def _num(v: str, name: str = "value") -> float | None:
    """A number cell: empty is None; anything else must be a finite number (`nan` and `inf` are refused)."""
    if v == "":
        return None
    try:
        f = float(v)
    except ValueError:
        raise ValueError(f"{name} {v!r} is not a number") from None
    if not math.isfinite(f):
        raise ValueError(f"{name} {v!r} is not a finite number")
    return f


def load(directory: Path | str, market: str) -> NodeRegistry:
    """A market's registry from `nodes.csv`, `aggregates.csv` and `memberships.csv` in `directory` (each optional;
    the columns exactly as `NODE_COLUMNS`, `AGGREGATE_COLUMNS`, `MEMBERSHIP_COLUMNS`). RegistryError lists every
    error, the cell ones and the cross-row ones."""
    d = Path(directory)
    errs: list[str] = []
    built: dict[str, list] = {"nodes": [], "aggregates": [], "memberships": []}
    specs = (("nodes", NODE_COLUMNS, lambda c: Node(
                 id=c["id"], kind=c["kind"], name=c["name"], station=c["station"] or None, kv=_num(c["kv"], "kv"),
                 area=c["area"] or None, owner=c["owner"] or None, lon=_num(c["lon"], "lon"), lat=_num(c["lat"], "lat"),
                 effective_from=parse_day(c["effective_from"]),
                 effective_to=parse_day(c["effective_to"]) if c["effective_to"] else None, source=c["source"])),
             ("aggregates", AGGREGATE_COLUMNS, lambda c: Aggregate(
                 id=c["id"], kind=c["kind"], rule=c["rule"], title=c["title"],
                 effective_from=parse_day(c["effective_from"]),
                 effective_to=parse_day(c["effective_to"]) if c["effective_to"] else None, source=c["source"])),
             ("memberships", MEMBERSHIP_COLUMNS, lambda c: Membership(
                 aggregate=c["aggregate"], node=c["node"], weight=_num(c["weight"], "weight"),
                 effective_from=parse_day(c["effective_from"]),
                 effective_to=parse_day(c["effective_to"]) if c["effective_to"] else None, source=c["source"])))
    for name, cols, make in specs:
        p = d / f"{name}.csv"
        if not p.is_file():
            continue
        for line, c in _cells(p, cols, errs):
            if not c.get("source"):
                errs.append(f"{p.name}:{line}: `source` is required (where the row was published)")
                continue
            try:
                built[name].append(make(c))
            except (ValueError, ModelError) as e:
                errs.append(f"{p.name}:{line}: {e}")
    if errs:
        raise RegistryError(errs)
    return NodeRegistry(market, built["nodes"], built["aggregates"], built["memberships"])


def ended(r, day: date):
    """A copy of a row ending on `day` (to close a row when its successor is added)."""
    return replace(r, effective_to=day)


__all__ = ["Node", "Aggregate", "Membership", "NodeRegistry", "RegistryChange", "RegistryError", "NodeKind",
           "AggregateKind", "Rule", "NODE_COLUMNS", "AGGREGATE_COLUMNS", "MEMBERSHIP_COLUMNS", "load", "ended"]
