"""The forecast scoreboard: every method's as-of backtest, scored by window and regime on the same hours.

Windows: since 2024, the last 365 days, post-RTC+B (from 2025-12-05), the days with a published System λ, and the
full history. Regimes, each on the series' own prices (for a spread, a spike is either leg above $250): all hours,
normal (no spike, outside HE17-21), the evening peak HE17-21, spikes held out, spike hours only. Metrics: MAE, RMSE,
median AE, bias, rMAE against last week, skill against yesterday, and a Diebold-Mariano test of the best ridge against
each naive baseline (daily mean absolute-loss differentials, Newey-West with 7 lags).

System λ is scored only on hours with a published λ on T, T−1 and T−7, so the naive baselines never score the
HB_NORTH splice. The board is written to `<data>/market-ercot/forecast/scoreboard[-nogas].json` on your machine, with
the notice (`reports.NOTICE`): its figures are computed from ERCOT's public reports (and EIA's public-domain EIA-930;
Henry Hub too unless `gas=False`), and publishing one is a deliberate step of your own, after reading ERCOT's current
terms (`reports.TERMS_NOTE`).
"""
from __future__ import annotations

import json
import math
import os
import warnings

import numpy as np

from .. import reports
from . import ridge
from .tables import HUBS, LAMBDA, RTC_B, SPREADS, ZONES, Market, load_market

CACHE = reports.WORK / "forecast" / "cache"
TEST_START = "2012-01-02"  # a Monday
SPIKE = 250.0
EVENING = (17, 21)
SERIES = [LAMBDA] + HUBS + ZONES + [f"{a}-{b}" for a, b in SPREADS]
REGIMES = {"all": "All hours", "normal": "Normal (no spike, outside HE17-21)", "evening": "Evening peak HE17-21",
           "no_spikes": "Spikes held out (|P| ≤ $250)", "spikes": "Spike hours only (|P| > $250)"}
WINDOWS = {"since2024": ("Since 2024", "2024-01-01"), "last365": ("Last 365 days", None),
           "post_rtcb": ("Post-RTC+B", "2025-12-05"), "lambda": ("Days with a published System λ", "lambda"),
           "full": ("Full history", TEST_START)}
CITATION = ("Computed from ERCOT public reports you downloaded (NP4-180-ER, NP4-190-CD, NP4-523-CD) and EIA-930 (public "
            "domain). " + reports.TERMS_NOTE)


def series_kind(s: str) -> str:
    return "lambda" if s == LAMBDA else "spread" if "-" in s else "zone" if s.startswith("LZ_") else "hub"


def _cache_path(m: Market, gas: bool):
    return CACHE / f"backtest-{m.fingerprint}-{'gas' if gas else 'nogas'}.npz"


def backtests(m: Market | None = None, gas: bool = True, verbose: bool = False) -> dict:
    """{'fc': {series: {method: (n, 24)}}, 'test': start index}, cached under `CACHE` by the data's fingerprint."""
    m = m or load_market(gas)
    path = _cache_path(m, gas)
    i0 = m.index(TEST_START)
    if path.exists():
        try:
            z = np.load(path)
            fc: dict = {}
            for k in z.files:
                _, s, meth = k.split("|")
                fc.setdefault(s, {})[meth] = z[k].astype(float)
            if set(fc) == set(SERIES):
                return {"fc": fc, "test": i0}
        except (OSError, ValueError):
            pass  # unreadable: build again
    test = np.arange(i0, len(m.days))
    fc = {}
    for s in SERIES:
        fc[s] = ridge.run(m.series[s], m.gas, m.days, m.lf, test, is_spread=series_kind(s) == "spread")
        if verbose:
            print(f"backtest {s}", flush=True)
    CACHE.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    with open(tmp, "wb") as f:
        np.savez_compressed(f, **{f"fc|{s}|{k}": v.astype(np.float32) for s, d in fc.items() for k, v in d.items()})
    os.replace(tmp, path)
    return {"fc": fc, "test": i0}


def scorable(m: Market, s: str) -> np.ndarray:
    """Hours that may be scored: published values; for System λ, also a published λ on T−1 and T−7."""
    obs = m.observed[s]
    if s != LAMBDA:
        return obs
    day = obs.all(1)
    ok = day.copy()
    ok[:7] = False
    ok[7:] &= day[6:-1] & day[:-7]
    return obs & ok[:, None]


def regime_masks(m: Market, s: str) -> dict[str, np.ndarray]:
    n = len(m.days)
    if series_kind(s) == "spread":
        a, b = s.split("-")
        spike = (np.abs(m.series[a]) > SPIKE) | (np.abs(m.series[b]) > SPIKE)
    else:
        spike = np.abs(m.series[s]) > SPIKE
    he = np.broadcast_to(np.arange(1, 25), (n, 24))
    eve = (he >= EVENING[0]) & (he <= EVENING[1])
    return {"all": np.ones((n, 24), bool), "normal": ~spike & ~eve, "evening": eve, "no_spikes": ~spike,
            "spikes": spike}


def _stats(e: np.ndarray) -> dict:
    if e.size == 0:
        return {"n": 0, "mae": None, "rmse": None, "medae": None, "bias": None}
    a = np.abs(e)
    return {"n": int(e.size), "mae": float(a.mean()), "rmse": float(math.sqrt((e * e).mean())),
            "medae": float(np.median(a)), "bias": float(e.mean())}


def diebold_mariano(e1: np.ndarray, e2: np.ndarray, day_idx: np.ndarray, lag: int = 7) -> dict | None:
    """DM test on daily mean absolute-loss differentials (method 1 − method 2), Newey-West variance (Bartlett, `lag`
    days). Negative statistic: method 1 is more accurate. Two-sided normal p-value."""
    if e1.size == 0:
        return None
    _, inv = np.unique(day_idx, return_inverse=True)
    d = np.bincount(inv, np.abs(e1) - np.abs(e2)) / np.bincount(inv)
    n = d.size
    if n < 20:
        return None
    dc = d - d.mean()
    var = dc @ dc / n
    for k in range(1, min(lag, n - 1) + 1):
        var += 2 * (1 - k / (lag + 1)) * (dc[k:] @ dc[:-k]) / n
    if var <= 0:
        return None
    stat = d.mean() / math.sqrt(var / n)
    return {"stat": float(stat), "p": float(math.erfc(abs(stat) / math.sqrt(2))), "days": int(n),
            "mean_diff": float(d.mean())}


def _window(m: Market, window: str, test_i0: int) -> tuple[int, int]:
    last = len(m.days) - 2  # the extra row is the unpublished next operating day
    if window == "last365":
        return max(test_i0, last - 364), last
    start = WINDOWS.get(window, WINDOWS["since2024"])[1]
    if start == "lambda":
        lam = np.where(m.observed[LAMBDA].any(1))[0]
        return (max(test_i0, int(lam[0])), last) if len(lam) else (last + 1, last)
    return max(test_i0, m.index(start)), last


def score(window: str = "since2024", m: Market | None = None, gas: bool = True) -> dict:
    """The board for one window: per series, every method on the same hours, by regime."""
    m = m or load_market(gas)
    bt = backtests(m, gas)
    i0, i1 = _window(m, window, bt["test"])
    out_series = []
    if i1 < i0:
        return {"notice": reports.NOTICE, "window": window, "series": [], "note": "no day in this window"}
    rows = slice(i0, i1 + 1)
    day_idx = np.broadcast_to(np.arange(i0, i1 + 1)[:, None], (i1 - i0 + 1, 24))
    for s in SERIES:
        fc = bt["fc"][s]
        y = m.series[s][rows]
        obs = scorable(m, s)[rows]
        have = {k: np.isfinite(v[rows]) & obs for k, v in fc.items()}
        n_obs = int(obs.sum())
        core = [k for k in ridge.METHODS if n_obs and have[k].sum() >= 0.5 * n_obs]
        common = obs.copy()
        for k in core:
            common &= have[k]
        reg = {}
        for rk, mk in regime_masks(m, s).items():
            sel = common & mk[rows]
            st = {k: _stats((fc[k][rows] - y)[sel]) for k in core}
            w1 = st.get("naive_w1", {}).get("mae")
            d1 = st.get("naive_d1", {}).get("mae")
            for k in core:
                if st[k]["mae"] is not None:
                    st[k]["rmae"] = st[k]["mae"] / w1 if w1 else None
                    st[k]["skill_d1"] = 1 - st[k]["mae"] / d1 if d1 else None
            reg[rk] = st
        best = "ridge_lf" if "ridge_lf" in core else ("ridge" if "ridge" in core else None)
        dm = {}
        if best:
            eb = (fc[best][rows] - y)[common]
            for ref in ("naive_d1", "naive_w1"):
                if ref in core:
                    dm[ref] = diebold_mariano(eb, (fc[ref][rows] - y)[common], day_idx[common])
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            by_he = {k: [None if not np.isfinite(v) else round(float(v), 3)
                         for v in np.nanmean(np.abs(np.where(common, fc[k][rows] - y, np.nan)), 0)] for k in core}
        out_series.append({"id": s, "kind": series_kind(s), "hours": int(common.sum()),
                           "days": int(common.any(1).sum()), "methods": core, "best": best, "regimes": reg,
                           "dm": dm, "by_he": by_he})
    return {"notice": reports.NOTICE, "window": {"id": window, "title": WINDOWS.get(window, WINDOWS["since2024"])[0],
                       "start": str(m.days[i0]), "end": str(m.days[i1]), "days": i1 - i0 + 1},
            "gas": m.gas is not None, "series": out_series, "data": m.meta,
            "protocol": {"issue": "09:00 Central on T−1, before the 10:00 DAM close", "window_days": ridge.WINDOW,
                         "refit_days": ridge.REFIT, "spike": SPIKE, "test_start": TEST_START},
            "publishable": False, "citation": CITATION}


def write(gas: bool = True, windows=tuple(WINDOWS)) -> dict:
    """Every window's board in one JSON under `<data>/market-ercot/forecast/`, beside the notice."""
    m = load_market(gas)
    board = {"notice": reports.NOTICE, **{w: score(w, m, gas) for w in windows}}
    out = reports.WORK / "forecast" / f"scoreboard{'' if gas else '-nogas'}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(board, indent=1, default=str))
    return board


def forecast(target=None, gas: bool = True) -> dict:
    """Every method's forecast for one Operating Day (default: the day after the last DAM day), from what was public
    at its 09:00 issue on the day before; the published DAM beside it when the day has been published."""
    m = load_market(gas)
    i = len(m.days) - 1 if target is None else m.index(target)
    if i >= len(m.days) or i < 8:
        raise ValueError(f"no forecast for {target}: your DAM history runs {m.days[0]} to {m.days[-2]}")
    out = {"notice": reports.NOTICE, "target": str(m.days[i]), "gas": m.gas is not None,
           "load_forecast": bool(np.isfinite(m.lf[i]).all()), "series": {}}
    for s in SERIES:
        fc = ridge.forecast_day(m.series[s], m.gas, m.days, m.lf, i, is_spread=series_kind(s) == "spread")
        pub = m.series[s][i] if m.observed[s][i].any() else None
        out["series"][s] = {k: [None if not np.isfinite(x) else round(float(x), 2) for x in v] for k, v in fc.items()}
        if pub is not None:
            out["series"][s]["published"] = [round(float(x), 2) for x in pub]
    return out
