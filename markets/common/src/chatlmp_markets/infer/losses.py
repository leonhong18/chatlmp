"""Loss factors from published components (the `chatlmp_markets.losses` series, read for E1).

With the canonical loss component `L_i = −ℓ_i · energy` (panel.py), each location-interval gives ℓ_i(t) = −L_i/energy.
Where the energy price is near zero the ratio is not identified (a $0.01 rounding on a $0.50 price is a 2% error), so
those values are flagged and left out of the fit. A market whose loss factors follow the flow pattern (all of them)
shows a spread over time; `fit` summarizes each location by its median and scores how well that constant reproduces
the held-out loss components, the E1 loss metric.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from .shift import holdout_mask


def loss_factors(L: np.ndarray, energy: np.ndarray, *, min_energy: float = 1.0) -> tuple[np.ndarray, np.ndarray]:
    """(ℓ, identified): T × N loss sensitivities from canonical loss components L and the locations' energy prices
    (T × N, or T × 1 for one area), and the mask of values identified (|energy| ≥ `min_energy`, both finite)."""
    L = np.asarray(L, dtype=float)
    E = np.broadcast_to(np.asarray(energy, dtype=float), L.shape)
    ok = np.isfinite(L) & np.isfinite(E) & (np.abs(E) >= min_energy)
    ell = np.full(L.shape, np.nan)
    np.divide(-L, E, out=ell, where=ok)
    return ell, ok


@dataclass(frozen=True)
class LossFit:
    locations: tuple[str, ...]
    ell: np.ndarray          # (N,) median loss sensitivity over the training intervals
    spread: np.ndarray       # (N,) interquartile range of ℓ over the training intervals
    n: np.ndarray            # (N,) identified training values
    series: np.ndarray       # T × N ℓ(t), NaN where not identified
    identified: np.ndarray   # T × N
    residual: np.ndarray     # T × N published minus reproduced loss component (−ℓ̄ · energy), NaN where missing
    train: np.ndarray        # (T,)

    @property
    def heldout(self) -> np.ndarray:
        r = self.residual[~self.train]
        return r[np.isfinite(r)]

    @property
    def unidentified(self) -> tuple[str, ...]:
        return tuple(loc for loc, k in zip(self.locations, self.n) if k == 0)

    def table(self) -> pd.DataFrame:
        return pd.DataFrame({"location": self.locations, "ell": self.ell, "iqr": self.spread, "n": self.n})


def fit(L: np.ndarray, energy: np.ndarray, locations, *, train: np.ndarray | None = None,
        min_energy: float = 1.0, exclude: np.ndarray | None = None) -> LossFit:
    """Per-location constant loss sensitivities from the training intervals, and their residuals everywhere.
    `exclude` (T × N) drops values (IESO's re-split prices) from the fit and the residuals."""
    L = np.array(L, dtype=float)
    if exclude is not None:
        L[np.asarray(exclude, dtype=bool)] = np.nan
    T, N = L.shape
    E = np.broadcast_to(np.asarray(energy, dtype=float), L.shape)
    tr = holdout_mask(T) if train is None else np.asarray(train, dtype=bool)
    ell_t, ok = loss_factors(L, E, min_energy=min_energy)
    use = ok & tr[:, None]
    med = np.full(N, np.nan)
    iqr = np.full(N, np.nan)
    n = use.sum(axis=0)
    for i in range(N):
        v = ell_t[use[:, i], i]
        if len(v):
            med[i] = float(np.median(v))
            q1, q3 = np.percentile(v, [25, 75])
            iqr[i] = float(q3 - q1)
    resid = L - (-np.nan_to_num(med)[None, :] * E)
    resid[~np.isfinite(L) | ~np.isfinite(E)] = np.nan
    resid[:, n == 0] = np.nan
    return LossFit(tuple(locations), med, iqr, n, ell_t, ok, resid, tr)


__all__ = ["LossFit", "fit", "loss_factors"]
