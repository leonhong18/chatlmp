"""Reserve and regulation prices by zone: day-ahead (P-5, `<day>damasp.csv`, hour beginning) and real time (P-6B,
`<day>rtasp.csv`, RTD interval end from 00:05 to 24:00, with RTD-CAM's irregular intervals). Both carry a `Time Zone`
column (EST/EDT), which decides the repeated hour.

Columns: `Time Stamp, Time Zone, Name, PTID, 10 Min Spinning Reserve ($/MWHr), 10 Min Non-Synchronous Reserve
($/MWHr), 30 Min Operating Reserve ($/MWHr), NYCA Regulation Capacity ($/MWHr)`; real time adds `NYCA Regulation
Movement ($/MW)`. The names are the reserve regions' posting zones (the 11 load zones), not the nested requirement
sets; `rules.reserves_nested` maps them.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from ._base import AdapterError, Table, integer, num, timed_rows


@dataclass(frozen=True, slots=True)
class ReservePriceRecord:
    interval_end: datetime
    seconds: int
    name: str
    ptid: int
    spin_10: float
    nonsync_10: float
    operating_30: float
    regulation_capacity: float
    regulation_movement: float | None  # $/MW of movement; real time only
    process: Literal["da", "rt"]


PRODUCTS = {"dam-asp": ("da", "begin", 3600, False), "rt-asp": ("rt", "end", 300, True)}

_WANT = {"name": "Name", "ptid": "PTID", "spin_10": "10 Min Spinning Reserve ($/MWHr)",
         "nonsync_10": "10 Min Non-Synchronous Reserve ($/MWHr)", "operating_30": "30 Min Operating Reserve ($/MWHr)",
         "regulation_capacity": "NYCA Regulation Capacity ($/MWHr)"}
_OPTIONAL = {"regulation_movement": "NYCA Regulation Movement ($/MW)"}


def parse(product: str, source, *, name: str | None = None) -> Table:
    try:
        process, stamp, seconds, irregular = PRODUCTS[product]
    except KeyError:
        raise AdapterError(f"{product!r} is not a reserve-price product ({', '.join(PRODUCTS)})") from None
    want = dict(_WANT)
    if process == "rt":
        want.update(_OPTIONAL)
    rows, issues, fname = timed_rows(source, want=want, optional=None if process == "rt" else _OPTIONAL,
                                     stamp=stamp, seconds=seconds, key=("name",), irregular=irregular, name=name)
    recs = []
    for r in rows:
        f, w = r.f, r.where
        recs.append(ReservePriceRecord(
            r.end, r.seconds, f["name"], integer(f["ptid"], f"{w} PTID"), num(f["spin_10"], f"{w} spin"),
            num(f["nonsync_10"], f"{w} non-sync"), num(f["operating_30"], f"{w} 30-min"),
            num(f["regulation_capacity"], f"{w} regulation"),
            num(f["regulation_movement"], f"{w} movement", blank=True) if "regulation_movement" in f else None,
            process))
    return Table(product, fname, tuple(recs), tuple(issues))
