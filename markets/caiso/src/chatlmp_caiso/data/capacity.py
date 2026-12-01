"""Day-ahead capacity prices: imbalance reserve (IRU, IRD) and reliability capacity (RCU, RCD) at every node, from
the group `DAM_CAP_PRC_GRP` (member `..._CAP_PRC_GRP_N_v1.csv`; products exist from the EDAM go-live, 2026-05-01).

**Layout** (the published file format): wide, one row per node, interval and product. Columns `MKT_TYPE,
INTERVAL_START_GMT, INTERVAL_END_GMT, NODE, PRODUCT, MARGINAL_CLEARING_PRICE, CAPACITY_PRICE, CONGESTION_PRICE,
LOSS_PRICE, GROUP`. There are no Pacific labels; the GMT end is the interval's time. `LOSS_PRICE` can be empty
(no loss component published), read as None.

**Components.** `MARGINAL_CLEARING_PRICE = CAPACITY_PRICE + CONGESTION_PRICE (+ LOSS_PRICE)`, all with sign +1;
`CapacityPrice.residual` is the published total minus that sum, so a file whose parts do not add up says so.
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from . import oasis as O
from .long import _paths

START, END = "INTERVAL_START_GMT", "INTERVAL_END_GMT"
REQUIRED = ("MKT_TYPE", START, END, "NODE", "PRODUCT", "MARGINAL_CLEARING_PRICE", "CAPACITY_PRICE",
            "CONGESTION_PRICE")
PRODUCTS = ("IRU", "IRD", "RCU", "RCD")


@dataclass(frozen=True, slots=True)
class CapacityPrice:
    node: str
    product: str  # IRU, IRD, RCU, RCD
    market_run: str
    interval_end: datetime
    seconds: int
    price: float | None  # MARGINAL_CLEARING_PRICE, $/MW per hour
    capacity: float | None
    congestion: float | None
    loss: float | None

    @property
    def residual(self) -> float | None:
        if self.price is None or self.capacity is None or self.congestion is None:
            return None
        return self.price - (self.capacity + self.congestion + (self.loss or 0.0))


def parse(paths: Path | str | Iterable[Path | str]) -> O.ParseResult[CapacityPrice]:
    """Every capacity price in the downloads. Issues: the table's, time issues, `unknown_product`, `duplicate`, and
    `missing` hours per node and product over the days the file names cover."""
    out: list[CapacityPrice] = []
    issues: list[O.Issue] = []
    files: list[str] = []
    for p in _paths(paths):
        for t in O.tables(p, required=REQUIRED):
            files.append(t.name)
            issues.extend(t.issues)
            try:
                days = O.parse_name(t.name).days
            except O.FormatError:
                days = None
            keyed: dict[str, list] = {}
            for line, row in t.rows:
                if row["PRODUCT"] not in PRODUCTS:
                    issues.append(O.Issue("unknown_product", t.name, line, f"PRODUCT {row['PRODUCT']!r}"))
                    continue
                st = O.stamp(row, issues, t.name, line, start=START, end=END, seconds=3600, labels=False)
                if st is None:
                    continue
                n = lambda c: O.number(row.get(c, ""), issues, t.name, line, c)  # noqa: E731
                out.append(CapacityPrice(row["NODE"], row["PRODUCT"], row["MKT_TYPE"], st.end, st.seconds,
                                         n("MARGINAL_CLEARING_PRICE"), n("CAPACITY_PRICE"), n("CONGESTION_PRICE"),
                                         n("LOSS_PRICE")))
                keyed.setdefault(f"{row['NODE']}/{row['PRODUCT']}", []).append(st.end)
            issues.extend(O.series_issues(t.name, keyed, 3600, days))
    out.sort(key=lambda r: (r.node, r.product, r.interval_end))
    return O.ParseResult(out, issues, files, O.terms_code())


__all__ = ["PRODUCTS", "CapacityPrice", "parse"]
