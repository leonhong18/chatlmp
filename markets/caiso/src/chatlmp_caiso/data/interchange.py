"""Interchange and schedules: WEIM transfers and limits (`ENE_EIM_TRANSFER[_TIE]`, `ENE_EIM_TRANSFER_LIMITS[_TIE]`,
`ENE_EIM_DYN_NSI`), tie schedules (`DAM_ENE_SCH_BY_TIE_GRP`) and system load and resource schedules (`ENE_SLRS`).
The transfer pairs per interval fill the Market's empty `links` (gap G1 in params/KEYS.md).

**Layout.** None of these was sampled. They follow the OASIS long layout and are read by the generic parser, which
keeps every identifying column (`BAA_GRP_ID`, `FROM_BAA`, `TO_BAA`, `TIE_NAME`, `DIRECTION`, ...). `Flow.pair`
reads the two ends from whichever pair of `FROM_`/`TO_` columns a file has. Check a real file against this before
building on it.
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from . import oasis as O
from .long import parse_long

PAIRS = (("FROM_BAA", "TO_BAA"), ("FROM_BAA_ID", "TO_BAA_ID"), ("FROM_BAA_GRP", "TO_BAA_GRP"))


@dataclass(frozen=True, slots=True)
class Flow:
    report: str
    market_run: str | None
    item: str
    keys: tuple[tuple[str, str], ...]
    interval_end: datetime
    seconds: int
    mw: float | None

    @property
    def pair(self) -> tuple[str, str] | None:
        k = dict(self.keys)
        for a, b in PAIRS:
            if k.get(a) and k.get(b):
                return k[a], k[b]
        return None


def parse(paths: Path | str | Iterable[Path | str]) -> O.ParseResult[Flow]:
    res = parse_long(paths)
    out = [Flow(r.report, r.market_run, r.item, r.keys, r.interval_end, r.seconds, r.value) for r in res.records]
    return O.ParseResult(out, res.issues, res.files, res.terms_code)


__all__ = ["Flow", "parse"]
