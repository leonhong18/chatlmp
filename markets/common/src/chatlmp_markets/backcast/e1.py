"""Rung E1, the network at the point: shift factors and loss factors that reproduce the
published congestion and loss components.

`check_e1(market, spec, e0, constraints)` reads the canonical frame E0 produced (so every market's columns, signs and
clipping are already adapted) and the binding-constraint table, and scores:
- **congestion**: shift factors fitted on the training intervals (`regress`) and the held-out residual (median and
  p99), or, with `method="projection"`, a prior corrected by the minimum-norm projection (ERCOT's DAM, where K > T).
  The projection reproduces whatever it is fitted on, so its test is a second projection fitted on the training
  intervals only, scored on the held-out ones; the shipped shift factors are the projection on every interval.
- **losses**: per-location loss sensitivities ℓ = −loss/energy and the held-out loss residual (`loss_insample` when
  nothing is held out);
- **identifiability**: the constraints whose shift factors the intervals do not pin (a failure unless
  `allow_unidentified`), never-binding and collinear constraints;
- **the single-constraint read-off** wherever one constraint binds alone, and whether each read-off is consistent;
- **coverage**: with a constraint library and the keys a registry maps, the share of shadow-price mass covered.

**What is held out, and what is scored.** The intervals with a binding constraint and those without are held out
separately, every `holdout_every`-th of each, so a day whose constraints bind only in some hours still holds some of
them out. The congestion residual is scored on the observations that carry congestion, published or predicted
(beyond half the rounding): a held-out location-interval with neither is zero against zero, tests nothing, and is
counted in `congestion["trivial"]` instead of diluting the median. A regression fits each location on its own
intervals: a factor they do not identify (`Fit.unidentified_at`, NaN) is named in a note, and a held-out value whose
prediction needs it is counted in `congestion["unpredicted"]`, never scored against a made-up 0; when every held-out
value carrying congestion needs one, nothing is tested, and that is a reason.

**The verdict** (`E1Report.ok`): False when a check fails (`reasons`), including too little to test (constraints
bind, but too few times to hold any of those intervals out); None, "not checked", when the congestion check had
nothing to test (no constraint binds, no held-out observation carries congestion, a projection with nothing held
out, or the check is `report_only`); True otherwise. With `holdout_every=1` the market asks for no hold-out, and a
regression is then tested in sample. `report_only` names checks ("congestion", "losses") that are scored and reported but never a reason, for a
market whose bars are not yet measured; `checked` names the checks that were enforced and had evidence.

Each failure is a sentence in `E1Report.reasons`.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, fields
from typing import Any, Literal

import numpy as np
import pandas as pd

from ..infer.identify import Identifiability
from ..infer.library import ConstraintLibrary
from ..infer.losses import LossFit, fit as fit_losses
from ..infer.panel import pivot, repeated_shadows, shadows
from ..infer.shift import Fit, Projection, holdout_mask, project, readoff, regress
from ..model import Market, Rung, money
from ..model.components import TOLERANCE_SLACK
from .e0 import AREA, INTERVAL, LMP, LOCATION, E0Report, _score_rows
from .scoreboard import HourClassifier, error_stats


SIGN_BEARING = "sign_bearing"  # the optional column of a binding-constraint table: false on a row with no canonical sign
# the optional column: true on a row whose posted sign may be either (a row type that binds both ways, such as a
# phase shifter's): it stays in the fit, and only the sign test passes it by. sign_bearing=false drops a row from the
# fit altogether.
EITHER_SIGN = "either_sign"
REPORT_ONLY = ("congestion", "losses")  # the E1 checks `E1Spec.report_only` can name
MAX_POOL = 31  # the most days `E1Spec.pool_days` fits together


@dataclass(frozen=True)
class E1Spec:
    """How E1 runs for a market. Written into the ladder's "E1" rung config (`E1Spec.from_rung`). Its `by_source` maps
    a price source to the fields, `bars` and `classifier` that differ for it (real time's tolerance is often wider)."""

    method: Literal["regress", "projection"] = "regress"
    offset: bool = False               # an interval-wide congestion term (ERCOT's reference drift)
    anchor: str | None = None          # with offset: the location whose shift factors are zero (default: the
                                       # first area's single-bus reference, when it is a location)
    holdout_every: int = 4             # every n-th interval is held out
    shadow_sign: int = 1               # -1 for a market that posts −μ (NYISO's constraint cost)
    min_mu: float = 1.0                # read-off: shadow prices below this are too small to read
    min_energy: float = 1.0            # loss factors: energy prices below this do not identify ℓ
    rounding: float = 0.01
    congestion_median: float = 0.01    # bars on the congestion residual (in the market's currency)
    congestion_p99: float = 0.05
    losses: bool = True                # score loss factors (False where the price has no loss term: ERCOT)
    loss_median: float = 0.01
    loss_p99: float = 0.05
    allow_unidentified: bool = False
    coverage_min: float | None = None  # the least share of shadow-price mass a registry must map
    penalty_tolerance: float = 0.005   # per MW, in the market's currency: a posted shadow price within this of a penalty band's price was set by it
    report_only: tuple[str, ...] = ()  # "congestion", "losses": scored and reported, never a reason (bars not yet measured)
    pool_days: int = 1                 # a day's shift factors are fitted on it and the pool_days − 1 price days before it
                                       # (`check_e1(before=)`), and tested on its own held-out intervals only

    def __post_init__(self):
        if isinstance(self.report_only, str):
            raise ValueError("E1Spec: report_only is a list of checks, not one string")
        ro = tuple(self.report_only)
        unknown = sorted(set(ro) - set(REPORT_ONLY))
        if unknown:
            raise ValueError(f"E1Spec: report_only names {unknown}; the checks it can name are {list(REPORT_ONLY)}")
        object.__setattr__(self, "report_only", ro)
        if isinstance(self.pool_days, bool) or not isinstance(self.pool_days, int) or not 1 <= self.pool_days <= MAX_POOL:
            raise ValueError(f"E1Spec: pool_days is a whole number of days from 1 to {MAX_POOL}, not {self.pool_days!r}")

    @classmethod
    def from_config(cls, cfg: Mapping[str, Any]) -> "E1Spec":
        names = {f.name for f in fields(cls)}
        unknown = set(cfg) - names - {"bars", "classifier", "by_source"}
        if unknown:
            raise ValueError(f"E1 config: unknown keys {sorted(unknown)}; known: {sorted(names)}")
        return cls(**{k: v for k, v in cfg.items() if k in names})

    @classmethod
    def from_rung(cls, rung: Rung, source: str | None = None) -> "E1Spec":
        cfg = dict(rung.config)
        return cls.from_config({**cfg, **dict(dict(cfg.get("by_source") or {}).get(source) or {})})


def e1_spec(market: Market, source: str | None = None) -> E1Spec:
    """The E1 spec of a market's ladder, with that price source's overrides (`by_source`)."""
    for r in market.ladder:
        if r.id == "E1":
            return E1Spec.from_rung(r, source)
    return E1Spec()


@dataclass(frozen=True)
class E1Report:
    market: str
    method: str
    intervals: int
    locations: int
    constraints: int
    congestion: dict
    loss: dict | None
    identifiability: Identifiability
    readoff: pd.DataFrame = field(repr=False, compare=False)
    fit: Fit | Projection = field(repr=False, compare=False)
    losses: LossFit | None = field(repr=False, compare=False, default=None)
    coverage: dict | None = None
    reasons: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()
    errors: pd.DataFrame = field(repr=False, compare=False, default_factory=pd.DataFrame)
    canonical: pd.DataFrame = field(repr=False, compare=False, default_factory=pd.DataFrame)
    currency: str = "USD"
    checked: tuple[str, ...] = ()  # the checks enforced with evidence: "congestion", "losses"

    @property
    def ok(self) -> bool | None:
        """False when a check failed (too little to test is a failure); None ("not checked") when the congestion check
        had nothing to test or is report-only; True otherwise."""
        if self.reasons:
            return False
        return True if "congestion" in self.checked else None

    def shift_factors(self) -> pd.DataFrame:
        f = self.fit
        return pd.DataFrame([{"location": loc, "constraint": k, "sf": float(f.sf[i, j])}
                             for i, loc in enumerate(f.locations) for j, k in enumerate(f.keys)])

    def summary(self) -> str:
        c = self.congestion
        verdict = {True: "pass", False: "FAIL", None: "not checked"}[self.ok]
        head = (f"E1 {self.market} ({self.method}): {verdict}; {self.intervals} intervals, "
                f"{self.locations} locations, {self.constraints} constraints; congestion {c.get('scope')} median "
                f"{money(self.currency, c.get('median', float('nan')), '.4f')}, p99 "
                f"{money(self.currency, c.get('p99', float('nan')), '.4f')}")
        return "\n".join([head, *(f"  - {r}" for r in self.reasons), *(f"  · {n}" for n in self.notes)])

    def rows_for_scoreboard(self, classifier: HourClassifier | None = None,
                            binding: Mapping[Any, int] | None = None) -> pd.DataFrame:
        return _score_rows("E1", self.errors, self.canonical, classifier, binding,
                           pd.DataFrame(columns=[INTERVAL, "energy"]))


def _default_anchor(market: Market, locations: tuple[str, ...]) -> str | None:
    for a in market.areas:
        for ref in (a.reference_rt, a.reference_da):
            if ref.kind == "bus" and ref.bus in locations:
                return ref.bus
    return None


def _bar_reason(what: str, scope: str, st: dict, med_bar: float, p99_bar: float, worst: str, currency: str = "USD") -> str | None:
    if st.get("n", 0) == 0:
        return f"{what}: no {scope} values to score"
    bad = []
    if st["median"] > med_bar + TOLERANCE_SLACK:
        bad.append(f"median {money(currency, st['median'], '.4f')} > {money(currency, med_bar, 'g')}")
    if st["p99"] > p99_bar + TOLERANCE_SLACK:
        bad.append(f"p99 {money(currency, st['p99'], '.4f')} > {money(currency, p99_bar, 'g')}")
    if not bad:
        return None
    return f"{what}: {scope} residual {' and '.join(bad)} over {st['n']} location-intervals ({worst})"


def _says_no(v: Any) -> bool:
    """A flag cell that says no: blank means yes, so a table that fills only the exceptions reads as written."""
    if isinstance(v, str):
        return v.strip().lower() in ("0", "false", "f", "n", "no")
    return False if v is None or pd.isna(v) else not bool(v)


def _says_yes(v: Any) -> bool:
    """A flag cell that says yes: blank means no (`either_sign` marks the exceptions)."""
    if isinstance(v, str):
        return v.strip().lower() in ("1", "true", "t", "y", "yes")
    return False if v is None or pd.isna(v) else bool(v)


def check_e1(market: Market, spec: E1Spec, e0: E0Report | pd.DataFrame, constraints: pd.DataFrame, *,
             prior: pd.DataFrame | np.ndarray | None = None, exclude: pd.Series | None = None,
             library: ConstraintLibrary | None = None, mapped: Iterable[str] | None = None,
             interval: str = INTERVAL, key: str = "constraint", shadow: str = "shadow_price",
             before: Sequence[tuple[E0Report | pd.DataFrame, pd.DataFrame | None]] = ()) -> E1Report:
    """Rung E1 on the canonical frame of an E0 report (or a canonical frame) and the binding-constraint table (one
    row per interval and binding constraint, μ in the market's posted sign; a row whose optional `sign_bearing` cell is
    false is left out, since its posted sign says nothing about μ; a row whose optional `either_sign` cell is true stays
    in the fit and is passed by the sign test only). `exclude` marks canonical rows that are
    not congestion observations (default: the E0 report's clipped rows). `prior` (method "projection") is a
    location × constraint table of shift factors (columns location, constraint, sf), or an N × K array whose rows and
    columns follow the report's order: locations and constraint ids sorted as text (prefer the table).

    `before` pools earlier days (`E1Spec.pool_days`; the generic ops pass the price days before this one): each an
    (E0 report or canonical frame, binding-constraint table) pair whose intervals precede this day's. Their intervals
    train the fit and are never held out or scored, so a day with more binding constraints than training hours can be
    pinned, and the report (residuals, reasons, counts) is this day's alone."""
    canon = e0.canonical if isinstance(e0, E0Report) else e0
    if exclude is None and isinstance(e0, E0Report):
        exclude = e0.clipped
    for c in (INTERVAL, LOCATION, "congestion"):
        if c not in canon:
            raise ValueError(f"E1 {market.id}: the canonical frame lacks {c!r} (run E0 first, or give the column)")
    reasons: list[str] = []
    notes: list[str] = []
    own_canon = canon
    own_ivs = pd.Index(pd.unique(canon[INTERVAL]))
    canon, exclude, constraints, pooled_days = _pool(canon, exclude, constraints, before, own_ivs, interval)
    if SIGN_BEARING in constraints:
        off = constraints[SIGN_BEARING].map(_says_no).to_numpy(dtype=bool)
        if off.any():
            names = sorted(set(constraints.loc[off, key].astype(str)))
            notes.append(f"{int(off.sum())} binding row(s) of {', '.join(names[:5])} left out: the market marks them as "
                         "having no canonical sign")
            constraints = constraints[~off]
    either = None  # the rows marked either_sign: in the fit, out of the sign test
    if EITHER_SIGN in constraints:
        yes = constraints[EITHER_SIGN].map(_says_yes).to_numpy(dtype=bool)
        if yes.any():
            either = yes
            names = sorted(set(constraints.loc[yes, key].astype(str)))
            notes.append(f"{int(yes.sum())} binding row(s) of {', '.join(names[:5])} kept in the fit with no sign test: "
                         "the market marks them as posting either sign")
    intervals = tuple(sorted(canon[INTERVAL].unique()))
    Yp = pivot(canon, "congestion", intervals=intervals)
    locs = Yp.locations
    table = constraints.rename(columns={interval: INTERVAL, key: "constraint", shadow: "shadow_price"})
    found = repeated_shadows(table)
    # an earlier pooled day's repeats are that day's reason; unpooled, every repeat is this day's
    rep = [x for x in found if not (pooled_days and x[0] < own_ivs.min())]
    if rep:  # summed, the repeats would double those shadow prices; which row is meant is the market's to say
        names = sorted({k for _, k in rep})
        reasons.append(f"binding constraints: {len(rep)} interval-constraint pair(s) repeat in the table "
                       f"({', '.join(names[:5])}; first at {rep[0][0]}), as a second run or a file read twice "
                       "would; give one row per interval and constraint. The repeats are left out of this score, "
                       "never summed")
    if found:
        table = table.drop_duplicates(subset=[INTERVAL, "constraint"], keep="first")
    S = shadows(table, intervals, sign=spec.shadow_sign)
    keys, M = S.keys, S.values
    T, N, K = len(intervals), len(locs), len(keys)
    ex = None
    if exclude is not None and bool(np.any(exclude)):
        ex = pivot(canon.assign(_x=np.asarray(exclude, dtype=float)), "_x", intervals=intervals,
                   locations=locs).values > 0.5
        notes.append(f"{int(ex.sum())} location-intervals left out as not congestion observations (clipped prices)")
    binding = (np.abs(M) > 0).any(axis=1) if K else np.zeros(T, dtype=bool)
    own = pd.Index(intervals).isin(own_ivs)  # this day's intervals; the rest are pooled days', training only
    T_own = int(own.sum())
    train = np.ones(T, dtype=bool)
    train[own] = _holdout(binding[own], spec.holdout_every)
    held = ~train
    if not held.any():
        why = (f"holdout_every={spec.holdout_every} holds nothing out" if not spec.holdout_every or spec.holdout_every <= 1
               else f"{T_own} intervals leave none to hold out at holdout_every={spec.holdout_every}")
        notes.append(f"no interval is held out ({why}): the residuals are in-sample")
    rows_t = held if held.any() else own  # the intervals scored: this day's
    if pooled_days:
        notes.append(f"pooled (E1Spec.pool_days={spec.pool_days}): the shift factors are fitted on {T - T_own} "
                     f"intervals of {pooled_days} earlier day(s), from {pd.Timestamp(min(intervals)).isoformat()}, and "
                     "this day's training intervals; only this day's held-out intervals are scored")
    scope = "held-out" if held.any() else "in-sample"
    ivs = np.asarray(intervals, dtype=object)[rows_t]
    checked: list[str] = []

    # The sign test reads each sign-bearing row's own μ: a row marked either_sign is passed by (its μ stays in the fit),
    # and a repeated row, left out of the fit above, is still read, so it never hides a wrong sign by summing.
    mu = spec.shadow_sign * pd.to_numeric(constraints[shadow], errors="coerce").to_numpy(dtype=float)
    negative = (mu < 0) & constraints[interval].isin(own_ivs).to_numpy(dtype=bool)
    if either is not None:
        negative &= ~either
    if np.any(negative):
        neg = sorted(set(constraints.loc[negative, key].astype(str)))
        rows = f"{', '.join(neg[:5])}{f' and {len(neg) - 5} more' if len(neg) > 5 else ''}"
        exempt = (f"if a row type posts either sign by design (a market-area or phase-shifter row), mark those rows "
                  f"{EITHER_SIGN}=true: they stay in the fit and skip this test ({SIGN_BEARING}=false would drop them "
                  f"from the fit and lose their information); otherwise it is a sign fault in the rows or the adapter")
        if spec.shadow_sign < 0:  # the market's sign is already in force: these rows post the other sign
            advice = f"this market's shadow_sign is already -1 (keep it): these rows post the other sign from the rest; {exempt}"
        else:
            advice = f"a market that posts −μ on every row needs shadow_sign=-1; {exempt}"
        reasons.append(f"shadow prices: {rows} have negative canonical shadow prices; {advice}")

    # congestion
    Y = Yp.values.copy()
    if ex is not None:
        Y[ex] = np.nan
    worst = ""
    if spec.method == "regress":
        anchor = spec.anchor or (_default_anchor(market, locs) if spec.offset else None)
        if spec.offset and anchor is None:
            raise ValueError(f"E1 {market.id}: offset=True needs an anchor location (E1Spec.anchor)")
        f = regress(Y, M, keys, locs, train=train, offset=spec.offset, anchor=anchor)
        res = f.residual[rows_t]
        ident = f.identifiability
        # a published value whose prediction needs a factor its location's training values do not identify
        unknown = np.isfinite(Y[rows_t]) & ~np.isfinite(f.predict(M[rows_t]))
    else:
        if prior is None:
            raise ValueError(f"E1 {market.id}: method 'projection' needs a prior")
        P0 = _prior_matrix(prior, locs, keys)
        f = project(P0, Y, M, keys, locs)  # the shift factors shipped: every interval reproduced
        ident = f.identifiability
        unknown = np.zeros((int(rows_t.sum()), N), dtype=bool)  # a factor a projection does not pin keeps its prior
        if held.any():  # the test: a projection that never saw the held-out intervals
            cv = project(P0, Y[train], M[train], keys, locs)
            res = Y[held] - (-(M[held] @ cv.sf.T))
        else:
            res = f.residual
        notes.append(f"projection: {f.pinned} of {K} directions pinned by {T} intervals; the rest keep the prior")
        if f.left_at_prior:
            at = sorted({loc for loc, _ in f.left_at_prior})
            eg = ", ".join(f"{loc}/{k}" for loc, k in f.left_at_prior[:5])
            notes.append(f"projection: at {len(at)} location(s) with values missing, {len(f.left_at_prior)} factor(s) "
                         f"the intervals pin elsewhere keep their prior, with no value where the constraint binds "
                         f"(location/constraint: {eg})")
    # the observations that carry congestion, published or predicted: a value zero against zero tests nothing
    pub = Y[rows_t]
    half = spec.rounding / 2 + 1e-9
    fin = np.isfinite(res)
    carries = fin & ((np.abs(np.nan_to_num(pub)) > half) | (np.abs(np.nan_to_num(pub - res)) > half))
    blind = unknown & (np.abs(np.nan_to_num(pub)) > half)  # published congestion no identified factor can predict
    if spec.method == "regress" and f.unidentified_at:
        at = sorted({loc for loc, _ in f.unidentified_at})
        eg = ", ".join(f"{loc}/{k}" for loc, k in f.unidentified_at[:5])
        lost = f"; {int(unknown.sum())} {scope} value(s) that need one cannot be predicted and are not scored" \
            if unknown.any() else ""
        notes.append(f"identifiability: at {len(at)} location(s) with values missing or left out, "
                     f"{len(f.unidentified_at)} factor(s) are not identified (NaN): the location has no value in the "
                     f"training intervals where the constraint binds, or only where it binds with others in step "
                     f"(location/constraint: {eg}){lost}")
    scored = np.where(carries, res, np.nan)
    flat = scored[np.isfinite(scored)]
    cst = error_stats(flat)
    heldout_binding = int((binding & held).sum())
    in_sample_asked = not spec.holdout_every or spec.holdout_every <= 1  # the market asked for no hold-out
    # A projection reproduces whatever it is fitted on, so only a held-out residual tests it; a regression asked to
    # run in sample is tested there (one set of shift factors must explain every interval).
    tested = bool(carries[binding[rows_t]].any()) and (
        scope == "held-out" or (in_sample_asked and spec.method == "regress"))
    binds_today = bool((binding & own).any())  # this day's: a pooled earlier day's binding tests nothing here
    too_few = binds_today and heldout_binding == 0 and not in_sample_asked
    if len(flat):
        ti, li = np.unravel_index(np.nanargmax(np.abs(np.where(np.isfinite(scored), scored, 0))), scored.shape)
        worst = f"worst {locs[li]} at {ivs[ti]}, residual {scored[ti, li]:+.4f}"
    err_rows = [pd.DataFrame({INTERVAL: np.repeat(ivs, N), "metric": f"congestion_{scope.replace('-', '')}",
                              "error": scored.reshape(-1)}).dropna()]
    enforced = "congestion" not in spec.report_only
    r = _bar_reason("congestion", scope, cst, spec.congestion_median, spec.congestion_p99, worst, market.currency) \
        if len(flat) else None
    ro = readoff(Y, M, keys, locs, min_mu=spec.min_mu, rounding=spec.rounding)
    if too_few and enforced:  # constraints bound, too few times to hold any out: too little to test is not a pass
        reasons.append(f"holdout: only {int((binding & own).sum())} of {T_own} intervals have a binding constraint, which leaves "
                       f"none to hold out at holdout_every={spec.holdout_every}: the shift factors are not tested out "
                       "of sample")
    if r and enforced:
        bad = ro[~ro.consistent] if len(ro) else ro
        if len(bad):
            r += (f"; the single-constraint read-off varies beyond rounding for {len(bad)} of {len(ro)} (constraint, "
                  f"location) pairs (e.g. {bad.iloc[0].constraint} at {bad.iloc[0].location}, spread "
                  f"{bad.iloc[0].spread:.4f}), so the shift factors moved within the sample (a topology change?) or "
                  "a binding constraint is missing from the table")
        reasons.append(r)
    else:
        if not enforced:
            said = r or f"{scope} residual within the bars over {cst.get('n', 0)} observations"
            notes.append(f"congestion: report-only (E1Spec.report_only), never a reason: {said}")
        elif not tested and not too_few and blind[binding[rows_t]].any():
            # held-out congestion exists, but only where a factor is not identified: too little to test, not a pass
            eg = ", ".join(f"{loc}/{k}" for loc, k in f.unidentified_at[:5])
            reasons.append(f"congestion: every {scope} value that carries published congestion ({int(blind.sum())}) "
                           f"needs a factor that is not identified ({eg}): those locations have no value in the "
                           "training intervals where the constraint binds, so the shift factors are not tested out of "
                           "sample")
        elif not tested and not too_few:
            if K == 0 or not binds_today:
                why = "no constraint binds in these intervals, so there is no shift factor to test"
            elif scope == "in-sample" and spec.method == "projection":
                why = "nothing is held out, and the projection reproduces every interval it is fitted on"
            else:
                why = f"no {scope} observation carries congestion, published or predicted"
            notes.append(f"congestion: not checked: {why}")
        if len(ro) and (~ro.consistent).any():
            notes.append(f"read-off: {int((~ro.consistent).sum())} of {len(ro)} (constraint, location) pairs vary "
                         "beyond rounding")
    if enforced and (tested or r):
        checked.append("congestion")
    # Pooled, only the constraints that bind on this day are its own to pin: one that bound only on an earlier day is
    # in the fit for that day's sake, and its identifiability is that day's reason.
    unpinned = list(ident.unidentified)
    if pooled_days and unpinned:
        today = {keys[j] for j in np.flatnonzero((M[own] != 0).any(axis=0))} if K else set()
        earlier = [k for k in unpinned if k not in today]
        unpinned = [k for k in unpinned if k in today]
        if earlier:
            notes.append(f"identifiability: {len(earlier)} constraint(s) that bind only on the pooled earlier day(s) "
                         f"are not identified ({', '.join(sorted(earlier)[:5])}): they are that day's reason, not this one's")
    if unpinned and not spec.allow_unidentified and spec.method == "regress":
        if pooled_days:
            why = (f"{ident.constraints} constraints against {ident.intervals} intervals" if ident.constraints >
                   ident.intervals else "their shadow prices are linearly dependent")
            said = (f"identifiability: shift factors of {', '.join(sorted(unpinned))}, which bind on this day, are not "
                    f"identified (rank {ident.rank} of {ident.constraints}: {why}); use a prior and the projection, or "
                    "more intervals")
        else:
            said = "identifiability: " + next(x for x in ident.flags() if "not identified" in x)
        if ident.constraints > ident.intervals:  # the day is too short, not its prices inconsistent
            if pooled_days:
                more = f"even with {pooled_days} earlier day(s) pooled (E1Spec.pool_days={spec.pool_days}): pool more days"
            elif spec.pool_days > 1:
                more = f"and no earlier day with prices was there to pool (E1Spec.pool_days={spec.pool_days})"
            else:
                more = "in one day: set E1Spec.pool_days to fit each day together with the days before it"
            said += f"; that is too few hours to pin every binding constraint's shift factors {more}"
        reasons.append(said)
    for x in ident.flags():
        if "not identified" not in x:
            notes.append(f"identifiability: {x}")

    # losses
    lst, lfit = None, None
    if spec.losses:
        if "loss" not in canon or "energy" not in canon:
            reasons.append("losses: the canonical frame has no loss or energy component; set losses=False for a "
                           "market whose price has no loss term")
        else:
            L = pivot(canon, "loss", intervals=intervals, locations=locs).values
            E = pivot(canon, "energy", intervals=intervals, locations=locs).values
            lfit = fit_losses(L, E, locs, train=train, min_energy=spec.min_energy, exclude=ex)
            lres = lfit.residual[rows_t]
            lflat = lres[np.isfinite(lres)]
            lst = error_stats(lflat)
            lw = ""
            if len(lflat):
                ti, li = np.unravel_index(np.nanargmax(np.abs(np.where(np.isfinite(lres), lres, 0))), lres.shape)
                lw = f"worst {locs[li]} at {ivs[ti]}, residual {lres[ti, li]:+.4f}"
            lr = _bar_reason("losses", scope, lst, spec.loss_median, spec.loss_p99, lw, market.currency)
            if "losses" in spec.report_only:
                said = lr or f"{scope} residual within the bars over {lst.get('n', 0)} values"
                notes.append(f"losses: report-only (E1Spec.report_only), never a reason: {said}")
            else:
                if lr:
                    reasons.append(lr + "; loss factors that follow the flow pattern need a loss model, not a constant")
                if lst.get("n", 0):
                    checked.append("losses")
            if lfit.unidentified:
                notes.append(f"losses: no identified value at {len(lfit.unidentified)} locations (energy price below "
                             f"{money(market.currency, spec.min_energy, 'g')} in every training interval)")
            err_rows.append(pd.DataFrame({INTERVAL: np.repeat(ivs, N), "metric": f"loss_{scope.replace('-', '')}",
                                          "error": lres.reshape(-1)}).dropna())
            lst = {"scope": scope, **lst}

    # coverage
    cov = None
    if library is not None and mapped is not None:
        cov = library.coverage(mapped)
        if spec.coverage_min is not None and not (cov["mass_share"] >= spec.coverage_min):
            reasons.append(f"coverage: the registry maps {cov['mass_share']:.1%} of shadow-price mass "
                           f"({cov['mapped']} of {cov['constraints']} constraints), below the bar "
                           f"{spec.coverage_min:.0%}")

    kept = [e for e in err_rows if len(e)]  # none when nothing is scored (every value trivial or unpredicted)
    errors = pd.concat(kept, ignore_index=True) if kept else pd.DataFrame(columns=[INTERVAL, "metric", "error"])
    congestion = {"scope": scope, **cst, "binding_intervals": int((binding & own).sum()),
                  "heldout_intervals": heldout_binding, "trivial": int((fin & ~carries).sum()),
                  "unpredicted": int(unknown.sum())}
    if pooled_days:
        congestion["pooled_intervals"] = T - T_own
    return E1Report(market.id, spec.method, T_own, N, K, congestion, lst, ident, ro, f, lfit, cov, tuple(reasons),
                    tuple(notes), errors, own_canon, market.currency, tuple(checked))


def _pool(canon: pd.DataFrame, exclude, constraints: pd.DataFrame, before, own_ivs: pd.Index, interval: str):
    """(canonical frame, exclude mask, constraint table, days pooled): this day's with the earlier days of `before`
    ahead of it (`check_e1`). An earlier frame's rows at or after this day's first interval are left out."""
    if not before or not len(own_ivs):
        return canon, exclude, constraints, 0
    first = own_ivs.min()
    frames, flags, tables = [], [], []
    for rep, cons in before:
        c = rep.canonical if isinstance(rep, E0Report) else rep
        if c is None or not len(c) or INTERVAL not in c:
            continue
        keep = (c[INTERVAL] < first).to_numpy(dtype=bool)
        if not keep.any():
            continue
        clip = rep.clipped if isinstance(rep, E0Report) else None
        flags.append(np.zeros(int(keep.sum()), dtype=bool) if clip is None else np.asarray(clip, dtype=bool)[keep])
        frames.append(c[keep])
        if cons is not None and len(cons):
            tables.append(cons[(cons[interval] < first).to_numpy(dtype=bool)])
    if not frames:
        return canon, exclude, constraints, 0
    own_ex = np.zeros(len(canon), dtype=bool) if exclude is None else np.asarray(exclude, dtype=bool)
    return (pd.concat([*frames, canon], ignore_index=True), np.concatenate([*flags, own_ex]),
            pd.concat([*tables, constraints], ignore_index=True), len(frames))


def _holdout(binding: np.ndarray, every: int) -> np.ndarray:
    """(T,) training mask: every `every`-th interval held out (`holdout_mask`), counted separately among the intervals
    with a binding constraint and among those without, so both kinds are held out whenever there are enough of them."""
    train = np.ones(len(binding), dtype=bool)
    for stratum in (binding, ~binding):
        idx = np.flatnonzero(stratum)
        train[idx] = holdout_mask(len(idx), every)
    return train


def _prior_matrix(prior, locs: tuple[str, ...], keys: tuple[str, ...]) -> np.ndarray:
    if isinstance(prior, pd.DataFrame):
        p = prior.pivot_table(index="location", columns="constraint", values="sf", aggfunc="first")
        return p.reindex(index=list(locs), columns=list(keys)).fillna(0.0).to_numpy(dtype=float)
    a = np.asarray(prior, dtype=float)
    if a.shape != (len(locs), len(keys)):
        raise ValueError(f"prior must be {len(locs)} × {len(keys)}, not {a.shape}")
    return a


__all__ = ["E1Report", "E1Spec", "EITHER_SIGN", "SIGN_BEARING", "check_e1", "e1_spec"]
