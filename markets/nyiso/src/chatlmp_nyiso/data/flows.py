"""Interface and PAR flows: interface limits and flows (P-32, `<day>ExternalLimitsFlows.csv`), PAR flows (P-34,
`<day>ParFlows.csv`), and Lake Erie loop flow, real time and day ahead (P-34A `<day>ErieCirculationRT.csv`, P-53B
`<day>ErieCirculationDA.csv`).

| Product | Columns | Stamp | Evidence |
|---|---|---|---|
| `interface-flows` | `Timestamp, Interface Name, Point ID, Flow (MWH), Positive Limit (MWH), Negative Limit (MWH)` | about 5-minute snapshots, read as interval beginning, 00:00 to 23:55 | file |
| `par-flows` | `Timestamp, Point ID, Flow (MWH)` | about 5-minute snapshots, read as interval beginning, 00:00 to 23:55 | file |
| `erie-rt`, `erie-da` | `Time Stamp` or `Timestamp`, `Lake Erie Circulation (MWH)` | an instant (real time), the hour (day ahead) | reference client |

A limit of ±9999 means unlimited in that direction (`UNLIMITED`); it is kept as posted and `limited()` tells it
apart. The interfaces include the internal interfaces (Central East and Dysinger East among them) and the
scheduled external ones; flows are MW over the interval.

**Stamps follow RTD runs, not the clock.** Around RTD-CAM runs, an interface file can stamp the same time twice with
different flows, and both files can have stamps off the 5-minute grid and lack some grid stamps. So a repeated stamp is
kept as posted (`Issue` "repeated"), a hole or off-grid stamp
is an `Issue`, and `latest` gives one row per (series, stamp), the file's last, for anything that adds flows up. Which
of two repeated rows is the 5-minute one is not stated by the file. The same Issue from every series is reported once.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from ._base import AdapterError, Table, collapse_issues, integer, latest_per_stamp, num, timed_rows

UNLIMITED = 9999.0


@dataclass(frozen=True, slots=True)
class InterfaceFlowRecord:
    interval_end: datetime
    seconds: int
    interface: str
    ptid: int
    flow_mw: float
    positive_limit_mw: float
    negative_limit_mw: float

    def limited(self, direction: int = 1) -> bool:
        lim = self.positive_limit_mw if direction > 0 else self.negative_limit_mw
        return abs(lim) < UNLIMITED


@dataclass(frozen=True, slots=True)
class ParFlowRecord:
    interval_end: datetime
    seconds: int
    ptid: int
    flow_mw: float


@dataclass(frozen=True, slots=True)
class LoopFlowRecord:
    interval_end: datetime  # the instant for real time
    seconds: int
    mw: float
    process: str


def parse(product: str, source, *, name: str | None = None) -> Table:
    if product == "interface-flows":
        want = {"interface": "Interface Name", "ptid": "Point ID", "flow": "Flow (MWH)",
                "pos": "Positive Limit (MWH)", "neg": "Negative Limit (MWH)"}
        rows, issues, fname = timed_rows(source, want=want, stamp="begin", seconds=300, key=("interface",),
                                         name=name, repeats="issue")
        recs = tuple(InterfaceFlowRecord(r.end, r.seconds, r.f["interface"], integer(r.f["ptid"], r.where),
                                         num(r.f["flow"], r.where), num(r.f["pos"], r.where),
                                         num(r.f["neg"], r.where)) for r in rows)
        return Table(product, fname, recs, tuple(collapse_issues(issues)))
    if product == "par-flows":
        rows, issues, fname = timed_rows(source, want={"ptid": "Point ID", "flow": "Flow (MWH)"}, stamp="begin",
                                         seconds=300, key=("ptid",), name=name, repeats="issue")
        recs = tuple(ParFlowRecord(r.end, r.seconds, integer(r.f["ptid"], r.where), num(r.f["flow"], r.where))
                     for r in rows)
        return Table(product, fname, recs, tuple(collapse_issues(issues)))
    if product in ("erie-rt", "erie-da"):
        rt = product == "erie-rt"
        # real time follows RTD runs like the interface files (repeated stamps kept with an Issue); day ahead is hourly
        rows, issues, fname = timed_rows(source, want={"mw": "Lake Erie Circulation (MWH)"},
                                         stamp="instant" if rt else "begin", seconds=0 if rt else 3600,
                                         grid=not rt, name=name, repeats="issue" if rt else "error")
        recs = tuple(LoopFlowRecord(r.end, r.seconds, num(r.f["mw"], r.where), "rt" if rt else "da") for r in rows)
        return Table(product, fname, recs, tuple(issues), evidence="reference-client")
    raise AdapterError(f"{product!r} is not a flow product")


def latest(records) -> tuple:
    """One record per (interface or PAR, stamp): the file's last row of a repeated stamp (module docstring)."""
    return latest_per_stamp(records, lambda r: getattr(r, "interface", r.ptid))


PRODUCTS = ("interface-flows", "par-flows", "erie-rt", "erie-da")
