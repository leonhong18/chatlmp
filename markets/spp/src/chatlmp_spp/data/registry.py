"""The pricing-node registry from the modeling reports (products `spp.sl-pnode-registry`, `spp.hub-definitions`,
`spp.interface-definitions`), and its conversion into the shared node registry (`chatlmp_markets.nodes.registry`).

- **`SL_to_Pnode_to_Zone_with_Area.csv`**: `EFFECTIVEDATE, TERMINATIONDATE, SETLOCNAME, SETLOCTYPE, ASSET_TYPE,
  PARENTPNODE, CHILDPNODE, ENODE, NODE_AREA, RESZONE`. Dated rows. The dates are GMT instants of a local (CPT)
  midnight: `01/01/2017 06:00:00` is 2017-01-01 00:00 CST. So a row applies from the CPT day of its effective
  instant, and its last day is the CPT day before its termination instant (`12/31/2999` means open).
- **`Hub_Definitions.csv`, `Interface_Definitions.csv`**: `Settlement Location Name, Parent PNode, Child PNode,
  Weighting Factor, Settlement Location Type, BAA`. Not dated: they are snapshots, so `to_registry` dates them from
  the day the snapshot was taken (`as_of`) and never earlier. Never backdate them.

`to_registry` gives `Node`, `Aggregate` and `Membership` rows: each settlement location and each child pnode is a
node; each hub or interface an aggregate with rule `fixed` and its child pnodes as members at the published weights;
each Reserve Zone (`reserve_zone.<z>`, rule `equal`) with its pnodes, dated as the registry rows are.
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from chatlmp_markets import timeline

from ._read import FormatError, Issue, Parsed, area, first_of_repeats, gmt, num, read_table, req, text

OPEN_YEAR = 2999
SL_TYPES = {"HUB": "hub", "INT": "interface"}


@dataclass(frozen=True, slots=True)
class SettlementPnode:
    effective_from: date
    effective_to: date | None
    settlement_location: str
    sl_type: str
    asset_type: str
    parent_pnode: str
    child_pnode: str
    enode: str
    node_area: str
    reserve_zone: str


@dataclass(frozen=True, slots=True)
class Weight:
    settlement_location: str
    parent_pnode: str
    child_pnode: str
    weight: float
    sl_type: str
    area: str


def _local_day(cell: str, t, ln) -> datetime:
    try:
        return gmt(cell)
    except FormatError as e:
        raise FormatError(f"{t.name}: line {ln}: {e}") from None


def day_from(instant: datetime) -> date:
    w, _ = timeline.from_utc(instant, timeline.CPT)
    return w.date()


def last_day(instant: datetime) -> date | None:
    """The last CPT day a row ending at `instant` applies: the day before when it ends at a local midnight."""
    if instant.year >= OPEN_YEAR:
        return None
    w, _ = timeline.from_utc(instant, timeline.CPT)
    return w.date() - timedelta(days=1) if (w.hour, w.minute, w.second) == (0, 0, 0) else w.date()


def parse(source, product: str, *, day: date | None = None, name: str = "", version: str | None = None) -> Parsed:
    issues: list[Issue] = []
    if product == "spp.sl-pnode-registry":
        t = read_table(source, ["EFFECTIVEDATE", "TERMINATIONDATE", "SETLOCNAME", "CHILDPNODE"], name=name)
        c = {k: t.col(k) for k in ("EFFECTIVEDATE", "TERMINATIONDATE", "SETLOCNAME", "SETLOCTYPE", "ASSET_TYPE",
                                   "PARENTPNODE", "CHILDPNODE", "ENODE", "NODE_AREA", "RESZONE")}
        recs = []
        for ln, cells in t.rows():
            start = day_from(_local_day(cells[c["EFFECTIVEDATE"]], t, ln))
            end = last_day(_local_day(cells[c["TERMINATIONDATE"]], t, ln))
            if end is not None and end < start:
                issues.append(Issue("empty_range", f"terminates {end} before it starts {start}", ln,
                                    text(cells[c["SETLOCNAME"]])))
                continue
            recs.append((ln, SettlementPnode(start, end, *(text(cells[c[k]]) for k in (
                "SETLOCNAME", "SETLOCTYPE", "ASSET_TYPE", "PARENTPNODE", "CHILDPNODE", "ENODE", "NODE_AREA",
                "RESZONE")))))
        kept = first_of_repeats(recs, issues, label=lambda r: r.settlement_location)  # a row equal to an earlier one
        return Parsed(product, tuple(kept), tuple(issues), t.name, day, version)
    if product in ("spp.hub-definitions", "spp.interface-definitions"):
        t = read_table(source, ["Settlement Location Name", "Parent PNode", "Child PNode", "Weighting Factor"],
                       name=name)
        cs, cp, cc, cw = (t.col(k) for k in ("Settlement Location Name", "Parent PNode", "Child PNode",
                                             "Weighting Factor"))
        ct = t.col("Settlement Location Type") if t.has("Settlement Location Type") else None
        cb = t.col("BAA") if t.has("BAA") else None
        recs, seen = [], {}
        for ln, cells in t.rows():
            k = (text(cells[cs]), text(cells[cc]))
            if k in seen:
                issues.append(Issue("duplicate", f"member repeats line {seen[k]}", ln, k[0]))
                continue
            seen[k] = ln
            w = req(cells[cw], t.name, ln)
            if w < 0:
                raise FormatError(f"{t.name}: line {ln}: negative weighting factor {w}")
            recs.append(Weight(k[0], text(cells[cp]), k[1], w, text(cells[ct]) if ct is not None else "",
                               area(cells[cb] if cb is not None else None, t.name, ln)))
        return Parsed(product, tuple(recs), tuple(issues), t.name, day, version)
    raise FormatError(f"{product!r} is not a registry product")


def to_registry(sl_rows: Iterable[SettlementPnode], weights: Iterable[Weight], as_of: date,
                source: str = "spp modeling-reports"):
    """(nodes, aggregates, memberships) for `chatlmp_markets.nodes.registry.NodeRegistry`. The weights are a
    snapshot taken on `as_of`, so their aggregates and memberships start that day."""
    from chatlmp_markets.nodes.registry import Aggregate, Membership, Node

    nodes: dict[tuple[str, date], Node] = {}
    for r in sl_rows:
        for nid, kind in ((r.settlement_location, "settlement"), (r.child_pnode, "pnode")):
            if not nid or (nid, r.effective_from) in nodes:
                continue
            nodes[(nid, r.effective_from)] = Node(nid, kind, r.effective_from, r.effective_to, area=r.node_area or None,
                                                  source=source)
    aggs: dict[str, Aggregate] = {}
    mems: list[Membership] = []
    zones: dict[str, list[SettlementPnode]] = {}
    for r in sl_rows:
        if r.reserve_zone and r.child_pnode:
            zones.setdefault(r.reserve_zone, []).append(r)
    for z, rows in zones.items():
        aid = f"reserve_zone.{z.lower()}"
        aggs[aid] = Aggregate(aid, "zone", "equal", min(r.effective_from for r in rows), source=source)
        mems.extend(_zone_memberships(aid, rows, source))
    for w in weights:
        kind = SL_TYPES.get(w.sl_type.upper(), "aggregate")
        if w.settlement_location not in aggs:
            aggs[w.settlement_location] = Aggregate(w.settlement_location, kind, "fixed", as_of, source=source)
        mems.append(Membership(w.settlement_location, w.child_pnode, as_of, weight=w.weight, source=source))
    return list(_one_per_key(nodes.values())), list(aggs.values()), mems


def _zone_memberships(aggregate: str, rows: list[SettlementPnode], source: str):
    """One membership per pnode and date range of a Reserve Zone: ranges of one pnode (several settlement locations
    can sit on it) are merged, so memberships do not overlap."""
    from chatlmp_markets.nodes.registry import Membership

    by_node: dict[str, list[tuple[date, date | None]]] = {}
    for r in sorted(rows, key=lambda x: x.effective_from):
        spans = by_node.setdefault(r.child_pnode, [])
        if spans and (spans[-1][1] is None or r.effective_from <= spans[-1][1] + timedelta(days=1)):
            start, end = spans[-1]
            spans[-1] = (start, None if end is None or r.effective_to is None else max(end, r.effective_to))
        else:
            spans.append((r.effective_from, r.effective_to))
    return [Membership(aggregate, node, a, b, source=source) for node, spans in by_node.items() for a, b in spans]


def _one_per_key(nodes):
    """Nodes keyed by id with overlapping dated rows merged (a pnode that sits under several settlement locations
    appears once per range)."""
    by_id: dict[str, list] = {}
    for n in nodes:
        by_id.setdefault(n.id, []).append(n)
    for rows in by_id.values():
        rows.sort(key=lambda n: n.effective_from)
        cur = rows[0]
        for n in rows[1:]:
            end = cur.effective_to
            if end is None or n.effective_from <= end + timedelta(days=1):
                if end is not None and (n.effective_to is None or n.effective_to > end):
                    cur = type(cur)(cur.id, cur.kind, cur.effective_from, n.effective_to, area=cur.area,
                                    source=cur.source)
                continue
            yield cur
            cur = n
        yield cur
