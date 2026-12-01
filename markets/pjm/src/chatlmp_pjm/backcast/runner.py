"""`rung`: one rung over days on PJM's data, in this process and without the agent op: E0 and E1 for any price source of
the ladder (as `markets.backcast --source` does), E2 through the harness, and the frame scored against the inferred targets
too, which the shared op does not do.

    rep = rung("E1", days, data=PjmData(root))             # data defaults to $CHATLMP_PJM_ARCHIVE
    rep.ok, rep.reasons, rep.frame, rep.reports[day], rep.without
    rung("E0", days, source="rt_fivemin_hrl_lmps")         # the five-minute components

**The verdict is `RungReport.ok`**, three-valued as the shared op's (`markets.backcast`): False when a day's own check
failed (an E0 or E1 report's `reasons`, each in `reasons` with its day), an E2 hour lacked an input or did not solve,
a day had nothing the rung needs, or a bar failed; None ("not checked") when nothing was enforced (no rung check had
anything to test and no bar applies: every PJM bar is report-only today); True only when something was checked and
everything checked passed. `RungReport.scoreboard` is scored against the ladder's bars (the verified ones: none yet),
so its own `ok` is None with no bar; `targets` scores the same frame against the inferred targets (`ladder.TARGETS`),
report-only, and never enters `ok`. A day missing what the rung needs is in `without` with the reason, not an error.
"""
from __future__ import annotations

import datetime as dt
from collections.abc import Iterable
from dataclasses import dataclass, field

import pandas as pd
from chatlmp_markets.backcast import (MISSING_INPUT, Harness, ResultStore, bars_from_ladder, check_e0, check_e1, e0_spec,
                                      e1_spec, from_rows, score)
from chatlmp_markets.data import unread

from .. import market as pm
from . import ladder
from .provider import PjmData

COLS = ["rung", "metric", "hour_class", "error"]


@dataclass
class RungReport:
    rung: str
    source: str | None
    days: list[dt.date] = field(default_factory=list)
    without: list[tuple[dt.date, str]] = field(default_factory=list)
    frame: pd.DataFrame = field(default_factory=lambda: pd.DataFrame(columns=COLS))
    reports: dict = field(default_factory=dict)
    scoreboard: object = None
    targets: object = None
    issues: list[str] = field(default_factory=list)  # what the adapters noticed in the files read, per day
    reasons: list[str] = field(default_factory=list)  # why the rung failed, each naming its day (module docstring)
    tested: int = 0  # the days (E0, E1) or bars on which something was checked

    @property
    def ok(self) -> bool | None:
        """False when anything failed, None ("not checked") when nothing was enforced, True otherwise (module
        docstring)."""
        if self.reasons or (self.scoreboard is not None and self.scoreboard.ok is False):
            return False
        return True if self.tested else None


def rung(which: str, days: Iterable[dt.date], *, data: PjmData | None = None, source: str | None = None,
         variant: str | None = None, force: bool = False) -> RungReport:
    """Module docstring. E0 and E1 default to the ladder's day-ahead source."""
    data = data or PjmData()
    if which == "E2":
        return _e2(data, days, variant, force)
    if which not in ("E0", "E1"):
        raise ValueError(f"PJM rung {which!r}: E0, E1 or E2")
    source = source or ladder.DA_SOURCE
    spec = e0_spec(pm.MARKET, source)
    out = RungReport(which, source)
    frames = []
    for day in days:
        frame, found = unread(data.prices(day, source))
        out.issues += [f"{day}: {i}" for i in found]
        if frame is None:
            out.without.append((day, f"no {source} rows"))
            continue
        try:
            m = pm.on_day(day)
        except Exception as e:  # noqa: BLE001: reported with the day
            out.without.append((day, f"market on {day}: {e}"))
            continue
        cons, found = unread(data.constraints(day, source))
        out.issues += [f"{day}: {i}" for i in found]
        bound = set(cons["interval_end"]) if cons is not None else None
        unc = [t for t in pd.unique(frame[spec.interval]) if t not in bound] if bound is not None else None
        clf = ladder.classifier(float(next(r for r in m.ladder if r.id == which).config["classifier"]["scarcity_price"]))
        e0 = check_e0(m, spec, frame, aggregates=data.aggregates(day), unconstrained=unc, day=day)
        binding = cons.groupby("interval_end").size().to_dict() if cons is not None and len(cons) else None
        if which == "E0":
            out.reports[day] = e0
            frames.append(e0.rows_for_scoreboard(clf, binding))
            out.reasons += [f"{day}: {r}" for r in e0.reasons]
            out.tested += bool(e0.checked)
        else:
            if cons is None:
                out.without.append((day, f"no binding constraints read with {source}"))
                continue
            e1 = check_e1(m, e1_spec(m, source), e0, cons)
            out.reports[day] = e1
            frames.append(e1.rows_for_scoreboard(clf, binding))
            # E0's failures are E1's too: shift factors fitted on prices that do not decompose test nothing
            out.reasons += [f"{day}: {r}" for r in (*e0.reasons, *e1.reasons)]
            out.tested += "congestion" in e1.checked
        out.days.append(day)
    return _finish(out, frames, pm.MARKET)


def _e2(data: PjmData, days, variant, force) -> RungReport:
    model = data.hour_model()
    out = RungReport("E2", None)
    if model is None:
        out.without = [(d, "no market data folder") for d in days]
        return _finish(out, [], pm.MARKET)
    root = data.results_root()
    h = Harness(model, ResultStore(root, **dict(data.store_layout())))
    v = variant or model.default_variant
    plan = {d: list(model.hours(d)) for d in days if model.inputs_key(v, d) is not None}
    for d in days:
        if d not in plan:
            out.without.append((d, "no inputs on this day (offers, prices or a market definition)"))
    h.run(plan, v, force=force)
    out.days = sorted(plan)
    rows = h.load(v, out.days) if out.days else pd.DataFrame()
    frames = []
    if len(rows):
        frames.append(from_rows(rows, "E2", dict(data.scored("E2")), "hour_class"))
        out.reports = rows
        status = rows["solve_status"].astype(str) if "solve_status" in rows else pd.Series(dtype=str)
        lacking = rows[status == MISSING_INPUT]
        if len(lacking):
            told = lacking["missing"].astype(str) if "missing" in lacking else pd.Series(dtype=str)
            what = sorted({x for v in told for x in v.split("; ") if x})
            out.reasons.append(f"{len(lacking)} of {len(rows)} hours have a missing input, so they were not cleared and "
                               f"are left out of the scores: {'; '.join(what[:3]) or 'not said'}")
        failed = rows[(status != "Optimal") & (status != MISSING_INPUT)]
        if len(failed):
            out.reasons.append(f"{len(failed)} of {len(rows)} hours did not solve (their prices are left out of the "
                               f"scores): {failed['solve_status'].astype(str).value_counts().head(3).to_dict()}")
    return _finish(out, frames, pm.MARKET)


def _finish(out: RungReport, frames, market) -> RungReport:
    frame = pd.concat([f[COLS] for f in frames if len(f)], ignore_index=True) if any(len(f) for f in frames) \
        else pd.DataFrame(columns=COLS)
    out.frame = frame
    out.scoreboard = score(frame, market.id, [b for b in bars_from_ladder(market) if b.rung == out.rung])
    out.targets = ladder.report(frame, market.id, out.rung)
    out.tested += len(out.scoreboard.bars)
    if out.without:
        out.reasons.append(f"{len(out.without)} day(s) were not scored (see `without`): the verdict covers only "
                           f"{len(out.days)} day(s)")
    if not len(frame):
        out.reasons.append("nothing scored: no day had what this rung needs")
    return out


__all__ = ["RungReport", "rung"]
