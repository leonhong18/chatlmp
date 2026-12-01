"""The dated parameter registry: (market, key) → dated values, each cited, never edited in place.

    table = load(package_dir / "params", market="pjm")      # raises ParamError listing every error
    table.value("reserves.sync.requirement_pct", date(2026, 1, 9))
    table.at_interval("caps.energy_offer", interval_end_utc, EPT)  # the value on that interval's operating day
    table.diff(date(2025, 12, 1), date(2026, 2, 1))          # what changed between two days

Lookup on day d returns the row whose range covers d; where one row ends on the day the next starts, the later row
wins that day (reader.py's boundary rule).
"""
from __future__ import annotations

import bisect
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any, Literal

from ..model import Param
from .reader import Issue, ParamError, Row, check_rows, notices, read

_MISSING = object()


class MissingParam(KeyError):
    """No value for a key on a day: the key is unknown, or it has no row covering the day."""

    def __init__(self, market: str, key: str, day: date | None, known: bool):
        self.market, self.key, self.day, self.known = market, key, day, known
        msg = (f"market {market!r}: parameter {key!r} has no value on {day}" if known
               else f"market {market!r} has no parameter {key!r}")
        super().__init__(msg)

    def __str__(self) -> str:
        return self.args[0]


@dataclass(frozen=True)
class Change:
    """One key's difference between two days: `added` (no value before), `removed` (no value after), `changed`
    (another value or unit), `recited` (same value and unit, a different row: a new citation or confidence)."""

    key: str
    kind: Literal["added", "removed", "changed", "recited"]
    before: Param | None
    after: Param | None


class ParamTable:
    """One market's parameters. Built from `Param`s (or `load`), it refuses a row without a citation, a second row
    for one (key, effective_from) and overlapping ranges of one key (invariant 1), with every error listed.
    `notices`: the notices its files carry (`reader.file_notices`), which go wherever its rows are shown."""

    def __init__(self, market: str, params: Iterable[Param], warnings: Iterable[Issue] = (),
                 notices: Iterable[str] = ()):
        rows = []
        for i, p in enumerate(params):
            if not isinstance(p, Param):
                raise TypeError(f"ParamTable holds Param records, not {p!r}")
            if p.market != market:
                raise ParamError([Issue("error", "<table>", 0, p.key, f"row of market {p.market!r} in the table of "
                                                                     f"market {market!r}")])
            rows.append(Row(p, "<table>", i + 1))
        errors = [i for i in check_rows(rows) if i.level == "error"]
        if errors:
            raise ParamError(errors)
        self.market = market
        self.warnings: tuple[Issue, ...] = tuple(warnings)
        self.notices: tuple[str, ...] = tuple(dict.fromkeys(notices))
        self._hist: dict[str, tuple[Param, ...]] = {}
        by: dict[str, list[Param]] = {}
        for r in rows:
            by.setdefault(r.param.key, []).append(r.param)
        for k, ps in sorted(by.items()):
            self._hist[k] = tuple(sorted(ps, key=lambda p: p.effective_from))
        self._starts = {k: [p.effective_from for p in ps] for k, ps in self._hist.items()}

    # ---- reading -------------------------------------------------------------------------------------------
    def keys(self) -> list[str]:
        return list(self._hist)

    def __contains__(self, key: str) -> bool:
        return key in self._hist

    def __iter__(self) -> Iterator[Param]:
        for ps in self._hist.values():
            yield from ps

    def __len__(self) -> int:
        return sum(len(ps) for ps in self._hist.values())

    def history(self, key: str) -> tuple[Param, ...]:
        """Every row of `key`, oldest first."""
        if key not in self._hist:
            raise MissingParam(self.market, key, None, False)
        return self._hist[key]

    def at(self, key: str, day: date) -> Param:
        """The row of `key` in force on `day`."""
        if isinstance(day, datetime):
            raise TypeError("ParamTable.at takes an operating day (a date); for an interval use at_interval")
        hist = self.history(key)
        i = bisect.bisect_right(self._starts[key], day) - 1
        if i >= 0 and hist[i].covers(day):
            return hist[i]
        raise MissingParam(self.market, key, day, True)

    def value(self, key: str, day: date, default: Any = _MISSING) -> Any:
        """The value of `key` on `day` (`default` when there is none, if given)."""
        try:
            return self.at(key, day).value
        except MissingParam:
            if default is _MISSING:
                raise
            return default

    def at_interval(self, key: str, interval_end: datetime, base) -> Param:
        """The row of `key` in force for the interval ending at `interval_end` (timezone-aware), on the operating day
        that `base` (a timeline TimeBase or its id) assigns it: the local day the interval starts in."""
        from ..timeline import operating_day

        return self.at(key, operating_day(interval_end, base))

    def snapshot(self, day: date, prefix: str = "") -> dict[str, Param]:
        """Every key (under `prefix`) with a value on `day`."""
        out = {}
        for k in self._hist:
            if k.startswith(prefix):
                try:
                    out[k] = self.at(k, day)
                except MissingParam:
                    pass
        return out

    def diff(self, before: date, after: date, prefix: str = "") -> list[Change]:
        """What differs between the values in force on two days, key by key (key order)."""
        a, b = self.snapshot(before, prefix), self.snapshot(after, prefix)
        out = []
        for k in sorted(set(a) | set(b)):
            pa, pb = a.get(k), b.get(k)
            if pa is None:
                out.append(Change(k, "added", None, pb))
            elif pb is None:
                out.append(Change(k, "removed", pa, None))
            elif (pa.value, pa.unit) != (pb.value, pb.unit) or type(pa.value) is not type(pb.value):
                out.append(Change(k, "changed", pa, pb))
            elif pa != pb:
                out.append(Change(k, "recited", pa, pb))
        return out


def load(source: Path | str | Iterable[Path | str], market: str) -> ParamTable:
    """Load a market's parameter CSVs (a directory's `*.csv`, a file, or a list). Raises `ParamError` with every
    error; the warnings are kept on the table (`ParamTable.warnings`), and so are the notices its files' headers carry
    (`ParamTable.notices`)."""
    rows, issues = read(source, market)
    errors = [i for i in issues if i.level == "error"]
    if errors:
        raise ParamError(issues)
    return ParamTable(market, (r.param for r in rows), warnings=[i for i in issues if i.level == "warning"],
                      notices=notices(source))


def validate(source: Path | str | Iterable[Path | str], market: str = "?") -> list[Issue]:
    """Every error and warning of a market's parameter CSVs, without raising."""
    return read(source, market)[1]
