"""Load and renewable forecasts: `SLD_FCST` (every vintage: `7DA`, `2DA`, `DAM`, `RTPD`, `RTM`, `ACTUAL`),
`SLD_REN_FCST` and `EDAM_WND_SLR_FORECAST_GRP`. Day-ahead demand in the back-cast, and the forecast bias study.

**Layout** (the published file format of `SLD_FCST` DAM): `INTERVALSTARTTIME_GMT, INTERVALENDTIME_GMT, LOAD_TYPE, OPR_DT,
OPR_HR, OPR_INTERVAL, MARKET_RUN_ID, TAC_AREA_NAME, LABEL, XML_DATA_ITEM, POS, MW, EXECUTION_TYPE, GROUP`. The
forecast area is a TAC area (or a WEIM BAA, `AVA`, ...); `MARKET_RUN_ID` is the vintage. The renewable reports were
not sampled and are read by the generic long parser (their area is typically `TRADING_HUB` and the kind
`RENEWABLE_TYPE`).

**The real-time vintages** are asked as `market_run_id=RTM` with `execution_type=RTPD` (fifteen-minute) or `RTD`
(five-minute) (OASIS Interface Specification v5.1.2, `SLD_FCST` examples), so `MARKET_RUN_ID` alone
does not say which: `Forecast.execution` keeps `EXECUTION_TYPE`, and the interval length is checked against it. Not
seen in a real file yet.
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from . import oasis as O
from .long import parse_long

VINTAGE_SECONDS = {"7DA": 3600, "2DA": 3600, "DAM": 3600, "ACTUAL": 3600, "RTPD": 900, "RTM": 300, "RTD": 300}


def vintage(market_run: str | None, execution: str | None) -> str | None:
    """The forecast vintage a row is: `EXECUTION_TYPE` for a real-time (`RTM`) row that names one, else the run."""
    return execution if market_run == "RTM" and execution in ("RTPD", "RTD") else market_run


@dataclass(frozen=True, slots=True)
class Forecast:
    report: str
    area: str
    vintage: str | None  # MARKET_RUN_ID
    kind: str  # LABEL, RENEWABLE_TYPE, or the data item
    item: str
    interval_end: datetime
    seconds: int
    mw: float | None
    execution: str | None = None  # EXECUTION_TYPE (module docstring, "The real-time vintages")


def parse(paths: Path | str | Iterable[Path | str], complete: bool = True) -> O.ParseResult[Forecast]:
    """Every forecast value; with `complete`, intervals an area lacks over the covered days are `missing`."""
    res = parse_long(paths, complete=complete)
    out = []
    wrong: dict[tuple, int] = {}
    for r in res.records:
        execution = r.key("EXECUTION_TYPE") or None
        run = vintage(r.market_run, execution)
        want = VINTAGE_SECONDS.get(run or "")
        if r.report == "SLD_FCST" and want is not None and r.seconds != want:
            wrong[(run, r.seconds, want)] = wrong.get((run, r.seconds, want), 0) + 1
        area = r.key("TAC_AREA_NAME") or r.key("TRADING_HUB") or r.key("BAA_ID")
        kind = r.key("LABEL") or r.key("RENEWABLE_TYPE") or r.item
        out.append(Forecast(r.report, area, r.market_run, kind, r.item, r.interval_end, r.seconds, r.value, execution))
    for (run, got, want), n in wrong.items():
        res.issues.append(O.Issue("interval_length", "SLD_FCST", None, f"{run}: {n} row(s) of {got} s, expected {want} s"))
    return O.ParseResult(out, res.issues, res.files, res.terms_code)


__all__ = ["VINTAGE_SECONDS", "Forecast", "parse", "vintage"]
