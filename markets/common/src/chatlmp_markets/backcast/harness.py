"""The back-cast harness: re-clear planned hours through a market's hour model, stamp the rows, keep them per day in
the result store, and re-clear only what is missing or stale.

A market plugs in by implementing `HourModel` (docs/interfaces.md "Back-cast harness"). The harness owns everything
generic:
- the **stamp** of a variant's rows for a day: the engine hash (`HourModel.engine_sources`), the variant's options,
  and the day's inputs (`HourModel.inputs_key`); a day whose inputs are missing (None) has no stamp and is skipped;
- the **plan**: {operating day: hour labels}. Hours with a current row are not re-cleared unless `force`, and hours
  the day does not have (`HourModel.hours`: a spring daylight-saving day has 23) are dropped;
- the **work split**: each day's hours are cut into `chunks` tasks run through `map` (the builtin `map` by default,
  or a process pool's `map` or `imap_unordered`: tasks and the model are then pickled);
- the **store**: a day is saved as soon as all its tasks are back, so a long run killed halfway keeps every finished
  day, and the next run picks up where it stopped (`history` is resumable);
- **progress**: `<root>/<variant>.progress.json`, written atomically.

A market package that already keeps back-cast results can wrap its own clearing in an `HourModel` without moving a
file: its engine sources are its engine modules by their relative names, its options are its own options object, and
its inputs are what it stamps today, so the stamps, and with `ResultStore(day_col=..., key=...)` set to its layout the
stored files, are the ones it already writes.
"""
from __future__ import annotations

import datetime as dt
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from functools import cached_property
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

import pandas as pd
from chatlmp.agent import testhooks

from .stamps import source_hash, stamp as make_stamp
from .store import ResultStore

Plan = Mapping[dt.date, Sequence[int]]


class HarnessError(RuntimeError):
    """An hour model that breaks the protocol (rows without their hour, an unknown variant), named in the message."""


@runtime_checkable
class HourModel(Protocol):
    """What a market implements to plug its hour clearing into the harness.

    Attributes:
        market: the market id (the plug-in name).
        variants: {variant name: options}. Options are a dataclass or a mapping; they enter the stamp.
        default_variant: the variant `history` and `day` use by default.

    Optional hooks (looked up with getattr; leave them out when not needed):
        prepare(day) -> None: called once per day in the parent before its tasks run (parse a cold day once,
            instead of each task racing to parse it).
        finalize(day, rows, previous day's current rows or None) -> rows: columns that need the neighbouring day.
        hour_class(row) -> str: the row's hour class for the scoreboard (`scoreboard.HOUR_CLASSES`).
    """

    market: str
    variants: Mapping[str, Any]
    default_variant: str

    def engine_sources(self) -> Mapping[str, str | Path]:
        """{name hashed: file} of everything a stored row depends on: its code and its tables. Any change re-clears
        every stored hour. Derive it (`stamps.module_sources`, `stamps.package_data`) rather than list it by hand."""
        ...

    def days(self) -> Sequence[dt.date]:
        """The operating days with inputs, oldest first."""
        ...

    def hours(self, day: dt.date) -> Sequence[int]:
        """The hour labels the day has (23, 24 or 25 of them), in the market's own numbering."""
        ...

    def inputs_key(self, variant: str, day: dt.date) -> Mapping[str, Any] | None:
        """What the variant reads for the day, as stamp inputs ({"package": id, "flags": content hash, ...}); None
        when the day has no inputs (it is skipped)."""
        ...

    def run_hours(self, variant: str, day: dt.date, hours: Sequence[int]) -> list[dict]:
        """Re-clear and score some hours of one day: one row (a flat dict) per hour, each carrying its hour label
        under the store's key. Runs in a worker when the harness is given a pool."""
        ...


def check_model(model: Any) -> list[str]:
    """What keeps `model` from being an `HourModel`, as messages (empty when it conforms)."""
    out = []
    for name in ("market", "variants", "default_variant"):
        if not hasattr(model, name):
            out.append(f"missing attribute {name!r}")
    for name in ("engine_sources", "days", "hours", "inputs_key", "run_hours"):
        if not callable(getattr(model, name, None)):
            out.append(f"missing method {name}()")
    if out:
        return out
    if not isinstance(model.variants, Mapping) or not model.variants:
        out.append("variants must be a non-empty mapping of name -> options")
    elif model.default_variant not in model.variants:
        out.append(f"default_variant {model.default_variant!r} is not one of {sorted(model.variants)}")
    for name in ("prepare", "finalize", "hour_class"):
        if hasattr(model, name) and not callable(getattr(model, name)):
            out.append(f"{name} must be callable")
    return out


def _task(task: tuple) -> tuple[str, tuple, list[dict]]:
    """Worker: (model, variant, day ISO, hours) -> (day ISO, hours, rows). Module-level so a process pool can pickle
    it; the result names its task, so a pool may return results in any order."""
    model, variant, day_iso, hours = task
    return day_iso, hours, list(model.run_hours(variant, dt.date.fromisoformat(day_iso), list(hours)))


class Harness:
    """Runs one market's hour model against its result store."""

    def __init__(self, model: HourModel, store: ResultStore, *, chunks: int = 4,
                 map: Callable[[Callable, Iterable], Iterable] | None = None):
        problems = check_model(model)
        if problems:
            raise HarnessError(f"{type(model).__name__} is not an HourModel: {'; '.join(problems)}")
        if chunks < 1:
            raise HarnessError("chunks must be >= 1")
        self.model, self.store, self.chunks = model, store, chunks
        self._map = map

    # ---- stamps ----
    @cached_property
    def engine_hash(self) -> str:
        return source_hash(self.model.engine_sources())

    def options(self, variant: str) -> Any:
        try:
            return self.model.variants[variant]
        except KeyError:
            raise HarnessError(f"market {self.model.market!r} has no variant {variant!r}; it has "
                               f"{', '.join(sorted(self.model.variants))}") from None

    def stamp(self, variant: str, day: dt.date) -> str | None:
        """The current stamp of a variant's rows for one day (None when the day has no inputs)."""
        opt = self.options(variant)
        inputs = self.model.inputs_key(variant, day)
        if inputs is None:
            return None
        return make_stamp(self.engine_hash, opt, inputs)

    # ---- reading ----
    def load(self, variant: str | None = None, days: Iterable[dt.date] | None = None,
             current: bool = True) -> pd.DataFrame:
        """Stored rows of a variant; `current` keeps only rows whose stamp is today's."""
        v = variant or self.model.default_variant
        self.options(v)
        return self.store.load(v, days, (lambda d: self.stamp(v, d)) if current else None)

    # ---- running ----
    def todo(self, plan: Plan, variant: str, force: bool = False) -> dict[dt.date, list[int]]:
        """The planned hours that need clearing: no current stored row (every planned hour with `force`), on a day
        with inputs, and an hour the day has."""
        out: dict[dt.date, list[int]] = {}
        key = self.store.key
        for day, hours in sorted(plan.items()):
            s = self.stamp(variant, day)
            if s is None:
                continue
            have = self.store.current(self.store.read(variant, day), s)
            done = set() if force or not len(have) else set(have[key])
            present = set(self.model.hours(day))
            need = [h for h in dict.fromkeys(hours) if h not in done and h in present]
            if need:
                out[day] = need
        return out

    def run(self, plan: Plan, variant: str | None = None, *, force: bool = False, log: Callable[[str], Any] | None = None,
            progress: bool = False) -> pd.DataFrame:
        """Re-clear the planned hours that need it, save each day as it completes, and return the plan's current
        rows."""
        v = variant or self.model.default_variant
        self.options(v)
        todo = self.todo(plan, v, force)
        stamps = {d.isoformat(): self.stamp(v, d) for d in todo}
        prepare = getattr(self.model, "prepare", None)
        if prepare is not None:
            for d in todo:
                prepare(d)
        tasks = [(self.model, v, d.isoformat(), tuple(hours[k::self.chunks]))
                 for d, hours in todo.items() for k in range(min(self.chunks, len(hours)))]
        expected = {d.isoformat(): set(h) for d, h in todo.items()}
        mapper = self._map or map
        t0 = time.time()
        by_day: dict[str, list[dict]] = {}
        n_done = 0
        key, day_col = self.store.key, self.store.day_col
        for day_iso, hours, rows in mapper(_task, tasks):
            got = {r.get(key) for r in rows}
            if got != set(hours):
                raise HarnessError(f"market {self.model.market!r}: run_hours({v!r}, {day_iso}, {list(hours)}) returned "
                                   f"rows for hours {sorted(got, key=str)}; it must return one row per hour asked, "
                                   f"each with its hour under {key!r}")
            for r in rows:
                r.setdefault(day_col, day_iso)
                r.setdefault("variant", v)
                r[self.store.stamp_col] = stamps[day_iso]
            by_day.setdefault(day_iso, []).extend(rows)
            n_done += 1
            testhooks.at("markets.backcast.chunk")
            if {r[key] for r in by_day[day_iso]} == expected[day_iso]:
                self._save(v, dt.date.fromisoformat(day_iso), pd.DataFrame(by_day.pop(day_iso)))
                testhooks.at("markets.backcast.day-saved")
            if progress:
                el = time.time() - t0
                self.store.write_progress(v, {"market": self.model.market, "variant": v, "tasks_done": n_done,
                                              "tasks": len(tasks), "elapsed_s": round(el),
                                              "eta_s": round(el / n_done * (len(tasks) - n_done))})
            if log is not None and n_done % 20 == 0:
                log(f"  {v}: {n_done}/{len(tasks)} tasks, {time.time() - t0:.0f} s")
        for day_iso, rows in by_day.items():  # never reached when every task returns its hours
            self._save(v, dt.date.fromisoformat(day_iso), pd.DataFrame(rows))
        return self.load(v, list(plan))

    def _save(self, variant: str, day: dt.date, rows: pd.DataFrame) -> None:
        fin = getattr(self.model, "finalize", None)
        if fin is None:
            self.store.save(variant, day, rows)
            return

        def finalize(d: dt.date, df: pd.DataFrame, prev: pd.DataFrame | None) -> pd.DataFrame:
            if prev is not None:
                prev = self.store.current(prev, self.stamp(variant, d - dt.timedelta(days=1)))
            return fin(d, df, prev if prev is not None and len(prev) else None)

        self.store.save(variant, day, rows, finalize)

    def history(self, variant: str | None = None, *, force: bool = False,
                log: Callable[[str], Any] | None = None) -> pd.DataFrame:
        """Every hour of every day with inputs (the background job; resumable, with progress)."""
        days = self.model.days()
        if log is not None:
            log(f"history {self.model.market}/{variant or self.model.default_variant}: {len(days)} days")
        return self.run({d: list(self.model.hours(d)) for d in days}, variant, force=force, log=log, progress=True)

    def day(self, day: dt.date, variant: str | None = None) -> pd.DataFrame:
        """One operating day, every hour (computed on first request, then read back)."""
        return self.run({day: list(self.model.hours(day))}, variant)


__all__ = ["Harness", "HarnessError", "HourModel", "Plan", "check_model"]
