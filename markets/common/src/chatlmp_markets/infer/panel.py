"""Panels: published prices and shadow prices as interval × location and interval × constraint matrices.

**Canonical conventions** (every inference in this package uses them; E0's `decompose` produces them):
- the congestion component at location i is `c_i = −Σ_k SF_ik · μ_k`, with μ_k ≥ 0 the shadow price of constraint
  k in its limiting direction and SF_ik the flow on k per MW injected at i (and withdrawn at the reference). This is
  ERCOT's `LMP = λ − Σ SF·SP` and MISO's MCC. NYISO posts its congestion as −c and its constraint cost as −μ: the
  component's sign (E0) and `shadow_sign=-1` here adapt them.
- the loss component is `L_i = −ℓ_i · energy`, with ℓ_i = ∂Losses/∂P_i the marginal loss sensitivity (positive where
  an injection adds losses) and `energy` the location's area energy price. So ℓ = −MLC/MEC (MISO, SPP),
  ℓ = 1 − DF = −loss/λ_R (NYISO), ℓ = −loss/PRef (IESO), ℓ = −MCL/MCE (CAISO).
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
import pandas as pd

INTERVAL, LOCATION, CONSTRAINT, SHADOW = "interval_end", "location", "constraint", "shadow_price"


@dataclass(frozen=True)
class Panel:
    """A T × N matrix of one canonical component (NaN where a location has no value in an interval)."""

    intervals: tuple
    locations: tuple[str, ...]
    values: np.ndarray

    def column(self, location: str) -> np.ndarray:
        return self.values[:, self.locations.index(location)]


@dataclass(frozen=True)
class Shadows:
    """A T × K matrix of canonical shadow prices (μ ≥ 0, zero where a constraint did not bind)."""

    intervals: tuple
    keys: tuple[str, ...]
    values: np.ndarray

    @property
    def binding(self) -> np.ndarray:
        """(T,) the number of constraints binding in each interval."""
        return (np.abs(self.values) > 0).sum(axis=1)


def pivot(canon: pd.DataFrame, value: str, *, interval: str = INTERVAL, location: str = LOCATION,
          intervals: Sequence | None = None, locations: Sequence[str] | None = None) -> Panel:
    """`canon[value]` as an interval × location matrix (sorted intervals and locations unless given)."""
    p = canon.pivot_table(index=interval, columns=location, values=value, aggfunc="first")
    if intervals is not None:
        p = p.reindex(index=list(intervals))
    if locations is not None:
        p = p.reindex(columns=list(locations))
    return Panel(tuple(p.index), tuple(str(c) for c in p.columns), p.to_numpy(dtype=float))


def shadows(constraints: pd.DataFrame, intervals: Sequence, *, interval: str = INTERVAL, key: str = CONSTRAINT,
            value: str = SHADOW, sign: int = 1, keys: Sequence[str] | None = None) -> Shadows:
    """The binding-constraint table (one row per interval and binding constraint) as a T × K matrix over
    `intervals`, μ = sign × the published value. `sign=-1` reads a market that posts −μ (NYISO's constraint cost).
    A table that repeats an interval and constraint (a second run, a file read twice) is refused with a
    `ValueError` naming it: summing the repeats would double that shadow price (`repeated_shadows` finds them)."""
    if sign not in (1, -1):
        raise ValueError("shadows: sign must be 1 or -1")
    rep = repeated_shadows(constraints, interval=interval, key=key)
    if rep:
        raise ValueError(f"shadows: the binding-constraint table repeats {rep[0][1]!r} at {rep[0][0]} "
                         f"({len(rep)} interval-constraint pair(s) repeated); give one row per interval and constraint")
    if len(constraints):
        p = constraints.pivot_table(index=interval, columns=key, values=value, aggfunc="sum")
    else:
        p = pd.DataFrame(index=pd.Index([], name=interval))
    p = p.reindex(index=list(intervals))
    if keys is not None:
        p = p.reindex(columns=list(keys))
    return Shadows(tuple(intervals), tuple(str(c) for c in p.columns), sign * p.fillna(0.0).to_numpy(dtype=float))


def repeated_shadows(constraints: pd.DataFrame, *, interval: str = INTERVAL, key: str = CONSTRAINT) -> list[tuple]:
    """The (interval, constraint) pairs a binding-constraint table holds more than once, in table order."""
    if not len(constraints) or interval not in constraints or key not in constraints:
        return []
    dup = constraints.duplicated(subset=[interval, key], keep="first")
    if not dup.any():
        return []
    pairs = constraints.loc[dup, [interval, key]].drop_duplicates()
    return [(i, str(k)) for i, k in pairs.itertuples(index=False, name=None)]


__all__ = ["CONSTRAINT", "INTERVAL", "LOCATION", "Panel", "SHADOW", "Shadows", "pivot", "repeated_shadows", "shadows"]
