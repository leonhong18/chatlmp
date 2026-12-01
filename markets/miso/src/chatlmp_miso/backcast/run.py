"""`run_rung`: MISO's own report form of the back-cast, one rung over days, beside the `markets.backcast` op.

It does not wrap the op: the op scores one source a call (`--source`, by default `ladder.SCORING_SOURCE`) over a window,
while this entry runs E0 over every price source in the archive, over the days given (every recorded day by default),
and returns each rung with its report-only bars beside the hard ones. It reads and checks each day as the op does (the
same `check_e0`, `check_e1` with the same pooled days, the same E2 harness), and its verdict is the op's rule:
`RungResult.ok` is False when a hard bar fails, a day's own check gives a reason (E0's unconstrained check, coverage or
unscorable rows; E1's sign, identifiability or repeated rows; on the scoring source a day asked for with no file), an E2
hour is left out for a missing input or did not solve, or nothing was scored; True when nothing failed and the rung's
own checks had something to test; None ("not checked") otherwise. `board.ok` is the hard bars alone and never the
verdict. Days before the rule rows are noted and skipped, not reasons. `absent_reason` says why a rung has nothing to
score, which is what a recorded-day test skips with: nothing downloads MISO's files (its terms forbid automated
access), so without an archive a person filed by hand every rung skips.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd

from chatlmp_markets.backcast import (Harness, HourClassifier, ResultStore, Scoreboard, bars_from_ladder, check_e0,
                                      check_e1, e0_spec, e1_spec, from_rows, score)
from chatlmp.agent.errors import AgentError
from chatlmp_markets.backcast.e2 import MISSING_INPUT
from chatlmp_markets.backcast.scoreboard import COLUMNS
from chatlmp_markets.data import unread
from chatlmp_markets.params import MissingParam

from ..market import RULE_START, market_on
from ..tables import Unresolved, table
from . import ladder as L
from . import masked as M
from .data import MisoData

COLS = list(COLUMNS)


@dataclass
class RungResult:
    """One rung over days. `ok` and `reasons` are the verdict (module docstring); `board` holds the scores and the hard
    bars alone, `report_only` the report-only bars, `reports` each day's E0/E1 report (E2: the stored rows)."""

    rung: str
    board: Scoreboard
    days: list[dt.date]
    report_only: dict = field(default_factory=dict)
    reports: list = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    ok: bool | None = None
    reasons: list[str] = field(default_factory=list)


def _on_day(day: dt.date):
    from chatlmp_markets.model.dated import resolve

    return resolve(market_on(day), table(), day)


def _classifier() -> HourClassifier:
    return HourClassifier.from_config(L.classifier())


def absent_reason(rung: str, data: MisoData | None = None) -> str | None:
    """Why `rung` has nothing to score, or None when it has days to run."""
    d = data or MisoData()
    if not d.price_days():
        return f"{rung}: {d.no_data_reason('prices', source=L.SCORING_SOURCE)}"
    if rung == "E2" and not [day for day in M.days(d.masked_root()) if day in set(d.price_days())]:
        return f"E2: no masked-supply package in {d.masked_root()}; MISO's masked cleared-offer files have no " \
               "parser yet (backcast/masked.py)"
    return None


def _day_e0(day: dt.date, d: MisoData, source: str, notes: list[str] | None = None):
    """(market, E0 report, binding constraints or None) of one day and source, as the generic ops read it: the
    constraints' intervals are the unconstrained check's complement only when the list is whole (`MisoData.constraints`
    serves none otherwise). None when the day has no file. Findings go to `notes`, prefixed with the day."""
    market = _on_day(day)
    frame, found = unread(d.prices(day, source))
    if notes is not None:
        notes += [f"{day}: {x}" for x in found]
    if frame is None or not len(frame):
        if notes is not None:
            notes.append(f"{day}: no {source} file")
        return None
    cons, found = unread(d.constraints(day, price_source=source))
    if notes is not None:
        notes += [f"{day}: {x}" for x in found]
    spec = e0_spec(market, source)
    bound = set(cons["interval_end"]) if cons is not None else set()
    unc = [t for t in pd.unique(frame[spec.interval]) if t not in bound] if cons is not None else None
    return market, check_e0(market, spec, frame, aggregates=d.aggregates(day), unconstrained=unc, day=day), cons


def _before(day: dt.date, d: MisoData, k: int, ran: dict) -> tuple[list, list[str]]:
    """The (E0 report, constraints) of the k - 1 price days before `day` that E1 pools with it (`E1Spec.pool_days`),
    and notes naming those pooled and those it could not use: a day whose E0 failed or that has no constraint list is
    left out, as the generic ops leave it out (chatlmp_markets.commands.markets `_e1_before`)."""
    pairs, used, skipped = [], [], []
    for x in [p for p in d.price_days(L.SCORING_SOURCE) if p < day][-(k - 1):] if k > 1 else []:
        if x not in ran:
            try:
                ran[x] = _day_e0(x, d, L.SCORING_SOURCE)
            except AgentError as e:  # a damaged file on the earlier day: skip it, as the ops do
                ran[x] = e.message
            except (MissingParam, Unresolved) as e:
                ran[x] = str(e)
        got = ran[x]
        if isinstance(got, str) or got is None:
            skipped.append(f"{x} ({got or 'no price file'})")
        elif got[1].reasons:
            skipped.append(f"{x} (its E0 failed: {got[1].reasons[0]})")
        elif got[2] is None:
            skipped.append(f"{x} (no binding-constraint table)")
        else:
            pairs.append((got[1], got[2]))
            used.append(x)
    notes = []
    if used:
        notes.append(f"E1 pooled the price day(s) {', '.join(map(str, used))} before this one (E1Spec.pool_days={k}): "
                     "their intervals train the shift factors and are not scored")
    if skipped:
        notes.append(f"E1 could not pool {'; '.join(skipped)}")
    return pairs, notes


def _e0(days, d: MisoData, sources, rung="E0"):
    """(frames, reports, days used, notes, reasons, tested): `reasons` are each day's own failures, prefixed with the
    day and source; `tested` counts the days whose rung's own check had something to test (E0: a day scored; E1: its
    congestion check ran), as the op counts them."""
    frames, reports, used, notes, reasons = [], [], [], [], []
    tested = 0
    clf = _classifier()
    ran: dict = {}  # day -> the scoring source's (market, E0 report, constraints), for pooling
    if rung == "E0" and (n := d.aggregate_note()) is not None:
        notes.append(n)
    for day in days:
        try:
            _on_day(day)
        except (MissingParam, Unresolved) as e:  # a filed day may be older than most rule rows (RULE_START)
            if day >= RULE_START:
                raise  # a gap in the tables on a day they cover is a table error, never skipped
            notes.append(f"{day}: {_early(day)}: {e}")
            continue
        for source in sources:
            try:
                got = _day_e0(day, d, source, notes)
            except AgentError as e:  # an unreadable (or invented) file: the op lists the day without data, a reason
                if e.code not in ("unavailable", "not_found"):
                    raise
                reasons.append(f"{day} {source}: {e.message}")
                continue
            if got is None:
                if source == L.SCORING_SOURCE:  # a day asked for with no file: not scored, as the op's days_without_data
                    reasons.append(f"{day}: {d.no_data_reason('prices', day, source) or f'no {source} file'}")
                continue
            market, rep, cons = got
            if source == L.SCORING_SOURCE:
                ran[day] = got
            binding = cons.groupby("interval_end").size().to_dict() if cons is not None and len(cons) else None
            reports.append(rep)
            reasons += [f"{day} {source}: {x}" for x in rep.reasons]
            frames.append(rep.rows_for_scoreboard(clf, binding))
            if rung == "E0":
                tested += 1
            if rung == "E1" and source == L.SCORING_SOURCE:
                if cons is None:  # the op refuses such a day: a reason, never a silent skip
                    reasons.append(f"{day}: {d.no_data_reason('constraints', day)}; E1 not scored")
                    continue
                spec = e1_spec(market)
                before, pooled = _before(day, d, spec.pool_days, ran)
                notes += [f"{day}: {x}" for x in pooled]
                e1 = check_e1(market, spec, rep, cons, before=before)
                reports.append(e1)
                reasons += [f"{day} {source}: {x}" for x in e1.reasons]
                tested += "congestion" in e1.checked
                frames[-1] = e1.rows_for_scoreboard(clf, binding)
            used.append(day)
    return frames, reports, sorted(set(used)), notes, reasons, tested


def _early(day: dt.date) -> str:
    return f"not scored: the parameter tables have no rule for this day (most rows start at {RULE_START})"


def _e2(days, d: MisoData, variant=None):
    model = d.hour_model()
    v = variant or model.default_variant
    h = Harness(model, ResultStore(d.results_root(), **dict(d.store_layout())))
    wanted = [x for x in model.days() if days is None or x in days]
    notes = [f"{x}: {_early(x)}" for x in wanted if x < RULE_START]
    wanted = [x for x in wanted if x >= RULE_START]
    rows = h.run({x: list(model.hours(x)) for x in wanted}, v) if wanted else pd.DataFrame()
    frame = from_rows(rows, "E2", model.scored_metrics(), "hour_class") if len(rows) else pd.DataFrame(columns=COLS)
    return [frame], rows, wanted, model, notes


def _e2_reasons(rows: pd.DataFrame) -> list[str]:
    """E2's hours that count against the run, as the op counts them: left out for a missing input, or not solved, or
    priced on a commitment that did not solve to optimality."""
    if not len(rows) or "solve_status" not in rows:
        return []
    out = []
    status = rows["solve_status"].astype(str)
    lacking = rows[status == MISSING_INPUT]
    if len(lacking):
        told = lacking["missing"].astype(str) if "missing" in lacking else pd.Series("", index=lacking.index)
        what = sorted({x for v in told for x in v.split("; ") if x})
        out.append(f"{len(lacking)} of {len(rows)} hours have a missing input, so they were not cleared and are left out "
                   f"of the scores: {'; '.join(what[:3]) or 'the hour model did not say which'}")
    failed = rows[(status != "Optimal") & (status != MISSING_INPUT)]
    if len(failed):
        out.append(f"{len(failed)} of {len(rows)} hours did not solve (their prices are left out of the scores): "
                   f"{failed['solve_status'].astype(str).value_counts().head(3).to_dict()}")
    if "commitment_status" in rows:
        cst = rows["commitment_status"].fillna("").astype(str)
        stopped = rows[~cst.isin(("", "Optimal"))]
        if len(stopped):
            out.append(f"{len(stopped)} of {len(rows)} hours were priced on a commitment that did not solve to "
                       "optimality (scored, but their prices rest on the solver's last incumbent)")
    return out


def run_rung(rung: str, days: list[dt.date] | None = None, data: MisoData | None = None, *,
             sources=None) -> RungResult:
    """One rung over days (all recorded days by default). E0 runs every source in the archive; E1 and E2 are scored on
    `ladder.SCORING_SOURCE`. `result.ok` and `result.reasons` are the verdict, judged as the op judges a window (module
    docstring); `result.board` holds the scores and the hard bars alone; `result.report_only` the report-only bars."""
    d = data or MisoData()
    if rung == "E2":
        frames, rows, used, model, notes = _e2(days, d)
        notes += [] if used else [str(absent_reason("E2", d))]
        extra = [f"E2 variant {model.default_variant}"]
        reasons, tested = _e2_reasons(rows), 0
    else:
        wanted = days if days is not None else d.price_days()
        sources = sources or (L.ALL_SOURCES if rung == "E0" else (L.SCORING_SOURCE,))
        frames, rows, used, notes, reasons, tested = _e0(wanted, d, sources, rung)
        extra = []
    frame = pd.concat([f[COLS] for f in frames if len(f)], ignore_index=True) if any(len(f) for f in frames) \
        else pd.DataFrame(columns=COLS)
    market = market_on(used[-1]) if used else market_on(dt.date(2026, 1, 1))
    board = score(frame, market.id, [b for b in bars_from_ladder(market) if b.rung == rung], [*notes, *extra])
    reasons = [*board.reasons, *reasons]
    if not len(frame):
        reasons.append("nothing scored: no day had what this rung needs")
    if rung == "E2":
        tested = len(board.bars)  # a re-clear has no check of its own: only its bars test it
    ok = False if reasons else (True if tested else None)
    return RungResult(rung, board, used, L.report_only(rung), rows if rung == "E2" else list(rows or []),
                      [*notes, *extra], ok, reasons)


__all__ = ["RungResult", "absent_reason", "run_rung"]
