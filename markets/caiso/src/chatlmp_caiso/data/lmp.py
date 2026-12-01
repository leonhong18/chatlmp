"""LMP and its components: `PRC_LMP` (day-ahead, also the all-node group `DAM_LMP_GRP`), `PRC_HASP_LMP`,
`PRC_RTPD_LMP` (FMM), `PRC_INTVL_LMP` (RTD) and `PRC_SPTIE_LMP`.

**Layout** (the published file format of the day-ahead `DAM_LMP_GRP` and single-node `PRC_LMP`): long, one row per node,
interval and data item. Columns `INTERVALSTARTTIME_GMT, INTERVALENDTIME_GMT, OPR_DT, OPR_HR, OPR_INTERVAL,
NODE_ID_XML, NODE_ID, NODE, MARKET_RUN_ID, LMP_TYPE, XML_DATA_ITEM, PNODE_RESMRID, GRP_TYPE, POS, MW, GROUP`.
- The all-node group holds one member per data item (`..._PRC_LMP_DAM_LMP_v12.csv`, `_MCE_`, `_MCC_`, `_MCL_`,
  `_MGHG_`); a single-node SingleZip holds all items in one CSV. Both pivot the same way.
- The value column is `MW` in the day-ahead files. The real-time reports were not sampled; the OASIS specification
  and common practice give `PRC` (FMM) and `VALUE` (RTD), and the adapter takes whichever one of `MW`, `PRC`,
  `VALUE` the header has.
- Aggregate node ids end in `-APND` (`TH_<name>_GEN-APND`); `NodePrice.location` drops it, as the Market's location
  ids do.

**Components.** The data items are table rows, not literals: `component.oasis_item.lmp` (`LMP_PRC`) and
`component.oasis_item.{MCE,MCC,MCL,MGHG}`, mapped to the canonical `energy`, `congestion`, `loss`, `ghg`, all with
sign +1 (`data.oasis.LMP_PART_SIGN`). `LMP_GHG_PRC` is read as the day-ahead GHG item too (the published group file's
format; open item H15 in docs/sources.md). `identity()` runs the shared E0 check
(`chatlmp_markets.model.components.schema`) on the pivoted rows with the Market's components.

**Time.** The interval end is `INTERVALENDTIME_GMT`; `OPR_DT`/`OPR_HR`/`OPR_INTERVAL` are checked against it
(`data.clock`). Day-ahead hours are 3,600 s, HASP and FMM 900 s, RTD 300 s.
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime
from functools import lru_cache
from pathlib import Path

from . import oasis as O
from .long import VALUE_COLUMNS, _paths

SECONDS = {"PRC_LMP": 3600, "DAM_LMP_GRP": 3600, "PRC_HASP_LMP": 900, "PRC_RTPD_LMP": 900, "PRC_INTVL_LMP": 300,
           "PRC_SPTIE_LMP": None}
REPORTS = tuple(SECONDS)
APND = "-APND"
REQUIRED = (O.START, O.END, O.OPR_DT, O.OPR_HR, "NODE_ID", "MARKET_RUN_ID", "XML_DATA_ITEM")
FIELDS = ("lmp", "energy", "congestion", "loss", "ghg")


@lru_cache(maxsize=1)
def items() -> dict[str, str]:
    """{OASIS data item: NodePrice field}, from the parameter tables."""
    from ..rules import reader
    r = reader()
    out = {r.text("component.oasis_item.lmp"): "lmp"}
    for name, f in (("MCE", "energy"), ("MCC", "congestion"), ("MCL", "loss"), ("MGHG", "ghg")):
        out[r.text(f"component.oasis_item.{name}")] = f
    return out


@lru_cache(maxsize=1)
def sources() -> dict[str, str]:
    """{OASIS report: component source key} (`component.source.*`: PRC_LMP -> dam_lmp, ...)."""
    from ..rules import reader
    r = reader()
    return {r.text(f"component.source.{s}"): s for s in r.suffixes("component.source.")}


@dataclass(frozen=True, slots=True)
class NodePrice:
    """One node's price at one interval: the published total and its four components ($/MWh; None when the file
    did not carry that item)."""

    report: str
    node: str
    market_run: str
    interval_end: datetime
    seconds: int
    lmp: float | None
    energy: float | None
    congestion: float | None
    loss: float | None
    ghg: float | None
    opr_day: date | None = None
    opr_hour: int | None = None
    opr_interval: int | None = None

    @property
    def location(self) -> str:
        """The Market's location id: the node id without OASIS's `-APND` suffix."""
        return self.node[:-len(APND)] if self.node.endswith(APND) else self.node

    @property
    def aggregate(self) -> bool:
        return self.node.endswith(APND)

    def identity_row(self) -> dict[str, float | None]:
        """The row keyed by OASIS data item, as the Market's components name the columns (E0)."""
        return {item: getattr(self, f) for item, f in items().items()}


def parse(paths: Path | str | Iterable[Path | str]) -> O.ParseResult[NodePrice]:
    """Every node price in the given downloads (a group zip, a SingleZip, or several), pivoted from the long
    layout. Issues: the table's own, plus `unknown_item`, `duplicate` (one item twice for a node-interval),
    `incomplete` (node-intervals lacking items that others have), `missing` (intervals a node lacks on the operating
    days the file names cover) and the time issues of `oasis.stamp`."""
    known = items()
    acc: dict[tuple, dict] = {}
    meta: dict[tuple, tuple] = {}
    issues: list[O.Issue] = []
    files: list[str] = []
    days: dict[str, set] = {}
    for p in _paths(paths):
        for t in O.tables(p, required=REQUIRED, one_of=(VALUE_COLUMNS,)):
            files.append(t.name)
            issues.extend(t.issues)
            try:
                fn = O.parse_name(t.name)
                rep = "PRC_LMP" if fn.report == "DAM_LMP_GRP" else fn.report
                file_days = fn.days
            except O.FormatError:
                rep, file_days = "?", None
            sec = SECONDS.get(rep)
            vcol = t.column(*VALUE_COLUMNS)
            for line, row in t.rows:
                item = row["XML_DATA_ITEM"]
                f = known.get(item)
                if f is None:
                    issues.append(O.Issue("unknown_item", t.name, line, f"XML_DATA_ITEM {item!r}"))
                    continue
                st = O.stamp(row, issues, t.name, line, seconds=sec)
                if st is None:
                    continue
                v = O.number(row[vcol], issues, t.name, line, vcol)
                key = (rep, row["NODE_ID"], row["MARKET_RUN_ID"], st.end)
                cell = acc.setdefault(key, {})
                if f in cell:
                    issues.append(O.Issue("duplicate", t.name, line,
                                          f"{row['NODE_ID']} {item} at {st.end:%Y-%m-%dT%H:%M}Z appears twice"))
                    continue
                cell[f] = v
                meta.setdefault(key, (st.seconds, st.opr_day, st.opr_hour, st.opr_interval))
                if file_days:
                    days.setdefault(rep, set()).update(file_days)
    out = []
    for key, cell in acc.items():
        rep, node, run, end = key
        sec, d, h, i = meta[key]
        out.append(NodePrice(rep, node, run, end, sec, *(cell.get(f) for f in FIELDS), d, h, i))
    out.sort(key=lambda r: (r.report, r.node, r.interval_end))
    if out:
        have = {f for c in acc.values() for f in c}
        short = sum(1 for c in acc.values() if set(c) != have)
        if short:
            issues.append(O.Issue("incomplete", ",".join(files), None,
                                  f"{short} node-interval(s) lack some of {sorted(have)}"))
        by: dict[tuple, dict] = {}
        for r in out:
            by.setdefault((r.report, r.seconds), {}).setdefault(f"{r.node}/{r.market_run}", []).append(r.interval_end)
        for (rep, sec), keyed in by.items():
            issues.extend(O.series_issues(",".join(files), keyed, sec, days.get(rep)))
    return O.ParseResult(out, issues, files, O.terms_code())


def identity(records: Iterable[NodePrice], rounding: float = 0.00001, tolerance: float | None = None):
    """The E0 identity (LMP = MCE + MCC + MCL + MGHG with the table signs) over parsed prices, per component
    source: {source key: IdentityReport}. OASIS publishes five decimals, hence the default rounding."""
    from chatlmp_markets.model.components import schema

    from ..market import MARKET
    src = sources()
    total = next(i for i, f in items().items() if f == "lmp")
    groups: dict[str, list[dict]] = {}
    for r in records:
        s = src.get(r.report)
        if s is not None:
            groups.setdefault(s, []).append(r.identity_row())
    return {s: schema(MARKET.components, s, total, rounding=rounding, tolerance=tolerance).check(rows)
            for s, rows in groups.items()}


__all__ = ["SECONDS", "REPORTS", "APND", "NodePrice", "items", "sources", "parse", "identity"]
