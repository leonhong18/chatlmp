"""The OASIS long layout, read generically: one row per interval, key set and data item, the value in one column.

Most OASIS reports share it (`PRC_AS`, `SLD_FCST`, `AS_REQ`, the WEIM transfer reports, `PRC_FUEL`, ...): the GMT
interval columns, the Pacific labels (`OPR_DT`, `OPR_HR`, `OPR_INTERVAL`), identifying columns that differ by report
(`ANC_TYPE` and `ANC_REGION`, `TAC_AREA_NAME`, `BAA_GRP_ID`, ...), an `XML_DATA_ITEM` and the value in `MW`, `PRC` or
`VALUE`. `parse_long` keeps every identifying column it finds, so a report whose columns were not sampled still
parses, and a family adapter gives the rows typed names.
"""
from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from . import oasis as O

VALUE_COLUMNS = ("MW", "PRC", "VALUE")
# Columns that are never part of a row's key: time, labels, the value, and OASIS bookkeeping.
NOT_KEYS = frozenset({O.START, O.END, O.OPR_DT, O.OPR_HR, O.OPR_INTERVAL, "XML_DATA_ITEM", "GROUP", "POS",
                      *VALUE_COLUMNS})


@dataclass(frozen=True, slots=True)
class LongRow:
    """One value of a long-layout report at one interval (canonical UTC end)."""

    report: str
    market_run: str | None
    item: str
    keys: tuple[tuple[str, str], ...]
    interval_end: datetime
    seconds: int
    value: float | None
    opr_day: date | None = None
    opr_hour: int | None = None
    opr_interval: int | None = None

    def key(self, column: str, default: str = "") -> str:
        return dict(self.keys).get(column, default)


def _paths(paths: Path | str | Iterable[Path | str]) -> list[Path]:
    if isinstance(paths, (str, Path)):
        return [Path(paths)]
    return [Path(p) for p in paths]


def _report(name: str, fallback: str) -> tuple[str, list[date] | None]:
    try:
        f = O.parse_name(name)
    except O.FormatError:
        return fallback, None
    return f.report, f.days


def parse_long(paths, *, report: str | None = None, seconds: int | None = None, required: Sequence[str] = (),
               keys: Sequence[str] | None = None, complete: bool = False, item_column: str = "XML_DATA_ITEM",
               ) -> O.ParseResult[LongRow]:
    """Every long-layout row of the given downloads. `seconds`: the expected interval length (an
    `interval_length` issue otherwise); `keys`: the identifying columns (default: every column not in `NOT_KEYS`);
    `complete`: also report intervals missing from the operating days the file names cover."""
    rows: list[LongRow] = []
    issues: list[O.Issue] = []
    files: list[str] = []
    for p in _paths(paths):
        for t in O.tables(p, required=(O.START, O.END, item_column, *required), one_of=(VALUE_COLUMNS,)):
            files.append(t.name)
            issues.extend(t.issues)
            rep, days = _report(t.name, report or "?")
            vcol = t.column(*VALUE_COLUMNS)
            # sorted, so a file with its columns in another order gives the same records
            kcols = sorted(c for c in (keys if keys is not None else t.header) if c in t.header and c not in NOT_KEYS
                           and c != item_column)
            keyed: dict[tuple, list] = {}
            for line, row in t.rows:
                st = O.stamp(row, issues, t.name, line, seconds=seconds)
                if st is None:
                    continue
                val = O.number(row[vcol], issues, t.name, line, vcol)
                k = tuple((c, row[c]) for c in kcols)
                item = row[item_column]
                rows.append(LongRow(rep, row.get("MARKET_RUN_ID") or None, item, k, st.end, st.seconds, val,
                                    st.opr_day, st.opr_hour, st.opr_interval))
                keyed.setdefault((item, k), []).append(st.end)
            if keyed:
                sec = seconds or rows[-1].seconds
                issues.extend(O.series_issues(t.name, {_show(k): v for k, v in keyed.items()}, sec,
                                              days if complete else None))
    return O.ParseResult(rows, issues, files, O.terms_code())


def _show(key: tuple) -> str:
    item, k = key
    return "/".join([*(v for _, v in k), item])


__all__ = ["VALUE_COLUMNS", "NOT_KEYS", "LongRow", "parse_long"]
