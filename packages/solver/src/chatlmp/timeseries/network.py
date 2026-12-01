"""The topology of one hour: the target's network, the hour's known de-energized points and the outage list.

    sw = network_for(case, day, he, branch_on, gen_on, outages)   # the switching state of that hour, and why

- **The base** is the target's own switching (the case plus any edit: a scenario overlay).
- **Known de-energized points**: whatever the run's inputs provider knows for the hour (`deenergized(case, day, he)
  -> (points published, buses they darken)`; `provider.HourlyInputs`). A file knows none; a market's archive
  may publish them. A darkened bus's branches open
  and its units go off.
- **The outage list**: branches and units out over a window of hours (inclusive, hour-ending timestamps); empty in
  the public version, since outage schedules are not public.

Shift factors are never carried between hours: every hour's are solved from its own topology (a design rule).
"""
from __future__ import annotations

import datetime as dt
import hashlib
from collections.abc import Callable
from dataclasses import dataclass, field

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..model.case import Case


class Outage(BaseModel):
    """One element out of service over a window of hours (both ends inclusive; omit one for an open end)."""

    model_config = ConfigDict(extra="forbid")
    branch: int | str | None = Field(None, description="a branch, as edits name it: its case row, its name or "
                                                       "from-to[-ckt] in bus numbers")
    gen: int | str | None = Field(None, description="or a unit, as edits name it: its case row or its name")
    start: dt.datetime | None = Field(None, description="first hour out, as its hour-ending time (YYYY-MM-DDTHH:00)")
    end: dt.datetime | None = Field(None, description="last hour out, as its hour-ending time")

    @model_validator(mode="after")
    def _one(self):
        if (self.branch is None) == (self.gen is None):
            raise ValueError("give exactly one of branch or gen")
        for name, t in (("start", self.start), ("end", self.end)):
            if t is not None and t.tzinfo is not None:  # it was dropped, keeping the wall time: never applied
                raise ValueError(f"{name}: give the hour as the inputs' own hour-ending wall time, without a UTC offset "
                                 f"(e.g. {t.replace(tzinfo=None):%Y-%m-%dT%H:00}): the core knows no case's time zone "
                                 "to convert one to")
        return self

    def active(self, day: dt.date, he: int) -> bool:
        t = dt.datetime.combine(day, dt.time()) + dt.timedelta(hours=he)
        return (self.start is None or self.start <= t) and (self.end is None or t <= self.end)


@dataclass
class HourSwitching:
    branch_on: np.ndarray
    gen_on: np.ndarray
    record: dict = field(default_factory=dict)

    @property
    def key(self) -> str:
        return hashlib.sha1(self.branch_on.tobytes() + self.gen_on.tobytes()).hexdigest()[:12]


def network_for(case: Case, day: dt.date, he: int, branch_on: np.ndarray, gen_on: np.ndarray,
                outages: list[Outage] = (), deenergized: Callable | None = None) -> HourSwitching:
    """`outages` name their elements by position in `case` here: `runner.positional_outages` resolves an agent's
    references (case rows and names) on the session's network first. `deenergized(case, day, he)` gives the hour's
    known de-energized points and the buses they darken (None: none known)."""
    from ..session import _branch_row

    on = np.asarray(branch_on, bool).copy()
    g_on = np.asarray(gen_on, bool).copy()
    rec: dict = {"outages": 0, "deenergized_sps": 0, "dark_buses": 0}
    for o in outages:
        if not o.active(day, he):
            continue
        if o.branch is not None:
            on[_branch_row(case, o.branch)] = False
        else:
            if not 0 <= o.gen < case.ng:
                raise IndexError(f"generator {o.gen} out of range (0..{case.ng - 1})")
            g_on[o.gen] = False
        rec["outages"] += 1
    if deenergized:
        n, dark = deenergized(case, day, he)
        rec["deenergized_sps"] = n
        if dark:
            d = np.zeros(case.nb, bool)
            d[dark] = True
            on[d[case.f] | d[case.t]] = False
            g_on[d[case.gen_bus]] = False
        rec["dark_buses"] = len(dark)
    rec["opened"] = int((np.asarray(branch_on, bool) & ~on).sum())
    rec["units_out"] = int((np.asarray(gen_on, bool) & ~g_on).sum())
    sw = HourSwitching(on, g_on, rec)
    rec["topology"] = sw.key
    return sw


__all__ = ["Outage", "HourSwitching", "network_for"]
