"""The scoreboard: errors scored by ladder rung (E0 to E3) and hour class, checked against each rung's bars, and
written as Markdown and JSON.

**Input.** A long frame with one row per scored error: `rung` ("E0" to "E4"), `metric` (what is scored, such as
"identity", "energy", "aggregate:HUB_A", "congestion_heldout", "lambda"), `hour_class`, and `error` (the signed
error; statistics use its absolute value, the bias the signed one). The E0 and E1 reports give such frames
(`rows_for_scoreboard`); `from_rows` turns a market's stored E2 or E3 re-clear rows into them.

**Hour classes**: `uncongested`, `normal`, `peak`, `scarcity`, `flagged`. Flagged hours (a market's known-bad window,
such as days its operator has said were published wrong) are scored and shown separately and never enter a bar or the
headline row ("all" = every class but flagged). `HourClassifier` assigns a class from the interval, the number of
binding constraints, the energy price and whether a penalty priced it.

**Bars** come from the market's ladder: `Rung.config["bars"]` = {metric: {"stat": "median", "le": 0.05,
"min_n": 100, "classes": [...]}} (`bars_from_ladder`). A bar passes when the statistic over its classes (default:
all but flagged) is at most `le` with at least `min_n` scored errors; otherwise its reason says which and by how much.
A `bias` bar bounds the size of the signed mean (|bias| ≤ `le`), so an underprediction fails it as an overprediction does.

**The verdict** (`Scoreboard.ok`) is True when every bar passes, False when one fails, and None when no bar applies:
a board that enforced nothing is "not checked", never a pass. `ungated` names the metrics no bar covers; their scores
are report-only.
"""
from __future__ import annotations

import dataclasses
import datetime as dt
import json
import math
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from ..model import Market, Rung, money, per_mwh
from ..model.components import TOLERANCE_SLACK
from ..timeline import from_utc
from .store import write_atomic

HOUR_CLASSES = ("uncongested", "normal", "peak", "scarcity", "flagged")
RUNGS = ("E0", "E1", "E2", "E3", "E4")
ALL = "all"
STATS = ("median", "mae", "p90", "p99", "max", "bias")
WITHIN = (0.01, 0.05, 0.10, 1.0)
COLUMNS = ("rung", "metric", "hour_class", "error")


def error_stats(err: Iterable[float]) -> dict[str, Any]:
    """n, median, MAE, p90, p99 and max of |error|, the bias (mean signed error), and the share within 0.01, 0.05, 0.10
    and 1 of the market's currency (NaN errors are dropped)."""
    e = np.asarray(list(err) if not isinstance(err, (np.ndarray, pd.Series)) else err, dtype=float)
    e = e[np.isfinite(e)]
    if not len(e):
        return {"n": 0}
    a = np.abs(e)
    out = {"n": int(len(a)), "median": float(np.median(a)), "mae": float(a.mean()),
           "p90": float(np.percentile(a, 90)), "p99": float(np.percentile(a, 99)), "max": float(a.max()),
           "bias": float(e.mean())}
    for t in WITHIN:
        out[f"within_{t:g}"] = float(np.mean(a <= t + 1e-9))
    return out


@dataclass(frozen=True)
class HourClassifier:
    """Assigns an interval's hour class. Precedence: flagged (a day in a flagged window) > scarcity (a penalty-priced
    dual, or the energy price at or above `scarcity_price`) > uncongested (no binding constraint) > peak (the local
    hour ending in `peak_hours`, on `peak_days` weekdays) > normal. `base` is the time base local hours are read in."""

    base: str = "UTC"
    peak_hours: tuple[int, ...] = tuple(range(8, 24))  # hour ending 8 to 23 local (07:00-23:00)
    peak_days: tuple[int, ...] = (0, 1, 2, 3, 4)       # Monday to Friday
    scarcity_price: float | None = None
    flagged: tuple[tuple[dt.date, dt.date], ...] = ()

    def is_flagged(self, day: dt.date) -> bool:
        return any(a <= day <= b for a, b in self.flagged)

    def classify(self, interval_end: dt.datetime, *, binding: int = 0, energy: float | None = None,
                 penalty_priced: bool = False) -> str:
        wall, _ = from_utc(interval_end - dt.timedelta(seconds=1), self.base)
        if self.is_flagged(wall.date()):
            return "flagged"
        if penalty_priced or (self.scarcity_price is not None and energy is not None and math.isfinite(energy)
                              and energy >= self.scarcity_price):
            return "scarcity"
        if binding == 0:
            return "uncongested"
        if wall.weekday() in self.peak_days and (wall.hour + 1) in self.peak_hours:
            return "peak"
        return "normal"

    @classmethod
    def from_config(cls, cfg: Mapping[str, Any] | None) -> "HourClassifier":
        cfg = dict(cfg or {})
        if "flagged" in cfg:
            cfg["flagged"] = tuple((_day(a), _day(b)) for a, b in cfg["flagged"])
        for k in ("peak_hours", "peak_days"):
            if k in cfg:
                cfg[k] = tuple(cfg[k])
        return cls(**cfg)


def _day(v) -> dt.date:
    return v if isinstance(v, dt.date) else dt.date.fromisoformat(str(v))


@dataclass(frozen=True)
class Bar:
    """One pass/fail bar: `stat` of |error| over `classes` at most `le`, with at least `min_n` errors."""

    rung: str
    metric: str
    stat: str
    le: float
    min_n: int = 1
    classes: tuple[str, ...] | None = None  # None: every class but flagged

    def __post_init__(self):
        if self.stat not in STATS and not self.stat.startswith("within_"):
            raise ValueError(f"bar {self.rung}/{self.metric}: unknown statistic {self.stat!r}")


@dataclass(frozen=True)
class BarResult:
    bar: Bar
    value: float | None
    n: int
    ok: bool
    reason: str


def bars_from_ladder(ladder: Iterable[Rung] | Market) -> list[Bar]:
    """The bars of a market's ladder (`Rung.config["bars"]`)."""
    rungs = ladder.ladder if isinstance(ladder, Market) else ladder
    out = []
    for r in rungs:
        for metric, b in dict(r.config.get("bars", {})).items():
            b = dict(b)
            cls = b.get("classes")
            out.append(Bar(r.id, metric, b.get("stat", "median"), float(b["le"]), int(b.get("min_n", 1)),
                           tuple(cls) if cls is not None else None))
    return out


def _metric_match(pattern: str, metric: str) -> bool:
    return metric == pattern or (pattern.endswith("*") and metric.startswith(pattern[:-1]))


@dataclass
class Scoreboard:
    """Statistics per (rung, metric, hour class), plus an "all" row per (rung, metric) over every class but flagged,
    and the bar results."""

    market: str
    table: pd.DataFrame
    bars: list[BarResult] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    currency: str = "USD"  # what the money errors are in (`Market.currency`); labels only

    @property
    def ok(self) -> bool | None:
        """True when every bar passes, False when one fails, None when no bar applies ("not checked")."""
        if not self.bars:
            return None
        return all(b.ok for b in self.bars)

    @property
    def reasons(self) -> list[str]:
        return [b.reason for b in self.bars if not b.ok]

    @property
    def ungated(self) -> list[str]:
        """The scored metrics no bar covers, as "<rung> <metric>": their scores are report-only."""
        t = self.table
        if not len(t) or "rung" not in t:
            return []
        pairs = dict.fromkeys(zip(t.rung, t.metric))
        return [f"{r} {m}" for r, m in pairs
                if not any(b.bar.rung == r and _metric_match(b.bar.metric, m) for b in self.bars)]

    def stat(self, rung: str, metric: str, hour_class: str = ALL, stat: str = "median") -> float | None:
        t = self.table
        if not len(t) or "rung" not in t:
            return None
        x = t[(t.rung == rung) & (t.metric == metric) & (t.hour_class == hour_class)]
        if not len(x) or stat not in x or pd.isna(x.iloc[0][stat]):
            return None
        return float(x.iloc[0][stat])

    def to_json(self) -> dict:
        rows = [{k: (None if isinstance(v, float) and not math.isfinite(v) else v) for k, v in r.items()}
                for r in self.table.to_dict("records")]
        return {"market": self.market, "currency": self.currency, "ok": self.ok, "scores": rows, "notes": list(self.notes),
                "bars": [{**dataclasses.asdict(b.bar), "value": b.value, "n": b.n, "ok": b.ok, "reason": b.reason}
                         for b in self.bars], "ungated": self.ungated}

    def to_markdown(self, title: str | None = None) -> str:
        lines = [f"# {title or f'{self.market} back-cast scoreboard'}", ""]
        if self.bars:
            lines += ["## Bars", "", "| Rung | Metric | Statistic | Value | Bar | n | Result |", "|---|---|---|---|---|---|---|"]
            for b in self.bars:
                v = "—" if b.value is None else f"{b.value:.4f}"
                bar = f"|bias| ≤ {b.bar.le:g}" if b.bar.stat == "bias" else (
                    f"≥ {b.bar.le:g}" if b.bar.stat.startswith("within_") else f"≤ {b.bar.le:g}")
                lines.append(f"| {b.bar.rung} | {b.bar.metric} | {b.bar.stat} | {v} | {bar} | {b.n} | "
                             f"{'pass' if b.ok else 'FAIL: ' + b.reason} |")
            lines.append("")
        else:
            lines += ["Result: **not checked**: no bar applies, so these scores are report-only, never a pass.", ""]
        if self.bars and self.ungated:
            lines += [f"Not gated by any bar (report-only): {', '.join(self.ungated)}.", ""]
        lines += ["## Scores by rung and hour class", "", f"Money errors are in {per_mwh(self.currency)}.", "",
                  f"| Rung | Metric | Hour class | n | Median | MAE | p90 | p99 | Max | Bias | ≤ {money(self.currency, 0.01)} |",
                  "|---|---|---|---|---|---|---|---|---|---|---|"]

        def f(v):
            return "—" if v is None or (isinstance(v, float) and not math.isfinite(v)) else f"{v:.4f}"

        for r in self.table.to_dict("records"):
            lines.append(f"| {r['rung']} | {r['metric']} | {r['hour_class']} | {int(r['n'])} | {f(r.get('median'))} | "
                         f"{f(r.get('mae'))} | {f(r.get('p90'))} | {f(r.get('p99'))} | {f(r.get('max'))} | "
                         f"{f(r.get('bias'))} | {f(r.get('within_0.01'))} |")
        if self.notes:
            lines += ["", "## Notes", ""] + [f"- {n}" for n in self.notes]
        return "\n".join(lines) + "\n"

    def write(self, md: str | Path, js: str | Path, title: str | None = None) -> None:
        """Write both documents atomically."""
        text = self.to_markdown(title)
        data = json.dumps(self.to_json(), indent=1, sort_keys=True, default=str)
        write_atomic(md, lambda t: t.write_text(text))
        write_atomic(js, lambda t: t.write_text(data + "\n"))


def from_rows(rows: pd.DataFrame, rung: str, metrics: Mapping[str, str | tuple[str, str]],
              hour_class: str | Callable[[Mapping], str] = "hour_class") -> pd.DataFrame:
    """Scoreboard rows from stored harness rows (an E2 or E3 re-clear). `metrics` maps a metric to an error column
    or to (model column, published column), scored as model − published; `hour_class` is a column of the rows or a
    function of one row (an `HourModel.hour_class`). Rows where either value is missing are dropped, and so are rows
    whose `solve_status` column (when the rows have one) says the hour did not solve: their prices measure nothing."""
    if rung not in RUNGS:
        raise ValueError(f"from_rows: rung {rung!r} is not one of {RUNGS}")
    if len(rows) and "solve_status" in rows:
        rows = rows[rows["solve_status"].astype(str) == "Optimal"]
    if not len(rows):
        return pd.DataFrame(columns=list(COLUMNS))
    hc = rows[hour_class] if isinstance(hour_class, str) else rows.apply(lambda r: hour_class(r.to_dict()), axis=1)
    parts = []
    for metric, how in metrics.items():
        err = rows[how] if isinstance(how, str) else rows[how[0]] - rows[how[1]]
        parts.append(pd.DataFrame({"rung": rung, "metric": metric, "hour_class": hc.to_numpy(),
                                   "error": pd.to_numeric(err, errors="coerce").to_numpy(dtype=float)}))
    out = pd.concat(parts, ignore_index=True)
    return out[np.isfinite(out.error)].reset_index(drop=True)


def score(frame: pd.DataFrame, market: str, bars: Sequence[Bar] = (), notes: Iterable[str] = (),
          currency: str = "USD") -> Scoreboard:
    """The scoreboard of a long error frame (`COLUMNS`), its money errors labelled in `currency`."""
    missing = [c for c in COLUMNS if c not in frame]
    if missing:
        raise ValueError(f"score: the frame lacks columns {missing}; it needs {list(COLUMNS)}")
    bad = sorted(set(frame.hour_class) - set(HOUR_CLASSES))
    if bad:
        raise ValueError(f"score: unknown hour classes {bad}; use {list(HOUR_CLASSES)}")
    recs = []
    order = {c: i for i, c in enumerate(HOUR_CLASSES)}
    for (rung, metric), g in frame.groupby(["rung", "metric"], sort=True):
        for hc, gg in sorted(g.groupby("hour_class"), key=lambda kv: order[kv[0]]):
            recs.append({"rung": rung, "metric": metric, "hour_class": hc, **error_stats(gg.error.to_numpy())})
        head = g[g.hour_class != "flagged"]
        recs.append({"rung": rung, "metric": metric, "hour_class": ALL, **error_stats(head.error.to_numpy())})
    table = pd.DataFrame(recs) if recs else pd.DataFrame(columns=["rung", "metric", "hour_class", "n"])
    results = []
    for b in bars:
        sel = frame[(frame.rung == b.rung) & frame.metric.map(lambda m: _metric_match(b.metric, m))]
        sel = sel[sel.hour_class.isin(b.classes)] if b.classes is not None else sel[sel.hour_class != "flagged"]
        st = error_stats(sel.error.to_numpy())
        n = st["n"]
        if n < b.min_n:
            results.append(BarResult(b, st.get(b.stat), n, False,
                                     f"{b.rung} {b.metric}: {n} scored errors, fewer than the {b.min_n} the bar needs"))
            continue
        v = st[b.stat]
        if b.stat.startswith("within_"):
            ok, said = v >= b.le - TOLERANCE_SLACK, f"{b.stat} {v:.4f} <"
        elif b.stat == "bias":  # the signed mean: its size is what the bar bounds
            ok, said = abs(v) <= b.le + TOLERANCE_SLACK, f"|bias| {abs(v):.4f} (bias {v:+.4f}) >"
        else:
            ok, said = v <= b.le + TOLERANCE_SLACK, f"{b.stat} {v:.4f} >"
        results.append(BarResult(b, v, n, ok, "" if ok else f"{b.rung} {b.metric}: {said} bar {b.le:g} over {n} errors"))
    return Scoreboard(market, table, results, list(notes), currency)


__all__ = ["ALL", "Bar", "BarResult", "COLUMNS", "HOUR_CLASSES", "HourClassifier", "RUNGS", "Scoreboard",
           "bars_from_ladder", "error_stats", "from_rows", "score"]
