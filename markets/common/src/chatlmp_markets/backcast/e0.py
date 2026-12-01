"""Rung E0, the exact decomposition: published prices are internally consistent, and our
reading of them (columns, signs, areas, weights) is right.

`check_e0(market, spec, frame)` runs every check that applies to one price source and returns an `E0Report` whose
`reasons` say, in words, what failed and where (empty when E0 passes):

1. **Identity.** The total equals the signed sum of the components at every location-interval, within the published
   rounding (`PriceSchema`). The signs are the market's `Component.sign`: NYISO's congestion column enters with
   −1 (posted congestion = −γC). When the identity fails and flipping one component's sign would fix it, the reason
   says so.
2. **One energy price per area-interval.** The energy component (published, or implied as the total minus the other
   components when the source does not publish it: NYISO's λ_R, IESO's PRef) takes one value per area and interval:
   per balancing area for SPP and per BAA for CAISO, one for the others.
3. **Implied components.** `spec.implied` names a component the source does not publish (ERCOT publishes λ and the
   LMP only, so its congestion is LMP − λ). With `unconstrained` intervals given (no binding constraint), the
   congestion must vanish there: ERCOT's λ identity (every bus priced at λ, to the published rounding). Two settings
   narrow this check. `spec.unconstrained_exempt` names location kinds it does not hold (NYISO's proxy buses also carry
   external-interface congestion, which a binding-constraint file need not list); `spec.constraints_complete=False`
   says the market's published list does not name everything that binds, so an interval without a row says nothing
   (its prices may still carry congestion), and the generic ops pass no `unconstrained`.
4. **Bounds.** With `spec.bounds` (IESO's [settlement floor, MMCP]), the total and the energy price lie within them.
   The rows at a bound are reported as `clipped`: their loss and congestion were re-split by the clipping rule
   (`ieso_clip_resplit`), so E1 leaves them out.
5. **Aggregates.** Every aggregate (hub, zone, interface) recomputed from its members with the published weights,
   component by component, within $0.01 (`spec.aggregate_tolerance`), or within a documented residual with its
   reason (ERCOT's North and South hubs: energization). Members may be aggregates themselves (ERCOT: a hub averages
   hub buses, each the average of its energized electrical buses). **A missing input is never renormalised away:** an
   interval is compared only when the members present carry at least `spec.aggregate_min_share` of the weight (1: every
   weighted member); the rest are counted in `AggregateResult.unchecked` and noted with the missing members, and an
   aggregate with no interval left fails, naming them. `present` is the fewest members present in a published
   interval. An aggregate the source does not publish is `unpublished`, and a note says it was not checked. With
   `spec.aggregates_report_only` (a market whose hub recompute has no measured bar yet), every aggregate is still
   recomputed, scored and listed with its status, but a miss is a note, never a reason, and the check is not in
   `E0Report.checked` (its scoreboard rows are then ungated), as `E1Spec.report_only` does for E1's checks. (The
   switch has a name of its own: a market's E0 rung may already keep a `report_only` dict of its own bars, which this
   package never reads.)

`decompose` gives the canonical frame E1 reads: one row per location-interval with `lmp` and every component in the
canonical sign (`infer.panel`).
"""
from __future__ import annotations

import datetime as dt
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, fields
from typing import Any, Literal, get_args, get_type_hints

import numpy as np
import pandas as pd

from ..model import ENERGY, Component, IdentityReport, Market, PriceSchema, Rung, money, schema
from ..model.components import TOLERANCE_SLACK
from ..model.money import places
from ..model.records import Location
from .scoreboard import HourClassifier

INTERVAL, LOCATION, AREA, LMP = "interval_end", "location", "area", "lmp"
_RUNG_ONLY = ("sources", "extra_sources", "default_source")  # an E0 rung's keys that describe no one source
_RUNG_WIDE = ("unconstrained_exempt", "constraints_complete", "aggregate_min_share", "aggregates_report_only")  # at the rung's top level: every source's, unless it says
_LOCATION_KINDS = get_args(get_type_hints(Location)["kind"])


# ---- the spec -----------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class E0Spec:
    """How to read one price source for E0. Market packages write it into their ladder: `Rung("E0", ...,
    config={"sources": [{"source": ..., "price": ...}, ...], "bars": {...}})` (or the fields at the top level for
    one source), and `E0Spec.from_rung` reads it.

    **Several sources.** The answer to a call that names no source is the rung's one `sources` entry, or the entry
    `default_source` names. Sources beyond that are `extra_sources` (same fields), or more `sources` beside a
    `default_source`; without a default, several `sources` are refused as before. A source entry may carry its own `bars`
    and `classifier`, used in place of the rung's when that source is scored."""

    source: str
    price: str                                  # the column of the published total
    rounding: float = 0.01                      # what the source rounds every value to
    tolerance: float | None = None              # the identity's tolerance (default: PriceSchema's rounding rule)
    implied: str | None = None                  # a component the source does not publish: total − the others
    energy: str = ENERGY                        # the component that is one value per area-interval
    bounds: tuple[float, float] | None = None   # floor and cap the total and energy lie in (IESO)
    aggregate_tolerance: float = 0.01           # the aggregate recompute bar (in the market's currency)
    interval: str = INTERVAL                    # the column of the canonical interval end
    location: str = LOCATION                    # the column of the location id
    area: str | None = None                     # a column with the location's area (else the market's locations)
    max_skipped: float = 0.01                   # the share of rows the identity may fail to score and E0 still pass
    unconstrained_exempt: tuple[str, ...] = ()  # `Location.kind`s the unconstrained check does not hold ("proxy")
    constraints_complete: bool = True           # False: an interval with no binding row is not read as unconstrained
    aggregate_min_share: float = 1.0            # the share of an aggregate's weight that must be present to compare
    interval_minutes: int | None = None         # the source's interval length (default: the day's commonest gap, at
                                                # most an hour; a source with longer intervals states it)
    min_coverage: float = 0.5                   # a day with fewer of its intervals, or an interval with fewer of the
                                                # day's locations, than this share is cut off: E0 fails
    aggregates_report_only: bool = False        # the aggregate recompute is scored and listed, never a reason

    def __post_init__(self):
        if not isinstance(self.aggregates_report_only, bool):
            raise ValueError(f"E0Spec {self.source!r}: aggregates_report_only must be true or false")
        share = self.aggregate_min_share
        if isinstance(share, bool) or not isinstance(share, (int, float)) or not 0.0 < float(share) <= 1.0:
            raise ValueError(f"E0Spec {self.source!r}: aggregate_min_share must be a share in (0, 1], not {share!r}")
        object.__setattr__(self, "aggregate_min_share", float(share))
        if isinstance(self.unconstrained_exempt, str):
            raise ValueError(f"E0Spec {self.source!r}: unconstrained_exempt is a list of location kinds, not one string")
        kinds = tuple(self.unconstrained_exempt)
        unknown = sorted(set(kinds) - set(_LOCATION_KINDS))
        if unknown:
            raise ValueError(f"E0Spec {self.source!r}: unconstrained_exempt names {unknown}; location kinds are "
                             f"{list(_LOCATION_KINDS)}")
        object.__setattr__(self, "unconstrained_exempt", kinds)
        if not isinstance(self.constraints_complete, bool):
            raise ValueError(f"E0Spec {self.source!r}: constraints_complete must be true or false")
        if self.bounds is not None:
            lo, hi = self.bounds
            if not lo < hi:
                raise ValueError(f"E0Spec {self.source!r}: bounds must be (floor, cap) with floor < cap")
            object.__setattr__(self, "bounds", (float(lo), float(hi)))

    @classmethod
    def from_config(cls, cfg: Mapping[str, Any]) -> "E0Spec":
        names = {f.name for f in fields(cls)}
        unknown = set(cfg) - names - {"bars", "sources", "classifier", "aggregates"}
        if unknown:
            raise ValueError(f"E0 config: unknown keys {sorted(unknown)}; known: {sorted(names)}")
        kw = {k: v for k, v in cfg.items() if k in names}
        if kw.get("bounds") is not None:
            kw["bounds"] = tuple(kw["bounds"])
        return cls(**kw)  # a bare string in unconstrained_exempt is refused by __post_init__

    @classmethod
    def from_rung(cls, rung: Rung, source: str | None = None) -> "E0Spec":
        cfg = dict(rung.config)
        specs = source_entries(rung)
        if not specs:
            raise ValueError(f"rung {rung.id}: its config names no price source for E0")
        if source is None:
            source = default_source(rung)
            if source is None:
                raise ValueError(f"rung {rung.id}: several sources ({[s['source'] for s in specs]}); name one")
        for s in specs:
            if s.get("source") == source:
                return cls.from_config(s)
        raise KeyError(f"rung {rung.id}: no E0 config for source {source!r}")

    def schema(self, components: Iterable[Component]) -> PriceSchema:
        return schema(components, self.source, self.price, self.rounding, self.tolerance)


def source_entries(rung: Rung) -> list[dict]:
    """Every price source of an E0 rung, in order: its `sources` (or the top-level one), then its `extra_sources`. The
    market-wide settings (`unconstrained_exempt`, `constraints_complete`) may stand at the rung's top level, and hold for
    every source that does not state its own."""
    cfg = dict(rung.config)
    main = [dict(s) for s in cfg.get("sources", ())] or ([{k: v for k, v in cfg.items() if k not in _RUNG_ONLY}]
                                                        if "source" in cfg else [])
    wide = {k: cfg[k] for k in _RUNG_WIDE if k in cfg}
    return [{**wide, **s} for s in [*main, *(dict(s) for s in cfg.get("extra_sources", ()))]]


def default_source(rung: Rung) -> str | None:
    """The source of a call that names none: `default_source`, else the one entry of `sources`; None when the rung
    leaves it open (several `sources`, no `default_source`) or names no source."""
    cfg = dict(rung.config)
    named = cfg.get("default_source")
    if named is not None:
        return str(named)
    main = [dict(s) for s in cfg.get("sources", ())] or ([cfg] if "source" in cfg else [])
    return str(main[0]["source"]) if len(main) == 1 else None


def e0_spec(market: Market, source: str | None = None) -> E0Spec:
    """The E0 spec of a market's ladder (its "E0" rung)."""
    for r in market.ladder:
        if r.id == "E0":
            return E0Spec.from_rung(r, source)
    raise KeyError(f"market {market.id!r} has no E0 rung in its ladder")


# ---- aggregates ---------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Aggregate:
    """An aggregate location recomputed from its members: Σ w·member / Σ w over the members present (and energized,
    with `drop_deenergized`: a member priced exactly at its area's energy price is the de-energized fallback, ERCOT NP
    §6.6.1(1)(b)(iii); when every member is dropped, all are kept). `members` maps a member location (or another
    aggregate's id) to its weight; equal weights for a simple average. `residual` documents a known gap ($) with its
    `reason`, such as ERCOT's North and South hubs (per-bus energization is not public)."""

    id: str
    members: Mapping[str, float]
    drop_deenergized: bool = False
    residual: float | None = None
    reason: str = ""

    @classmethod
    def equal(cls, id: str, members: Iterable[str], **kw) -> "Aggregate":
        return cls(id, {m: 1.0 for m in members}, **kw)


def aggregates_from_params(market: Market, table, day: dt.date) -> list[Aggregate]:
    """The aggregates of a market on an operating day: each `Location` with a weight set, its members read from the
    parameter table (`WeightSet.members`: a JSON array of member ids for equal weights, or an object {member: weight}).
    A `load_lagged` set with lag "OD-n" reads its members as of n days earlier (MISO's zones use OD−7); v2's lags
    "same_interval" and "latest" read them on `day` (`model.refs.parse_lag`)."""
    from ..model.refs import parse_lag

    ws = {w.id: w for w in market.weight_sets}
    out = []
    for loc in market.locations:
        if loc.weights is None or loc.kind == "node":
            continue
        w = ws[loc.weights]
        d = day
        if w.lag:
            lag = w.lag.strip().upper()
            if lag.startswith("OD-") and lag[3:].isdigit():
                d = day - dt.timedelta(days=int(lag[3:]))
            else:
                parsed = parse_lag(w.lag)
                if parsed is None:
                    raise ValueError(f"weight set {w.id!r}: lag {w.lag!r} is not of the form OD-<days> (or v2's "
                                     "same_interval, latest)")
                d = parsed.day(day)
        v = table.value(w.members, d)
        if isinstance(v, Mapping):
            members = {str(k): float(x) for k, x in v.items()}
        elif isinstance(v, (tuple, list)):
            members = {str(k): 1.0 for k in v}
        else:
            raise ValueError(f"weight set {w.id!r}: {w.members!r} on {d} is {v!r}, not member ids or weights")
        out.append(Aggregate(loc.id, members))
    return out


@dataclass(frozen=True)
class AggregateResult:
    id: str
    members: int
    intervals: int
    max_abs: float           # the largest residual over intervals and components (in the market's currency)
    worst: tuple[Any, str, float] | None  # (interval, component, residual)
    status: Literal["ok", "documented", "fail", "unpublished"]
    reason: str = ""
    present: int | None = None  # the fewest members present in a published interval (None: not published)
    unchecked: int = 0          # published intervals not compared: too little of the weight present


def _ordered(aggs: Sequence[Aggregate]) -> list[Aggregate]:
    by = {a.id: a for a in aggs}
    done: list[Aggregate] = []
    seen: set[str] = set()
    stack: set[str] = set()

    def visit(a: Aggregate):
        if a.id in seen:
            return
        if a.id in stack:
            raise ValueError(f"aggregate {a.id!r} is its own member (through {sorted(stack)})")
        stack.add(a.id)
        for m in a.members:
            if m in by:
                visit(by[m])
        stack.discard(a.id)
        seen.add(a.id)
        done.append(a)

    for a in aggs:
        visit(a)
    return done


def recompute(canon: pd.DataFrame, aggregates: Sequence[Aggregate], columns: Sequence[str],
              drop: bool | None = None) -> dict[str, pd.DataFrame]:
    """{aggregate id: interval × column frame} recomputed from the canonical frame. `drop` overrides each
    aggregate's `drop_deenergized`."""
    out_cols = list(columns)
    if ENERGY in canon and ENERGY not in columns:
        columns = [*columns, ENERGY]  # nested aggregates need their members' energy to find de-energized ones
    piv = {c: canon.pivot_table(index=INTERVAL, columns=LOCATION, values=c, aggfunc="first") for c in columns}
    energy = canon.pivot_table(index=INTERVAL, columns=LOCATION, values=ENERGY, aggfunc="first") \
        if ENERGY in canon else None
    vals: dict[str, dict[str, pd.Series]] = {}
    out = {}
    for a in _ordered(aggregates):
        dropping = a.drop_deenergized if drop is None else drop
        mem = list(a.members)
        w = pd.Series({m: float(a.members[m]) for m in mem})
        lmp_m = _member_frame(piv[LMP], vals, mem, LMP)
        present = lmp_m.notna()
        if dropping and energy is not None:
            en = _member_frame(energy, vals, mem, ENERGY)
            dead = (lmp_m - en).abs() < 1e-9
            k = (present & ~dead).to_numpy()
            p = present.to_numpy()
            gone = k.sum(axis=1) == 0  # every member at the energy price: keep them all
            k[gone] = p[gone]
            keep = pd.DataFrame(k, index=present.index, columns=present.columns)
        else:
            keep = present
        weights = keep.astype(float).mul(w, axis=1)
        tot = weights.sum(axis=1).replace(0.0, np.nan)
        res = {}
        for c in columns:
            m = _member_frame(piv[c], vals, mem, c)
            res[c] = (m.fillna(0.0) * weights).sum(axis=1) / tot
        vals[a.id] = res
        out[a.id] = pd.DataFrame({c: res[c] for c in out_cols})
    return out


def aggregate_coverage(canon: pd.DataFrame, aggregates: Sequence[Aggregate], min_share: float = 1.0
                       ) -> dict[str, tuple[pd.DataFrame, pd.Series]]:
    """{aggregate id: (interval × member presence, share of the weight present per interval)} over the canonical
    frame. A member is present where it has a price; a member that is an aggregate is present where its own share is
    at least `min_share`. De-energized members are present (`drop_deenergized` drops them by rule, not for want of a
    price). Not `E0Report.coverage`, which counts the day's intervals and locations (`check_e0(..., day=)`)."""
    lmp = canon.pivot_table(index=INTERVAL, columns=LOCATION, values=LMP, aggfunc="first")
    out: dict[str, tuple[pd.DataFrame, pd.Series]] = {}
    for a in _ordered(aggregates):
        cols = {}
        for m in a.members:
            if m in out:
                cols[m] = out[m][1] >= min_share - 1e-9
            elif m in lmp.columns:
                cols[m] = lmp[m].notna()
            else:
                cols[m] = pd.Series(False, index=lmp.index)
        here = pd.DataFrame(cols, index=lmp.index, columns=list(a.members))
        w = pd.Series({m: abs(float(a.members[m])) for m in a.members}, dtype=float)
        total = float(w.sum())
        share = here.astype(float).mul(w, axis=1).sum(axis=1) / total if total > 0 else pd.Series(1.0, index=lmp.index)
        out[a.id] = (here, share)
    return out


def _member_frame(base: pd.DataFrame, vals: dict, members: list[str], col: str) -> pd.DataFrame:
    cols = {}
    for m in members:
        if m in vals:
            cols[m] = vals[m][col]
        elif m in base.columns:
            cols[m] = base[m]
        else:
            cols[m] = pd.Series(np.nan, index=base.index)
    return pd.DataFrame(cols, index=base.index)


# ---- IESO's clip and re-split ----------------------------------------------------------------------------------------
def ieso_clip_resplit(pref, loss, cong, floor: float, cap: float):
    """IESO's price post-processing (Market Rules App. 7.5 §23.3.1.3–6), vectorized:
    1. the reference price and the LMP are clipped to [floor, cap];
    2. when the reference price is clipped, the loss component is rescaled with it (PLoss = MLF·SPL);
    3. congestion is the remainder, LMP − PRef − PLoss; if that remainder has another sign than the unclipped
       congestion, congestion is set to 0 and the remainder goes to the loss component.
    Returns (lmp, pref, loss, congestion) after clipping. The order of the steps is our reading of that section."""
    pref = np.asarray(pref, dtype=float)
    loss = np.asarray(loss, dtype=float)
    cong = np.asarray(cong, dtype=float)
    lmp_c = np.clip(pref + loss + cong, floor, cap)
    pref_c = np.clip(pref, floor, cap)
    scale = np.divide(pref_c, pref, out=np.ones_like(pref), where=pref != 0)
    loss_c = loss * scale
    cong_c = lmp_c - pref_c - loss_c
    flip = (cong_c != 0) & (np.sign(cong_c) != np.sign(cong))
    loss_c = np.where(flip, lmp_c - pref_c, loss_c)
    cong_c = np.where(flip, 0.0, cong_c)
    return lmp_c, pref_c, loss_c, cong_c


# ---- reports ------------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Uniformity:
    """One-value-per-group check: groups scored, groups whose values spread beyond `allowed`, the largest spread and
    the worst groups ((area, interval), spread)."""

    groups: int
    failures: int
    max_spread: float
    allowed: float
    worst: tuple[tuple[tuple[str, Any], float], ...] = ()

    @property
    def ok(self) -> bool:
        return self.failures == 0 and self.groups > 0


@dataclass(frozen=True)
class Residuals:
    """Values that must vanish (an implied congestion in unconstrained intervals): rows scored, rows beyond
    `tolerance`, the largest and the worst ((location, interval), value). `exempt` counts the rows left out by
    `E0Spec.unconstrained_exempt`."""

    rows: int
    failures: int
    max_abs: float
    tolerance: float
    worst: tuple[tuple[tuple[str, Any], float], ...] = ()
    exempt: int = 0

    @property
    def ok(self) -> bool:
        return self.failures == 0


@dataclass(frozen=True)
class Bounds:
    lo: float
    hi: float
    rows: int
    outside: int
    clipped: int
    worst: tuple[tuple[tuple[str, Any], float], ...] = ()

    @property
    def ok(self) -> bool:
        return self.outside == 0


@dataclass(frozen=True)
class E0Report:
    market: str
    source: str
    rows: int
    identity: IdentityReport | None
    energy: Uniformity
    unconstrained: Residuals | None
    bounds: Bounds | None
    aggregates: tuple[AggregateResult, ...]
    reasons: tuple[str, ...]
    notes: tuple[str, ...]
    canonical: pd.DataFrame = field(repr=False, compare=False)
    energy_series: pd.DataFrame = field(repr=False, compare=False)   # area, interval_end, energy (the midrange)
    clipped: pd.Series = field(repr=False, compare=False)            # canonical-row mask: priced at a bound
    errors: pd.DataFrame = field(repr=False, compare=False)          # interval_end, metric, error (for the scoreboard)
    coverage: dict | None = None  # with `check_e0(day=)`: the day's intervals and locations present against expected
    report_only: tuple[str, ...] = ()  # checks scored and listed but never a reason: ("aggregates",) or ()

    @property
    def ok(self) -> bool:
        return not self.reasons

    @property
    def checked(self) -> tuple[str, ...]:
        """The checks that ran on something and were enforced: "identity", "energy", "unconstrained", "bounds",
        "aggregates" (unless `report_only` names it), "coverage"."""
        out = []
        if self.identity is not None and self.identity.rows:
            out.append("identity")
        if self.energy.groups:
            out.append("energy")
        if self.unconstrained is not None and self.unconstrained.rows:
            out.append("unconstrained")
        if self.bounds is not None and self.bounds.rows:
            out.append("bounds")
        if "aggregates" not in self.report_only and any(a.status != "unpublished" and a.intervals for a in self.aggregates):
            out.append("aggregates")
        if self.coverage is not None:
            out.append("coverage")
        return tuple(out)

    def summary(self) -> str:
        head = f"E0 {self.market}/{self.source}: {'pass' if self.ok else 'FAIL'} over {self.rows} rows"
        return "\n".join([head, *(f"  - {r}" for r in self.reasons), *(f"  · {n}" for n in self.notes)])

    def rows_for_scoreboard(self, classifier: HourClassifier | None = None,
                            binding: Mapping[Any, int] | None = None) -> pd.DataFrame:
        """The errors as scoreboard rows (rung "E0"). `binding` gives the binding-constraint count per interval;
        without it an interval counts as congested when any canonical congestion exceeds the identity tolerance."""
        return _score_rows("E0", self.errors, self.canonical, classifier, binding, self.energy_series)


def _score_rows(rung, errors, canon, classifier, binding, energy_series) -> pd.DataFrame:
    if not len(errors):
        return pd.DataFrame(columns=["rung", "metric", "hour_class", "error", INTERVAL])
    clf = classifier or HourClassifier()
    if binding is None:
        if "congestion" in canon:
            cong = canon.assign(_c=canon["congestion"].abs() > 0.011).groupby(INTERVAL)["_c"].any()
            binding = {k: int(v) for k, v in cong.items()}
        else:
            binding = {}
    en = energy_series.groupby(INTERVAL)["energy"].max().to_dict() if len(energy_series) else {}
    cls = {t: clf.classify(pd.Timestamp(t).to_pydatetime(), binding=int(binding.get(t, 0)), energy=en.get(t))
           for t in errors[INTERVAL].unique()}
    out = errors.assign(rung=rung, hour_class=errors[INTERVAL].map(cls))
    return out[["rung", "metric", "hour_class", "error", INTERVAL]]


def _expr(s: PriceSchema, implied: str | None) -> str:
    parts = []
    for c in s.components:
        sg = "−" if c.sign_in(s.source) < 0 else "+"
        parts.append(f"{sg} {c.column(s.source)}")
    if implied:
        parts.append(f"+ {implied} (implied)")
    text = " ".join(parts)
    return f"{s.price} = {text[2:] if text.startswith('+ ') else text}"


def _area_of(market: Market, spec: E0Spec, frame: pd.DataFrame) -> pd.Series:
    if spec.area is not None:
        if spec.area not in frame:
            raise ValueError(f"E0 {market.id}/{spec.source}: no area column {spec.area!r}")
        return frame[spec.area].astype(str)
    locs = {loc.id: loc.area for loc in market.locations}
    if len(market.areas) == 1:
        a = market.areas[0].id
        return frame[spec.location].map(lambda x: locs.get(str(x), a)).astype(str)
    area = frame[spec.location].astype(str).map(locs)
    if area.isna().any():
        missing = sorted(frame.loc[area.isna(), spec.location].astype(str).unique())[:5]
        raise ValueError(f"E0 {market.id}/{spec.source}: market has {len(market.areas)} areas and locations "
                         f"{missing} are in none; give an area column (E0Spec.area) or list them in Market.locations")
    return area


def decompose(market: Market, spec: E0Spec, frame: pd.DataFrame) -> pd.DataFrame:
    """The canonical frame: interval_end, location, area, lmp, then each component of the source in canonical sign
    (the market's sign × the published column), with the implied component as the remainder."""
    s = spec.schema(market.components)
    missing = [c for c in (spec.interval, spec.location, *s.columns) if c not in frame]
    if missing:
        raise ValueError(f"E0 {market.id}/{spec.source}: the frame lacks columns {missing}")
    out = pd.DataFrame({INTERVAL: frame[spec.interval].to_numpy(), LOCATION: frame[spec.location].astype(str).to_numpy(),
                        AREA: _area_of(market, spec, frame).to_numpy(),
                        LMP: pd.to_numeric(frame[s.price], errors="coerce").to_numpy(dtype=float)})
    acc = np.zeros(len(out))
    for c in s.components:
        v = c.sign_in(spec.source) * pd.to_numeric(frame[c.column(spec.source)], errors="coerce").to_numpy(dtype=float)
        out[c.id] = v
        acc = acc + v
    if spec.implied is not None:
        if spec.implied in out:
            raise ValueError(f"E0 {market.id}/{spec.source}: component {spec.implied!r} is both published and implied")
        out[spec.implied] = out[LMP].to_numpy() - acc
    return out


def _uniform(canon: pd.DataFrame, col: str, allowed: float, keep: int = 20) -> tuple[Uniformity, pd.DataFrame,
                                                                                     pd.Series]:
    g = canon.groupby([AREA, INTERVAL], sort=True)[col]
    lo, hi = g.min(), g.max()
    spread = (hi - lo).dropna()
    mid = ((hi + lo) / 2).rename("energy").reset_index()
    bad = spread[spread > allowed + 1e-9].sort_values(ascending=False)
    gt = canon.groupby([AREA, INTERVAL], sort=False)[col]
    dev = canon[col] - (gt.transform("min") + gt.transform("max")) / 2
    rep = Uniformity(int(len(spread)), int(len(bad)), float(spread.max()) if len(spread) else 0.0, allowed,
                     tuple(((str(a), t), float(v)) for (a, t), v in bad.head(keep).items()))
    return rep, mid, dev


def check_e0(market: Market, spec: E0Spec, frame: pd.DataFrame, *,
             aggregates: Sequence[Aggregate] = (), unconstrained: Iterable[Any] | None = None,
             keep: int = 20, day: dt.date | None = None) -> E0Report:
    """Rung E0 over one source's published rows (one row per location-interval, the source's own column names).
    `aggregates` are the market's aggregates with their weights that day (`aggregates_from_params`);
    `unconstrained` the intervals with no binding constraint (for an implied congestion). Every money figure in the
    reasons is labelled in `market.currency`. With `day` (the operating day the frame is), E0 also checks the day's
    coverage: its intervals against those a day of the market's time base holds at the source's interval length, and
    each interval's locations against the day's (`E0Spec.min_coverage`), so a cut-off file fails rather than passing
    on what is left of it."""
    def cash(v: float, f: str | None = None) -> str:
        return money(market.currency, v, f or f".{dp}f")

    s = spec.schema(market.components)
    canon = decompose(market, spec, frame)
    reasons: list[str] = []
    notes: list[str] = []
    dup = canon[LOCATION].astype(str) + "|" + canon[INTERVAL].astype(str)
    if dup.duplicated().any():
        first = canon.loc[dup.duplicated(keep=False)].iloc[0]
        reasons.append(f"duplicates: {int(dup.duplicated().sum())} location-interval rows are posted more than once "
                       f"(first: {first[LOCATION]} at {first[INTERVAL]}): the prices cannot be read unambiguously")
    errs: list[pd.DataFrame] = []
    tol = s.tol
    dp = places(min(tol, spec.aggregate_tolerance or tol))  # money and residuals at the finest tolerance's precision

    # 1. identity
    ident = None
    if spec.implied is None:
        ident = s.check_columns({c: pd.to_numeric(frame[c], errors="coerce").to_numpy(dtype=float) for c in s.columns})
        r = canon[LMP].to_numpy() - sum(canon[c.id].to_numpy() for c in s.components)
        errs.append(pd.DataFrame({INTERVAL: canon[INTERVAL], "metric": "identity", "error": r}))
        if ident.rows == 0:
            reasons.append(f"identity: no row of {spec.source} could be scored ({ident.skipped} rows have a missing "
                           f"or non-numeric value in {list(s.columns)})")
        elif not ident.ok:
            i, res = ident.worst[0]
            reasons.append(f"identity: {ident.failures} of {ident.rows} rows break {_expr(s, None)} beyond "
                           f"{cash(tol)} (worst: {canon[LOCATION].iat[i]} at {canon[INTERVAL].iat[i]}, residual "
                           f"{res:+.{dp}f}){_sign_hint(market, spec, frame)}")
        if ident.skipped:
            notes.append(f"identity: {ident.skipped} rows skipped for a missing or non-numeric value")
            total = ident.rows + ident.skipped
            if total and ident.skipped / total > spec.max_skipped:
                reasons.append(f"identity: {ident.skipped} of {total} rows could not be scored (a missing or non-numeric "
                               f"component), more than the {spec.max_skipped:.1%} the rung allows")

    # 2. one energy price per area-interval
    if spec.energy not in canon:
        raise ValueError(f"E0 {market.id}/{spec.source}: no {spec.energy!r} component, published or implied")
    if spec.energy == spec.implied:
        e_tol = tol            # the total and every published component are rounded
    else:
        e_tol = spec.rounding / 2 + 1e-9
    uni, series, dev = _uniform(canon, spec.energy, 2 * e_tol, keep)
    errs.append(pd.DataFrame({INTERVAL: canon[INTERVAL], "metric": "energy", "error": dev.to_numpy()}))
    if not uni.ok:
        if uni.groups == 0:
            reasons.append(f"energy: no area-interval has an energy price ({spec.energy!r} is missing everywhere)")
        else:
            (a, t), sp = uni.worst[0]
            what = (f"the implied {spec.energy} ({_expr(s, spec.energy)})" if spec.energy == spec.implied
                    else f"the published {spec.energy} column")
            reasons.append(f"energy: {uni.failures} of {uni.groups} area-intervals have more than one energy price: "
                           f"{what} spreads by up to {cash(sp)} (allowed {cash(uni.allowed)}; worst area {a} at {t})"
                           f"{_sign_hint(market, spec, frame) if spec.energy == spec.implied else ''}")

    # 3. an implied congestion vanishes where nothing binds
    unc = None
    if unconstrained is not None:
        want = set(pd.Index(list(unconstrained)))
        comp = "congestion"  # the component that must vanish, published or implied (implied is the energy for some)
        if comp not in canon:
            raise ValueError(f"E0 {market.id}/{spec.source}: no {comp!r} component to check in unconstrained intervals")
        sel = canon[canon[INTERVAL].isin(want)]
        exempt = 0
        if spec.unconstrained_exempt:
            kinds = {loc.id: loc.kind for loc in market.locations}
            off = sel[LOCATION].map(kinds).isin(spec.unconstrained_exempt).to_numpy()
            exempt = int(off.sum())
            if exempt:
                w = sel.loc[off, comp].to_numpy(dtype=float)
                w = np.abs(w[np.isfinite(w)])
                over = int((w > tol + TOLERANCE_SLACK).sum())
                notes.append(f"unconstrained: {exempt} location-intervals at {'/'.join(spec.unconstrained_exempt)} locations "
                             f"are exempt from this check ({over} carry {comp}"
                             f"{f', up to {cash(float(w.max()))}' if over else ''})")
            sel = sel[~off]
        v = sel[comp].to_numpy(dtype=float)
        fin = np.isfinite(v)
        bad = np.flatnonzero(fin & (np.abs(v) > tol + TOLERANCE_SLACK))
        order = bad[np.argsort(-np.abs(v[bad]))][:keep]
        unc = Residuals(int(fin.sum()), int(len(bad)), float(np.abs(v[fin]).max()) if fin.any() else 0.0, tol,
                        tuple(((sel[LOCATION].iat[i], sel[INTERVAL].iat[i]), float(v[i])) for i in order), exempt)
        errs.append(pd.DataFrame({INTERVAL: sel[INTERVAL], "metric": "unconstrained", "error": v}))
        if not unc.ok:
            (loc, t), val = unc.worst[0]
            reasons.append(f"unconstrained: in {len(want)} intervals with no binding constraint, {unc.failures} of "
                           f"{unc.rows} location-intervals are priced away from the energy price ({comp} up to "
                           f"{cash(abs(val))}, allowed {cash(tol)}; worst {loc} at {t})")

    # 4. bounds and the clipped rows
    clipped = pd.Series(False, index=canon.index)
    bnd = None
    if spec.bounds is not None:
        lo, hi = spec.bounds
        half = spec.rounding / 2 + 1e-9
        lmp = canon[LMP].to_numpy(dtype=float)
        en = canon[spec.energy].to_numpy(dtype=float)
        out_l = (lmp < lo - half) | (lmp > hi + half)
        out_e = (en < lo - 2 * e_tol) | (en > hi + 2 * e_tol)
        out_mask = out_l | out_e
        at = (np.abs(lmp - lo) <= half) | (np.abs(lmp - hi) <= half) | (np.abs(en - lo) <= 2 * e_tol) | \
             (np.abs(en - hi) <= 2 * e_tol)
        clipped = pd.Series(at | out_mask, index=canon.index)
        idx = np.flatnonzero(out_mask)
        far = np.maximum(np.maximum(lo - lmp, lmp - hi), np.maximum(lo - en, en - hi))
        order = idx[np.argsort(-far[idx])][:keep]
        bnd = Bounds(lo, hi, len(canon), int(out_mask.sum()), int(at.sum()),
                     tuple(((canon[LOCATION].iat[i], canon[INTERVAL].iat[i]), float(lmp[i])) for i in order))
        if not bnd.ok:
            (loc, t), val = bnd.worst[0]
            reasons.append(f"bounds: {bnd.outside} rows price outside the published floor and cap "
                           f"[{cash(lo, 'g')}, {cash(hi, 'g')}] "
                           f"(worst {s.price} {cash(val, '.2f')} at {loc}, {t}): the clip and re-split was not applied, or "
                           "the bounds are wrong for this date")
        if bnd.clipped:
            notes.append(f"bounds: {bnd.clipped} rows are priced at a bound; their loss and congestion are re-split "
                         "and E1 leaves them out")

    # 5. aggregates
    results = []
    lenient = spec.aggregates_report_only

    def missed(text: str) -> None:  # a failed recompute: a reason, or report-only a note that is never one
        if lenient:
            notes.append(f"{text} (report-only: E0Spec.aggregates_report_only, so this is never a reason)")
        else:
            reasons.append(text)

    if aggregates:
        # the published columns only: an implied component is their difference and adds no check of its own
        comps = [LMP] + [c for c in canon.columns if c not in (INTERVAL, LOCATION, AREA, LMP, spec.implied)]
        rec = recompute(canon, aggregates, comps)
        pub = {c: canon.pivot_table(index=INTERVAL, columns=LOCATION, values=c, aggfunc="first") for c in comps}
        cover = aggregate_coverage(canon, aggregates, spec.aggregate_min_share)
        unpublished = []
        for a in aggregates:
            if a.id not in pub[LMP].columns:
                results.append(AggregateResult(a.id, len(a.members), 0, float("nan"), None, "unpublished",
                                               "recomputed only: the source publishes no price for it"))
                unpublished.append(a.id)
                continue
            here, share = cover[a.id]
            published = pub[LMP][a.id].notna()
            whole = (share >= spec.aggregate_min_share - 1e-9).reindex(published.index, fill_value=False)
            short = published & ~whole
            present = int(here.loc[published[published].index].sum(axis=1).min()) if published.any() else 0
            gone = here.loc[short[short].index]
            missing_members = sorted((m for m in gone.columns if not gone[m].all()),
                                     key=lambda m: (-abs(float(a.members[m])), m)) if len(gone) else []
            lacking = (f"{', '.join(missing_members[:5])}{' and more' if len(missing_members) > 5 else ''} missing; as "
                       f"little as {float(share[short].min()):.0%} of the weight present") if short.any() else ""
            keep = whole[whole].index
            worst, mx, n = None, 0.0, 0
            for c in comps:
                d = (pub[c][a.id] - rec[a.id][c]).reindex(keep).dropna()
                if c == LMP:
                    n = len(d)
                    errs.append(pd.DataFrame({INTERVAL: d.index, "metric": f"aggregate:{a.id}", "error": d.to_numpy()}))
                if len(d) and float(d.abs().max()) > mx:
                    mx = float(d.abs().max())
                    t = d.abs().idxmax()
                    worst = (t, c, float(d[t]))
            bar = spec.aggregate_tolerance + 1e-6
            unchecked = int(short.sum())
            kw = {"present": present, "unchecked": unchecked}
            if n == 0 and unchecked:  # every published interval lacks members: nothing honest to compare
                results.append(AggregateResult(a.id, len(a.members), 0, 0.0, None, "fail",
                                               f"members missing in every published interval: {lacking}", **kw))
                missed(f"aggregate {a.id}: not recomputed in any of its {unchecked} published intervals, "
                               f"because members are missing from the prices ({lacking}; at least "
                               f"{spec.aggregate_min_share:.0%} must be present): a recompute over the members left "
                               f"would hide them")
                continue
            if n == 0:  # nothing to compare: no recomputed value matched a published one
                results.append(AggregateResult(a.id, len(a.members), 0, 0.0, None, "fail",
                                               "no published interval matched the members' recomputed value", **kw))
                missed(f"aggregate {a.id}: no published interval has a recomputed value to compare")
                continue
            if unchecked:
                notes.append(f"aggregate {a.id}: {unchecked} of {unchecked + n} published intervals not checked, "
                             f"because members are missing from the prices ({lacking})")
            if mx <= bar:
                results.append(AggregateResult(a.id, len(a.members), n, mx, worst, "ok", **kw))
            elif a.residual is not None and mx <= a.residual + 1e-9:
                results.append(AggregateResult(a.id, len(a.members), n, mx, worst, "documented", a.reason, **kw))
                notes.append(f"aggregate {a.id}: within its documented residual {cash(a.residual, 'g')} (max {cash(mx)}): "
                             f"{a.reason}")
            else:
                hint = ""
                if not a.drop_deenergized:
                    alt = recompute(canon, aggregates, [LMP], drop=True)[a.id][LMP]  # every level dropping
                    if float((pub[LMP][a.id] - alt).reindex(keep).dropna().abs().max()) <= bar and \
                            float((pub[LMP][a.id] - rec[a.id][LMP]).reindex(keep).dropna().abs().max()) > bar:
                        hint = ("; dropping members priced exactly at the energy price (de-energized) makes it "
                                "match: set drop_deenergized")
                t, c, r = worst
                results.append(AggregateResult(a.id, len(a.members), n, mx, worst, "fail",
                                               f"misses by up to {cash(mx)}", **kw))
                missed(f"aggregate {a.id}: recomputed from {len(a.members)} members misses the published "
                               f"{c} by up to {cash(mx)} (bar {cash(spec.aggregate_tolerance, 'g')}"
                               f"{'' if a.residual is None else ', documented residual ' + cash(a.residual, 'g')}; worst at "
                               f"{t}, residual {r:+.{dp}f}){hint}")
        if unpublished:
            notes.append(f"aggregates not checked, because this source publishes no price for them: "
                         f"{', '.join(unpublished)}")

    # 6. the day's coverage
    cov = _coverage(market, spec, canon, day, reasons, notes) if day is not None and len(canon) else None

    errors = pd.concat([e for e in errs if len(e)], ignore_index=True) if errs else pd.DataFrame()
    if len(canon) == 0:
        reasons.insert(0, f"no rows: the frame of {spec.source} is empty")
    return E0Report(market.id, spec.source, len(canon), ident, uni, unc, bnd, tuple(results), tuple(reasons),
                    tuple(notes), canon, series, clipped, errors, cov, report_only=("aggregates",) if lenient else ())


def _day_hours(market: Market, day: dt.date) -> int:
    """23, 24 or 25: the operating day's length in the market's time base (its display zone when it names none)."""
    from ..timeline import bases

    try:
        b = bases.base(market.time_base) if market.time_base else bases.TimeBase(market.display_tz, market.display_tz)
        return bases.hours_in_day(day, b)
    except (KeyError, ValueError):
        return 24


def _coverage(market: Market, spec: E0Spec, canon: pd.DataFrame, day: dt.date, reasons: list[str],
              notes: list[str]) -> dict:
    """The day's intervals present against expected, and the intervals carrying fewer of the day's locations than
    `spec.min_coverage`: a cut-off file fails, a short one is noted."""
    ivs = pd.to_datetime(pd.Series(canon[INTERVAL].unique()), utc=True).sort_values().reset_index(drop=True)
    minutes = spec.interval_minutes
    if minutes is None and len(ivs) > 1:
        gaps = (ivs.diff().dropna().dt.total_seconds() / 60.0).round()
        gaps = gaps[gaps > 0]
        # the commonest gap, but never longer than an hour: a price file's intervals are five minutes to an hour, so a
        # longer gap is a thinned file, which must not set its own yardstick (a source with longer intervals states it)
        minutes = min(int(gaps.mode().iloc[0]), 60) if len(gaps) else None
    expected = int(round(_day_hours(market, day) * 60 / minutes)) if minutes else None
    per = canon.groupby(INTERVAL)[LOCATION].nunique()
    locations = int(canon[LOCATION].nunique())
    thin = per[per < spec.min_coverage * locations]
    out = {"intervals": int(len(ivs)), "expected_intervals": expected, "interval_minutes": minutes,
           "locations": locations, "thin_intervals": int(len(thin))}
    if expected is None:
        reasons.append(f"coverage: {day} has prices for one interval only ({ivs.iloc[0]}): E0 cannot tell a whole day "
                       "from a cut-off file (a source that posts one interval a day states E0Spec.interval_minutes)")
    elif len(ivs) < spec.min_coverage * expected:
        reasons.append(f"coverage: {day} has prices for {len(ivs)} of {expected} intervals of {minutes} minutes: a "
                       "cut-off or partial file, so E0 checked a fraction of the day")
    elif len(ivs) != expected:
        notes.append(f"coverage: {day} has prices for {len(ivs)} of {expected} intervals of {minutes} minutes")
    if len(thin):
        t, k = thin.index[0], int(thin.iloc[0])
        reasons.append(f"coverage: {len(thin)} interval(s) carry fewer than {spec.min_coverage:.0%} of the day's "
                       f"{locations} locations (first: {t}, with {k}): a cut-off file")
    return out


def _sign_hint(market: Market, spec: E0Spec, frame: pd.DataFrame) -> str:
    """When flipping one component's sign makes the source consistent, say which."""
    s = spec.schema(market.components)
    cols = {c: pd.to_numeric(frame[c], errors="coerce").to_numpy(dtype=float) for c in s.columns}
    for c in s.components:
        flipped = tuple(Component(x.id, x.source_names, {**x.sign, spec.source: -x.sign_in(spec.source)})
                        if x.id == c.id else x for x in s.components)
        alt = PriceSchema(s.source, s.price, flipped, s.rounding, s.tolerance)
        if spec.implied is None:
            if alt.check_columns(cols).ok:
                return (f"; flipping the sign of {c.id!r} (column {c.column(spec.source)!r}) makes every row add up: "
                        "check the source's sign adapter")
        else:
            acc = sum(x.sign_in(spec.source) * cols[x.column(spec.source)] for x in flipped)
            implied = cols[s.price] - acc
            g = pd.DataFrame({"a": _area_of(market, spec, frame).to_numpy(), "t": frame[spec.interval].to_numpy(),
                              "v": implied}).groupby(["a", "t"])["v"]
            if float((g.max() - g.min()).max()) <= 2 * s.tol + 1e-9:
                return (f"; flipping the sign of {c.id!r} (column {c.column(spec.source)!r}) makes the implied "
                        f"{spec.implied} one value per area-interval: check the source's sign adapter")
    return ""


__all__ = ["Aggregate", "AggregateResult", "Bounds", "E0Report", "E0Spec", "Residuals", "Uniformity",
           "aggregate_coverage", "aggregates_from_params", "check_e0", "decompose", "e0_spec", "ieso_clip_resplit",
           "recompute"]
