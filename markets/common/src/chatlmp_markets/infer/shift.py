"""Shift factors from published prices: the single-constraint read-off, the regression on published
components, and the minimum-norm projection. All three use the canonical congestion `c_i = −Σ_k SF_ik μ_k`
(panel.py).

- **Read-off**: in an interval where exactly one constraint k binds, SF_ik = −c_i / μ_k, exactly up to
  rounding. Every such interval gives an estimate; their spread says whether one shift factor explains them.
- **Regression**: per location, least squares of c_i(t) on −μ(t) over the training
  intervals. With `offset`, an interval-wide term c_t shared by every location is removed first, by differencing
  against an `anchor` location whose shift factors are taken as zero (the drift a distributed reference leaves, as
  in ERCOT):
  shift factors are then relative to the anchor, which is all the prices identify. A location with values missing (or
  left out, as clipped) is fitted on its own intervals only, which may not pin a constraint the whole matrix pins (one
  that never binds where the location has a value): that factor is NaN, never the minimum-norm 0, and
  `Fit.unidentified_at` names it.
- **Projection** (for a market whose days bind more constraints than they have intervals): from a prior SF⁰ (a
  network model, an earlier regression), the minimum-norm change that reproduces every published congestion value exactly:
  `SF_b = SF_b⁰ + M⁺ (y_b − M SF_b⁰)`, y_b = −c_b. Directions the intervals do not pin keep the prior. With M of full
  row rank (T ≤ K and independent rows) the reproduction is exact; otherwise it is the least-squares best.
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
import pandas as pd

from .identify import Identifiability, diagnose


# ---- read-off ---------------------------------------------------------------------------------------------------
def readoff(Y: np.ndarray, M: np.ndarray, keys: Sequence[str], locations: Sequence[str], *, min_mu: float = 1.0,
            rounding: float = 0.01) -> pd.DataFrame:
    """Single-constraint read-off. Y: T × N canonical congestion; M: T × K shadow prices. One row per (constraint,
    location) read in at least one single-binding interval with μ ≥ `min_mu`: `sf` (median estimate), `n`, `spread`
    (max − min), `bound` (the spread rounding alone explains: rounding / min μ) and `consistent` (spread ≤ bound)."""
    Y = np.asarray(Y, dtype=float)
    M = np.nan_to_num(np.asarray(M, dtype=float))
    single = (np.abs(M) > 0).sum(axis=1) == 1
    out = []
    for j, k in enumerate(keys):
        rows = np.flatnonzero(single & (M[:, j] >= min_mu))
        if not len(rows):
            continue
        mu = M[rows, j]
        est = -Y[rows] / mu[:, None]  # (n, N)
        for i, loc in enumerate(locations):
            e = est[:, i]
            ok = np.isfinite(e)
            if not ok.any():
                continue
            e = e[ok]
            bound = rounding / float(mu[ok].min())
            spread = float(e.max() - e.min())
            out.append({"constraint": k, "location": loc, "sf": float(np.median(e)), "n": int(len(e)),
                        "spread": spread, "bound": bound, "consistent": bool(spread <= bound + 1e-12)})
    return pd.DataFrame(out, columns=["constraint", "location", "sf", "n", "spread", "bound", "consistent"])


# ---- regression -------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Fit:
    """Shift factors fitted on the training intervals and their residuals.

    `sf` is N × K; `offset` (T,) the interval term (zero without `offset`); `residual` is T × N, published minus
    fitted congestion, NaN where a value is missing or its prediction is unknown; `train` marks the intervals fitted
    on (the rest are held out). `identifiability` is the whole training matrix's; `unidentified_at` names each
    (location, constraint) whose factor that location's own training intervals do not pin beyond it (the constraint
    never binds, or binds only in step with others, where the location has a value): its `sf` is NaN."""

    keys: tuple[str, ...]
    locations: tuple[str, ...]
    sf: np.ndarray
    offset: np.ndarray
    residual: np.ndarray
    train: np.ndarray
    identifiability: Identifiability
    anchor: str | None = None
    unidentified_at: tuple[tuple[str, str], ...] = ()

    def predict(self, M: np.ndarray, offset: np.ndarray | None = None) -> np.ndarray:
        """Canonical congestion for shadow prices M (T × K): −M SFᵀ (+ the interval offset). A factor that is not
        identified (NaN) adds nothing where its constraint does not bind, and makes the prediction NaN where it does."""
        c = _congestion(np.nan_to_num(np.asarray(M, dtype=float)), self.sf)
        return c if offset is None else c + np.asarray(offset)[:, None]

    @property
    def heldout(self) -> np.ndarray:
        """The held-out residuals, flattened, NaN dropped."""
        r = self.residual[~self.train]
        return r[np.isfinite(r)]

    @property
    def insample(self) -> np.ndarray:
        r = self.residual[self.train]
        return r[np.isfinite(r)]

    def table(self) -> pd.DataFrame:
        """One row per (location, constraint) shift factor."""
        rows = [{"location": loc, "constraint": k, "sf": float(self.sf[i, j])}
                for i, loc in enumerate(self.locations) for j, k in enumerate(self.keys)]
        return pd.DataFrame(rows, columns=["location", "constraint", "sf"])


def _congestion(M: np.ndarray, sf: np.ndarray) -> np.ndarray:
    """−M SFᵀ (T × N) for finite shadow prices M, with NaN where a binding constraint's factor is NaN (not identified)
    and a NaN factor of a constraint that does not bind contributing nothing."""
    known = np.isfinite(sf)
    c = -(M @ np.where(known, sf, 0.0).T)
    if not known.all():
        c[((M != 0).astype(float) @ (~known).astype(float).T) > 0] = np.nan
    return c


def holdout_mask(T: int, every: int = 4, phase: int = 3) -> np.ndarray:
    """(T,) True for training intervals: every `every`-th interval (from `phase`) is held out. Deterministic, and
    spread over the sample, so a held-out interval is never far from a training one."""
    m = np.ones(T, dtype=bool)
    if every and every > 1:
        m[phase::every] = False
    return m


def regress(Y: np.ndarray, M: np.ndarray, keys: Sequence[str], locations: Sequence[str], *,
            train: np.ndarray | None = None, offset: bool = False, anchor: str | None = None,
            exclude: np.ndarray | None = None) -> Fit:
    """Least-squares shift factors per location. Y: T × N canonical congestion; M: T × K shadow prices. `exclude`
    (T × N, True = not a congestion observation, such as an IESO clipped price) drops values from the fit and the
    residuals. With `offset`, `anchor` (a location) is required. Each location is fitted on its own training
    intervals (those where it has a value), and diagnosed on them: a factor they leave unpinned, beyond the
    constraints the whole training matrix leaves unpinned (`identifiability.unidentified`), is NaN and named in
    `Fit.unidentified_at`."""
    Y = np.array(Y, dtype=float)
    M = np.nan_to_num(np.asarray(M, dtype=float))
    T, N = Y.shape
    K = M.shape[1]
    keys, locations = tuple(keys), tuple(locations)
    if exclude is not None:
        Y[np.asarray(exclude, dtype=bool)] = np.nan
    tr = holdout_mask(T) if train is None else np.asarray(train, dtype=bool)
    if tr.shape != (T,):
        raise ValueError("regress: train must be a (T,) mask")
    c = np.zeros(T)
    a = None
    if offset:
        if anchor is None:
            raise ValueError("regress: offset=True needs an anchor location")
        a = locations.index(anchor)
        c = Y[:, a].copy()
        Y = Y - c[:, None]
    ident = diagnose(M[tr], keys)
    everywhere = set(ident.unidentified)
    own: dict[bytes, set[str]] = {tr.tobytes(): everywhere}  # one diagnosis per pattern of rows a location is fitted on
    unpinned: list[tuple[str, str]] = []
    sf = np.zeros((N, K))
    X = -M
    for i in range(N):
        if (a is not None and i == a) or K == 0:
            continue
        rows = tr & np.isfinite(Y[:, i])
        if offset:
            rows &= np.isfinite(c)
        sig = rows.tobytes()
        if sig not in own:
            own[sig] = set(diagnose(M[rows], keys).unidentified if rows.any() else keys)
        if rows.any():
            sol, *_ = np.linalg.lstsq(X[rows], Y[rows, i], rcond=None)
            sf[i] = sol
        for j, k in enumerate(keys):  # the minimum-norm value of a direction its rows leave free is no estimate
            if k in own[sig] and k not in everywhere:
                sf[i, j] = np.nan
                unpinned.append((locations[i], k))
    resid = Y - _congestion(M, sf)
    if offset:
        resid[~np.isfinite(c)] = np.nan
        resid[:, a] = np.where(np.isfinite(Y[:, a]), 0.0, np.nan)
    return Fit(keys, locations, sf, c, resid, tr, ident, anchor, tuple(unpinned))


# ---- projection -------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Projection:
    """`pinned` is the rank of the whole shadow-price matrix. A location with values missing is projected on its own
    intervals only, so it can leave a direction the whole matrix pins at its prior: `left_at_prior` names each such
    (location, constraint), beyond the directions no interval pins at all (`identifiability.unidentified`)."""

    keys: tuple[str, ...]
    locations: tuple[str, ...]
    sf: np.ndarray        # N × K after the projection
    delta: np.ndarray     # N × K change from the prior
    residual: np.ndarray  # T × N published minus reproduced congestion (zero when the projection is exact)
    pinned: int           # directions the intervals pin (the rank of M)
    identifiability: Identifiability
    left_at_prior: tuple[tuple[str, str], ...] = ()

    @property
    def exact(self) -> bool:
        r = self.residual[np.isfinite(self.residual)]
        return bool(len(r) == 0 or np.abs(r).max() < 1e-6)


def project(prior: np.ndarray, Y: np.ndarray, M: np.ndarray, keys: Sequence[str], locations: Sequence[str]) -> Projection:
    """The minimum-norm correction of `prior` (N × K) that reproduces the canonical congestion Y (T × N) under the
    shadow prices M (T × K). A location with a missing value in some interval is projected on its other intervals, and
    the constraints those intervals leave unpinned at that location are named in `left_at_prior`."""
    S0 = np.asarray(prior, dtype=float)
    Y = np.asarray(Y, dtype=float)
    M = np.nan_to_num(np.asarray(M, dtype=float))
    T, N = Y.shape
    K = M.shape[1]
    if S0.shape != (N, K):
        raise ValueError(f"project: prior must be {N} × {K}, not {S0.shape}")
    Z = -Y  # M · SF_b = y_b = −c_b
    S = S0.copy()
    full = np.all(np.isfinite(Z), axis=0)
    if full.any():
        P = np.linalg.pinv(M)
        S[full] = S0[full] + (P @ (Z[:, full] - M @ S0[full].T)).T
    for i in np.flatnonzero(~full):
        rows = np.isfinite(Z[:, i])
        if rows.any():
            S[i] = S0[i] + np.linalg.pinv(M[rows]) @ (Z[rows, i] - M[rows] @ S0[i])
    resid = Y - (-(M @ S.T))
    ident = diagnose(M, keys)
    everywhere = set(ident.unidentified)
    left: list[tuple[str, str]] = []
    own: dict[bytes, tuple[str, ...]] = {}  # one diagnosis per pattern of missing values
    for i in np.flatnonzero(~full):
        rows = np.isfinite(Z[:, i])
        sig = rows.tobytes()
        if sig not in own:
            own[sig] = diagnose(M[rows], keys).unidentified if rows.any() else tuple(keys)
        left.extend((locations[i], k) for k in own[sig] if k not in everywhere)
    return Projection(tuple(keys), tuple(locations), S, S - S0, resid, ident.rank, ident, tuple(left))


__all__ = ["Fit", "Projection", "holdout_mask", "project", "readoff", "regress"]
