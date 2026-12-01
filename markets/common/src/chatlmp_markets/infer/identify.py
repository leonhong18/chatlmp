"""Identifiability: which shift factors a set of intervals can pin.

Regressing a location's congestion on the shadow prices recovers its shift factors only in the directions the
shadow-price matrix M (intervals × constraints) spans. A constraint that never binds, or that always binds in a fixed
ratio to others, leaves a direction unpinned: any value there fits the published prices equally well. A day-ahead
market whose day binds more constraints K than it has hours T is the extreme case, which is why it needs a prior plus
the minimum-norm projection instead of a regression.
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

NULL_TOL = 1e-6


@dataclass(frozen=True)
class Identifiability:
    intervals: int
    constraints: int
    rank: int
    condition: float  # largest over smallest singular value of M (inf when rank-deficient)
    never_binding: tuple[str, ...]
    unidentified: tuple[str, ...]  # constraints whose shift factors the intervals do not pin
    collinear: tuple[tuple[str, str, float], ...]  # pairs of constraints whose shadow prices correlate beyond 0.999

    @property
    def underdetermined(self) -> bool:
        return self.rank < self.constraints

    @property
    def ok(self) -> bool:
        return not self.unidentified

    def flags(self) -> list[str]:
        out = []
        if self.never_binding:
            out.append(f"{len(self.never_binding)} constraint(s) never bind in these intervals: "
                       f"{', '.join(self.never_binding)}")
        if self.unidentified:
            why = (f"{self.constraints} constraints against {self.intervals} intervals"
                   if self.constraints > self.intervals else "their shadow prices are linearly dependent")
            out.append(f"shift factors of {', '.join(self.unidentified)} are not identified (rank {self.rank} of "
                       f"{self.constraints}: {why}); use a prior and the projection, or more intervals")
        for a, b, r in self.collinear:
            out.append(f"shadow prices of {a} and {b} move together (correlation {r:+.4f})")
        if not self.unidentified and np.isfinite(self.condition) and self.condition > 1e6:
            out.append(f"the shadow-price matrix is ill-conditioned (condition {self.condition:.3g})")
        return out


def diagnose(M: np.ndarray, keys: Sequence[str]) -> Identifiability:
    """The identifiability of shift factors from the shadow-price matrix M (T × K, NaN read as 0)."""
    M = np.nan_to_num(np.asarray(M, dtype=float))
    T, K = M.shape
    keys = tuple(keys)
    if len(keys) != K:
        raise ValueError("diagnose: one key per column of M")
    never = tuple(k for j, k in enumerate(keys) if not np.any(M[:, j] != 0))
    if K == 0:
        return Identifiability(T, 0, 0, 1.0, (), (), ())
    if T == 0:
        return Identifiability(0, K, 0, float("inf"), never, keys, ())
    _, s, vt = np.linalg.svd(M, full_matrices=True)
    scale = s[0] if len(s) and s[0] > 0 else 1.0
    rank = int(np.sum(s > NULL_TOL * scale * max(T, K)))
    null = vt[rank:].T  # K × (K − rank)
    unid = tuple(k for j, k in enumerate(keys) if null.shape[1] and np.linalg.norm(null[j]) > NULL_TOL)
    cond = float(s[0] / s[K - 1]) if rank == K and s[K - 1] > 0 else float("inf")
    col = []
    live = [j for j in range(K) if np.std(M[:, j]) > 0]
    if len(live) > 1:
        C = np.corrcoef(M[:, live], rowvar=False)
        for a in range(len(live)):
            for b in range(a + 1, len(live)):
                if abs(C[a, b]) > 0.999:
                    col.append((keys[live[a]], keys[live[b]], float(C[a, b])))
    return Identifiability(T, K, rank, cond, never, unid, tuple(col))


__all__ = ["Identifiability", "diagnose"]
