"""Ancillary services, imbalance reserves, reliability capacity and flexible ramp: prices (`PRC_AS`,
`PRC_INTVL_AS`, `PRC_FLEX_RAMP`), requirements (`AS_REQ`, `ENE_FLEX_RAMP_REQT`, `DAM_CAP_REQ_AWRD_GRP`) and awards
(`AS_RESULTS`). They bind the Market's `series:` requirement quantities (`market.SERIES`).

**Layout** (the published file format of `PRC_AS` DAM): the long layout, `INTERVALSTARTTIME_GMT, INTERVALENDTIME_GMT, OPR_DT,
OPR_HR, OPR_INTERVAL, OPR_TYPE, ANC_TYPE, ANC_REGION, MARKET_RUN_ID, XML_DATA_ITEM, MW, GROUP`. `ANC_TYPE` is CAISO's
product code (`RU`, `RD`, `SR`, `NR`, `RMU`, `RMD`, ...), `ANC_REGION` the AS region (`AS_CAISO`, `AS_CAISO_EXP`,
...). The other reports were not sampled; they are read by the generic long parser, which keeps whatever
identifying columns they have.
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from . import oasis as O
from .long import LongRow, parse_long

# CAISO's AS codes -> the Market's product ids (market.TRAITS).
PRODUCT = {"RU": "reg_up", "RD": "reg_down", "SR": "spin", "NR": "non_spin", "IRU": "iru", "IRD": "ird",
           "RCU": "rcu", "RCD": "rcd", "FRU": "fru", "FRD": "frd"}
SECONDS = {"PRC_AS": 3600, "AS_REQ": 3600, "AS_RESULTS": 3600, "DAM_CAP_REQ_AWRD_GRP": 3600}


@dataclass(frozen=True, slots=True)
class ReserveValue:
    report: str
    code: str  # ANC_TYPE as published
    product: str | None  # the Market's product id, or None for a code it does not model (mileage, ...)
    region: str
    market_run: str | None
    item: str
    interval_end: datetime
    seconds: int
    value: float | None
    keys: tuple[tuple[str, str], ...] = ()


def _typed(r: LongRow) -> ReserveValue:
    code = r.key("ANC_TYPE") or r.key("PRODUCT") or r.key("FLEX_PROD_TYPE")
    region = r.key("ANC_REGION") or r.key("BAA_GRP_ID") or r.key("BAA_ID") or r.key("REQ_POINT")
    return ReserveValue(r.report, code, PRODUCT.get(code), region, r.market_run, r.item, r.interval_end, r.seconds,
                        r.value, r.keys)


def parse(paths: Path | str | Iterable[Path | str], report: str | None = None) -> O.ParseResult[ReserveValue]:
    paths = [paths] if isinstance(paths, (str, Path)) else list(paths)
    res = parse_long(paths, report=report)
    wrong: dict[tuple, int] = {}
    for r in res.records:
        sec = SECONDS.get(r.report) if r.market_run == "DAM" else None
        if sec is not None and r.seconds != sec:
            wrong[(r.report, r.seconds, sec)] = wrong.get((r.report, r.seconds, sec), 0) + 1
    for (rep, got, want), n in wrong.items():
        res.issues.append(O.Issue("interval_length", rep, None, f"{n} row(s) of {got} s, expected {want} s"))
    return O.ParseResult([_typed(r) for r in res.records], res.issues, res.files, res.terms_code)


__all__ = ["PRODUCT", "ReserveValue", "parse"]
