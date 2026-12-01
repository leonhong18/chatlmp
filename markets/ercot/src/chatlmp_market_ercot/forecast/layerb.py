"""The constraint layer's backtest: layer B (which DAM constraints bind tomorrow, and how hard) refit for every test day
on the days before it, scored against persistence and recurrence on the same pair-hours.

Per pair-hour: precision, recall, F1, shadow-price-weighted recall and the rent of the misses per day, by regime
(chronic pairs bound on 5 or more of the last 7 days, episodic 1-4, new or dormant, HE17-21, other hours); layer B
against persistence at persistence's precision, with the cut picked for each test day on its own training days and a
90% interval of the recall gain over resampled test days; Brier scores; and the shadow price given binding (the
regression against persistence and against zero).

Only what your NP4-191-CD files report is scored: a day with no file is unknown, never a day nothing bound. The board
is written to `<data>/market-ercot/forecast/constraints-board.json` on your machine, with the notice
(`reports.NOTICE`) and `publishable: false`; it holds aggregates only, no constraint name. Its figures are computed
from ERCOT's public reports, plus EIA-930 and, when you have it, Henry Hub. `forecast` lists pairs by ERCOT's own
constraint and contingency names, read from your files: it prints them and stores none.
"""
from __future__ import annotations

import datetime as dt
import json
import time

import numpy as np

from .. import reports
from . import binding as B

TEST_FROM = B.LAGS + 7  # first test day index: 7 lag days + 7 training days
REGIMES = {"all": "All pair-hours", "chronic": "Chronic pairs (bound ≥5 of the last 7 days)",
           "episodic": "Episodic pairs (bound 1-4 of the last 7 days)", "new": "New or dormant pairs (0 of the last 7 days)",
           "evening": "Evening peak HE17-21", "other": "Outside HE17-21"}


def cls_metrics(y: np.ndarray, pred: np.ndarray, sp: np.ndarray, days: int) -> dict:
    tp = int((y & pred).sum())
    npred, nact = int(pred.sum()), int(y.sum())
    tot = float(sp[y].sum())
    caught = float(sp[y & pred].sum())
    prec = tp / npred if npred else None
    rec = tp / nact if nact else None
    return {"precision": prec, "recall": rec, "f1": (2 * prec * rec / (prec + rec)) if prec and rec else None,
            "sp_recall": caught / tot if tot else None, "fn_rent_per_day": (tot - caught) / max(days, 1),
            "predicted": npred, "actual": nact}


def recall_at_precision(p: np.ndarray, y: np.ndarray, precision: float) -> dict:
    """Best recall of a ranking at a precision no worse than `precision`, and its cut."""
    order = np.argsort(-p, kind="stable")
    ys, ps = y[order], p[order]
    tp = np.cumsum(ys)
    k = np.arange(1, len(ys) + 1)
    end = np.r_[ps[1:] != ps[:-1], True]  # a threshold can only cut between distinct scores
    ok = (tp / k >= precision) & end
    if not ok.any() or not y.any():
        return {"recall": None, "threshold": None}
    j = int(np.flatnonzero(ok)[-1])
    return {"recall": float(tp[j] / y.sum()), "threshold": float(ps[j])}


def sp_metrics(est: np.ndarray, act: np.ndarray) -> dict:
    if est.size == 0:
        return {"n": 0, "mae": None, "medae": None, "bias": None}
    e = est - act
    return {"n": int(e.size), "mae": float(np.abs(e).mean()), "medae": float(np.median(np.abs(e))), "bias": float(e.mean())}


def _regime_masks(F: B.Features, sel: np.ndarray) -> dict[str, np.ndarray]:
    he = F.rows_he[sel] + 1
    cls = F.cls[sel]
    eve = (he >= B.EVENING[0]) & (he <= B.EVENING[1])
    return {"all": np.ones(sel.sum(), bool), "chronic": cls == 2, "episodic": cls == 1, "new": cls == 0, "evening": eve,
            "other": ~eve}


def _sub(F: B.Features, s: np.ndarray) -> B.Features:
    return B.Features(F.rows_day[s], F.rows_he[s], F.rows_k[s], {k: v[s] for k, v in F.X.items()}, F.y[s], F.sp[s],
                      F.cls[s], F.seen[s], F.valid[s])


def _training_cut(m: B.LayerBModel, F: B.Features, t: int) -> float:
    """The P(bind) cut at which the model, on its own training days, matches persistence's precision there."""
    cs = (F.rows_day < t) & F.seen & F.valid
    yt = F.y[cs]
    pers = yt[F.X["b1"][cs] > 0]
    if not len(pers) or not yt.any():
        return m.clf.threshold
    cut = recall_at_precision(m.p_bind(_sub(F, cs)), yt, float(pers.mean()))["threshold"]
    return m.clf.threshold if cut is None else cut


def _day_bootstrap(day: np.ndarray, y: np.ndarray, a: np.ndarray, b: np.ndarray, reps: int = 2000) -> list[float] | None:
    """90% interval of recall(a) − recall(b) over test days resampled with replacement."""
    days = np.unique(day)
    if len(days) < 2:
        return None
    pos = np.array([(y & (day == d)).sum() for d in days])
    ta = np.array([(y & a & (day == d)).sum() for d in days])
    tb = np.array([(y & b & (day == d)).sum() for d in days])
    rng = np.random.default_rng(0)
    k = rng.integers(0, len(days), (reps, len(days)))
    n = pos[k].sum(1)
    ok = n > 0
    diff = (ta[k].sum(1) - tb[k].sum(1))[ok] / n[ok]
    return [float(np.quantile(diff, 0.05)), float(np.quantile(diff, 0.95))]


def run(log=print, write: bool = True) -> dict:
    """The rolling backtest over every test day your history allows; the board (also written when `write`)."""
    t0 = time.perf_counter()
    p = B.panel()
    D = len(p.days)
    log(f"constraint panel: {D} days ({p.days[0]} to {p.days[-1]}), {len(p.keys)} pairs")
    F = B.features(p, list(range(B.LAGS, D)), include_actual=True)
    test = list(range(TEST_FROM, D))
    if not test:
        raise RuntimeError(f"need at least {TEST_FROM + 1} days of DAM shadow prices; your files hold {D}")
    scored = [t for t in test if p.observed[t].any()]
    rows = np.isin(F.rows_day, scored) & F.valid
    pB = np.zeros(len(F.y))
    spB = np.zeros(len(F.y))
    thr = np.full(len(F.y), np.inf)
    cutP = np.full(len(F.y), np.inf)
    for t in test:
        m = B.train(p, t, F)
        if m is None:
            continue
        s = F.rows_day == t
        pB[s] = m.p_bind(_sub(F, s))
        spB[s] = m.sp_if_bound(_sub(F, s))
        thr[s] = m.clf.threshold
        cutP[s] = _training_cut(m, F, t)
    log(f"  layer B: {len(test)} rolling refits in {time.perf_counter() - t0:.0f} s")
    y, sp = F.y[rows], F.sp[rows]
    seen = F.seen[rows]
    P = {"layer_b": pB[rows], "persistence": F.X["b1"][rows], "recurrence": F.X["f7h"][rows]}
    pred = {"layer_b": pB[rows] >= thr[rows], "persistence": F.X["b1"][rows] > 0, "freq1": F.X["f7h"][rows] > 0,
            "freq3": F.X["f7h"][rows] >= 3 / 7 - 1e-9}
    pred = {k: v.astype(bool) & seen for k, v in pred.items()}
    masks = _regime_masks(F, rows)
    ndays = len(scored)
    cls = {r: {k: cls_metrics(y[mk], v[mk], sp[mk], ndays) for k, v in pred.items()} for r, mk in masks.items()}
    pers = cls["all"]["persistence"]["precision"] or 0.0
    at_cut = (pB[rows] >= cutP[rows]) & seen
    rank = {"layer_b_at_persistence_precision": cls_metrics(y, at_cut, sp, ndays)
            | {"cut": "picked per test day on its training days to match persistence's precision there",
               "recall_gain_ci90": _day_bootstrap(F.rows_day[rows], y, at_cut, pred["persistence"])},
            "layer_b_test_curve_at_persistence_precision": recall_at_precision(P["layer_b"], y, pers),
            "recurrence_test_curve_at_persistence_precision": recall_at_precision(P["recurrence"], y, pers)}
    brier = {k: float(((v - y) ** 2)[seen].mean()) for k, v in P.items()}
    pos = y
    est = {"zero": np.zeros(pos.sum()), "persistence": np.expm1(F.X["lsp1"][rows][pos]),
           "persistence_cond": np.expm1(F.X["lsplast"][rows][pos]), "regression": spB[rows][pos]}
    act = sp[pos]
    spm = {r: {k: sp_metrics(v[mk[pos]], act[mk[pos]]) for k, v in est.items()} for r, mk in masks.items()}
    srcs: dict[str, dict[str, int]] = {}
    for row in p.cond_src:
        for k, v in row.items():
            if k != "date":
                tag = v.split("@")[0]
                srcs.setdefault(k, {})[tag] = srcs.setdefault(k, {}).get(tag, 0) + 1
    out = {"notice": reports.NOTICE, "built": dt.datetime.now().isoformat(timespec="seconds"),
           "build_s": round(time.perf_counter() - t0, 1),
           "panel": {"days": D, "first": str(p.days[0]), "last": str(p.days[-1]), "pairs": len(p.keys),
                     "binding_pair_hours": int((p.sp > 0).sum()), "zones_known": int((p.zone >= 0).sum()),
                     "condition_sources": srcs},
           "window": {"start": str(p.days[test[0]]), "end": str(p.days[test[-1]]), "days": ndays},
           "binding": {"regimes": cls, "rank": rank, "brier": brier, "regime_titles": REGIMES},
           "shadow_price": {"regimes": spm}, "publishable": False,
           "citation": "Computed from ERCOT public reports you downloaded (NP4-191-CD, NP3-560-CD, NP3-561-CD, "
                       "NP4-742-CD, NP4-745-CD, NP3-233-CD, NP6-346-CD, NP4-160-SG) and EIA-930. " + reports.TERMS_NOTE}
    if write:
        path = reports.WORK / "forecast" / "constraints-board.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(out, indent=1, default=str))
        log(f"wrote the constraint board in {out['build_s']} s")
    return out


def forecast(target: dt.date | None = None) -> list[dict]:
    """Layer B's forecast for one Operating Day (default: the day after your last NP4-191-CD day): every candidate pair
    and hour with P(bind) at or above the model's cut, with its expected shadow price given binding."""
    p = B.panel()
    D = len(p.days)
    t = D if target is None else (target - p.days[0]).days
    if t < TEST_FROM or t > D:
        raise ValueError(f"no forecast for {target}: your constraint history runs {p.days[0]} to {p.days[-1]}")
    F = B.features(p, list(range(B.LAGS, min(t + 1, D + 1))), include_actual=False)
    m = B.train(p, t, F)
    if m is None:
        return []
    s = F.rows_day == t
    G = _sub(F, s)
    pb, spb = m.p_bind(G), m.sp_if_bound(G)
    on = pb >= m.clf.threshold
    day = p.days[0] + dt.timedelta(days=t)
    return [{"date": str(day), "he": int(h) + 1, "pair": p.keys[int(k)], "p_bind": round(float(a), 3),
             "sp_if_bound": round(float(b), 2)}
            for h, k, a, b, o in zip(G.rows_he, G.rows_k, pb, spb, on) if o]
