"""Binding (limiting) constraints: day-ahead (P-511A, `<day>DAMLimitingConstraints.csv`, hour beginning) and real
time (P-33, `<day>LimitingConstraints.csv`, RTD interval end). Only binding intervals have rows.

Columns: `Time Stamp, Time Zone, Limiting Facility, Facility PTID, Contingency, Constraint Cost($)`. The facility is
`FROMSTN kV TOSTN kV ckt`; the contingency is `BASE CASE` or a contingency name. The posted cost is the negative of
the shadow price (`rules.components.POSTED_CONSTRAINT_COST_SIGN`, this package's unverified reading, which E1's
read-off checks): `shadow_prices` applies the sign, and E1
reads the posted value with `shadow_sign=-1`. Limits and flows of facility constraints are not published.

**Real-time stamps.** The real-time file of day D holds stamps 00:00 to 23:55 and they are interval ends, like the
real-time LBMP file's: a row's cost prices the LBMP interval ending at its own stamp (checked on real files with each
constraint's own median shift factors; a repeated stamp, below, is where it can miss). Its first interval belongs to the
day before. The length of a real-time row is not posted; it is the nominal 300 s (join
the LBMP table's interval for the exact seconds). Around RTD-CAM runs the stamps stop being clean: a file can stamp one
constraint twice at the same time, and can have rows at stamps where no LBMP interval ends. A repeated stamp keeps both
rows (`Issue` "repeated"); `latest` gives the row to use, the file's last, which is read as the one whose cost matches
the LBMP interval ending at the stamp (an earlier one can belong to an RTD-CAM interval ending just before). A row with
no LBMP interval is kept and prices nothing.

**DNI rows.** `<CONTROL AREA> ACTIVE DNI` rows (contingency `ACTIVE DNI`, a control-area number as PTID; `is_dni`) are the
inter-hour dynamic net interchange limit, not a transmission facility. Their posted cost can be positive, so a DNI
row has no canonical sign; it is read as moving congestion at one proxy bus only, in that hour and the hour before.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Literal

from ._base import AdapterError, Table, integer, latest_per_stamp, num, timed_rows


@dataclass(frozen=True, slots=True)
class ConstraintRecord:
    interval_end: datetime
    seconds: int
    facility: str
    facility_ptid: int
    contingency: str
    posted_cost: float  # $/MWh, posted sign (= -μ)
    process: Literal["da", "rt"]

    @property
    def key(self) -> str:
        return f"{self.facility} / {self.contingency}"

    @property
    def is_dni(self) -> bool:
        return self.contingency.upper() == "ACTIVE DNI" or self.facility.upper().endswith(" ACTIVE DNI")


PRODUCTS = {"dam-constraints": ("da", "begin", 3600), "rt-constraints": ("rt", "end", 300)}

_WANT = {"facility": "Limiting Facility", "ptid": "Facility PTID", "contingency": "Contingency",
         "cost": ("Constraint Cost($)", "Constraint Cost ($)")}


def parse(product: str, source, *, name: str | None = None) -> Table:
    try:
        process, stamp, seconds = PRODUCTS[product]
    except KeyError:
        raise AdapterError(f"{product!r} is not a constraint product ({', '.join(PRODUCTS)})") from None
    rows, issues, fname = timed_rows(source, want=_WANT, stamp=stamp, seconds=seconds,
                                     key=("facility", "contingency"), grid=False, name=name, repeats="issue")
    recs = tuple(ConstraintRecord(r.end, r.seconds, r.f["facility"], integer(r.f["ptid"], f"{r.where} PTID"),
                                  r.f["contingency"], num(r.f["cost"], f"{r.where} cost"), process) for r in rows)
    return Table(product, fname, recs, tuple(issues))


def latest(records) -> tuple:
    """One record per (constraint, stamp): the file's last row of a repeated stamp (module docstring)."""
    return latest_per_stamp(records, lambda r: r.key)


def shadow_prices(table: Table, params, day: date) -> list[tuple[datetime, str, float]]:
    """(interval end, constraint key, μ ≥ 0 in $/MWh) with `rules.components.POSTED_CONSTRAINT_COST_SIGN` (`params` and
    `day` are kept for callers)."""
    from ..rules.components import shadow_price
    return [(r.interval_end, r.key, shadow_price(r.posted_cost, params, day)) for r in latest(table.records)]
