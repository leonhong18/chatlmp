"""The harness entry of the IESO ladder: rungs from IESO-format files to a scoreboard, for every source.

`markets.backcast --market ieso` scores one `--source` (default the day-ahead file) and runs E1 day by day. `run` does the
same work for each price source, pooling E1 over the window of days (the fit E1's bar is set for; constraint names repeat
across days). E2 is the fundamental reference-price model through the shared harness: a model, never a
re-clear, because offers are never public.

    result = run("E0", IesoData(), source="rt_lmp")
    result.ok, result.reasons, result.notes, result.days, result.without, result.issues, result.report_only

**The verdict** (`RungResult.ok`) is the generic op's, so the package entry and `markets.backcast` agree: False when a
bar fails, when any day's report has a reason (E0's identity, bounds or coverage, E1's sign test or held-out congestion),
when a day in the window was not scored, or when an E2 hour lacked an input or did not solve; None ("not checked") when
the rung's own checks had nothing to test and no bar failed (E2, which has no bar); True otherwise. On days nothing
binds the shared E1 congestion check has nothing to test, but IESO's congestion bar needs `min_n` congested held-out
observations, so such a window is False with the bar's reason, never a pass. `board.ok` is the bars alone and is never
the verdict.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field

import pandas as pd
from chatlmp.agent.errors import AgentError
from chatlmp_markets.backcast import (MISSING_INPUT, E0Spec, Harness, HourClassifier, ResultStore, Scoreboard,
                                      bars_from_ladder, check_e0, check_e1, e1_spec, from_rows, score)
from chatlmp_markets.backcast.e0 import source_entries
from chatlmp_markets.backcast.scoreboard import error_stats
from chatlmp_markets.data import unread
from chatlmp_markets.registry import NotDefinedOn

from .. import CURRENCY
from . import ladder
from .e2 import AT_CAP, RungRefused

SOURCES = ("da_lmp", "rt_lmp", "da_intertie_lmp")
COLUMNS = ["rung", "metric", "hour_class", "error"]
INTERTIE = "da_intertie_lmp"


@dataclass
class RungResult:
    rung: str
    source: str | None
    days: list[dt.date]
    without: dict[dt.date, str]  # days not scored, each with its reason
    board: Scoreboard            # the bars alone: never the verdict (`ok`)
    report_only: dict[str, float | None] = field(default_factory=dict)  # backcast.ladder.REPORT_ONLY's statistics
    reports: list = field(default_factory=list)  # the E0 (by day) or E1 (pooled) reports
    issues: list[str] = field(default_factory=list)  # what was readable but incomplete in the files read
    reasons: list[str] = field(default_factory=list)  # every failure: bars, the reports' own checks, unscored days and hours
    notes: list[str] = field(default_factory=list)    # what was not checked, and why; the report-only context
    tested: bool = False                              # the rung's own checks (or, for E2, a bar) had something to test
    report_only_detail: dict[str, dict] = field(default_factory=dict)  # each report-only target's n, MAE, bias, bound share

    @property
    def ok(self) -> bool | None:
        """False when anything failed (`reasons`), None when nothing was checked, True otherwise (module docstring)."""
        if self.reasons or self.board.ok is False:
            return False
        return True if self.tested else None


def _spec(market, source: str) -> tuple[E0Spec, HourClassifier]:
    for s in source_entries(next(r for r in market.ladder if r.id == "E0")):
        if s["source"] == source:
            return E0Spec.from_config(dict(s)), HourClassifier.from_config(s["classifier"])
    raise KeyError(f"the IESO ladder has no E0 source {source!r}; it has {SOURCES}")


def _e0(data, day: dt.date, source: str):
    """One day's E0 report, with the constraint table, the hour classifier and the adapter's findings (None when the
    day has no prices). An intertie row reads the day-ahead list for hour classes and E1, but its congestion is not the
    internal list's, so nothing requires it to vanish where the list has no constraint. The day's coverage is checked
    as the generic op checks it (`check_e0(day=)`)."""
    from ..data.market_data import market_on

    try:
        market = market_on(day, data if hasattr(data, "report_days") else None)
    except NotDefinedOn as e:  # a day before the renewed market: not scored, with the market's start
        raise AgentError("unavailable", str(e), f"ask for a day from {e.since}") from None
    spec, clf = _spec(market, source)
    frame, issues = unread(data.prices(day, source))
    if frame is None or not len(frame):
        return None
    cons, found = unread(data.constraints(day, price_source=None if source == INTERTIE else source))
    unconstrained = None
    if cons is not None and source != INTERTIE:
        bound = set(cons["interval_end"])
        unconstrained = [t for t in pd.unique(frame[spec.interval]) if t not in bound]
    report = check_e0(market, spec, frame, aggregates=[], unconstrained=unconstrained, day=day)
    return market, spec, clf, frame, report, cons, [*issues, *found]


def _binding(cons) -> dict | None:
    return None if cons is None else cons.groupby("interval_end").size().to_dict()


def _report_only(rung: str, frame: pd.DataFrame, bound: float | None = None) -> tuple[dict, dict]:
    """Each report-only target's statistic, and beside it what a lone statistic hides: n, MAE, bias and (E2) the share
    of the scored hours the model priced at a bound."""
    stat, detail = {}, {}
    for metric, b in ladder.REPORT_ONLY.get(rung, {}).items():
        sel = frame[frame.metric == metric]
        if "classes" in b:
            sel = sel[sel.hour_class.isin(b["classes"])]
        else:
            sel = sel[sel.hour_class != "flagged"]
        st = error_stats(sel.error.to_numpy()) if len(sel) else {}
        stat[metric] = st.get(b["stat"]) if len(sel) else None
        detail[metric] = {"stat": b["stat"], "value": stat[metric], "n": int(len(sel)), "mae": st.get("mae"),
                          "bias": st.get("bias"), "target_le": b["le"], "evidence": b.get("evidence")}
    return stat, detail


def _result(rung: str, source: str | None, market, frames, days, without, reports, issues=(), *, reasons=(), notes=(),
            tested: bool = False, wanted: int | None = None) -> RungResult:
    frame = pd.concat([f[COLUMNS] for f in frames if len(f)], ignore_index=True) if any(len(f) for f in frames) \
        else pd.DataFrame(columns=COLUMNS)
    bars = [b for b in bars_from_ladder(market) if b.rung == rung] if market is not None else []
    board = score(frame, "ieso", bars, currency=CURRENCY)
    stat, detail = _report_only(rung, frame)
    reasons, notes = list(reasons), list(notes)
    reasons += board.reasons
    if not len(frame):
        reasons.append("nothing scored: no day in the window had what this rung needs")
    if without:
        reasons.append(f"{len(without)} of {wanted if wanted is not None else len(days) + len(without)} days in the window "
                       f"were not scored (see `without`): the verdict covers only the {len(days)} day(s) in `days`")
    if rung == "E2":
        tested = bool(board.bars)
    out = RungResult(rung, source, days, without, board, stat, reports, list(issues), reasons, notes, tested, detail)
    if out.ok is None:
        if rung == "E2":
            notes.insert(0, "not checked: rung E2 carries no bar for IESO (its target is report-only until measured), so "
                            "these scores are report-only, never a pass")
        else:
            notes.insert(0, f"not checked: on no day in the window did {rung}'s own checks have anything to test, so "
                            "these scores are report-only, never a pass")
    return out


def _days(data, days, source: str | None = None) -> list[dt.date]:
    return sorted(days) if days is not None else list(data.price_days(price_source=source))


def run_e0(data, *, source: str = "da_lmp", days=None) -> RungResult:
    """Rung E0 of one source over days."""
    frames, reports, done, without, market, issues, reasons, notes = [], [], [], {}, None, [], [], []
    wanted = _days(data, days, source)
    for day in wanted:
        try:
            got = _e0(data, day, source)
        except AgentError as e:
            without[day] = e.message
            continue
        if got is None:
            without[day] = data.no_data_reason("prices", day, source) or f"no {source} file for {day}"
            continue
        market, _spec_, clf, _frame, rep, cons, found = got
        issues += found
        reasons += [f"{day}: {x}" for x in rep.reasons]
        notes += [f"{day}: {x}" for x in rep.notes]
        frames.append(rep.rows_for_scoreboard(clf, _binding(cons)))
        reports.append(rep)
        done.append(day)
    return _result("E0", source, market, frames, done, without, reports, issues, reasons=reasons, notes=notes,
                   tested=bool(done), wanted=len(wanted))


def run_e1(data, *, source: str = "da_lmp", days=None) -> RungResult:
    """Rung E1 of one source, pooled over the days that have both prices and shadow prices. A day whose own E0 fails
    is left out of the pool (its prices cannot be read unambiguously), with its reasons."""
    pieces, cons_all, done, without, issues, reasons = [], [], [], {}, [], []
    market = clf = spec = None
    wanted = _days(data, days, source)
    for day in wanted:
        try:
            got = _e0(data, day, source)
        except AgentError as e:
            without[day] = e.message
            continue
        if got is None:
            without[day] = data.no_data_reason("prices", day, source) or f"no {source} file for {day}"
            continue
        market, spec, clf, frame, rep, cons, found = got
        if cons is None:
            without[day] = data.no_data_reason("constraints", day, None if source == INTERTIE else source)
            continue
        issues += found
        if rep.reasons:
            without[day] = f"its E0 failed: {'; '.join(rep.reasons)}"
            continue
        pieces.append(frame)
        cons_all.append(cons)
        done.append(day)
    if not pieces:
        return _result("E1", source, market, [], [], without, [], issues, wanted=len(wanted))
    frame, cons = pd.concat(pieces, ignore_index=True), pd.concat(cons_all, ignore_index=True)
    rep = check_e0(market, spec, frame, aggregates=[])
    out = check_e1(market, e1_spec(market), rep, cons)
    rows = out.rows_for_scoreboard(clf, _binding(cons))
    reasons += list(out.reasons)
    return _result("E1", source, market, [rows], done, without, [out], issues, reasons=reasons, notes=list(out.notes),
                   tested="congestion" in out.checked, wanted=len(wanted))


def _missing_reason(rows: pd.DataFrame) -> str:
    from collections import Counter

    told = rows["missing"].astype(str) if "missing" in rows else pd.Series("", index=rows.index)
    what = Counter(x for v in told for x in v.split("; ") if x)
    top = "; ".join(f"{x} ({n} h)" for x, n in what.most_common(3)) or "the model did not say which"
    return f"{len(rows)} hours have a missing input, so they were not modelled and are left out of the scores: {top}"


def run_e2(data, *, days=None) -> RungResult:
    """Rung E2 over days: the modelled reference price against the published one, kept in the harness's result store.
    A day without inputs is not scored (with its own reason), and an hour that lacks an input or did not solve is left
    out of the scores and named in `reasons`."""
    from ..data.market_data import market_on

    try:
        model = data.hour_model()
    except AgentError as e:
        raise RungRefused(e.message) from None
    harness = Harness(model, ResultStore(data.results_root(), **dict(data.store_layout())))
    wanted = _days(data, days)
    plan = {d: list(model.hours(d)) for d in wanted if model.why(d) is None}
    without = {d: model.why(d) for d in wanted if model.why(d) is not None}
    rows = harness.run(plan, model.default_variant) if plan else pd.DataFrame()
    done = sorted(plan)
    market = market_on(done[-1], data if hasattr(data, "report_days") else None) if done else None
    frames = [from_rows(rows, "E2", dict(data.scored("E2")), "hour_class")] if len(rows) else []
    reasons, notes = [], []
    if len(rows) and "solve_status" in rows:
        status = rows["solve_status"].astype(str)
        lacking = status == MISSING_INPUT
        if lacking.any():
            reasons.append(_missing_reason(rows[lacking]))
        failed = rows[(status != "Optimal") & ~lacking]
        if len(failed):
            reasons.append(f"{len(failed)} of {len(rows)} hours did not solve (left out of the scores): "
                           f"{failed['solve_status'].astype(str).value_counts().head(3).to_dict()}")
        if AT_CAP in rows:
            ok_rows = rows[status == "Optimal"]
            k = int(pd.to_numeric(ok_rows[AT_CAP], errors="coerce").fillna(0).astype(bool).sum())
            if k:
                notes.append(f"lambda:ONT: the model priced {k} of {len(ok_rows)} scored hours at the price cap (short of "
                             "supply): those errors measure the shortage, not the price, and a median can hide them; "
                             "read `report_only_detail` (MAE, bias, the share at the cap) beside it")
    out = _result("E2", None, market, frames, done, without, [rows], reasons=reasons, notes=notes, wanted=len(wanted))
    if len(rows) and AT_CAP in rows:
        ok_rows = rows[rows["solve_status"].astype(str) == "Optimal"] if "solve_status" in rows else rows
        k = int(pd.to_numeric(ok_rows[AT_CAP], errors="coerce").fillna(0).astype(bool).sum())
        for d in out.report_only_detail.values():
            d["at_cap"], d["hours"] = k, int(len(ok_rows))
    return out


def run(rung: str, data, *, source: str = "da_lmp", days=None) -> RungResult:
    """One rung: E0, E1 or E2 (the fundamental model). E3 and E4 are refused."""
    if rung == "E0":
        return run_e0(data, source=source, days=days)
    if rung == "E1":
        return run_e1(data, source=source, days=days)
    if rung == "E2":
        return run_e2(data, days=days)
    raise RungRefused(f"the IESO ladder has no rung {rung!r}: only E0, E1 and E2 (a fundamental model, never a re-clear); "
                      "E3 and E4 need offers, which IESO never publishes")
