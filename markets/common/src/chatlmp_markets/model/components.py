"""The price-component schema and the E0 identity check.

A published price is a sum of components, each published under a source-specific column name and with a
source-specific sign. NYISO posts its congestion column as the negative of what it adds to the price, so for NYISO
`LBMP = energy + loss - posted congestion`; MISO adds MEC + MLC + MCC as posted. A `Component` records, per price
product (a "source": the key of the published file family the prices come from, such as "da_lmp" or "rt_lmp_5min"),
the column that carries it and the sign it enters with:

    Component("congestion", source_names={"da_lbmp": "Marginal Cost Congestion ($/MWHr)"}, sign={"da_lbmp": -1})

`PriceSchema` binds one source's components to the column of the published total and to the rounding the source
publishes at; `PriceSchema.check` is rung E0's first test: the components sum to the price, row by row, within the
stated rounding.

**Derived columns (v2).** Some sources do not publish every component. `Component.derived` says, per source, how
the column is made, and `derive_columns` adds it to a frame, so every adapter derives it the same way:
- `"remainder"`: the total minus the other components (MISO's MEC = LMP − MLC − MCC);
- `"row:<location id>"`: the published total of another row in the same interval (NYISO's energy is the LBMP of the
  reference row `NYISO_LBMP_REFERENCE`; IESO's reference price is the LMP of the reference location).
A remainder makes the identity true by construction; E0's test for it is that the energy is one value per
area-interval.
"""
from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from ._frozen import FrozenMap, ModelError, finish

# Canonical component ids. A market may add its own (an id is any non-empty string), but these four mean the same in
# every market: the area's reference energy price, the marginal-loss component, the congestion component, and
# CAISO's greenhouse-gas component.
ENERGY, LOSS, CONGESTION, GHG = "energy", "loss", "congestion", "ghg"
STANDARD = (ENERGY, LOSS, CONGESTION, GHG)


DERIVATIONS = ("remainder", "row:<location id>")
TOLERANCE_SLACK = 1e-9  # a residual of exactly the tolerance passes: 27.12 - 27.11 is 0.010000000000001563 in binary


def _derivation_ok(text: Any) -> bool:
    if not isinstance(text, str):
        return False
    if text == "remainder":
        return True
    return text.startswith("row:") and bool(text[4:].strip()) and text[4:] == text[4:].strip()


@dataclass(frozen=True)
class Component:
    """One price component: its column name and sign (+1 or -1) in each source that publishes it. v2: `derived`
    {source: derivation} for a column the source does not publish (module docstring)."""

    id: str
    source_names: Mapping[str, str]
    sign: Mapping[str, int]
    derived: Mapping[str, str] = field(default_factory=FrozenMap)

    def __post_init__(self):
        finish(self)
        for s, d in self.derived.items():
            if s not in self.source_names:
                raise ModelError(f"Component {self.id!r}: derived names source {s!r}, which has no column")
            if not _derivation_ok(d):
                raise ModelError(f"Component {self.id!r}: derivation {d!r} for source {s!r}; must be one of "
                                 f"{', '.join(DERIVATIONS)}")
        if not self.source_names:
            raise ModelError(f"Component {self.id!r}: names no source")
        if set(self.source_names) != set(self.sign):
            raise ModelError(f"Component {self.id!r}: sources with a name {sorted(self.source_names)} and sources "
                             f"with a sign {sorted(self.sign)} differ; give both for every source")
        for s, v in self.sign.items():
            if type(v) is not int or v not in (1, -1):
                raise ModelError(f"Component {self.id!r}: sign for source {s!r} is {v!r}; must be 1 or -1")
        for s, n in self.source_names.items():
            if not isinstance(n, str) or not n:
                raise ModelError(f"Component {self.id!r}: column name for source {s!r} is {n!r}")

    def column(self, source: str) -> str:
        return self.source_names[source]

    def sign_in(self, source: str) -> int:
        return self.sign[source]

    def derivation(self, source: str) -> str | None:
        """How the column is made in `source`, or None when the source publishes it."""
        return self.derived.get(source)


@dataclass(frozen=True)
class IdentityReport:
    """The E0 identity over a set of rows: how many rows, how many break it beyond the tolerance, the largest
    absolute residual (price minus the signed sum of components), and the worst rows (index, residual), worst first."""

    source: str
    rows: int
    failures: int
    max_abs: float
    tolerance: float
    worst: tuple[tuple[int, float], ...] = ()
    skipped: int = 0  # rows with a missing or non-numeric value in any column, not scored

    @property
    def ok(self) -> bool:
        return self.failures == 0 and self.rows > 0


@dataclass(frozen=True)
class PriceSchema:
    """One source's price identity: `price` (the published total's column) = sum over `components` of sign × the
    component's column, within `tolerance`. Unset, the tolerance is half a rounding step for each published value in
    the sum (the total and every component), plus 1e-9: the most that rounding each one to `rounding` can explain."""

    source: str
    price: str
    components: tuple[Component, ...]
    rounding: float = 0.01
    tolerance: float | None = None
    worst_kept: int = field(default=20, compare=False)

    def __post_init__(self):
        finish(self)
        if not self.components:
            raise ModelError(f"PriceSchema {self.source!r}: no components")
        ids = [c.id for c in self.components]
        if len(set(ids)) != len(ids):
            raise ModelError(f"PriceSchema {self.source!r}: a component appears twice ({ids})")
        for c in self.components:
            if self.source not in c.source_names:
                raise ModelError(f"PriceSchema {self.source!r}: component {c.id!r} has no column in this source")
        cols = [self.price, *(c.column(self.source) for c in self.components)]
        if len(set(cols)) != len(cols):
            raise ModelError(f"PriceSchema {self.source!r}: two terms read one column ({cols})")
        if not (self.rounding > 0 and math.isfinite(self.rounding)):
            raise ModelError(f"PriceSchema {self.source!r}: rounding must be a positive number")
        if self.tolerance is not None and not self.tolerance >= 0:
            raise ModelError(f"PriceSchema {self.source!r}: tolerance must be >= 0")

    @property
    def columns(self) -> tuple[str, ...]:
        """The columns the identity reads: the total first, then each component's."""
        return (self.price, *(c.column(self.source) for c in self.components))

    @property
    def tol(self) -> float:
        if self.tolerance is not None:
            return self.tolerance
        return (len(self.components) + 1) * self.rounding / 2 + 1e-9

    def residual(self, row: Mapping[str, Any]) -> float:
        """The published total minus the signed sum of the components, for one row (a mapping of column -> value)."""
        total = float(row[self.price])
        return total - sum(c.sign_in(self.source) * float(row[c.column(self.source)]) for c in self.components)

    def check(self, rows: Iterable[Mapping[str, Any]]) -> IdentityReport:
        """The identity over row mappings (csv.DictReader rows, records of a frame)."""
        res: list[float] = []
        skipped = 0
        for row in rows:
            try:
                r = self.residual(row)
            except (KeyError, TypeError, ValueError):
                skipped += 1
                res.append(math.nan)
                continue
            if not math.isfinite(r):
                skipped += 1
            res.append(r)
        return self._report(res, skipped)

    def check_columns(self, columns: Mapping[str, Sequence[float]]) -> IdentityReport:
        """The identity over whole columns (a DataFrame, or a mapping of column -> array); NaN rows are skipped."""
        import numpy as np

        total = np.asarray(columns[self.price], dtype=float)
        acc = np.zeros_like(total)
        for c in self.components:
            acc = acc + c.sign_in(self.source) * np.asarray(columns[c.column(self.source)], dtype=float)
        r = total - acc
        return self._report(r.tolist(), int(np.count_nonzero(~np.isfinite(r))))

    def _report(self, res: list[float], skipped: int) -> IdentityReport:
        tol = self.tol
        scored = [(i, r) for i, r in enumerate(res) if math.isfinite(r)]
        bad = sorted(((i, r) for i, r in scored if abs(r) > tol + TOLERANCE_SLACK), key=lambda x: -abs(x[1]))
        return IdentityReport(source=self.source, rows=len(scored), failures=len(bad),
                              max_abs=max((abs(r) for _, r in scored), default=0.0), tolerance=tol,
                              worst=tuple(bad[: self.worst_kept]), skipped=skipped)


def schema(components: Iterable[Component], source: str, price: str, rounding: float = 0.01,
           tolerance: float | None = None) -> PriceSchema:
    """The `PriceSchema` of `source` from a market's components: every component that names a column in `source`, in
    the market's order. `components` is a `Market.components` (or any iterable of `Component`)."""
    mine = tuple(c for c in components if source in c.source_names)
    return PriceSchema(source=source, price=price, components=mine, rounding=rounding, tolerance=tolerance)


def derive_columns(components: Iterable[Component], source: str, price: str, frame, *, location: str = "location",
                   interval: str = "interval_end"):
    """A copy of `frame` (a pandas DataFrame of one source's rows, in its own column names) with every derived
    column of `source` added (module docstring). A `row:` derivation reads the total (`price`) of that location in
    the same interval; an interval without that row gets NaN, which the E0 checks skip. A remainder is derived after
    the `row:` columns."""
    import numpy as np

    mine = [c for c in components if source in c.source_names]
    derived = [c for c in mine if c.derivation(source) is not None]
    rem = [c for c in derived if c.derivation(source) == "remainder"]
    if len(rem) > 1:
        raise ModelError(f"source {source!r}: {[c.id for c in rem]} are all derived as the remainder; at most one")
    out = frame.copy()
    for c in derived:
        d = c.derivation(source)
        if d == "remainder":
            continue
        loc = d[len("row:"):]
        ref = out.loc[out[location] == loc, [interval, price]]
        if ref[interval].duplicated().any():
            raise ModelError(f"source {source!r}: location {loc!r} has two rows in one interval")
        by = dict(zip(ref[interval], ref[price].astype(float)))
        out[c.column(source)] = c.sign_in(source) * out[interval].map(by).astype(float)
    for c in rem:
        acc = np.zeros(len(out))
        for o in mine:
            if o is not c:
                acc = acc + o.sign_in(source) * out[o.column(source)].astype(float).to_numpy()
        out[c.column(source)] = c.sign_in(source) * (out[price].astype(float).to_numpy() - acc)
    return out


def sources(components: Iterable[Component]) -> tuple[str, ...]:
    """Every source any of `components` names, in first-seen order."""
    return tuple(dict.fromkeys(s for c in components for s in c.source_names))


__all__ = ["Component", "PriceSchema", "IdentityReport", "schema", "sources", "STANDARD", "ENERGY", "LOSS",
           "CONGESTION", "GHG", "FrozenMap", "DERIVATIONS", "derive_columns"]
