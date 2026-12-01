"""Reference lists and daily reference prices: `ATL_APNODE` (aggregate pricing nodes), `ATL_PNODE`, `ATL_RESOURCE`,
`PRC_GHG_ALLOWANCE`, `PRC_FUEL` and `PRC_CORR_GRP` (price corrections). `ATL_APNODE` feeds the node registry.

**`ATL_APNODE` layout** (the published file format, checked against your own file when it is read): `APNODE_ID,
APNODE_TYPE, CRR_SOURCE_SINK, DESCRIPTION, COMMENTS, CB_NODE_FLAG, MAX_CB_MW, MAX_CB_MW_EFF_START_DT,
MAX_CB_MW_EFF_END_DT, MAX_CB_MW_EFF_START_DT_GMT, MAX_CB_MW_EFF_END_DT_GMT, EFF_START_DT_GMT, EFF_END_DT_GMT,
EFF_START_DT, EFF_END_DT`.
- Effective dates are given in Pacific wall time (`YYYY-MM-DDTHH:MM:SS`, no offset) and in GMT. The registry's days are
  Pacific operating days, so `effective_from` is the local start's day and `effective_to` the local end's day
  (inclusive, as `chatlmp_markets.nodes` reads it).
- Types the reader maps (`KIND`): `TH` (trading hubs, with `_ONPEAK` and `_OFFPEAK` variants) and the load zones
  `DPZ` (DLAPs), `DEPZ` (ELAPs) and `SPZ` (SLAPs); any other type code is kept as an `aggregate`.
- `to_registry` maps them onto `chatlmp_markets.nodes.Aggregate` records: `TH` is a `trading_hub`, the load zones
  (`DPZ`, `DEPZ`, `SPZ`) a `load_zone`, the rest `aggregate`. Weights are not in this list; hub and LAP weights are
  published elsewhere, so the rule is `generation` for hubs and `load_weighted` for load zones, as CAISO defines them
  (BPM-MO 3.1.5).

The other lists were not sampled: `parse_list` reads any one-row-per-entity listing with every column kept, and the
reference prices go through the generic long parser.
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from . import clock
from . import oasis as O
from .long import LongRow, _paths, parse_long

REQUIRED = ("APNODE_ID", "APNODE_TYPE", "EFF_START_DT", "EFF_END_DT")
KIND = {"TH": "trading_hub", "DPZ": "load_zone", "DEPZ": "load_zone", "SPZ": "load_zone"}
RULE = {"trading_hub": "generation", "load_zone": "load_weighted"}
APND = "-APND"


@dataclass(frozen=True, slots=True)
class ApNode:
    id: str  # as published, with -APND
    type: str
    description: str
    crr_source_sink: str
    cb_node: bool  # convergence bidding allowed
    max_cb_mw: float | None
    effective_from: date
    effective_to: date | None

    @property
    def location(self) -> str:
        return self.id[:-len(APND)] if self.id.endswith(APND) else self.id


def _local_day(cell: str) -> date | None:
    if not cell:
        return None
    return clock.local_wall(cell).date()


def parse(paths: Path | str | Iterable[Path | str]) -> O.ParseResult[ApNode]:
    out: list[ApNode] = []
    issues: list[O.Issue] = []
    files: list[str] = []
    for p in _paths(paths):
        for t in O.tables(p, required=REQUIRED):
            files.append(t.name)
            issues.extend(t.issues)
            seen: set[tuple] = set()
            for line, row in t.rows:
                try:
                    a, b = _local_day(row["EFF_START_DT"]), _local_day(row["EFF_END_DT"])
                except clock.ClockError as e:
                    issues.append(O.Issue("bad_time", t.name, line, str(e)))
                    continue
                if a is None or (b is not None and b < a):
                    issues.append(O.Issue("bad_time", t.name, line, f"effective {row['EFF_START_DT']!r} .. "
                                                                    f"{row['EFF_END_DT']!r}"))
                    continue
                key = (row["APNODE_ID"], a)
                if key in seen:
                    issues.append(O.Issue("duplicate", t.name, line, f"{row['APNODE_ID']} from {a} listed twice"))
                    continue
                seen.add(key)
                out.append(ApNode(row["APNODE_ID"], row["APNODE_TYPE"], row.get("DESCRIPTION", ""),
                                  row.get("CRR_SOURCE_SINK", ""), row.get("CB_NODE_FLAG", "") == "Y",
                                  O.number(row.get("MAX_CB_MW", ""), issues, t.name, line, "MAX_CB_MW"), a, b))
    out.sort(key=lambda r: (r.id, r.effective_from))
    return O.ParseResult(out, issues, files, O.terms_code())


def to_registry(apnodes: Iterable[ApNode], source: str = "CAISO OASIS ATL_APNODE"):
    """`chatlmp_markets.nodes.Aggregate` records for the aggregate pricing nodes, ids without `-APND` (as the
    Market's locations)."""
    from chatlmp_markets.nodes.registry import Aggregate
    out = []
    for n in apnodes:
        kind = KIND.get(n.type, "aggregate")
        out.append(Aggregate(id=n.location, kind=kind, rule=RULE.get(kind, "fixed"), title=n.description or n.type,
                             effective_from=n.effective_from, effective_to=n.effective_to,
                             source=f"{source} ({n.type})"))
    return out


@dataclass(frozen=True)
class ListRow:
    report: str
    cells: tuple[tuple[str, str], ...]

    def get(self, column: str, default: str = "") -> str:
        return dict(self.cells).get(column, default)


def parse_list(paths: Path | str | Iterable[Path | str], required: tuple[str, ...] = ()) -> O.ParseResult[ListRow]:
    """Any one-row-per-entity listing (`ATL_PNODE`, `ATL_RESOURCE`, ...), every column kept."""
    out: list[ListRow] = []
    issues: list[O.Issue] = []
    files: list[str] = []
    for p in _paths(paths):
        for t in O.tables(p, required=required):
            files.append(t.name)
            issues.extend(t.issues)
            try:
                rep = O.parse_name(t.name).report
            except O.FormatError:
                rep = "?"
            out.extend(ListRow(rep, tuple(row.items())) for _, row in t.rows)
    return O.ParseResult(out, issues, files, O.terms_code())


def parse_prices(paths: Path | str | Iterable[Path | str]) -> O.ParseResult[LongRow]:
    """`PRC_GHG_ALLOWANCE`, `PRC_FUEL`, `PRC_CORR_GRP`: the generic long layout."""
    return parse_long(paths)


__all__ = ["ApNode", "ListRow", "KIND", "parse", "to_registry", "parse_list", "parse_prices"]
