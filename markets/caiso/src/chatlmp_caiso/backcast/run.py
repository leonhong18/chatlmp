"""The package's own entry to the ladder: everything `markets.backcast` does, plus what only CAISO knows (the report-only
bars, the visibility gap, the E0 real-time sources). It wraps the same shared functions, so the two agree.

    report = scoreboard(CaisoData(), "E1", start=date(2026, 11, 1), days=7)
    report.hard, report.report_only, report.visibility

**The verdict** (`Report.ok`) is three-valued, as `markets.backcast`'s: False when a hard bar or a day's own check
failed, a day of the window was not scored, an hour had a missing input or did not solve; True when something was
tested and nothing failed; None ("not checked", never a pass) when nothing was: an E0 or E1 window whose own checks had
nothing to test (E1's congestion check is report-only for CAISO, `ladder.py`), or an E2 window with no hard bar.
"""
from __future__ import annotations

import dataclasses
import datetime as dt
from collections import Counter

import numpy as np
import pandas as pd
from chatlmp_markets.backcast import (MISSING_INPUT, Bar, E1Report, Harness, HourClassifier, ResultStore, Scoreboard,
                                      bars_from_ladder, check_e0, check_e1, e0_spec, e1_spec, from_rows, score)
from chatlmp_markets.data import unread

from ..market import MARKET, build_on
from ..rules import reader
from . import e1 as gaps
from . import ladder
from .provider import CONSTRAINT_PRODUCT, E0_SOURCES, CaisoData


@dataclasses.dataclass(frozen=True)
class Report:
    rung: str
    days: tuple[dt.date, ...]
    without_data: tuple[tuple[dt.date, str], ...]
    hard: Scoreboard
    report_only: Scoreboard
    visibility: tuple[gaps.AreaGap, ...] = ()
    e1: tuple[E1Report, ...] = dataclasses.field(default=(), compare=False)
    reasons: tuple[str, ...] = ()
    issues: tuple[str, ...] = dataclasses.field(default=(), compare=False)
    tested: int = 0  # E0: days its checks ran; E1: days its congestion check had something to test; E2: hard bars

    @property
    def ok(self) -> bool | None:
        """As `markets.backcast` (module docstring): False on a reason or a failed hard bar, True when something was
        tested, else None ("not checked")."""
        if self.reasons or self.hard.ok is False:
            return False
        return True if self.tested else None


def _classifier(rung: str) -> HourClassifier:
    for r in MARKET.ladder:
        if r.id == rung and r.config.get("classifier") is not None:
            return HourClassifier.from_config(r.config["classifier"])
    return HourClassifier()


def _asked(start: dt.date, n: int) -> list[dt.date]:
    """The calendar days `start` and `n` ask for: `start` and the `n - 1` days after it, with data or not."""
    return [start + dt.timedelta(days=i) for i in range(n)]


def _window(days, start: dt.date | None, n: int) -> list[dt.date]:
    """The days with data a window scores, as the shared `markets.backcast` takes them: without
    `start` the newest `n` days with data; with it the `n` calendar days from `start`, so a hole in the archive never
    pulls a later day in (`_gaps` lists the rest)."""
    days = sorted(set(days))
    if start is None:
        return days[-n:]
    asked = set(_asked(start, n))
    return [d for d in days if d in asked]


def _gaps(data: CaisoData, member: str, start: dt.date | None, n: int, have: list[dt.date],
          source: str | None) -> list[tuple[dt.date, str]]:
    """Each asked calendar day with no data and its reason, in `markets.backcast`'s words (`days_without_data`)."""
    if start is None:
        return []
    have = sorted(set(have))
    what = "published prices" if member == "prices" else "inputs for the hour model"
    out = []
    for day in _asked(start, n):
        if day in have:
            continue
        own = data.no_data_reason(member, day, source if member == "prices" else None)
        if have and day > have[-1]:
            why = f"after the newest day with {what} ({have[-1]})"
        elif have and day < have[0]:
            why = f"before the first day with {what} ({have[0]})"
        else:
            why = f"no {what} for this day"
        out.append((day, why + (f": {own}" if own else "")))
    return out


def _e0(data: CaisoData, day: dt.date, source: str):
    spec = e0_spec(MARKET, source)
    frame, found = unread(data.prices(day, source))
    if frame is None or not len(frame):
        return None, None, found
    cons = None
    if source == ladder.E0_SOURCE:  # binding constraints are read for this source only (provider, "Sources")
        cons, more = unread(data.constraints(day))
        found = [*found, *more]
    # No `unconstrained`: the E0 rung says `constraints_complete` false (a day-ahead file can show congestion in an hour
    # with no PRC_NOMOGRAM row, and constraints inside EDAM BAAs are not all published, H14), as the generic op reads it.
    aggs = data.aggregates(day) or []
    return check_e0(build_on(day), spec, frame, aggregates=aggs, day=day), cons, found


def _score(frame: pd.DataFrame, rung: str, bars: list[Bar]) -> Scoreboard:
    return score(frame, MARKET.id, bars)


def _missing(rows: pd.DataFrame) -> str:
    """What the hours with a missing input lacked, most frequent first (as `markets.backcast` says it)."""
    told = rows["missing"].astype(str) if "missing" in rows else pd.Series("", index=rows.index)
    what = Counter(x for v in told for x in v.split("; ") if x)
    return "; ".join(f"{x} ({n} h)" for x, n in what.most_common(3)) or "the hour model did not say which"


def _fitted(model, variant: str, frame: pd.DataFrame) -> pd.DataFrame:
    """Scores of the metrics the commitment inference was fitted to are renamed `fitted:<metric>`, as
    `markets.backcast` names them: their errors measure the fit, not the model."""
    pats = tuple(model.fitted_metrics(variant)) if hasattr(model, "fitted_metrics") else ()
    if not pats or not len(frame):
        return frame
    hit = frame["metric"].map(lambda x: any(x == p or (p.endswith("*") and x.startswith(p[:-1])) for p in pats))
    return frame.assign(metric=np.where(hit, "fitted:" + frame["metric"], frame["metric"]))


def scoreboard(data: CaisoData, rung: str, *, start: dt.date | None = None, days: int = 7, source: str | None = None,
               variant: str | None = None) -> Report:
    """One rung over days (the newest `days` days with data, or the `days` calendar days from `start`, each one without
    data listed in `without_data`), against its hard and report-only bars."""
    if source is not None and source not in E0_SOURCES:
        raise ValueError(f"no CAISO price source {source!r}: {E0_SOURCES}")
    src = source or ladder.E0_SOURCE
    r = reader()
    measured = rung != "E0" or src == ladder.E0_SOURCE
    hard = [b for b in bars_from_ladder(MARKET) if b.rung == rung] if measured else []
    soft = [Bar(rung, b.metric, b.stat, b.le, b.min_n, b.classes) for b in ladder.report_only(r, rung, measured=measured)]
    frames, ok_days, without, e1s, vis, reasons, issues = [], [], [], [], [], [], []
    tested = 0
    window: list[dt.date] = []
    holes: list[tuple[dt.date, str]] = []  # asked calendar days with no data at all
    if rung in ("E0", "E1"):
        clf = _classifier(rung)
        have = data.price_days(src)
        window = _window(have, start, days)
        holes = _gaps(data, "prices", start, days, have, src)
        for day in window:
            rep, cons, found = _e0(data, day, src)
            if rep is None:
                without.append((day, "; ".join(found) or f"no {src} rows on {day}"))
                continue
            issues.extend(f"{day}: {x}" for x in found)
            if cons is not None and cons.duplicated(["interval_end", "constraint"]).any():
                reasons.append(f"{day}: a constraint is posted more than once in an interval: its shadow prices are not trusted")
            if rung == "E0":
                reasons.extend(f"{day}: {x}" for x in rep.reasons)
                frames.append(rep.rows_for_scoreboard(clf))  # the hour classes read the prices: the list is incomplete
                tested += 1
            elif cons is None:
                without.append((day, f"no binding-constraint file ({CONSTRAINT_PRODUCT}) on {day}" if src == ladder.E0_SOURCE
                                else f"binding constraints are read for {ladder.E0_SOURCE} only, not {src}"))
                continue
            else:
                e = check_e1(build_on(day), e1_spec(MARKET, src), rep, cons)
                reasons.extend(f"{day}: {x}" for x in (*rep.reasons, *e.reasons))
                e1s.append(e)
                frames.append(e.rows_for_scoreboard(clf))
                vis.extend(gaps.visibility(e))
                tested += "congestion" in e.checked  # report-only (ladder.py): scored, never a pass
            ok_days.append(day)
    else:
        model = data.hour_model()
        h = Harness(model, ResultStore(data.results_root(), **dict(data.store_layout())))
        v = variant or model.default_variant
        have = model.days()
        window = _window(have, start, days)
        holes = _gaps(data, "hour_model", start, days, have, None)
        for day in window:
            h.run({day: list(model.hours(day))}, v)
        rows = h.load(v, window) if window else pd.DataFrame()
        day_col = h.store.day_col
        have = {dt.date.fromisoformat(str(x)[:10]) for x in rows[day_col]} if len(rows) and day_col in rows else set()
        for day in window:
            if day in have:
                ok_days.append(day)
            else:
                without.append((day, "no stored current rows: the day has no inputs"))
        if len(rows):
            frames.append(_fitted(model, v, from_rows(rows, rung, model.scored_metrics(), "hour_class")))
            if "solve_status" in rows:
                status = rows["solve_status"].astype(str)
                lacking = status == MISSING_INPUT
                if lacking.any():
                    reasons.append(f"{int(lacking.sum())} of {len(rows)} hours have a missing input, so they were not "
                                   f"cleared and are left out of the scores: {_missing(rows[lacking])}")
                failed = rows[(status != "Optimal") & ~lacking]
                if len(failed):
                    reasons.append(f"{len(failed)} of {len(rows)} hours did not solve: "
                                   f"{failed['solve_status'].astype(str).value_counts().head(3).to_dict()}")
            if "commitment_status" in rows:  # as markets.backcast: prices on a commitment that did not solve
                cst = rows["commitment_status"].fillna("").astype(str)
                stopped = rows[~cst.isin(("", "Optimal"))]
                if len(stopped):
                    reasons.append(f"{len(stopped)} of {len(rows)} hours were priced on a commitment that did not solve "
                                   f"to optimality: {stopped['commitment_status'].astype(str).value_counts().head(3).to_dict()}")
        pats = tuple(model.fitted_metrics(v)) if hasattr(model, "fitted_metrics") else ()
        if pats:  # a hard bar on a fitted metric scores it under its fitted: name, as markets.backcast does
            fit = lambda m: any(m == p or (p.endswith("*") and m.startswith(p[:-1])) for p in pats)  # noqa: E731
            hard = [dataclasses.replace(b, metric="fitted:" + b.metric) if fit(b.metric) else b for b in hard]
        tested = len(hard)  # a re-clear has no check of its own: only its hard bars test it
    without = sorted([*holes, *without])
    if without:
        reasons.append(f"{len(without)} of {len(window) + len(holes)} days in the window were not scored (see "
                       f"`without_data`): the verdict covers only the {len(ok_days)} day(s) in `days`")
    cols = ["rung", "metric", "hour_class", "error"]
    frame = pd.concat([f[cols] for f in frames if len(f)], ignore_index=True) if any(len(f) for f in frames) \
        else pd.DataFrame(columns=cols)
    if not len(frame):
        reasons.append("nothing scored in the window")
    return Report(rung, tuple(ok_days), tuple(without), _score(frame, rung, hard), _score(frame, rung, soft),
                  tuple(vis), tuple(e1s), tuple(reasons), tuple(issues), tested)


__all__ = ["Report", "scoreboard"]
