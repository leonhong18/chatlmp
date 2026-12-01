"""Market clearing summaries per balancing area (products `spp.da-market-clearing`, `spp.rtbm-market-clearing`).

DA columns: `Interval, GMTIntervalEnd, BAA, Generation, Cleared DR, Cleared Demand Bid, Cleared Fixed Demand Bid,
Cleared Virtual Bid, Cleared Virtual Offer, Total Demand, NSI, SMP, Min LMP, Max LMP, RegUP, RegDN, RampUP, RampDN,
UncUP, Spin, Supp, Capacity Available, Fixed Obligation, Net Capacity, Curtailed Fixed Demand Bid`. The RTBM file is
read the same way (its full header is unverified: `files.UNVERIFIED`).

`SMP` is the area's energy price, the MEC of the LMP files: one per area-interval. The reserve columns are cleared MW.
These are the published aggregates a masked-offer back-cast (E2) scores against. Every value column is kept, under a
snake-case id (`Cleared Virtual Bid` -> `cleared_virtual_bid`), so a column SPP adds later is not lost.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime

from ._read import FormatError, Issue, Parsed, area, norm, num, read_table, series_issues, text, timed

PRODUCTS = {"spp.da-market-clearing": ("da", 3600), "spp.rtbm-market-clearing": ("rt", 300)}
_TIME = {"interval", "gmtintervalend", "baa"}


def ident(column: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", norm(column)).strip("_")


@dataclass(frozen=True, slots=True)
class ClearingRecord:
    interval_end: datetime
    market: str
    area: str
    values: tuple[tuple[str, float | None], ...]

    def get(self, column_id: str) -> float | None:
        return dict(self.values).get(column_id)

    @property
    def smp(self) -> float | None:
        return self.get("smp")


def parse(source, product: str, *, day: date | None = None, name: str = "", version: str | None = None
          ) -> Parsed[ClearingRecord]:
    if product not in PRODUCTS:
        raise FormatError(f"{product!r} is not a market-clearing product ({', '.join(PRODUCTS)})")
    market, seconds = PRODUCTS[product]
    t = read_table(source, ["GMTIntervalEnd", "BAA", "SMP"], name=name)
    cb = t.col("BAA")
    cols = [(i, ident(h)) for i, h in enumerate(t.header) if norm(h) not in _TIME]
    issues: list[Issue] = []
    recs, keyed = [], []
    for ln, end, cells in timed(t, ["GMTIntervalEnd"], ["Interval"], issues, key=lambda c: text(c[cb])):
        a = area(cells[cb], t.name, ln)
        recs.append(ClearingRecord(end, market, a, tuple((k, num(cells[i], t.name, ln)) for i, k in cols)))
        keyed.append((a, end, ln))
    issues.extend(series_issues(keyed, seconds, day))
    return Parsed(product, tuple(recs), tuple(issues), t.name, day, version)
