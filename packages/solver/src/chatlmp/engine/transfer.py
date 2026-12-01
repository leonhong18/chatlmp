"""Transfer capability with contingencies (FCITC), its AC confirmation, and the screen the hosting map shares.

The **FCITC** (first contingency incremental transfer capability) of a source→sink transfer is the largest transfer
t ≥ 0 at which no monitored element exceeds its limit, in the base case or after any contingency of the set:

    P0_e,c + t · D_e,c  ≤  limit_e,c          for every (element e, contingency c) with |D_e,c| ≥ min_tdf

P0 is the element's pre-transfer flow and D its transfer distribution factor: the PTDF in the base case, the OTDF
after a contingency (flow on e per MW transferred, with c out). Both are exact DC quantities **solved from the
loaded topology on every run** (a design rule: no learned shift factor enters a solve). They come from the
SCOPF engine's post-contingency machinery (`scopf.PostFlows`): one block of LODF columns per 1,024 outages over the
topology's single LU factor, applied to the pre-transfer flows and to the flows with 1 MW transferred, so every
contingency kind the SCOPF handles (single branches, islanding singles, `.con` lists with tripped units, islanding
lists) is handled here the same way. D is the difference of the two, which is exact because DC flows are linear in
the injections.

- **Pre-existing violations.** An element already over its limit, in the direction the transfer pushes it, cannot
  set a capability (it would be negative). It is skipped and reported (`pre_existing`), as PowerWorld's ATC option
  and PJM's deliverability screens do; a transfer that relieves it is unaffected.
- **min_tdf.** An element whose |PTDF| or |OTDF| is below this is not limited by the transfer (SPP's deliverability
  study uses 3%, PJM 5%). The brute-force check (`tests/test_transfer.py`) applies the same rule.
- **Multiple directions** run together: every LODF block is computed once and applied to each direction's flows.

**AC confirmation** (`ac_transfer_limit`) takes a limiter (element, contingency) and searches the transfer at which
its full AC post-contingency flow reaches the limit (MVA, the larger end), starting from the DC answer: secant
steps with bisection safeguards, each step a Newton-Raphson solve with reactive limits warm-started from the last.
It reports `converged` (the AC limit), `collapse` (the power flow stops solving first: the transfer at the last
solved point, located within the tolerance), `not_located` (the solve budget ran out before either was located
within the tolerance: the largest transfer a solve found within the limit, its flow and the `bracket` [lo, hi] the
limit lies in, hi being a transfer past the limit or one that did not solve, or None if no solve went past it yet),
`not_reached` (still within the limit at the search's ceiling), `pre_existing` or `base_diverged`. This is PowerWorld's "iterated linear then full
contingency" for the pairs that matter, not a re-screen of every pair in AC.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field

from ..model.case import Case
from .acpf import ACOptions, ac_power_flow
from .dcpf import DCSolver
from .network import Topology, topology
from .scopf import CtgSet, Monitored, PostFlows, ScopfOptions, contingency_set, monitored_set
from .scopf import monitoring_notes as scopf_monitoring_notes
from .sensitivity import Group


class ScreenOptions(BaseModel):
    """What a transfer or hosting screen monitors, which contingencies it applies, and how it confirms in AC."""

    model_config = ConfigDict(extra="forbid")  # a misspelt option is refused, never run with the default

    contingencies: Literal["n1", "imported", "none"] = Field(
        "n1", description="n1: every in-service branch; imported: the case's .con list; none: base case only")
    monitored: Literal["all", "imported"] = Field(
        "all", description="all: every rated in-service branch; imported: the case's .mon set (branches, interfaces)")
    monitor_min_kv: float = Field(0.0, ge=0, description="monitor only branches at or above this kV")
    contingency_min_kv: float = Field(0.0, ge=0, description="N-1 only over branches at or above this kV")
    rating: Literal["a", "b"] = Field("a", description="post-contingency limit: rate A, or rate B where set")
    min_tdf: float = Field(0.03, ge=0.0, le=1.0, description="a |PTDF| or |OTDF| below this cannot limit the transfer")
    ac_top: int = Field(5, ge=0, le=200, description="AC-confirm this many of the most limiting results (0: DC only)")

    def scopf(self, islanding: str = "skip") -> ScopfOptions:
        return ScopfOptions(contingencies=self.contingencies, monitored=self.monitored,
                            monitor_min_kv=self.monitor_min_kv, contingency_min_kv=self.contingency_min_kv,
                            rating=self.rating, islanding=islanding)


class AtcOptions(ScreenOptions):
    islanding: Literal["skip", "include"] = Field(
        "skip", description="single-branch outages that island buses: skipped (counted) or included with the "
                            "island's injection lost and picked up by the reference")
    limiters: int = Field(50, ge=1, le=20000, description="limiter rows kept per direction, most limiting first")


# ---- the screen: monitored elements, contingencies, base flows ------------------------------------------------
@dataclass
class Screen:
    case: Case
    topo: Topology
    solver: DCSolver
    mon: Monitored
    ctgs: CtgSet
    pf: PostFlows
    active: np.ndarray  # bool per contingency (singles, then list entries)
    skipped: dict
    f0: np.ndarray  # pre-transfer DC branch flows, MW
    pg: np.ndarray
    pd: np.ndarray

    @property
    def ns(self) -> int:
        return len(self.ctgs.single)

    def ctg_name(self, c: int) -> str:
        return self.ctgs.name(c)

    def ctg_elements(self, c: int) -> tuple[list[int], list[int]]:
        """(branches opened, units tripped) by contingency c (−1: base case)."""
        if c < 0:
            return [], []
        if c < self.ns:
            return [int(self.ctgs.single[c])], []
        m = self.ctgs.multi[c - self.ns]
        return [int(b) for b in m.branches], [int(g) for g in m.gens]

    def element_branches(self, e: int) -> tuple[np.ndarray, np.ndarray]:
        w = self.mon.W[e]
        return w.indices.astype(int), w.data.astype(float)

    def limit(self, c: int) -> np.ndarray:
        return self.mon.limit if c < 0 else self.mon.limit_ctg


def monitoring_notes(sc: Screen) -> list[str]:
    """Plain notes when the screen monitors nothing, so no limit can bind (a null FCITC, every site at max_mw): the
    case has no thermal rating at all, or the monitored set's filters leave none. Empty when something is monitored."""
    return scopf_monitoring_notes(sc.case, sc.mon)


def build_screen(case: Case, topo: Topology, solver: DCSolver, pg: np.ndarray, pd: np.ndarray, opts: ScreenOptions,
                 islanding: str = "skip", skip_islanding_lists: bool = False) -> Screen:
    """Monitored set, contingency set (islanding singles classified) and the pre-transfer DC flows."""
    so = opts.scopf(islanding)
    mon = monitored_set(case, topo, so)
    ctgs = contingency_set(case, topo, so)
    pf = PostFlows(case, topo, solver, mon, ctgs, cache_bytes=0)  # blocks are streamed once: nothing to keep
    pf.classify()
    active = np.ones(ctgs.n, bool)
    skipped = dict(ctgs.skipped)
    nrad = int(ctgs.radial.sum())
    if nrad and islanding == "skip":
        active[: len(ctgs.single)] &= ~ctgs.radial
        skipped["islanding"] = nrad
    if skip_islanding_lists:
        for i in range(len(ctgs.multi)):
            if pf._multi_model(i)["islands"]:
                active[len(ctgs.single) + i] = False
                skipped["islanding list entries"] = skipped.get("islanding list entries", 0) + 1
    f0 = solver.solve(pg, pd).pf
    return Screen(case, topo, solver, mon, ctgs, pf, active, skipped, f0, np.asarray(pg, float), np.asarray(pd, float))


def injection(case: Case, source: Group, sink: Group) -> np.ndarray:
    """Bus injections (MW) of a 1 MW source→sink transfer."""
    x = np.zeros(case.nb)
    np.add.at(x, source.buses, source.weights)
    np.add.at(x, sink.buses, -sink.weights)
    return x


def pair_limits(P0: np.ndarray, D: np.ndarray, L: np.ndarray, tdf: float):
    """(transfer limit MW, pre-existing mask, headroom MW) per (element, contingency) entry: inf where the transfer
    cannot limit it (|D| < tdf) or it is already violated in the direction the transfer pushes it."""
    up = D >= max(tdf, 1e-12)
    dn = D <= -max(tdf, 1e-12)
    hit = up | dn
    head = np.where(up, L - P0, L + P0)
    pre = hit & (head < 0)
    with np.errstate(divide="ignore", invalid="ignore"):
        t = np.where(hit & ~pre, head / np.abs(D), np.inf)
    return t, pre, head


# ---- FCITC -------------------------------------------------------------------------------------------------
@dataclass
class Limiter:
    element: int  # row of the monitored set
    contingency: int  # −1: base case
    mw: float  # the transfer at which this pair reaches its limit (inf for a pre-existing violation)
    otdf: float  # D: PTDF in the base case, OTDF after the contingency
    ptdf: float  # the element's base-case PTDF for this transfer
    p0: float  # pre-transfer flow (base case or post-contingency), MW
    limit: float  # MW
    headroom: float  # MW to the limit in the direction the transfer pushes (< 0: pre-existing violation)
    ac: dict | None = None


@dataclass
class TransferResult:
    source: Group
    sink: Group
    x: np.ndarray  # bus injections of 1 MW transferred
    fcitc: float | None  # None: nothing limits the transfer
    limiters: list[Limiter]
    pre_existing: list[Limiter]
    n_pre_existing: int
    pairs: int  # (element, contingency) pairs with |D| ≥ min_tdf
    ptdf: np.ndarray  # base-case PTDF of every branch
    timings: dict = field(default_factory=dict)

    @property
    def label(self) -> str:
        return f"{self.source.label} → {self.sink.label}"


class _Keep:
    """The k smallest limits seen so far, with what identifies them."""

    def __init__(self, k: int):
        self.k = k
        self.cols: list[tuple] = []

    def add(self, t: np.ndarray, e: np.ndarray, c: np.ndarray, *extra: np.ndarray, largest: bool = False) -> None:
        if not len(t):
            return
        key = -t if largest else t
        if len(t) > self.k:
            sel = np.argpartition(key, self.k)[: self.k]
            t, e, c, extra = t[sel], e[sel], c[sel], tuple(a[sel] for a in extra)
        self.cols.append((t, e, c, *extra))
        if sum(len(x[0]) for x in self.cols) > 4 * self.k:
            self.compact(largest)

    def compact(self, largest: bool = False):
        if not self.cols:
            return
        cat = [np.concatenate([x[i] for x in self.cols]) for i in range(len(self.cols[0]))]
        key = -cat[0] if largest else cat[0]
        order = np.lexsort((cat[2], cat[1], key))[: self.k]  # ties: element, then contingency order
        self.cols = [tuple(a[order] for a in cat)]

    def rows(self, largest: bool = False) -> list[tuple]:
        self.compact(largest)
        return list(zip(*[a.tolist() for a in self.cols[0]])) if self.cols else []


def fcitc(screen: Screen, directions: list[tuple[Group, Group]], opts: AtcOptions, cancel=None,
          progress=None) -> list[TransferResult]:
    """FCITC of every direction over the screen's monitored set and contingencies (DC, exact)."""
    t0 = time.perf_counter()
    case, pf, mon = screen.case, screen.pf, screen.mon
    tdf = opts.min_tdf
    xs = [injection(case, s, k) for s, k in directions]
    fd = [screen.solver.solve(screen.pg, screen.pd - x).pf for x in xs]  # flows with 1 MW transferred
    keep = [_Keep(opts.limiters) for _ in xs]
    pre_keep = [_Keep(min(opts.limiters, 50)) for _ in xs]
    n_pre = [0] * len(xs)
    n_pairs = [0] * len(xs)
    W = mon.W
    P0b = np.asarray(W @ screen.f0)
    Db = [np.asarray(W @ f) - P0b for f in fd]
    eidx = np.arange(mon.n)

    def take(i, P0, D, L, cols):
        """Fold one block (elements × len(cols)) of one direction into its running results."""
        t, pre, head = pair_limits(P0, D, L, tdf)
        n_pairs[i] += int(np.count_nonzero(np.abs(D) >= max(tdf, 1e-12)))
        ok = np.isfinite(t)
        if ok.any():
            r, j = np.nonzero(ok)
            keep[i].add(t[r, j], eidx[r], cols[j], D[r, j], P0[r, j], head[r, j])
        if pre.any():
            r, j = np.nonzero(pre)
            n_pre[i] += len(r)
            pre_keep[i].add(-head[r, j], eidx[r], cols[j], D[r, j], P0[r, j], head[r, j], largest=True)

    for i in range(len(xs)):
        take(i, P0b[:, None], Db[i][:, None], mon.limit[:, None], np.array([-1]))
    ns = screen.ns
    js_all = np.flatnonzero(screen.active[:ns])
    total = len(js_all) + int(screen.active[ns:].sum())
    done = 0
    Lc_ctg = mon.limit_ctg[:, None]
    for s in range(0, len(js_all), PostFlows.BLOCK):
        if cancel and cancel():
            break
        js = js_all[s:s + PostFlows.BLOCK]
        Lc, zero = pf._lc_block(js)
        post0 = pf._elements(pf._single_post(js, screen.f0, Lc, zero))
        for i, f in enumerate(fd):
            D = pf._elements(pf._single_post(js, f, Lc, zero)) - post0
            take(i, post0, D, Lc_ctg, js)
        done += len(js)
        if progress:
            progress(done, total)
    for m in range(len(screen.ctgs.multi)):
        c = ns + m
        if not screen.active[c] or (cancel and cancel()):
            continue
        post0 = np.asarray(W @ pf.multi_post(m, screen.f0, screen.pg, screen.pd))[:, None]
        for i, (f, x) in enumerate(zip(fd, xs)):
            D = np.asarray(W @ pf.multi_post(m, f, screen.pg, screen.pd - x))[:, None] - post0
            take(i, post0, D, Lc_ctg, np.array([c]))
        done += 1
    if progress:
        progress(done, total)

    out = []
    ms = (time.perf_counter() - t0) * 1e3
    for i, (src, snk) in enumerate(directions):
        def lim(row, base_d=Db[i]):
            t, e, c, d, p0, head = row
            return Limiter(int(e), int(c), float(t), float(d), float(base_d[int(e)]), float(p0),
                           float(screen.limit(int(c))[int(e)]), float(head))

        rows = [lim(r) for r in keep[i].rows()]
        pre = [lim(r) for r in pre_keep[i].rows(largest=True)]
        for p in pre:
            p.mw = float("inf")
        ptdf = fd[i] - screen.f0
        out.append(TransferResult(src, snk, xs[i], rows[0].mw if rows else None, rows, pre, n_pre[i], n_pairs[i],
                                  ptdf, {"screen_ms": ms}))
    return out


# ---- AC confirmation --------------------------------------------------------------------------------------
def ac_transfer_limit(case: Case, topo: Topology, pg, vg, pd, qd, x: np.ndarray, branches: np.ndarray,
                      weights: np.ndarray, ctg_branches: list[int], ctg_gens: list[int], limit: float, t_dc: float,
                      slope: float, interface: bool = False, tol_pct: float = 0.1, tol_mw: float = 1.0,
                      max_solves: int = 14) -> dict:
    """The transfer t (MW along x) at which the element reaches `limit` in a full AC solve after the contingency.

    The element's flow is the larger end's |S| (MVA) for a branch, the signed weighted MW sum for an interface
    (sign: the way the DC transfer pushes it). Transfers are applied as in a transfer study: x · t added to the bus
    injections, units unchanged, the slack picking up losses."""
    t_start = time.perf_counter()
    on = topo.branch_on.copy()
    on[list(ctg_branches)] = False
    gen_on = topo.gen_on.copy()
    if ctg_gens:
        gen_on[list(ctg_gens)] = False
    pg2 = np.where(gen_on, pg, 0.0)
    t2 = topology(case, on, gen_on)
    sign = 1.0 if slope >= 0 else -1.0
    rate_tol = max(limit * tol_pct / 100.0, 0.05)
    state = {"V": None, "solves": 0}

    def g(t: float):
        state["solves"] += 1
        r = ac_power_flow(case, t2, pg=pg2, vg=vg, pd=pd - t * x, qd=qd, opts=ACOptions(), V0=state["V"])
        if not r.converged:
            return None
        state["V"] = r.V
        if interface:
            val = sign * float(np.dot(weights, r.sf.real[branches]))
        else:
            k = int(branches[0])
            val = float(max(abs(r.sf[k]), abs(r.st[k])))
        return val - limit

    def done(status, mw=None, flow=None):
        return {"status": status, "mw": None if mw is None else float(mw), "dc_mw": float(t_dc),
                "flow": None if flow is None else float(flow + limit), "limit": float(limit),
                "solves": state["solves"], "ms": round((time.perf_counter() - t_start) * 1e3, 1)}

    g0 = g(0.0)
    if g0 is None:
        return done("base_diverged")
    if g0 >= 0:
        return done("pre_existing", 0.0, g0)
    lo, glo = 0.0, g0
    pts = [(0.0, g0)]  # solved points below the limit, for the secant slope
    hi = ghi = None
    hi_div = False
    s = max(abs(slope), 1e-3)
    t = max(float(t_dc), 1.0)
    t_max = 4.0 * max(t_dc, 250.0) + 2000.0
    while state["solves"] < max_solves:
        gv = g(t)
        if gv is None:
            hi, ghi, hi_div = t, None, True
        elif abs(gv) <= rate_tol:
            return done("converged", t, gv)
        elif gv < 0:
            if t > lo:
                lo, glo = t, gv
                pts.append((t, gv))
        else:
            hi, ghi, hi_div = t, gv, False
        if hi is not None and hi - lo <= tol_mw:
            if hi_div:
                return done("collapse", lo, glo)
            return done("converged", lo + (-glo) * (hi - lo) / (ghi - glo), 0.0)
        if hi is None:
            (ta, ga), (tb, gb) = pts[-2:] if len(pts) > 1 else (pts[0], pts[0])
            if tb > ta and (gb - ga) / (tb - ta) > 1e-6:
                s = (gb - ga) / (tb - ta)
            t = lo + (-glo) / s
            if not np.isfinite(t) or t <= lo:
                t = lo * 1.5 + 100.0
            if t > t_max:
                g_far = g(t_max)
                if g_far is not None and g_far < 0:
                    return done("not_reached", None, g_far)
                t = t_max
        elif hi_div:
            t = 0.5 * (lo + hi)
        else:
            t = lo + (-glo) * (hi - lo) / (ghi - glo)
            if (t - lo) < 0.05 * (hi - lo) or (hi - t) < 0.05 * (hi - lo):
                t = 0.5 * (lo + hi)
    # The budget ran out before the limit was located within tol_mw (every located end returns inside the loop): the
    # largest transfer a solve found within the limit, its flow, and the bracket the limit lies in. Its upper end is the
    # smallest transfer tried past the limit or that did not solve (so the limit is a crossing or the collapse), or
    # None when no solve has gone past it yet: neither `collapse` nor `not_reached` (t_max) has been established.
    out = done("not_located", lo, glo)
    out["bracket"] = [float(lo), None if hi is None else float(hi)]
    return out


def ac_tasks(screen: Screen, items: list[tuple[np.ndarray, Limiter]], vg, qd) -> list[dict]:
    """One AC confirmation task per (injection vector, limiter), as plain data for a worker process."""
    tasks = []
    for x, lim in items:
        br, wt = screen.element_branches(lim.element)
        cb, cg = screen.ctg_elements(lim.contingency)
        tasks.append({"x": x, "branches": br, "weights": wt, "interface": bool(screen.mon.branch[lim.element] < 0),
                      "ctg_branches": cb, "ctg_gens": cg, "limit": lim.limit, "t_dc": lim.mw, "slope": lim.otdf})
    return tasks


def run_ac_tasks(case: Case, topo: Topology, pg, vg, pd, qd, tasks: list[dict], parallel: bool = True,
                 cancel=None, progress=None) -> list[dict | None]:
    """AC confirmations, on the worker pool when there are several (each is independent)."""
    out: list[dict | None] = [None] * len(tasks)
    if not tasks:
        return out
    from . import parallel as par

    common = {"pg": pg, "vg": vg, "pd": pd, "qd": qd}
    if parallel and len(tasks) > 1 and par.workers() > 1:
        from concurrent.futures import FIRST_COMPLETED, wait

        base = {"case_id": case.id, "patch": case.meta.get("patch"), "branch_on": topo.branch_on,
                "gen_on": topo.gen_on, **common}
        futs = {par.pool().submit(par.transfer_ac, {**base, **t}): i for i, t in enumerate(tasks)}
        pending = set(futs)
        n = 0
        while pending:
            done, pending = wait(pending, timeout=0.25, return_when=FIRST_COMPLETED)
            for f in done:
                out[futs[f]] = f.result()
                n += 1
                if progress:
                    progress(n, len(tasks))
            if cancel and cancel():
                for f in pending:
                    f.cancel()
                break
        return out
    for i, t in enumerate(tasks):
        if cancel and cancel():
            break
        out[i] = ac_transfer_limit(case, topo, **common, **t)
        if progress:
            progress(i + 1, len(tasks))
    return out


def run_atc(case: Case, topo: Topology, solver: DCSolver, pg, pd, directions: list[tuple[Group, Group]],
            opts: AtcOptions, vg=None, qd=None, parallel: bool = True, progress=None,
            cancel=None) -> tuple[Screen, list[TransferResult], str]:
    """FCITC of every direction, then AC confirmation of each direction's `ac_top` most limiting pairs. Returns
    (screen, results, state) with state "done" or "cancelled"."""
    t0 = time.perf_counter()
    sc = build_screen(case, topo, solver, pg, pd, opts, islanding=opts.islanding)
    res = fcitc(sc, directions, opts, cancel, progress)
    if cancel and cancel():
        return sc, res, "cancelled"
    if opts.ac_top and vg is not None and qd is not None and not case.meta.get("dc_only"):
        t1 = time.perf_counter()
        items = [(r.x, lim) for r in res for lim in r.limiters[: opts.ac_top]]
        out = run_ac_tasks(case, topo, pg, vg, pd, qd, ac_tasks(sc, items, vg, qd), parallel=parallel, cancel=cancel)
        for (_, lim), a in zip(items, out):
            lim.ac = a
        for r in res:
            r.timings["ac_ms"] = (time.perf_counter() - t1) * 1e3
    for r in res:
        r.timings["total_ms"] = (time.perf_counter() - t0) * 1e3
    return sc, res, "cancelled" if cancel and cancel() else "done"


__all__ = ["run_atc", "ScreenOptions", "AtcOptions", "Screen", "build_screen", "fcitc", "TransferResult", "Limiter",
           "pair_limits", "injection", "ac_transfer_limit", "ac_tasks", "run_ac_tasks"]
