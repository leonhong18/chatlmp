"""The package's back-cast entry: every rung scored end to end from SPP-format files, per price source, with VRL-priced
hours marked (the harness `markets.backcast --market spp` wraps).

    from chatlmp_spp.backcast import run
    board = run.scoreboard("E0", days=[date(2026, 11, 9)])            # settlement locations and buses, DA
    run.scoreboard("E0", source="rtbm_lmp_by_bus")                     # any of the four sources
    run.scoreboard("E2")                                               # the masked two-area copper plate

`markets.backcast` classifies E0 and E1 hours without `penalty_priced`, because its `rows_for_scoreboard` does not take one.
This module rewrites the hour classes from the constraints' VRL marks (a VRL-priced hour is `scarcity`). A day with no
binding-constraint file is not called uncongested: its hours are classed from the prices (congestion above the rounding),
as the op does with an incomplete list, and a note says so. E2's hour classes are marked by the shared rung itself.

**The verdict is the op's** (`markets.backcast`): `RungBoard.ok` is False when the rung's own checks gave a reason (E0's
identity, coverage and aggregates, E1's), a day in the window was not scored, an E2 hour had a missing input or did not
solve, or nothing was scored at all; else True when the rung's own checks (E0, E1) or its bars (E2) tested something,
and None ("not checked", never a pass) when nothing did, as for SPP's report-only E1 and E2. `reasons` holds those
reasons beside the bars'; `notes` holds what the files said and what a check reported without failing.

`constraint_library` folds binding rows into a `ConstraintLibrary` with the VRL and M2M marks on each constraint.
"""
from __future__ import annotations

import datetime as dt
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd

from chatlmp.agent.errors import AgentError
from chatlmp_markets.backcast import (Harness, HourClassifier, ResultStore, Scoreboard, bars_from_ladder, check_e0, check_e1,
                                      e0_spec, e1_spec, from_rows, score)
from chatlmp_markets.backcast.e2 import MISSING_INPUT
from chatlmp_markets.data import unread
from chatlmp_markets.infer import ConstraintLibrary
from chatlmp_markets.model import Rung

from ..commands import facts
from ..market import current, on
from . import ladder as lad
from .data import SppData
from .e2 import SppE2Source


def _days(data: SppData, days: Iterable[dt.date] | None, source: str) -> list[dt.date]:
    if days is not None:
        return sorted(days)
    found = sorted(data.price_days(source))
    why = None if found else data.no_data_reason("prices", None, source)
    if why:
        raise AgentError("unavailable", f"market 'spp' has no published prices from {source}: {why}",
                         "`chatlmp spp import --files PATH` copies in SPP price files you downloaded", {"market": "spp"})
    return found


def _source_bars(rung: str, market, source: str):
    """The hard bars that apply to one source: its own when it states them (the hub bars are the DA settlement-location
    file's, so the other three do), else the rung's."""
    if rung == "E0":
        e0 = next(r for r in market.ladder if r.id == "E0")
        own = next((s["bars"] for s in e0.config.get("extra_sources", ()) if s["source"] == source), None)
        if own is not None:
            return bars_from_ladder([Rung("E0", "", "", config={"bars": own})])
    return [b for b in bars_from_ladder(market) if b.rung == rung]


def _classes(cons: pd.DataFrame | None, classifier: HourClassifier, intervals, energy: dict) -> dict:
    """{interval: hour class}, VRL-priced hours marked `scarcity`."""
    binding: dict = {}
    priced: set = set()
    if cons is not None and len(cons):
        binding = cons.groupby("interval_end")["constraint"].nunique().to_dict()
        priced = set(cons.loc[cons["penalty_priced"].astype(bool), "interval_end"])
    return {t: classifier.classify(pd.Timestamp(t).to_pydatetime(), binding=int(binding.get(t, 0)), energy=energy.get(t),
                                   penalty_priced=t in priced) for t in intervals}


COLS = ["rung", "metric", "hour_class", "error"]
NO_CONSTRAINTS_NOTE = ("no binding-constraint file: its hours are classed from the prices (congestion above the rounding), "
                       "never called uncongested for want of the file, and a VRL-priced hour cannot be marked scarcity")


@dataclass
class RungBoard(Scoreboard):
    """A `Scoreboard` with the rung's own verdict (module docstring): `rung_reasons` are the rung's failures apart from its
    bars', and `tested` whether anything tested the window (E0 or E1's own checks; E2's bars)."""

    rung_reasons: list[str] = field(default_factory=list)
    tested: bool = False

    @property
    def ok(self) -> bool | None:
        if self.rung_reasons or any(not b.ok for b in self.bars):
            return False
        return True if self.tested else None

    @property
    def reasons(self) -> list[str]:
        return [*(b.reason for b in self.bars if not b.ok), *self.rung_reasons]

    def to_json(self) -> dict:
        return {**super().to_json(), "ok": self.ok, "reasons": self.reasons}

    def to_markdown(self, title: str | None = None) -> str:
        """The shared document with this verdict and its reasons at the head (the shared one reads only the bars)."""
        head, _, rest = super().to_markdown(title).partition("\n\n")
        said = {True: "**pass**", False: "**FAIL**", None: "**not checked** (report-only scores, never a pass)"}[self.ok]
        lines = [head, "", f"Verdict: {said}.", ""]
        if self.reasons:
            lines += ["## Reasons", "", *(f"- {r}" for r in self.reasons), ""]
        return "\n".join(lines) + "\n" + rest


def _e0_e1(rung: str, data: SppData, days: list[dt.date], source: str
           ) -> tuple[pd.DataFrame, list[str], list[str], bool, object]:
    """(rows, reasons, notes, whether the rung's own check tested anything, market) over the window."""
    frames, reasons, notes, market, tested = [], [], [], None, False
    for day in days:
        market = on(day)
        spec = e0_spec(market, source)
        frame, found = unread(data.prices(day, source))
        if frame is None or not len(frame):
            reasons.append(f"{day}: not scored: no prices from {source}")
            continue
        cons, cons_found = unread(data.constraints(day, source))
        notes += [f"{day}: {x}" for x in (*found, *cons_found)]
        rep = check_e0(market, spec, frame, aggregates=data.aggregates(day) if source == lad.DEFAULT_SOURCE else (),
                       unconstrained=None if cons is None else
                       [t for t in pd.unique(frame[spec.interval]) if t not in set(cons["interval_end"])], day=day)
        notes += [f"{day}: {x}" for x in rep.notes]
        reasons += [f"{day}: {x}" for x in rep.reasons]  # E0's own failures fail E1 too: its fit reads these prices
        clf = HourClassifier.from_config(lad.classifier_config())
        if rung == "E0":
            rows = rep.rows_for_scoreboard(clf)
            tested = True
        else:
            if cons is None:
                reasons.append(f"{day}: not scored: no binding-constraint file for E1 to fit")
                continue
            e1 = check_e1(market, e1_spec(market, source), rep, cons)
            rows = e1.rows_for_scoreboard(clf)
            reasons += [f"{day}: {x}" for x in e1.reasons]
            notes += [f"{day}: {x}" for x in e1.notes]
            tested = tested or "congestion" in e1.checked
        if cons is None:  # the shared rows' classes read the prices; nothing here can mark a VRL hour
            notes.append(f"{day}: {NO_CONSTRAINTS_NOTE}")
        else:
            energy = rep.energy_series.groupby("interval_end")["energy"].max().to_dict()
            classes = _classes(cons, clf, rows["interval_end"].unique(), energy)
            rows = rows.assign(hour_class=rows["interval_end"].map(classes))
        frames.append(rows)
    frame = pd.concat([f[COLS] for f in frames], ignore_index=True) if frames else pd.DataFrame(columns=COLS)
    return frame, reasons, notes, tested, market if market is not None else current()


def _missing_reason(rows: pd.DataFrame, total: int) -> str:
    """The E2 hours not cleared for a missing input: how many, and what they lacked (most frequent first)."""
    from collections import Counter

    told = rows["missing"].astype(str) if "missing" in rows else pd.Series("", index=rows.index)
    what = Counter(x for v in told for x in v.split("; ") if x)
    top = "; ".join(f"{x} ({n} h)" for x, n in what.most_common(3)) or "the hour model did not say which"
    return (f"{len(rows)} of {total} hours have a missing input, so they were not cleared and are left out of the scores: "
            f"{top}")


def _labelled(frame: pd.DataFrame, model, variant: str) -> pd.DataFrame:
    """E2's metrics named as `markets.backcast` names them: an identity of the hour model's own inputs
    (`balance_metrics`: generation) as `balance:<metric>`, then a figure the commitment inference was fitted to
    (`fitted_metrics`) as `fitted:<metric>`, so the package entry and the op score the same names."""
    def matches(pattern: str, metric: str) -> bool:
        return metric == pattern or (pattern.endswith("*") and metric.startswith(pattern[:-1]))

    for label, member in (("balance:", "balance_metrics"), ("fitted:", "fitted_metrics")):
        pats = tuple(getattr(model, member)(variant))
        if pats and len(frame):
            hit = frame["metric"].map(lambda m: not m.startswith(("balance:", "fitted:")) and any(matches(p, m) for p in pats))
            frame = frame.assign(metric=frame["metric"].where(~hit, label + frame["metric"]))
    return frame


def _e2(data: SppData, days: list[dt.date], variant: str | None, force: bool
        ) -> tuple[pd.DataFrame, list[str], list[str], object]:
    """(rows, reasons, notes, market) over the window: a day that did not run, an hour not cleared for a missing input and
    an hour that did not solve are reasons, as in `markets.backcast`."""
    model = data.hour_model()
    if model is None:
        raise ValueError("E2 spp: no SPP files folder ($CHATLMP_SPP_FILES): nothing to re-clear")
    variant = variant or model.default_variant
    store = ResultStore(data.results_root(), **dict(data.store_layout()))
    h = Harness(model, store)
    plan = {d: list(model.hours(d)) for d in days if d in set(model.days())}
    if plan:
        h.run(plan, variant, force=force)
    rows = h.load(variant, sorted(plan)) if plan else pd.DataFrame()
    frame = _labelled(from_rows(rows, "E2", data.scored("E2"), "hour_class"), model, variant) if len(rows) \
        else pd.DataFrame(columns=COLS)
    src: SppE2Source = model.source
    reasons = [f"{d}: not scored: missing {', '.join(src.missing(d))}" for d in days if d not in plan]
    if len(rows) and "solve_status" in rows:
        status = rows["solve_status"].astype(str)
        lacking = status == MISSING_INPUT
        if lacking.any():
            reasons.append(_missing_reason(rows[lacking], len(rows)))
        failed = rows[(status != "Optimal") & ~lacking]
        if len(failed):
            worst = failed["solve_status"].astype(str).value_counts().head(3).to_dict()
            reasons.append(f"{len(failed)} of {len(rows)} hours did not solve (their prices are left out of the scores): "
                           f"{worst}")
    if len(rows) and "commitment_status" in rows:
        cst = rows["commitment_status"].fillna("").astype(str)
        stopped = rows[~cst.isin(("", "Optimal"))]
        if len(stopped):
            worst = stopped["commitment_status"].astype(str).value_counts().head(3).to_dict()
            reasons.append(f"{len(stopped)} of {len(rows)} hours were priced on a commitment that did not solve to "
                           f"optimality (scored, but their prices rest on the solver's last incumbent): {worst}")
    notes =[facts.BALANCE_NOTE] if len(frame) else []
    return frame, reasons, notes, current()


def scoreboard(rung: str, *, days: Iterable[dt.date] | None = None, source: str | None = None, variant: str | None = None,
               data: SppData | None = None, force: bool = False) -> RungBoard:
    """One rung's scoreboard over `days` (default: every day with data), against the ladder's hard bars, with the rung's
    own verdict (module docstring)."""
    data = data or SppData()
    source = source or lad.DEFAULT_SOURCE
    if rung == "E2":
        ds = sorted(days) if days is not None else list(SppE2Source(data._root).days())
        frame, reasons, notes, market = _e2(data, ds, variant, force)
        tested = None  # E2 has no check of its own: only its bars test it
    elif rung in ("E0", "E1"):
        frame, reasons, notes, tested, market = _e0_e1(rung, data, _days(data, days, source), source)
    else:
        raise ValueError(f"scoreboard: rung {rung!r} is not wired yet (E0, E1, E2)")
    if not len(frame):
        reasons.append("nothing scored in the window")
    sb = score(frame, market.id, _source_bars(rung, market, source), notes=notes)
    return RungBoard(sb.market, sb.table, sb.bars, sb.notes, sb.currency, rung_reasons=reasons,
                     tested=bool(sb.bars) if tested is None else tested)


class MarkedLibrary(ConstraintLibrary):
    """A `ConstraintLibrary` that also keeps, per constraint, how often a VRL or MISO's shadow price set its price."""

    def __init__(self, market: str, entries=()):
        super().__init__(market, entries)
        self.marks: dict[str, dict[str, float]] = {}

    def observe(self, rows: pd.DataFrame, **kw) -> None:
        super().observe(rows, **kw)
        if not len(rows):
            return
        for key, g in rows.drop_duplicates(["interval_end", "constraint"]).groupby("constraint"):
            priced = g["penalty_priced"].astype(bool)
            m = self.marks.setdefault(str(key), {"vrl_bindings": 0, "vrl_mass": 0.0, "m2m": False})
            m["vrl_bindings"] += int(priced.sum())
            m["vrl_mass"] += float(g.loc[priced, "shadow_price"].abs().sum())
            m["m2m"] = bool(m["m2m"]) or (g["penalty_class"] == "operating_m2m").any()

    def vrl_priced(self) -> dict[str, float]:
        """{constraint: share of its shadow-price mass that was VRL-priced}."""
        return {k: (m["vrl_mass"] / self.entries[k].mass if self.entries[k].mass else 0.0) for k, m in self.marks.items()}

    def save(self, path: str | Path) -> None:
        import json

        super().save(path)
        Path(str(path) + ".marks.json").write_text(json.dumps(self.marks, indent=1, sort_keys=True))


def constraint_library(days: Iterable[dt.date] | None = None, *, process: str = "rt", data: SppData | None = None
                       ) -> MarkedLibrary:
    """The binding constraints of a process folded into a library, VRL and M2M marked on each constraint."""
    data = data or SppData()
    lib = MarkedLibrary("spp")
    source = "rtbm_lmp_by_location" if process == "rt" else lad.DEFAULT_SOURCE
    for day in _days(data, days, source):
        cons = unread(data.constraints(day, source))[0]
        if cons is not None and len(cons):
            lib.observe(cons, monitored="monitored", contingency="contingency")
    return lib


__all__ = ["MarkedLibrary", "RungBoard", "constraint_library", "scoreboard"]
