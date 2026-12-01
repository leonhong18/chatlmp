"""Layer B: which (monitored element, contingency) pairs bind in each hour of D+1, and how hard.

Inputs, all public and as of the 09:00 issue on T−1 (`conditions.py`):
  * DAM shadow-price history (your NP4-191-CD files, merged into a growing local table so the history outlives
    ERCOT's online window of about a month and your older files): persistence yesterday and last week, how often the
    pair bound in
    the last 7 days, at this hour and any hour, and its recent shadow prices;
  * system load, forecast-zone load, wind, solar and net-load forecasts, aggregate outage capacity, gas;
  * hour, weekday and season.

System conditions affect pairs differently, so they enter through a per-pair **affinity**: the as-of slope of
the pair's binding on each condition (computed only from days before the row's own day, so training rows
see no more than a live forecast would). The feature is affinity × the condition's change from T−1 to T,
which is what moves the probability away from persistence.

Models: a logistic regression for P(bind) over all pair-hours of pairs seen binding before T (its L2 penalty of 1
is divided by the number of training rows, so with any real history it is effectively unregularised), and a ridge
on log(1 + SP) over binding pair-hours for the shadow price given binding. Both are pooled across pairs, so
they need no per-pair history beyond the features; pairs never seen before are misses by construction.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field

import numpy as np
import pandas as pd
from scipy.optimize import minimize
from zoneinfo import ZoneInfo

from .. import reports
from . import conditions as C

STORE = reports.WORK / "forecast" / "constraints"
LAGS = 7
COND_FEATURES = ["lf", "net_load", "wind", "solar", "outage"]  # + the pair's own forecast-zone load
SCALE = {"lf": 5000.0, "net_load": 5000.0, "wind": 5000.0, "solar": 5000.0, "outage": 3000.0, "zone": 2000.0}
ZONE_OF_LZ = {"LZ_NORTH": "north", "LZ_RAYBN": "north", "LZ_SOUTH": "south", "LZ_AEN": "south", "LZ_CPS": "south",
              "LZ_LCRA": "south", "LZ_WEST": "west", "LZ_HOUSTON": "houston"}
EVENING = (17, 21)


# ---- the DAM constraint panel ------------------------------------------------------------------------
@dataclass
class Panel:
    days: list[dt.date]  # delivery days, continuous
    keys: list[str]  # "<element> | <contingency>"
    sp: np.ndarray  # (D, 24, K) shadow price, 0 where the pair did not bind (or where nothing was observed)
    limit: np.ndarray  # (D, 24, K) ConstraintLimit where listed, NaN otherwise
    info: pd.DataFrame  # one row per key: element, contingency, from, to, kv, kind
    cond: np.ndarray = field(default=None)  # (D + 1, 24, len(C.COLUMNS)) as-of conditions; last row = the next day
    cond_src: list = field(default_factory=list)
    zone: np.ndarray = field(default=None)  # (K,) index into FZONES of the pair's from-station, −1 unknown
    # (D, 24) the slot was observed: the day has a report in the history and the hour exists on the CPT calendar (no
    # HE3 on the spring-forward day). A zero in `sp` outside it is unknown, never "did not bind"; None = all observed.
    observed: np.ndarray = field(default=None)

    def __post_init__(self):
        if self.observed is None:
            self.observed = np.ones(self.sp.shape[:2], bool)

    def index(self, day: dt.date) -> int:
        return (day - self.days[0]).days

    @property
    def fingerprint(self) -> str:
        return f"{self.days[0]}_{self.days[-1]}_{len(self.keys)}_{int(self.sp.sum())}"


def _read_reports() -> pd.DataFrame:
    """Every row of your NP4-191-CD files, oldest posting first (a later posting's row wins in `history`)."""
    frames = []
    for f in reports.files("dam_shadow"):
        try:
            d = reports.read_table(f)
        except (ValueError, OSError):
            continue
        for c in ("ConstraintLimit", "ConstraintValue", "ShadowPrice", "FromStationkV", "ToStationkV"):
            if c in d:
                d[c] = pd.to_numeric(d[c], errors="coerce")
        frames.append(d)
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


def history(update: bool = True) -> pd.DataFrame:
    """Every DAM binding row in your files, merged into STORE/dam_constraints.parquet so the history keeps growing
    after older files are gone. Merges are serialized (a lock in STORE) and the store is replaced whole; an
    unreadable store is set aside and rebuilt from your files."""
    from chatlmp_markets.backcast import locked, write_atomic

    path = STORE / "dam_constraints.parquet"
    if not update:
        old = _read_store(path)
        if len(old):
            return old
    STORE.mkdir(parents=True, exist_ok=True)
    with locked(STORE, 600):
        old = _read_store(path)
        new = _read_reports()
        if len(new):
            new = new[new["DSTFlag"].astype(str).str.strip().str.upper() != "Y"].copy()
            new["date"] = pd.to_datetime(new["DeliveryDate"].astype(str).str.strip(), format="%m/%d/%Y").dt.date.astype(str)
            new["he"] = new["HourEnding"].astype(str).str.split(":").str[0].astype(int)
            for c in ("ConstraintName", "ContingencyName", "FromStation", "ToStation"):
                new[c] = new[c].fillna("").astype(str).str.strip()
            new = new[["date", "he", "ConstraintName", "ContingencyName", "ConstraintLimit", "ConstraintValue", "ShadowPrice",
                       "FromStation", "ToStation", "FromStationkV", "ToStationkV"]]
        d = pd.concat([old, new], ignore_index=True) if len(old) else new
        if not len(d):
            return d
        d = d.drop_duplicates(["date", "he", "ConstraintName", "ContingencyName"], keep="last").sort_values(["date", "he"])
        if len(new) and (not len(old) or len(d) != len(old)):
            write_atomic(path, lambda tmp: d.to_parquet(tmp, index=False))
        return d.reset_index(drop=True)


def _read_store(path) -> pd.DataFrame:
    if not path.exists():
        return pd.DataFrame()
    try:
        return pd.read_parquet(path)
    except (OSError, ValueError):  # torn or not Parquet (pyarrow's errors are both): set aside, rebuilt from files
        path.rename(path.with_name(f"{path.name}.corrupt-{dt.datetime.now():%Y%m%dT%H%M%S}"))
        return pd.DataFrame()


def _station_zones() -> dict[str, str]:
    """Station → forecast zone, from your newest NP4-160-SG mapping file (its SETTLEMENT_LOAD_ZONE per SUBSTATION);
    empty without one (the zone feature is then unknown for every pair)."""
    import io
    import zipfile

    files = reports.files("sp_mapping")
    if not files:
        return {}
    try:
        with zipfile.ZipFile(files[-1]) as z:
            name = next(n for n in z.namelist() if "Settlement_Points" in n and n.lower().endswith(".csv"))
            mp = pd.read_csv(io.BytesIO(z.read(name)), dtype=str, keep_default_na=False)
    except (zipfile.BadZipFile, StopIteration, OSError, ValueError):
        return {}
    mp.columns = mp.columns.str.strip()
    mp = mp.apply(lambda c: c.str.strip()).replace("", np.nan).drop_duplicates("SUBSTATION")
    return {s: ZONE_OF_LZ.get(z, "") for s, z in zip(mp["SUBSTATION"], mp["SETTLEMENT_LOAD_ZONE"].fillna(""))}


_PANEL: Panel | None = None
CPT = ZoneInfo("America/Chicago")


def slots(day: dt.date) -> np.ndarray:
    """(24,) which hour-ending slots exist on `day` in market time: all but HE3 on the spring-forward day (the fall-back
    day's repeated hour is dropped on read, so it has 24)."""
    out = np.ones(24, bool)
    a = dt.datetime.combine(day, dt.time(0), CPT).utcoffset()
    b = dt.datetime.combine(day + dt.timedelta(days=1), dt.time(0), CPT).utcoffset()
    if b > a:  # the clocks went forward: 02:00 → 03:00, so the hour ending 03:00 never happens
        out[2] = False
    return out


def observed(days: list[dt.date], reported: set[str]) -> np.ndarray:
    """(D, 24) the slots a DAM constraint report covers: a day in `reported` (dates with any row in the history; ERCOT's
    DAM binds something every day, so a day without one is a missing report), at the hours that exist that day."""
    return np.array([slots(d) & (str(d) in reported) for d in days], bool).reshape(len(days), 24)


def panel(update: bool = True, with_conditions: bool = True) -> Panel:
    global _PANEL
    d = history(update)
    if not len(d):
        raise FileNotFoundError("no DAM shadow prices (NP4-191-CD, '*DASPBCNP4191*') among your report files, and none "
                                f"stored in {STORE}")
    key = (len(d), d["date"].iloc[-1])
    if _PANEL is not None and getattr(_PANEL, "_key", None) == key and (_PANEL.cond is not None or not with_conditions):
        return _PANEL
    reported = set(d.date.astype(str))
    d = d[d.ShadowPrice > 0]
    days = pd.date_range(d.date.min(), d.date.max(), freq="D").date.tolist()
    d = d.assign(key=d.ConstraintName + " | " + d.ContingencyName)
    keys = d.groupby("key").ShadowPrice.sum().sort_values(ascending=False).index.tolist()
    kidx = {k: i for i, k in enumerate(keys)}
    D, K = len(days), len(keys)
    sp = np.zeros((D, 24, K), np.float32)
    lim = np.full((D, 24, K), np.nan, np.float32)
    di = (pd.to_datetime(d.date) - pd.Timestamp(days[0])).dt.days.to_numpy()
    ki = d.key.map(kidx).to_numpy()
    hi = d.he.to_numpy() - 1
    ok = (hi >= 0) & (hi < 24)
    sp[di[ok], hi[ok], ki[ok]] = d.ShadowPrice.to_numpy(np.float32)[ok]
    lim[di[ok], hi[ok], ki[ok]] = d.ConstraintLimit.to_numpy(np.float32)[ok]
    last = d.sort_values(["date", "he"]).groupby("key").tail(1).set_index("key").reindex(keys)
    kv = np.fmax(pd.to_numeric(last.FromStationkV, errors="coerce").to_numpy(float),
                 pd.to_numeric(last.ToStationkV, errors="coerce").to_numpy(float))
    info = pd.DataFrame({"key": keys, "element": last.ConstraintName.to_numpy(), "contingency": last.ContingencyName.to_numpy(),
                         "from": last.FromStation.to_numpy(), "to": last.ToStation.to_numpy(), "kv": kv})
    info["kind"] = np.where(info["from"] == "", "interface", np.where(info.contingency == "BASE CASE", "base", "contingency"))
    zones = _station_zones()
    zix = {z.lower(): j for j, z in enumerate(C.FZONES)}
    zone = np.array([zix.get(zones.get(f, ""), -1) for f in info["from"]])
    p = Panel(days, keys, sp, lim, info, zone=zone, observed=observed(days, reported))
    if with_conditions:
        p.cond, p.cond_src = C.table(days + [days[-1] + dt.timedelta(days=1)])
    p._key = key  # type: ignore[attr-defined]
    _PANEL = p
    return p


# ---- features -----------------------------------------------------------------------------------------
B_FEATURES = ["b1", "b2", "b7", "f7h", "f7d", "b1any", "b1nb", "lsp1", "lsp7", "fall", "recency",
              "dlf", "dnet", "lvl_lf", "hsin", "hcos", "evening", "weekend", "ssin", "scos", "hv", "base", "iface"]
B_FEATURES += [f"aff_d_{x}" for x in COND_FEATURES + ["zone"]] + [f"aff_l_{x}" for x in COND_FEATURES + ["zone"]]
SP_FEATURES = ["lsp1", "b1", "lsp7", "lsplast", "f7h", "f7d", "loglim", "hsin", "hcos", "evening", "hv", "base", "iface",
               "dlf", "dnet"] + [f"aff_d_{x}" for x in COND_FEATURES + ["zone"]]


def _cond_matrix(p: Panel) -> dict[str, np.ndarray]:
    """(D + 1, 24) scaled condition series, plus the per-pair zone load (D + 1, 24, K)."""
    cols = {c: j for j, c in enumerate(C.COLUMNS)}
    out = {x: p.cond[:, :, cols[x]] / SCALE[x] for x in COND_FEATURES}
    zl = np.stack([p.cond[:, :, cols[f"lf_{z.lower()}"]] for z in C.FZONES], axis=2) / SCALE["zone"]  # (D+1, 24, 4)
    zk = np.where(p.zone[None, None, :] >= 0, zl[:, :, np.maximum(p.zone, 0)], np.nan)
    out["zone"] = zk
    return out


def _affinity(bound: np.ndarray, x: np.ndarray, valid: np.ndarray | None = None) -> np.ndarray:
    """As-of slope of each pair's binding on a condition: aff[j, k] uses days < j only. `bound` (D, 24, K)
    bool, `x` (D, 24) or (D, 24, K), `valid` (D, 24) the observed slots (others count for nothing). Shrunk toward 0
    with n_bound / (n_bound + 20)."""
    D, _, K = bound.shape
    xx = x[:D] if x.ndim == 3 else np.broadcast_to(x[:D, :, None], (D, 24, K))
    good = np.isfinite(xx)
    if valid is not None:
        good = good & valid[:D, :, None]
    xz = np.where(good, xx, 0.0)
    y = bound.astype(float) * good
    n = good.sum(1).astype(float)  # (D, K)
    sx, sxx = xz.sum(1), (xz * xz).sum(1)
    sy, sxy = y.sum(1), (xz * y).sum(1)
    c = lambda a: np.vstack([np.zeros((1, K)), np.cumsum(a, 0)[:-1]])  # noqa: E731 - sums over days < j
    N, SX, SXX, SY, SXY = c(n), c(sx), c(sxx), c(sy), c(sxy)
    with np.errstate(invalid="ignore", divide="ignore"):
        var = SXX - SX * SX / N
        cov = SXY - SX * SY / N
        slope = np.where((N > 48) & (var > 1e-9), cov / var, 0.0)
    return np.nan_to_num(slope * SY / (SY + 20.0))


@dataclass
class Features:
    rows_day: np.ndarray  # day index per row
    rows_he: np.ndarray  # 0..23
    rows_k: np.ndarray  # pair index
    X: dict[str, np.ndarray]
    y: np.ndarray  # bound (bool), NaN-free; False on the unpublished next day
    sp: np.ndarray  # actual shadow price (0 if not bound)
    cls: np.ndarray  # as-of pair class: 2 chronic (≥5 of 7 days), 1 episodic (1-4), 0 new or dormant
    seen: np.ndarray  # the pair bound on some day before the target: a classifier candidate
    # the row's label was observed (`Panel.observed`): only these are trained on or scored; False on the next day
    valid: np.ndarray = field(default=None)

    def __post_init__(self):
        if self.valid is None:
            self.valid = np.ones(len(self.y), bool)


def _nth_latest(ow: np.ndarray, n: int) -> np.ndarray:
    """(24,) per hour, the window index of the n-th most recent observed slot (n = 1: the latest), −1 if there is none.
    `ow` (LAGS, 24) observed, oldest first."""
    rev = ow[::-1]
    hit = (np.cumsum(rev, 0) == n) & rev
    return np.where(hit.any(0), len(ow) - 1 - hit.argmax(0), -1)


def _at(a: np.ndarray, idx: np.ndarray) -> np.ndarray:
    """(24, nk) a[idx[h], h] for a (LAGS, 24, nk), 0 where idx is −1."""
    out = a[np.maximum(idx, 0), np.arange(24)]
    return np.where((idx >= 0)[:, None], out, 0)


def features(p: Panel, day_ix: list[int], include_actual: bool = False) -> Features:
    """Feature rows for target days `day_ix` (indices into p.days; len(p.days) = the next day). Candidates are
    pairs that bound on some day before the target; with `include_actual`, pairs that bind on the target day
    are added too (for scoring shadow prices given binding).

    Only observed slots (`Panel.observed`) count as evidence: the lag features read the latest observed slots at each
    hour (yesterday's, when it was observed), the frequencies are over the observed slots of the last 7 days, and a
    row whose own slot was not observed has `valid` False (its `y` is unknown, never "did not bind")."""
    D, _, K = p.sp.shape
    bound = p.sp > 0
    obs = p.observed
    obs_day = obs.any(1)  # (D,) the day has a report
    cond = _cond_matrix(p)
    aff = {x: _affinity(bound, cond[x], obs) for x in cond}
    obs1 = np.vstack([obs, np.ones((1, 24), bool)])
    for x in aff:  # the next day's affinity: all labelled days
        aff[x] = np.vstack([aff[x], _affinity(np.concatenate([bound, np.zeros((1, 24, K), bool)]), cond[x], obs1)[-1:]])
    lsp = np.log1p(p.sp)
    ever_before = np.vstack([np.zeros((1, K), bool), np.cumsum(bound.any(1), 0) > 0])  # (D+1, K)
    dayany = bound.any(1)  # (D, K)
    cols: dict[str, list] = {k: [] for k in set(B_FEATURES + SP_FEATURES)}
    rd, rh, rk, ry, rsp, rcls, rseen, rvalid = [], [], [], [], [], [], [], []
    for t in day_ix:
        if t < LAGS:
            continue
        cand = ever_before[t].copy()
        if include_actual and t < D:
            cand |= dayany[t]
        ks = np.flatnonzero(cand)
        if ks.size == 0:
            continue
        nk = ks.size
        b = bound[t - LAGS:t][:, :, ks]  # (7, 24, nk), oldest first
        w = lsp[t - LAGS:t][:, :, ks]
        ow, od = obs[t - LAGS:t], obs_day[t - LAGS:t]  # (7, 24), (7,) observed
        # a fully observed window reads exactly as before: latest = yesterday, second = two days ago, oldest = T−7
        i1, i2 = _nth_latest(ow, 1), _nth_latest(ow, 2)
        i7 = np.where(ow.any(0), ow.argmax(0), -1)
        jd = int(LAGS - 1 - od[::-1].argmax()) if od.any() else -1  # the latest day with a report
        f7d = dayany[t - LAGS:t][:, ks][od].mean(0) if od.any() else np.zeros(nk)
        hh = np.arange(24)
        cls = np.where(f7d >= 5 / 7 - 1e-9, 2, np.where(f7d > 0, 1, 0))
        grid = lambda a: np.broadcast_to(a, (24, nk)).reshape(-1)  # noqa: E731 - (24, nk) row order: hour-major
        b1 = _at(b, i1).astype(bool)
        nobs = ow.sum(0)[:, None]
        vals = {
            "b1": b1, "b2": _at(b, i2), "b7": _at(b, i7), "f7h": (b * ow[:, :, None]).sum(0) / np.maximum(nobs, 1),
            "f7d": np.broadcast_to(f7d, (24, nk)),
            "b1any": np.broadcast_to(b[jd].any(0) if jd >= 0 else np.zeros(nk, bool), (24, nk)),
            "b1nb": np.maximum(np.vstack([b1[1:], np.zeros((1, nk), bool)]), np.vstack([np.zeros((1, nk), bool), b1[:-1]])),
            "lsp1": _at(w, i1),
        }
        nb = b.sum((0, 1))
        lsp7 = np.where(nb > 0, w.sum((0, 1)) / np.maximum(nb, 1), 0.0)
        vals["lsp7"] = np.broadcast_to(lsp7, (24, nk))
        # the most recent SP at this hour in the last 7 days, else the 7-day mean when bound
        last = np.zeros((24, nk))
        for j in range(LAGS):
            last = np.where(b[j], w[j], last)
        vals["lsplast"] = np.where(b.any(0), last, lsp7[None, :])
        hist = max(t, 1)
        vals["fall"] = np.broadcast_to(dayany[:t][obs_day[:t]][:, ks].mean(0) if obs_day[:t].any() else np.zeros(nk), (24, nk))
        lastday = np.where(dayany[:t][:, ks].any(0), t - 1 - np.argmax(dayany[:t][:, ks][::-1], 0), -999)
        vals["recency"] = np.broadcast_to(np.log1p(np.where(lastday >= 0, t - lastday, hist + 30)), (24, nk))
        dlf = cond["lf"][t] - cond["lf"][t - 1]
        dnet = cond["net_load"][t] - cond["net_load"][t - 1]
        vals["dlf"] = np.broadcast_to(np.nan_to_num(dlf)[:, None], (24, nk))
        vals["dnet"] = np.broadcast_to(np.nan_to_num(dnet)[:, None], (24, nk))
        lvl = cond["lf"][t] - np.nanmean(cond["lf"][max(0, t - LAGS):t], 0)
        vals["lvl_lf"] = np.broadcast_to(np.nan_to_num(lvl)[:, None], (24, nk))
        for x in COND_FEATURES + ["zone"]:
            xt = cond[x][t] if cond[x].ndim == 2 else cond[x][t][:, ks]
            xp = cond[x][t - 1] if cond[x].ndim == 2 else cond[x][t - 1][:, ks]
            hist_x = cond[x][max(0, t - LAGS):t] if cond[x].ndim == 2 else cond[x][max(0, t - LAGS):t][:, :, ks]
            with np.errstate(invalid="ignore"):
                import warnings

                with warnings.catch_warnings():
                    warnings.simplefilter("ignore", RuntimeWarning)
                    mean_x = np.nanmean(hist_x, 0)
            dx = np.nan_to_num(xt - xp)
            lx = np.nan_to_num(xt - mean_x)
            if dx.ndim == 1:
                dx, lx = dx[:, None], lx[:, None]
            a = aff[x][t][ks][None, :]
            vals[f"aff_d_{x}"] = a * dx
            vals[f"aff_l_{x}"] = a * lx
        tday = p.days[0] + dt.timedelta(days=t)
        vals["hsin"] = np.broadcast_to(np.sin(2 * np.pi * (hh + 1) / 24)[:, None], (24, nk))
        vals["hcos"] = np.broadcast_to(np.cos(2 * np.pi * (hh + 1) / 24)[:, None], (24, nk))
        vals["evening"] = np.broadcast_to(((hh + 1 >= EVENING[0]) & (hh + 1 <= EVENING[1]))[:, None], (24, nk))
        vals["weekend"] = np.full((24, nk), float(tday.weekday() >= 5))
        doy = tday.timetuple().tm_yday
        vals["ssin"] = np.full((24, nk), np.sin(2 * np.pi * doy / 365.25))
        vals["scos"] = np.full((24, nk), np.cos(2 * np.pi * doy / 365.25))
        inf = p.info.iloc[ks]
        vals["hv"] = np.broadcast_to((inf.kv.fillna(0).to_numpy() >= 300)[None, :], (24, nk))
        vals["base"] = np.broadcast_to((inf.kind == "base").to_numpy()[None, :], (24, nk))
        vals["iface"] = np.broadcast_to((inf.kind == "interface").to_numpy()[None, :], (24, nk))
        lim = p.limit[:t][:, :, ks]
        with np.errstate(invalid="ignore"):
            import warnings

            with warnings.catch_warnings():
                warnings.simplefilter("ignore", RuntimeWarning)
                lastlim = np.nanmedian(lim[-LAGS:].reshape(-1, nk), 0)
        vals["loglim"] = np.broadcast_to(np.log1p(np.nan_to_num(np.abs(lastlim), nan=100.0))[None, :], (24, nk))
        for c in cols:
            cols[c].append(grid(np.asarray(vals[c], float)))
        rd.append(np.full(24 * nk, t))
        rh.append(np.repeat(hh, nk))
        rk.append(np.tile(ks, 24))
        if t < D:
            ry.append(bound[t][:, ks].reshape(-1))
            rsp.append(p.sp[t][:, ks].reshape(-1).astype(float))
            rvalid.append(np.repeat(obs[t], nk))
        else:
            ry.append(np.zeros(24 * nk, bool))
            rsp.append(np.zeros(24 * nk))
            rvalid.append(np.zeros(24 * nk, bool))
        rcls.append(np.tile(cls, 24))
        rseen.append(np.tile(ever_before[t][ks], 24))
    cat = lambda v, dt_=float: np.concatenate(v) if v else np.zeros(0, dt_)  # noqa: E731
    return Features(cat(rd, int), cat(rh, int), cat(rk, int), {c: cat(v) for c, v in cols.items()}, cat(ry, bool), cat(rsp),
                    cat(rcls, int), cat(rseen, bool), cat(rvalid, bool))


# ---- models -------------------------------------------------------------------------------------------
def _design(F: Features, names: list[str], sel: np.ndarray | None = None) -> np.ndarray:
    X = np.column_stack([F.X[n] for n in names])
    return X if sel is None else X[sel]


@dataclass
class Logistic:
    names: list[str]
    mu: np.ndarray
    sd: np.ndarray
    w: np.ndarray
    threshold: float = 0.5

    def predict(self, X: np.ndarray) -> np.ndarray:
        z = ((X - self.mu) / self.sd) @ self.w[1:] + self.w[0]
        return 1.0 / (1.0 + np.exp(-np.clip(z, -30, 30)))


def fit_logistic(X: np.ndarray, y: np.ndarray, l2: float = 1.0) -> Logistic:
    mu, sd = X.mean(0), X.std(0)
    sd[sd < 1e-9] = 1.0
    Z = (X - mu) / sd
    Z1 = np.column_stack([np.ones(len(Z)), Z])
    yf = y.astype(float)
    n = len(yf)
    pen = np.r_[0.0, np.full(Z.shape[1], l2)]

    def f(w):
        z = Z1 @ w
        ll = np.logaddexp(0, z) - yf * z
        pz = 1 / (1 + np.exp(-np.clip(z, -30, 30)))
        g = Z1.T @ (pz - yf) / n + pen * w / n
        return ll.mean() + 0.5 * (pen * w * w).sum() / n, g

    p0 = np.clip(yf.mean(), 1e-4, 1 - 1e-4)
    w0 = np.r_[np.log(p0 / (1 - p0)), np.zeros(Z.shape[1])]
    r = minimize(f, w0, jac=True, method="L-BFGS-B", options={"maxiter": 400})
    m = Logistic([], mu, sd, r.x)
    # decision threshold: the F1-maximising cut on the training rows
    pr = m.predict(X)
    m.threshold = best_threshold(pr, y)
    return m


def best_threshold(p: np.ndarray, y: np.ndarray) -> float:
    if not y.any():
        return 0.5
    order = np.argsort(-p)
    ys = y[order]
    tp = np.cumsum(ys)
    k = np.arange(1, len(ys) + 1)
    f1 = 2 * tp / (k + y.sum())
    j = int(np.argmax(f1))
    return float(p[order][j])


@dataclass
class Ridge:
    mu: np.ndarray
    sd: np.ndarray
    w: np.ndarray
    b: float

    def predict(self, X: np.ndarray) -> np.ndarray:
        return ((X - self.mu) / self.sd) @ self.w + self.b


def fit_ridge(X: np.ndarray, y: np.ndarray, alpha: float = 1.0) -> Ridge:
    mu, sd = X.mean(0), X.std(0)
    sd[sd < 1e-9] = 1.0
    Z = (X - mu) / sd
    b = float(y.mean())
    A = Z.T @ Z + alpha * np.eye(Z.shape[1])
    w = np.linalg.solve(A, Z.T @ (y - b))
    return Ridge(mu, sd, w, b)


SEASON_MIN_DAYS = 90  # with less history, the season terms only learn the sample's drift


@dataclass
class LayerBModel:
    clf: Logistic
    reg: Ridge
    b_names: list[str]
    sp_names: list[str]
    trained_days: int
    train_from: dt.date
    train_to: dt.date

    def p_bind(self, F: Features) -> np.ndarray:
        return np.where(F.seen, self.clf.predict(_design(F, self.b_names)), 0.0)

    def sp_if_bound(self, F: Features) -> np.ndarray:
        return np.expm1(np.clip(self.reg.predict(_design(F, self.sp_names)), 0, np.log1p(5000)))


def train(p: Panel, until: int, train_rows: Features | None = None) -> LayerBModel | None:
    """Fit both models on every labelled target day before index `until`: the classifier on candidate rows
    (pairs seen binding before the row's day), the shadow-price ridge on every binding row; never on a slot that was
    not observed."""
    F = train_rows if train_rows is not None else features(p, list(range(LAGS, until)), include_actual=True)
    sel = (F.rows_day < until) & F.valid
    if sel.sum() == 0 or not F.y[sel].any():
        return None
    days = np.unique(F.rows_day[sel])
    names = list(B_FEATURES)
    if days[-1] - days[0] + 1 < SEASON_MIN_DAYS:
        names = [n for n in names if n not in ("ssin", "scos")]
    cs = sel & F.seen
    clf = fit_logistic(_design(F, names, cs), F.y[cs])
    pos = sel & F.y
    reg = fit_ridge(_design(F, SP_FEATURES, pos), np.log1p(F.sp[pos]))
    return LayerBModel(clf, reg, names, list(SP_FEATURES), len(days), p.days[days[0]], p.days[days[-1]])
