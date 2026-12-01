"""As-of rolling-origin backtest and baselines for next-day ERCOT DAM prices.

Vectorised, with the ridge solved in closed form. The information set for operating day T is what is public at the
09:00 issue time on T−1, before the 10:00 DAM close:

  * DAM prices through T−1 (the DAM for T−1 posts in the afternoon of T−2);
  * Henry Hub spot for trade dates at least 8 days before T−1, EIA's weekly posting (`Market.gas`), when you have
    EIA's file; without it the gas column is a constant, which the standardised ridge ignores;
  * ERCOT's day-ahead load forecast for T and T−1 as archived by EIA-930 (vintage time undocumented,
    probably the afternoon before: near as-of, mildly optimistic for a 09:00 issue);
  * the calendar of T.

Methods
  naive_d1  P(T−1, h): the latest known DAM
  naive_w1  P(T−7, h): same day last week (the rMAE reference, as Lago et al. recommend)
  ridge     per series and hour: asinh-standardised LEAR-style ridge on P(T−1, 1..24), P(T−2, h), P(T−7, h),
            the mean and max of T−1, Henry Hub and day-of-week of T; 364-day window, refit every 7 days
  ridge_lf  ridge + the load forecast for T (hour h, daily max and mean) and for T−1 (hour h)

Ridge predictions are clipped to the training range in transformed space and, for prices, to the DAM
offer bounds [−$250, $5,000], which stops sinh blow-ups after extreme lag days.
"""
from __future__ import annotations

import warnings
from dataclasses import dataclass

import numpy as np

METHODS = ("naive_d1", "naive_w1", "ridge", "ridge_lf")
METHOD_TITLES = {"naive_d1": "Yesterday's DAM", "naive_w1": "Same day last week", "ridge": "Ridge (lags, gas, calendar)",
                 "ridge_lf": "Ridge + load forecast"}
N_PRICE = 28  # leading feature columns in $/MWh (transformed with asinh)
WINDOW = 364
REFIT = 7
ALPHA = 1.0
MIN_ROWS_LF = 100
PRICE_BOUNDS = (-250.0, 5000.0)


def tf(y, med, mad):
    return np.arcsinh((y - med) / mad)


def itf(z, med, mad):
    return np.sinh(z) * mad + med


def features(A: np.ndarray, gas: np.ndarray | None, days: np.ndarray, lf: np.ndarray | None = None) -> np.ndarray:
    """Feature tensor F[i, h, :] for target day i and hour h (NaN where the history is too short).

    Columns: P(i−1, 0..23) | P(i−2, h), P(i−7, h), mean P(i−1), max P(i−1) | gas(i) | dow(i) one-hot (7)
             [| LF(i, h), max LF(i), mean LF(i), LF(i−1, h)]
    Without gas (None) its column is 0: constant, so it carries no weight.
    """
    n = A.shape[0]
    if gas is None:
        gas = np.zeros(n)

    def lag(x, k):
        out = np.full_like(x, np.nan)
        out[k:] = x[:-k]
        return out

    L1, L2, L7 = lag(A, 1), lag(A, 2), lag(A, 7)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        m1 = np.nanmean(np.where(np.isfinite(L1).all(1, keepdims=True), L1, np.nan), 1)
        x1 = np.nanmax(np.where(np.isfinite(L1).all(1, keepdims=True), L1, np.nan), 1)
    dow = np.eye(7)[((days.astype("datetime64[D]").astype(np.int64) + 3) % 7)]  # Monday = 0
    p = 36 + (4 if lf is not None else 0)
    F = np.empty((n, 24, p))
    F[:, :, 0:24] = L1[:, None, :]
    F[:, :, 24] = L2
    F[:, :, 25] = L7
    F[:, :, 26] = m1[:, None]
    F[:, :, 27] = x1[:, None]
    F[:, :, 28] = gas[:, None]
    F[:, :, 29:36] = dow[:, None, :]
    if lf is not None:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            full = np.isfinite(lf).all(1, keepdims=True)
            lfm = np.where(full, lf, np.nan)
            F[:, :, 36] = lf
            F[:, :, 37] = np.nanmax(lfm, 1)[:, None]
            F[:, :, 38] = np.nanmean(lfm, 1)[:, None]
            F[:, :, 39] = lag(lf, 1)
    return F


@dataclass
class RidgeModel:
    w: np.ndarray
    b: float
    mu: np.ndarray
    sd: np.ndarray
    med: float
    mad: float
    zlo: float
    zhi: float
    rows: int

    def predict(self, x: np.ndarray, is_spread: bool) -> np.ndarray:
        x = x.copy()
        x[..., :N_PRICE] = tf(x[..., :N_PRICE], self.med, self.mad)
        z = ((x - self.mu) / self.sd) @ self.w + self.b
        v = itf(np.clip(z, self.zlo, self.zhi), self.med, self.mad)
        return v if is_spread else np.clip(v, *PRICE_BOUNDS)


def fit_ridge(X: np.ndarray, y: np.ndarray, med: float, mad: float, alpha: float = ALPHA) -> RidgeModel:
    """Standardised ridge with an unpenalised intercept (what sklearn's Ridge(alpha) does on these inputs)."""
    X = X.copy()
    X[:, :N_PRICE] = tf(X[:, :N_PRICE], med, mad)
    z = tf(y, med, mad)
    mu, sd = X.mean(0), X.std(0) + 1e-9
    Xs = (X - mu) / sd
    Xc = Xs - Xs.mean(0)
    zc = z - z.mean()
    w = np.linalg.solve(Xc.T @ Xc + alpha * np.eye(X.shape[1]), Xc.T @ zc)
    b = float(z.mean() - Xs.mean(0) @ w)
    return RidgeModel(w, b, mu, sd, med, mad, float(z.min()), float(z.max()), len(y))


def _fit_hourly(F: np.ndarray, A: np.ndarray, i: int, with_lf: bool) -> list[RidgeModel | None]:
    """Fit the 24 hourly models for a refit at target index i (training targets are days before i)."""
    tr = np.arange(max(8, i - WINDOW), i)
    vals = A[tr]
    if np.isfinite(vals).sum() < 30 * 24:
        return [None] * 24
    med = float(np.nanmedian(vals))
    mad = float(np.nanmedian(np.abs(vals - med)) * 1.4826 + 1e-3)
    models: list[RidgeModel | None] = []
    for h in range(24):
        X = F[tr, h, :]
        y = A[tr, h]
        ok = np.isfinite(X).all(1) & np.isfinite(y)
        if with_lf and ok.sum() < MIN_ROWS_LF or ok.sum() < 30:
            models.append(None)
            continue
        models.append(fit_ridge(X[ok], y[ok], med, mad))
    return models


def run(A: np.ndarray, gas: np.ndarray | None, days: np.ndarray, lf: np.ndarray | None, test: np.ndarray,
        is_spread: bool = False, methods: tuple[str, ...] = METHODS) -> dict[str, np.ndarray]:
    """Forecasts (n_days × 24, NaN where not produced) for each method over the test-day indices `test`
    (ascending). Models are refit every REFIT test days, counting from the first test day."""
    n = A.shape[0]
    out = {m: np.full((n, 24), np.nan) for m in methods}
    if "naive_d1" in out:
        out["naive_d1"][1:] = A[:-1]
    if "naive_w1" in out:
        out["naive_w1"][7:] = A[:-7]
    keep = np.zeros(n, bool)
    keep[test] = True
    for m in ("naive_d1", "naive_w1"):
        if m in out:
            out[m][~keep] = np.nan
    variants = [(m, m == "ridge_lf") for m in methods if m.startswith("ridge")]
    if not variants:
        return out
    F = features(A, gas, days, lf if any(v for _, v in variants) else None)
    for name, with_lf in variants:
        Fv = F if with_lf else F[:, :, :36]
        for k in range(0, len(test), REFIT):
            block = test[k:k + REFIT]
            models = _fit_hourly(Fv, A, int(block[0]), with_lf)
            for h, mdl in enumerate(models):
                if mdl is None:
                    continue
                X = Fv[block, h]
                ok = np.isfinite(X).all(1)
                if ok.any():
                    out[name][block[ok], h] = mdl.predict(X[ok], is_spread)
    return out


def forecast_day(A: np.ndarray, gas: np.ndarray | None, days: np.ndarray, lf: np.ndarray | None, i: int,
                 is_spread: bool = False) -> dict[str, np.ndarray]:
    """All methods for one target day i, with ridge models fit on the 364 days before it (a refit at i)."""
    out = run(A, gas, days, lf, np.array([i]), is_spread)
    return {m: v[i] for m, v in out.items()}
