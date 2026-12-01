"""Commitment inference from published aggregates.

Everywhere but ERCOT the unit commitment under the price is not published, and a copper plate over every offer clears
units that were never on (a market's masked offer stack can hold far more than its published capacity available). The
markets do publish aggregates per area and hour: capacity available, generation, net interchange and cleared
reserves. `infer_commitment` finds the on/off status of each masked offer key, hour by hour, that matches those
aggregates at least cost:

    min  Σ curve cost + no-load·u + start-up·v + transition·cap·(v + w) + Σ penalty·|mismatch|
    s.t. Σ_k (floor_k·u_kt + Σ_s g_kts) + e⁺ − e⁻ = G_gt                       (generation, per fit group and hour)
         Σ_k cap_k·u_kt + c⁺ − c⁻ = C_gt                                       (capacity available)
         R_pgt + short_pgt = published cleared reserve of online-only products (p)
         Σ_up R_pgt ≤ Σ_k (cap_k − floor_k)·u_kt − Σ g;   Σ_down R_pgt ≤ Σ g   (headroom holds what cleared)
         g_kts ≤ width_s·u_kt;  u_kt − u_k,t−1 = v_kt − w_kt;  minimum run and down time where published

**What is fitted and what is scored.** Generation (or demand + net interchange, where generation is unpublished) and
cleared reserves are always fitted, capacity available unless `fit_capacity=False`. Net interchange is never fitted,
and the published **price is never used**, so E2's λ is out of sample.

**An hour without its generation target.** A group's target is its members' sum, so it exists only when every member
published it (a partial sum would understate it). A group-hour without one is fitted on what is left, so its commitment
is not fitted to what ran: the hour is listed in `InferredCommitment.missing` with what was not published, and in its
`notes`, and E2 does not score it (`backcast/e2.py`, "Missing inputs").

**Fit groups.** An area can only be told apart from another by offers attributed to it. Areas that share unattributed
supply form one group, and the group's total is fitted. Each area's figures are then that area's share and are scored
as such: for a market with no attribution, the per-area scores measure the placement, not the commitment.

**Start-up and no-load costs** are used where published. Where they are not (MISO, SPP) `start_up_default` and
`no_load_default` stand in, both 0 by default; the small `transition` charge per MW of capacity stops codes from
trading places between hours for no reason. Where no-load is unpublished a committed key also pays `merit_weight` of
its average offer price per MW of capacity: without that an undispatched key costs nothing, and the MIP has no reason
to prefer cheap keys over dear ones that fit the noisy capacity target better.

**Forced status wins over minimum run and down times.** A published must-run or outage hour is a fact, not a choice:
minimum-time rows do not reach across one, and an outage is not counted as a discretionary stop.

**The identity boundary.** The status is per masked key and says only that the code was on. No fleet row enters here:
`SupplyMap.shares_for` gives every unattributed key the same shares. Columns are ordered by each offer's content, and
keys with identical content by their first row in the stack the market's adapter builds (`MaskedDay.offers`). So where
that order does not depend on the codes, relabelling codes relabels the answer and changes nothing else; where an
adapter orders its stack by code, which of two identical keys is on follows their labels. Either way the aggregates and
every score are the same, and no status says anything about a key beyond its offers.

**Identifiability.** Aggregates pin down a set of keys, not each key: two keys with the same curve and limits are
interchangeable, and subsets of equal capacity can swap. `recovery` scores a synthetic case with known truth.
"""
from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field

import numpy as np
import pandas as pd
import scipy.sparse as sp

from ..model._frozen import finish
from ..model.records import Product
from .masked import POOL, Key, MaskedDay, MaskedError, SupplyMap
from .scoreboard import COLUMNS, HOUR_CLASSES, HourClassifier

MEASURES = ("capacity_available", "generation", "net_interchange", "demand")
RESERVE = "reserves:"
SCORED = ("capacity_available", "generation", "net_interchange")


@dataclass(frozen=True)
class InferenceOptions:
    """Weights and limits of the inference MIP. Penalties are $ per MW of mismatch. `penalty_generation` must exceed
    any offer price, so a mismatch is never cheaper than the MW. `penalty_capacity` is a trade-off, and the one number
    here to re-check on a market's real data: too high and the MIP chases the measurement noise of the published
    capacity through ever different subsets of codes (on the synthetic cases at $1,000 agreement falls to 0.79 and the
    search runs out of time), too low and the committed capacity drifts ($15: 4% of the fleet). `capacity_band` is the
    share of the published capacity inside which no mismatch is charged, because the figure is not a sum of the offers'
    maxima. $60, 1% and `merit_weight` 0.3 were the best of the few values tried on synthetic cases whose capacity
    noise is itself 1%; no real market has been measured."""

    fit_capacity: bool = True
    penalty_generation: float = 5000.0
    penalty_capacity: float = 60.0
    penalty_reserves: float = 2000.0
    transition: float = 0.05
    start_up_default: float = 0.0
    no_load_default: float = 0.0
    merit_weight: float = 0.3
    capacity_band: float = 0.01
    mip_rel_gap: float = 3e-3
    time_limit: float = 60.0

    def __post_init__(self):
        finish(self)
        if not self.transition > 0:
            raise MaskedError("InferenceOptions.transition must be > 0: it is what makes a start and a stop cost "
                              "something, so the start and stop columns are tight")


def check_aggregates(frame: pd.DataFrame, areas: Sequence[str], hours: Sequence[int],
                     products: Iterable[str] = ()) -> pd.DataFrame:
    """The published aggregates, checked: one row per (`hour`, `area`) in the market's areas and the day's hours, and
    only the columns `MEASURES` and `reserves:<product>`. A missing value means not published. Net interchange is net
    export (generation minus demand). Refuses anything else, naming it."""
    missing = [c for c in ("hour", "area") if c not in frame]
    if missing:
        raise MaskedError(f"published aggregates: no column {missing[0]!r}")
    known = set(products)
    bad = [c for c in frame.columns if c not in ("hour", "area", *MEASURES)
           and not (c.startswith(RESERVE) and c[len(RESERVE):] in known)]
    if bad:
        raise MaskedError(f"published aggregates: unknown columns {bad}; use {list(MEASURES)} and "
                          f"reserves:<product> for one of {sorted(known)}")
    if frame.duplicated(["hour", "area"]).any():
        raise MaskedError("published aggregates: an (hour, area) appears twice")
    for col, allowed, what in (("area", set(areas), "areas"), ("hour", set(hours), "hours")):
        out = sorted(set(frame[col]) - allowed, key=str)
        if out:
            raise MaskedError(f"published aggregates: {col} {out[:5]} not in the market's {what}")
    return frame.copy()


def _on_nodes(pub: pd.DataFrame, supply: SupplyMap) -> pd.DataFrame:
    """Published aggregates on the clearing's areas: unchanged, or summed to the pool, an hour staying missing unless
    every area published it."""
    if not supply.pooled:
        return pub.copy()
    cols = [c for c in pub.columns if c not in ("hour", "area")]
    full = pub.set_index(["hour", "area"]).reindex(pd.MultiIndex.from_product(
        [sorted(pub.hour.unique()), list(supply.areas)], names=["hour", "area"]))
    out = full.groupby(level="hour")[cols].sum(min_count=len(supply.areas)).reset_index()
    out.insert(1, "area", POOL)
    return out


def _groups(stack: MaskedDay, supply: SupplyMap) -> dict[str, str]:
    """{clearing area: its fit group}: areas joined by any offer whose supply they share."""
    parent = {a: a for a in supply.nodes}

    def find(a: str) -> str:
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    for area in {o.area for o in stack.offers if not o.virtual and o.status != "unavailable"}:
        places = sorted(supply.shares_for(area))
        for b in places[1:]:
            parent[find(b)] = find(places[0])
    return {a: find(a) for a in supply.nodes}


class _Model:
    """A sparse MIP built column by column, solved on the core's HiGHS instance."""

    def __init__(self):
        self.c, self.lb, self.ub, self.integ = [], [], [], []
        self.ri, self.rj, self.rv, self.rl, self.ru = [], [], [], [], []

    def col(self, cost: float = 0.0, lb: float = 0.0, ub: float = math.inf, integer: bool = False) -> int:
        self.c.append(cost), self.lb.append(lb), self.ub.append(ub), self.integ.append(integer)
        return len(self.c) - 1

    def row(self, terms: Iterable[tuple[int, float]], lo: float, hi: float) -> None:
        r = len(self.rl)
        for j, v in terms:
            self.ri.append(r), self.rj.append(j), self.rv.append(v)
        self.rl.append(lo), self.ru.append(hi)

    def solve(self, gap: float, time_limit: float) -> tuple[str, np.ndarray, float, float]:
        """(status, x, objective, relative gap): the gap between the incumbent and the best bound when the solve
        stopped (0 for a problem with no integer column)."""
        import highspy
        from chatlmp.engine.opf import highs_instance, run_highs

        A = sp.csc_matrix((self.rv, (self.ri, self.rj)), shape=(len(self.rl), len(self.c)))
        d = {"A": A, "cost": np.array(self.c, float), "lb": np.array(self.lb, float), "ub": np.array(self.ub, float),
             "rl": np.array(self.rl, float), "ru": np.array(self.ru, float)}
        h = highs_instance(d)
        h.setOptionValue("time_limit", float(time_limit))
        k = np.flatnonzero(np.array(self.integ, bool)).astype(np.int32)
        if len(k):
            h.changeColsIntegrality(len(k), k, np.full(len(k), highspy.HighsVarType.kInteger))
            h.setOptionValue("mip_rel_gap", float(gap))
            h.setOptionValue("mip_abs_gap", 1e-7)
        x, _, status, obj = run_highs(h)
        info = h.getInfo()
        if info.primal_solution_status != highspy.SolutionStatus.kSolutionStatusFeasible:
            raise MaskedError(f"commitment inference: HiGHS found no feasible commitment (status {status})")
        return status, x, float(obj), float(info.mip_gap) if len(k) else 0.0


@dataclass
class InferredCommitment:
    """The answer for one day. `status`: `hour, code, seq, on, mw`, per masked key and hour. `aggregates`: `hour, area,
    capacity_available, generation`, `net_interchange` where demand is published, and `reserves:<product>` for the
    online-only products published, on the clearing's areas (the pool, when the supply is pooled). `missing`: {hour:
    what was not published} for each hour a fit group had no generation target (module docstring). `mip_gap`: the
    relative gap between the commitment's objective and the solver's best bound when it stopped, within
    `InferenceOptions.mip_rel_gap` when `ok`; a commitment stopped earlier (a time limit, which depends on machine load)
    is the solver's last incumbent, says so in `notes`, and may differ on a rerun."""

    day: object
    status: pd.DataFrame
    aggregates: pd.DataFrame
    solver_status: str
    objective: float
    groups: dict[str, str]
    pooled: bool
    notes: list[str] = field(default_factory=list)
    missing: dict[int, tuple[str, ...]] = field(default_factory=dict)
    ni_fitted: tuple[tuple[str, int], ...] = ()  # (area, hour) whose generation target was demand + net interchange
    mip_gap: float = math.nan  # the relative gap when the MIP stopped

    @property
    def ok(self) -> bool:
        return self.solver_status == "Optimal"

    def on(self, hour: int) -> dict[Key, bool]:
        s = self.status[self.status.hour == hour]
        return {(c, int(q)): bool(v) for c, q, v in zip(s.code, s.seq, s.on)}


def _content(stack: MaskedDay, key: Key) -> tuple:
    """A key's offers without its name: columns are ordered by this so that the solver never sees the code."""
    out = []
    for h in stack.hours:
        o = stack.offer(key, h)
        out.append(() if o is None else (h, o.curve.points, o.curve.kind, o.area or "", o.floor, o.cap, o.no_load or 0.0,
                                         o.start_up or 0.0, o.min_up_h or 0.0, o.min_down_h or 0.0, o.status))
    return tuple(out)


def infer_commitment(stack: MaskedDay, published: pd.DataFrame, supply: SupplyMap, *,
                     products: Sequence[Product] = (), options: InferenceOptions | None = None) -> InferredCommitment:
    """Infer the day's commitment (module docstring). `products` describes the `reserves:<product>` columns."""
    opt = options or InferenceOptions()
    prods = {p.id: p for p in products}
    pub = _on_nodes(check_aggregates(published, supply.areas, stack.hours, prods), supply)
    groups = _groups(stack, supply)
    members: dict[str, list[str]] = {}
    for a, g in groups.items():
        members.setdefault(g, []).append(a)
    cell = pub.set_index(["hour", "area"]).to_dict("index") if len(pub) else {}

    def target(col: str, g: str, hour: int) -> float | None:
        """The group's published total, None unless every member published it."""
        vals = [cell.get((hour, a), {}).get(col, math.nan) for a in members[g]]
        if not vals or any(v is None or not math.isfinite(float(v)) for v in vals):
            return None
        return float(sum(float(v) for v in vals))

    from_ni: set[tuple[str, int]] = set()  # (group, hour) fitted to demand + net interchange

    def generation(g: str, hour: int) -> float | None:
        v = target("generation", g, hour)
        if v is not None:
            return v
        d, ni = target("demand", g, hour), target("net_interchange", g, hour)
        if d is None or ni is None:
            return None
        from_ni.add((g, hour))
        return d + ni

    def unpublished(g: str, hour: int) -> tuple[str, ...]:
        """Why the group has no generation target that hour: the members that published neither form of it."""
        def has(a: str, col: str) -> bool:
            v = cell.get((hour, a), {}).get(col, math.nan)
            return v is not None and math.isfinite(float(v))

        lacking = [a for a in members[g] if not has(a, "generation")
                   and not (has(a, "demand") and has(a, "net_interchange"))]
        whole = [a for a in members[g] if a not in lacking]
        group = f"fit group {'+'.join(members[g])}" if len(members[g]) > 1 else f"area {members[g][0]}"
        if not lacking:  # each member has one form, not all the same one: the group's sum takes one form throughout
            return (f"generation target of {group}: its members publish it in different forms (generation, or demand "
                    f"with net interchange)",)
        return (f"generation target of {group}: not published by {', '.join(lacking)}"
                + (f" (published by {', '.join(whole)})" if whole else ""),)

    position: dict[Key, int] = {}
    for i, o in enumerate(stack.offers):
        position.setdefault(o.key, i)
    runs = {o.key for o in stack.offers if not o.virtual and o.status != "unavailable"}
    keys = sorted((k for k in stack.keys() if k in runs), key=lambda k: (_content(stack, k), position[k]))
    if not keys:
        raise MaskedError(f"commitment inference {stack.day}: the stack has no physical offers")
    if not any(generation(g, h) is not None for g in members for h in stack.hours):
        raise MaskedError(f"commitment inference {stack.day}: nothing to fit; the aggregates give neither generation "
                          f"nor demand with net interchange for any hour")

    m = _Model()
    hours = list(stack.hours)
    u: dict[tuple[Key, int], int] = {}
    pieces: dict[tuple[Key, int], list[int]] = {}
    gen_terms: dict[tuple[str, int], list[tuple[int, float]]] = {}
    cap_terms: dict[tuple[str, int], list[tuple[int, float]]] = {}
    head_terms: dict[tuple[str, int], list[tuple[int, float]]] = {}
    room_terms: dict[tuple[str, int], list[tuple[int, float]]] = {}
    group_of: dict[Key, str] = {}
    share_of: dict[Key, dict[str, float]] = {}

    for k in keys:
        offers = [o for h in hours if (o := stack.offer(k, h)) is not None]
        first = offers[0]
        share_of[k] = supply.shares_for(first.area)
        g = group_of[k] = groups[next(iter(share_of[k]))]
        cap_ref = max(o.cap for o in offers)
        columns: list[int] = []
        for h in hours:
            o = stack.offer(k, h)
            if o is None or o.status == "unavailable":
                j = m.col(ub=0.0)
                u[(k, h)] = j
                columns.append(j)
                pieces[(k, h)] = []
                continue
            no_load = float(o.no_load) if o.no_load is not None else opt.no_load_default + (
                opt.merit_weight * o.curve.cost(0.0, o.cap) if o.cap > 0 else 0.0)
            floor_cost = o.curve.cost(0.0, o.floor) if o.floor > 0 else 0.0
            j = m.col(cost=no_load + floor_cost, lb=1.0 if o.status == "must_run" else 0.0, ub=1.0, integer=True)
            u[(k, h)] = j
            columns.append(j)
            cols = []
            for s in o.curve.segments(o.floor, o.cap):
                c = m.col(cost=s.area() / s.width, ub=s.width)
                m.row([(c, 1.0), (j, -s.width)], -math.inf, 0.0)
                cols.append(c)
                gen_terms.setdefault((g, h), []).append((c, 1.0))
                head_terms.setdefault((g, h), []).append((c, -1.0))
                room_terms.setdefault((g, h), []).append((c, 1.0))
            pieces[(k, h)] = cols
            gen_terms.setdefault((g, h), []).append((j, o.floor))
            cap_terms.setdefault((g, h), []).append((j, o.cap))
            head_terms.setdefault((g, h), []).append((j, o.cap - o.floor))
        starts: list[int | None] = [None] * len(hours)
        stops: list[int | None] = [None] * len(hours)
        for t, h in enumerate(hours):
            o = stack.offer(k, h) or first
            up_cost = (opt.start_up_default if o.start_up is None else float(o.start_up)) + opt.transition * cap_ref
            if t == 0:
                init = stack.initial_on.get(k)
                if init is None:
                    continue
                lhs, rhs = [(columns[0], 1.0)], float(bool(init))
            else:
                lhs, rhs = [(columns[t], 1.0), (columns[t - 1], -1.0)], 0.0
            v, w = m.col(cost=up_cost, ub=1.0), m.col(cost=opt.transition * cap_ref, ub=1.0)
            m.row([*lhs, (v, -1.0), (w, 1.0)], rhs, rhs)
            starts[t], stops[t] = v, w
        min_up = max(int(math.ceil(o.min_up_h or 0)) for o in offers)
        min_down = max(int(math.ceil(o.min_down_h or 0)) for o in offers)
        forced_off = [m.ub[j] == 0.0 for j in columns]
        forced_on = [m.lb[j] == 1.0 for j in columns]

        def window(t: int, length: int, wall: list[bool], cols: list[int | None]) -> list[tuple[int, float]]:
            """The start (or stop) columns of the `length` hours up to `t`, not reaching back past a forced hour."""
            first = max(0, t - length + 1)
            for i in range(t, first - 1, -1):
                if wall[i]:
                    first = i + 1
                    break
            return [(c, 1.0) for c in cols[first:t + 1] if c is not None]

        # a forced outage is not a discretionary stop, so its stop column is not in the minimum-down window
        free_stops = [None if forced_off[t] else stops[t] for t in range(len(hours))]
        for t in range(len(hours)):
            if min_up > 1 and not forced_off[t]:
                recent = window(t, min_up, forced_off, starts)
                if recent:
                    m.row([*recent, (columns[t], -1.0)], -math.inf, 0.0)
            if min_down > 1 and not forced_on[t]:
                recent = window(t, min_down, forced_on, free_stops)
                if recent:
                    m.row([*recent, (columns[t], 1.0)], -math.inf, 1.0)

    # reserve products the headroom can hold: online-only ones, published as a column
    held = [p for c in pub.columns if c.startswith(RESERVE) for p in (prods[c[len(RESERVE):]],)
            if p.online and not p.offline]
    notes = [f"reserves:{p.id}: not inferred (a product offline resources can provide does not need online headroom)"
             for c in pub.columns if c.startswith(RESERVE) for p in (prods[c[len(RESERVE):]],)
             if not (p.online and not p.offline)]
    res: dict[tuple[str, str, int], int] = {}
    lost: dict[int, list[str]] = {}
    for g in members:
        for h in hours:
            v = generation(g, h)
            if v is not None:
                ep, en = m.col(cost=opt.penalty_generation), m.col(cost=opt.penalty_generation)
                m.row([*gen_terms.get((g, h), []), (ep, 1.0), (en, -1.0)], v, v)
            else:
                lost.setdefault(h, []).extend(unpublished(g, h))
            c = target("capacity_available", g, h)
            if opt.fit_capacity and c is not None:
                cp, cn = m.col(cost=opt.penalty_capacity), m.col(cost=opt.penalty_capacity)
                band = opt.capacity_band * abs(c)  # within the band the published figure says nothing; cost decides
                m.row([*cap_terms.get((g, h), []), (cp, 1.0), (cn, -1.0)], c - band, c + band)
            up, down = [], []
            for p in held:
                q = target(f"{RESERVE}{p.id}", g, h)
                if q is None:
                    continue
                r, short = m.col(), m.col(cost=opt.penalty_reserves)
                m.row([(r, 1.0), (short, 1.0)], q, q)
                res[(p.id, g, h)] = r
                if p.direction in ("up", "symmetric"):
                    up.append((r, 1.0))
                if p.direction in ("down", "symmetric"):
                    down.append((r, 1.0))
            if up:
                m.row([*up, *[(j, -v) for j, v in head_terms.get((g, h), [])]], -math.inf, 0.0)
            if down:
                m.row([*down, *[(j, -v) for j, v in room_terms.get((g, h), [])]], -math.inf, 0.0)

    status, x, obj, mip_gap = m.solve(opt.mip_rel_gap, opt.time_limit)
    if status != "Optimal":  # an incumbent, not a solution: a time limit stops it where machine load says
        notes.append(f"commitment: the MIP stopped at {status!r} with a relative gap of {mip_gap:.2%} (asked "
                     f"{opt.mip_rel_gap:.2%}): this is the solver's last incumbent, and a run with more time (or a "
                     "less loaded machine) may commit differently")

    rows = []
    totals: dict[tuple[int, str], dict[str, float]] = {(h, a): {"capacity_available": 0.0, "generation": 0.0}
                                                       for h in hours for a in supply.nodes}
    for k in keys:
        for h in hours:
            on = x[u[(k, h)]] > 0.5
            o = stack.offer(k, h)
            mw = 0.0
            if on and o is not None:
                mw = o.floor + float(sum(x[c] for c in pieces[(k, h)]))
                for a, s in share_of[k].items():
                    totals[(h, a)]["capacity_available"] += o.cap * s
                    totals[(h, a)]["generation"] += mw * s
            rows.append({"hour": h, "code": k[0], "seq": k[1], "on": bool(on), "mw": mw})
    frame = []
    for (h, a), v in totals.items():
        row = {"hour": h, "area": a, **v}
        d = cell.get((h, a), {}).get("demand")
        if d is not None and math.isfinite(float(d)):
            row["net_interchange"] = v["generation"] - float(d)
        for p in held:
            r = res.get((p.id, groups[a], h))
            if r is None:
                continue
            col = f"{RESERVE}{p.id}"
            own = cell.get((h, a), {}).get(col, math.nan)
            whole = target(col, groups[a], h)
            row[col] = float(x[r]) * (float(own) / whole if whole else 1.0 / len(members[groups[a]]))
        frame.append(row)
    missing = {h: tuple(lost[h]) for h in hours if h in lost}
    if missing:
        notes.append(f"hours {', '.join(map(str, missing))}: no generation target, so their commitment is not fitted to "
                     f"what ran and E2 does not score them ({'; '.join(dict.fromkeys(x for v in missing.values() for x in v))})")
    ni_fitted = sorted({(a, h) for g, h in from_ni for a in members[g]} |
                       ({(POOL, h) for _, h in from_ni} if supply.pooled else set()))
    if from_ni:
        notes.append(f"net_interchange: generation is unpublished in {len({h for _, h in from_ni})} hour(s), so the "
                     "inference fitted demand + net interchange there; their net interchange is the fit and is not "
                     "scored")
    return InferredCommitment(stack.day, pd.DataFrame(rows), pd.DataFrame(frame), status, obj, groups, supply.pooled,
                              notes, missing, tuple(ni_fitted), mip_gap)


# ---- scoring -------------------------------------------------------------------------------------------------------
def classify_hours(intervals: Mapping[int, object], classifier: HourClassifier,
                   binding: Mapping[int, int] | None = None, energy: Mapping[int, float] | None = None,
                   penalty_priced: Mapping[int, bool] | None = None) -> dict[int, str]:
    """{hour: hour class} from published facts only (interval end, binding constraints, published energy price,
    whether a penalty priced the hour), never from a model's answer."""
    return {h: classifier.classify(iv, binding=(binding or {}).get(h, 0), energy=(energy or {}).get(h),
                                   penalty_priced=bool((penalty_priced or {}).get(h, False)))
            for h, iv in intervals.items()}


def score_aggregates(inferred: InferredCommitment, published: pd.DataFrame, hour_class: Mapping[int, str] | Callable[[int], str],
                     *, rung: str = "E2") -> pd.DataFrame:
    """The errors of the inferred aggregates against the published ones, as a scoreboard frame (`score`'s input):
    metric `<measure>:<area>`, per hour class (model − published; hours or measures not published are left out).
    Generation, the cleared reserves and (with `fit_capacity`) the capacity are the inference's own targets, so their
    errors say how well the fit met them; net interchange is out of sample, except in the hours whose generation target
    was demand + net interchange (`InferredCommitment.ni_fitted`), which are left out."""
    pub = published
    if inferred.pooled:
        cols = [c for c in pub.columns if c not in ("hour", "area")]
        n = pub["area"].nunique()
        pub = pub.groupby("hour")[cols].sum(min_count=n).reset_index()
        pub.insert(1, "area", POOL)
    both = inferred.aggregates.merge(pub, on=["hour", "area"], suffixes=("", "__pub"))
    of = hour_class.__getitem__ if isinstance(hour_class, Mapping) else hour_class
    measures = [c for c in inferred.aggregates.columns if c in SCORED or c.startswith(RESERVE)]
    parts = []
    fit_ni = set(inferred.ni_fitted)
    for c in measures:
        pc = f"{c}__pub"
        if pc not in both:
            continue
        rows = both
        if c == "net_interchange" and fit_ni:  # generation was fitted to it there: the error would be the fit's
            rows = both[[(a, int(h)) not in fit_ni for a, h in zip(both.area, both.hour)]]
        err = pd.to_numeric(rows[c], errors="coerce") - pd.to_numeric(rows[pc], errors="coerce")
        parts.append(pd.DataFrame({"rung": rung, "metric": [f"{c}:{a}" for a in rows.area],
                                   "hour_class": [of(int(h)) for h in rows.hour], "error": err.to_numpy(float)}))
    if not parts:
        return pd.DataFrame(columns=list(COLUMNS))
    out = pd.concat(parts, ignore_index=True)
    bad = sorted(set(out.hour_class) - set(HOUR_CLASSES))
    if bad:
        raise MaskedError(f"score_aggregates: unknown hour classes {bad}")
    return out[np.isfinite(out.error)].reset_index(drop=True)


@dataclass(frozen=True)
class Recovery:
    """How close an inferred commitment is to a known truth (synthetic cases only): the share of code-hours with the
    true status, the same weighted by capacity, and the committed-capacity error per hour (MW)."""

    n: int
    agreement: float
    capacity_agreement: float
    capacity_mae: float
    capacity_max: float

    def within(self, agreement: float, capacity_mw: float) -> bool:
        return self.agreement >= agreement and self.capacity_max <= capacity_mw


def recovery(inferred: InferredCommitment, truth: Mapping[tuple[Key, int], bool], stack: MaskedDay) -> Recovery:
    """Compare with the known status {(key, hour): on}; keys absent from `truth` are off."""
    agree = weight = hits = 0.0
    n = 0
    by_hour: dict[int, float] = {h: 0.0 for h in stack.hours}
    for r in inferred.status.to_dict("records"):
        k, h = (r["code"], int(r["seq"])), int(r["hour"])
        o = stack.offer(k, h)
        if o is None:
            continue
        true_on = bool(truth.get((k, h), False))
        n += 1
        agree += float(bool(r["on"]) == true_on)
        weight += o.cap
        hits += o.cap * float(bool(r["on"]) == true_on)
        by_hour[h] += o.cap * (float(bool(r["on"])) - float(true_on))
    gaps = np.abs(np.array(list(by_hour.values()), float))
    return Recovery(n, agree / n if n else math.nan, hits / weight if weight else math.nan, float(gaps.mean()),
                    float(gaps.max()))


__all__ = ["InferenceOptions", "InferredCommitment", "MEASURES", "RESERVE", "Recovery", "check_aggregates",
           "classify_hours", "infer_commitment", "recovery", "score_aggregates"]
