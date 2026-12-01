"""Binding constraints and their shadow prices: `PRC_NOMOGRAM` (day-ahead and HASP), `PRC_RTM_NOMOGRAM`,
`PRC_RTM_FLOWGATE` and `PRC_CNSTR`. Feeds E1 (the network at the point) and the constraint registry.

**Layout** (the published file format of `PRC_NOMOGRAM` DAM): `INTERVALSTARTTIME_GMT, INTERVALENDTIME_GMT,
OPR_DT, OPR_HR, OPR_INTERVAL, OPR_TYPE, MARKET_RUN_ID, NOMOGRAM_ID_XML, NOMOGRAM_ID, CONSTRAINT_CAUSE, PRC, GROUP`.
- Only binding intervals appear, so absent hours are not missing data and are not reported.
- One constraint can bind under several causes in one hour (base case and contingencies): the key is the pair
  (constraint, cause).
- Constraint ids are kept exactly as published, inner spaces included (`..._BR_1 _1`); they carry the network
  model's bus numbers, names and kV, which is all OASIS says about a constraint (no limit, no flow).
- The real-time reports were not sampled. The adapter takes the id from `NOMOGRAM_ID`, `FLOWGATE_ID` or
  `CONSTRAINT_ID`, and the price from `PRC`, `SHADOW_PRC`, `MW` or `VALUE`, whichever the header has.
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from . import oasis as O
from .long import _paths

ID_COLUMNS = ("NOMOGRAM_ID", "FLOWGATE_ID", "CONSTRAINT_ID")
PRICE_COLUMNS = ("PRC", "SHADOW_PRC", "MW", "VALUE")
SECONDS = {("PRC_NOMOGRAM", "DAM"): 3600, ("PRC_NOMOGRAM", "HASP"): 900, ("PRC_RTM_NOMOGRAM", None): 300,
           ("PRC_RTM_FLOWGATE", None): 300}


@dataclass(frozen=True, slots=True)
class ShadowPrice:
    report: str
    constraint: str
    cause: str
    market_run: str
    interval_end: datetime
    seconds: int
    price: float | None  # $/MWh
    opr_day: date | None = None
    opr_hour: int | None = None


def parse(paths: Path | str | Iterable[Path | str]) -> O.ParseResult[ShadowPrice]:
    out: list[ShadowPrice] = []
    issues: list[O.Issue] = []
    files: list[str] = []
    for p in _paths(paths):
        for t in O.tables(p, required=(O.START, O.END, "MARKET_RUN_ID"), one_of=(ID_COLUMNS, PRICE_COLUMNS)):
            files.append(t.name)
            issues.extend(t.issues)
            try:
                rep = O.parse_name(t.name).report
            except O.FormatError:
                rep = "?"
            idc, pc = t.column(*ID_COLUMNS), t.column(*PRICE_COLUMNS)
            keyed: dict[str, list] = {}
            for line, row in t.rows:
                run = row["MARKET_RUN_ID"]
                sec = SECONDS.get((rep, run), SECONDS.get((rep, None)))
                st = O.stamp(row, issues, t.name, line, seconds=sec)
                if st is None:
                    continue
                cid, cause = row[idc], row.get("CONSTRAINT_CAUSE", "")
                out.append(ShadowPrice(rep, cid, cause, run, st.end, st.seconds,
                                       O.number(row[pc], issues, t.name, line, pc), st.opr_day, st.opr_hour))
                keyed.setdefault(f"{cid} | {cause} | {run}", []).append(st.end)
            issues.extend(O.series_issues(t.name, keyed, 3600))
    out.sort(key=lambda r: (r.interval_end, r.constraint, r.cause))
    return O.ParseResult(out, issues, files, O.terms_code())


__all__ = ["ShadowPrice", "parse"]
