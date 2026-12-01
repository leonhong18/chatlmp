"""The constraint library: every constraint a market has published as binding, with its limit history, its
shadow-price mass and its latest inferred shift factors.

- `observe(rows)` takes a binding-constraint table (interval, constraint, shadow price, limit; optionally the
  monitored element and the contingency) and folds it in: first and last seen, bindings, Σ|μ| (the shadow-price
  mass), and the limit history as dated changes (a new entry only when the limit changes). Feed it in time order: a
  row older than a later recorded change is entered as a change at its own time when it differs from the limit then
  in force, and that change holds until the next recorded one. An interval counts once per constraint, also when it
  is observed again in a later call or after a save and load (each entry keeps the intervals it counted; a library
  saved before that was kept has none, so its earlier intervals would count again).
- `limit_at(key, t)` is the limit in force at an instant (the last change at or before it).
- `coverage(mapped)` is the E1 coverage metric: the share of shadow-price mass (and of constraints) that a registry or
  network mapping covers.
- `set_sf` records inferred shift factors with their date and method; `candidates(flows, t)` lists library rows a
  what-if should add because their flow exceeds the limit in force (as an operator's security-monitoring loop adds the
  constraints a solve overloads).
- `save`/`load` keep it as JSON, written atomically, so a crash never leaves a torn library.
"""
from __future__ import annotations

import datetime as dt
import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from .._atomic import write_json

VERSION = 1


def _utc(t: Any) -> dt.datetime:
    if isinstance(t, str):
        t = dt.datetime.fromisoformat(t)
    if isinstance(t, pd.Timestamp):
        t = t.to_pydatetime()
    if not isinstance(t, dt.datetime) or t.tzinfo is None or t.utcoffset() != dt.timedelta(0):
        raise ValueError(f"constraint library: times are timezone-aware UTC interval ends, not {t!r}")
    return t


@dataclass
class Entry:
    key: str
    monitored: str = ""
    contingency: str = ""
    first_seen: dt.datetime | None = None
    last_seen: dt.datetime | None = None
    bindings: int = 0
    mass: float = 0.0
    limits: list[tuple[dt.datetime, float]] = field(default_factory=list)  # (since, limit), in time order
    sf: dict[str, float] = field(default_factory=dict)
    sf_as_of: str | None = None
    sf_method: str | None = None
    observed: set[dt.datetime] = field(default_factory=set)  # the intervals counted in `bindings` and `mass`

    def limit_at(self, t: dt.datetime) -> float | None:
        t = _utc(t)
        cur = None
        for since, lim in self.limits:
            if since <= t:
                cur = lim
            else:
                break
        return cur

    def to_json(self) -> dict:
        return {"key": self.key, "monitored": self.monitored, "contingency": self.contingency,
                "first_seen": self.first_seen.isoformat() if self.first_seen else None,
                "last_seen": self.last_seen.isoformat() if self.last_seen else None,
                "bindings": self.bindings, "mass": self.mass,
                "limits": [[s.isoformat(), v] for s, v in self.limits],
                "sf": self.sf, "sf_as_of": self.sf_as_of, "sf_method": self.sf_method,
                "observed": [t.isoformat() for t in sorted(self.observed)]}

    @classmethod
    def from_json(cls, d: Mapping) -> "Entry":
        return cls(d["key"], d.get("monitored", ""), d.get("contingency", ""),
                   _utc(d["first_seen"]) if d.get("first_seen") else None,
                   _utc(d["last_seen"]) if d.get("last_seen") else None,
                   int(d.get("bindings", 0)), float(d.get("mass", 0.0)),
                   [(_utc(s), float(v)) for s, v in d.get("limits", [])],
                   {str(k): float(v) for k, v in d.get("sf", {}).items()}, d.get("sf_as_of"), d.get("sf_method"),
                   {_utc(t) for t in d.get("observed", [])})


class ConstraintLibrary:
    """One market's constraint library."""

    def __init__(self, market: str, entries: Iterable[Entry] = ()):
        self.market = market
        self.entries: dict[str, Entry] = {e.key: e for e in entries}

    def __len__(self) -> int:
        return len(self.entries)

    def __contains__(self, key: str) -> bool:
        return key in self.entries

    def __getitem__(self, key: str) -> Entry:
        return self.entries[key]

    def observe(self, rows: pd.DataFrame, *, interval: str = "interval_end", key: str = "constraint",
                shadow: str = "shadow_price", limit: str | None = "limit", monitored: str | None = None,
                contingency: str | None = None) -> None:
        """Fold a binding-constraint table into the library (any order; repeated rows count once per interval, within
        a call and across calls: an interval a constraint was already counted in, by this library or the one it was
        loaded from, adds no binding and no mass; the first row of an interval is the one counted)."""
        if not len(rows):
            return
        df = rows.drop_duplicates([interval, key]).sort_values(interval)
        for r in df.itertuples(index=False):
            d = r._asdict()
            k = str(d[key])
            t = _utc(d[interval])
            e = self.entries.get(k)
            if e is None:
                e = self.entries[k] = Entry(k, str(d.get(monitored, "") or "") if monitored else "",
                                            str(d.get(contingency, "") or "") if contingency else "")
            mu = float(d[shadow])
            if t not in e.observed:
                e.observed.add(t)
                e.bindings += 1
                e.mass += abs(mu) if np.isfinite(mu) else 0.0
            e.first_seen = t if e.first_seen is None or t < e.first_seen else e.first_seen
            e.last_seen = t if e.last_seen is None or t > e.last_seen else e.last_seen
            if limit and limit in d and d[limit] is not None and np.isfinite(float(d[limit])):
                self._limit(e, t, float(d[limit]))

    @staticmethod
    def _limit(e: Entry, t: dt.datetime, lim: float) -> None:
        i = 0
        while i < len(e.limits) and e.limits[i][0] <= t:
            i += 1
        before = e.limits[i - 1][1] if i else None
        if i and e.limits[i - 1][0] == t:
            e.limits[i - 1] = (t, lim)
        elif before is None or before != lim:
            e.limits.insert(i, (t, lim))

    def limit_at(self, key: str, t: dt.datetime) -> float | None:
        e = self.entries.get(key)
        return None if e is None else e.limit_at(t)

    def history(self, key: str) -> list[tuple[dt.datetime, float]]:
        return list(self.entries[key].limits)

    def set_sf(self, key: str, sf: Mapping[str, float], as_of: dt.date | str, method: str) -> None:
        e = self.entries.get(key) or self.entries.setdefault(key, Entry(key))
        e.sf = {str(k): float(v) for k, v in sf.items()}
        e.sf_as_of = as_of.isoformat() if isinstance(as_of, dt.date) else str(as_of)
        e.sf_method = method

    def coverage(self, mapped: Iterable[str]) -> dict[str, float | int]:
        """The share of constraints and of shadow-price mass that `mapped` (registry or network keys) covers."""
        m = set(mapped)
        total = sum(e.mass for e in self.entries.values())
        got = sum(e.mass for k, e in self.entries.items() if k in m)
        n = len(self.entries)
        hit = sum(1 for k in self.entries if k in m)
        return {"constraints": n, "mapped": hit, "count_share": hit / n if n else float("nan"),
                "mass": total, "mass_share": got / total if total > 0 else float("nan")}

    def candidates(self, flows: Mapping[str, float], t: dt.datetime) -> list[str]:
        """Library rows whose flow exceeds the limit in force at `t` (the rows a what-if adds)."""
        out = []
        for k, f in flows.items():
            lim = self.limit_at(k, t)
            if lim is not None and np.isfinite(f) and f > lim:
                out.append(k)
        return sorted(out)

    def table(self) -> pd.DataFrame:
        rows = [{"constraint": e.key, "monitored": e.monitored, "contingency": e.contingency,
                 "first_seen": e.first_seen, "last_seen": e.last_seen, "bindings": e.bindings, "mass": e.mass,
                 "limit_changes": len(e.limits), "limit_now": e.limits[-1][1] if e.limits else None,
                 "sf_method": e.sf_method} for e in self.entries.values()]
        return pd.DataFrame(rows).sort_values("mass", ascending=False, ignore_index=True) if rows else pd.DataFrame()

    def to_json(self) -> dict:
        return {"version": VERSION, "market": self.market,
                "constraints": [self.entries[k].to_json() for k in sorted(self.entries)]}

    @classmethod
    def from_json(cls, d: Mapping) -> "ConstraintLibrary":
        if d.get("version") != VERSION:
            raise ValueError(f"constraint library version {d.get('version')!r}; this code reads {VERSION}")
        return cls(d["market"], (Entry.from_json(e) for e in d.get("constraints", [])))

    def save(self, path: str | Path) -> None:
        write_json(path, self.to_json())

    @classmethod
    def load(cls, path: str | Path, market: str | None = None) -> "ConstraintLibrary":
        p = Path(path)
        if not p.exists():
            if market is None:
                raise FileNotFoundError(p)
            return cls(market)
        lib = cls.from_json(json.loads(p.read_text()))
        if market is not None and lib.market != market:
            raise ValueError(f"{p} is the library of market {lib.market!r}, not {market!r}")
        return lib


__all__ = ["ConstraintLibrary", "Entry"]
