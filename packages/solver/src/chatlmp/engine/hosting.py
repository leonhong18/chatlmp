"""Injection capability and load hosting at every candidate bus, with N-1: the hosting heatmap.

For a candidate bus b, the **injection capability** (generation) is the FCITC of a transfer from b to the balancing
group (online units by capacity, or loads), and the **load hosting** is the FCITC of the reverse transfer: the
largest MW at b before any monitored element exceeds its limit in the base case or after any contingency, with the
same min_tdf rule and pre-existing-violation rule as `transfer.fcitc`. `tests/test_hosting.py` checks every bus it
samples against `fcitc(bus b → system)` itself.

Doing that FCITC per bus would cost elements × contingencies × buses (15k × 14k × 6.8k on an 8,800-bus case).
The screen gets the same numbers from three facts:

1. **Distribution factors factor.** With F[l, b] the flow on branch l per MW injected at b and withdrawn by the
   balancing group (one LU solve per candidate bus), the OTDF of element e after outage k is
   D_b(e, k) = F[e, b] + L(e, k) F[k, b], with L the LODF. L(e, ·) for every contingency comes from one transposed
   solve (e's PTDF row), so each element is processed independently: on the worker pool, F shared read-only.
2. **Candidates by threshold.** D_b(e, k) can reach min_tdf only at buses where |F[e, b]| ≥ min_tdf / 2 or
   |L(e, k) F[k, b]| ≥ min_tdf / 2 (a list entry over C: some |Lv_j|·|C|·|F[C_j, b]| ≥ min_tdf / 2): the rows of F
   thresholded at min_tdf / 2 and sorted give each pair's candidate buses without touching the rest. Where the
   coefficient is above 1 (a list entry, an interface, a negative reactance; a single outage on positive reactances
   has |L| ≤ 1, since a unit source-to-sink flow carries at most 1 on any branch) the row is read whole.
3. **Far contingencies are bounded together.** For the contingencies with |L(e, k)| < ε (most of them), D lies in
   F[e, b] ± ε·max_k |F[k, b]|, so the whole family is bounded below by its smallest headroom over that interval.
   Only where the bound falls under the bus's best limit so far (base case and near pairs, capped at `max_mw`) is
   the family evaluated exactly, which is O(contingencies) for that (element, bus).

Every capability is therefore exact under the screen's definition (to rounding), capped at `max_mw` (reported as
"≥ max_mw"). Shift factors are solved from the loaded topology on every run; nothing is learned. Islanding outages
(single branches and list entries) are skipped and counted: an injection inside the island would be lost with it.

AC confirmation re-solves the binding (element, contingency) of the `ac_top` best sites per side in full AC
(`transfer.ac_transfer_limit`), on the worker pool.
"""
from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from multiprocessing import shared_memory
from typing import Literal

import numpy as np
from pydantic import Field

from ..model.case import BASE_KV, Case
from .dcpf import DCSolver
from .network import Topology
from .sensitivity import lu_solve_columns, make_group
from .transfer import Limiter, Screen, ScreenOptions, ac_tasks, build_screen, run_ac_tasks


class HostingOptions(ScreenOptions):
    min_kv: float = Field(138.0, ge=0, description="candidate buses at or above this kV")
    buses: list[int] | None = Field(None, description="candidate buses by external number (overrides min_kv)")
    balance: Literal["gen", "load"] = Field(
        "gen", description="who balances the injection or serves the withdrawal: online units by capacity, or loads")
    max_mw: float = Field(3000.0, gt=0, description="study up to this many MW per bus (larger shows as ≥ max_mw)")
    min_tdf: float = Field(0.03, ge=0.005, le=1.0, description="a |PTDF| or |OTDF| below this cannot limit the site")
    ac_top: int = Field(10, ge=0, le=200, description="AC-confirm the binding limiter of this many best sites per side")
    near: float = Field(1.0, gt=0.0, le=4.0, description="ε as a share of min_tdf: contingencies with |LODF| below ε "
                        "are bounded as a family (speed only; the result is exact either way)")


SIDES = ("gen", "load")
CHUNK = 192  # elements per worker task


# ---- shared read-only arrays -----------------------------------------------------------------------------
class Shared:
    """Arrays in shared memory for the worker pool (read-only there). `arrays` are views into it."""

    def __init__(self):
        self.blocks: list[shared_memory.SharedMemory] = []
        self.spec: dict = {}
        self.arrays: dict = {}
        self.run = uuid.uuid4().hex[:12]

    def empty(self, name: str, shape, dtype) -> np.ndarray:
        n = int(np.prod(shape)) * np.dtype(dtype).itemsize
        shm = shared_memory.SharedMemory(create=True, size=max(n, 1))
        self.blocks.append(shm)
        a = np.ndarray(shape, dtype=dtype, buffer=shm.buf)
        self.spec[name] = (shm.name, tuple(shape), np.dtype(dtype).str)
        self.arrays[name] = a
        return a

    def put(self, name: str, a: np.ndarray) -> np.ndarray:
        out = self.empty(name, a.shape, a.dtype)
        out[...] = a
        return out

    def close(self) -> None:
        self.arrays.clear()
        for b in self.blocks:
            try:
                b.close()
                b.unlink()
            except FileNotFoundError:
                pass
        self.blocks.clear()


_ATTACHED: dict = {"run": None, "blocks": [], "arrays": {}}


def attach(run: str, spec: dict) -> dict:
    """The shared arrays of a run, in a worker (kept until the next run arrives)."""
    if _ATTACHED["run"] != run:
        for b in _ATTACHED["blocks"]:
            try:
                b.close()
            except BufferError:
                pass
        blocks, arrays = [], {}
        for name, (shm_name, shape, dtype) in spec.items():
            shm = shared_memory.SharedMemory(name=shm_name, track=False)
            blocks.append(shm)
            arrays[name] = np.ndarray(shape, dtype=np.dtype(dtype), buffer=shm.buf)
        _ATTACHED.update(run=run, blocks=blocks, arrays=arrays)
    return _ATTACHED["arrays"]


# ---- the screen --------------------------------------------------------------------------------------------
def side_limits(D: np.ndarray, hp: np.ndarray, hm: np.ndarray, t: float):
    """(injection limit, withdrawal limit) per entry, MW: inf where |D| < t or the pair is already violated on the
    side the injection (or withdrawal) pushes it. hp = limit − flow, hm = limit + flow."""
    up = D >= t
    dn = D <= -t
    a = np.abs(D)
    with np.errstate(divide="ignore", invalid="ignore"):
        gen = np.where(up & (hp >= 0), hp / a, np.where(dn & (hm >= 0), hm / a, np.inf))
        load = np.where(up & (hm >= 0), hm / a, np.where(dn & (hp >= 0), hp / a, np.inf))
    return gen, load


@dataclass
class Best:
    """The smallest limit per candidate bus so far, and the pair that sets it."""

    mw: np.ndarray
    element: np.ndarray
    contingency: np.ndarray
    tdf: np.ndarray
    p0: np.ndarray

    @classmethod
    def new(cls, n: int) -> "Best":
        return cls(np.full(n, np.inf), np.full(n, -1, np.int64), np.full(n, -2, np.int64), np.zeros(n), np.zeros(n))

    def fold(self, cols: np.ndarray, lim: np.ndarray, D: np.ndarray, p0: np.ndarray, e: int, ctg: np.ndarray) -> None:
        """lim, D: (rows × len(cols)); p0, ctg: per row."""
        if not lim.size:
            return
        r = np.argmin(lim, axis=0)
        v = lim[r, np.arange(lim.shape[1])]
        better = v < self.mw[cols]
        if better.any():
            c = cols[better]
            rb = r[better]
            self.mw[c] = v[better]
            self.element[c] = e
            self.contingency[c] = ctg[rb]
            self.tdf[c] = D[rb, np.flatnonzero(better)]
            self.p0[c] = p0[rb]

    def merge(self, other: "Best") -> None:
        """Keep the smaller limit; equal limits (parallel circuits) go to the lower element, then contingency, so
        the result does not depend on the order worker blocks finish in."""
        tie = (other.mw == self.mw) & np.isfinite(self.mw)
        b = (other.mw < self.mw) | (tie & ((other.element < self.element) | (
            (other.element == self.element) & (other.contingency < self.contingency))))
        for name in ("mw", "element", "contingency", "tdf", "p0"):
            getattr(self, name)[b] = getattr(other, name)[b]


def build_index(F: np.ndarray, gmax: np.ndarray, t: float) -> tuple[np.ndarray, np.ndarray, np.ndarray, tuple]:
    """The rows of F thresholded at t/2, each sorted by |F| (largest first), for `index_candidates`: (indptr, cols,
    keys, (S, O)). The keys are row·S + (O − |F|) with O above every |F| (`gmax`: max |F| per column) and S above
    O − t/2, so each row's keys stay inside [row·S, (row + 1)·S) whatever |F| is (a negative reactance takes it past
    1)."""
    nl = F.shape[0]
    O = 1.0 + float(gmax.max(initial=0.0))
    S = O + 1.0
    indptr = np.zeros(nl + 1, np.int64)
    parts_c, parts_k = [], []
    for r0 in range(0, nl, 2048):
        A = np.abs(F[r0:r0 + 2048])
        rr, cc = np.nonzero(A >= t / 2)
        key = (rr + r0) * S + (O - A[rr, cc])
        o = np.argsort(key, kind="stable")
        parts_c.append(cc[o].astype(np.int32))
        parts_k.append(key[o])
        indptr[r0 + 1:r0 + 1 + len(A)] = np.bincount(rr, minlength=len(A))
    return np.cumsum(indptr), np.concatenate(parts_c), np.concatenate(parts_k), (S, O)


def index_candidates(F: np.ndarray, indptr: np.ndarray, cols: np.ndarray, keys: np.ndarray, index: tuple,
                     rows: np.ndarray, coef: np.ndarray, t: float) -> np.ndarray:
    """Columns (candidate buses, with repeats) where coef_j · |F[rows_j, b]| ≥ t/2 for some j. The index holds
    |F| ≥ t/2 only, so a row whose coefficient is above 1 (a list entry's |C|·|Lv|, an |L| above 1) is read whole."""
    S, O = index
    with np.errstate(divide="ignore"):
        tau = np.minimum(t / (2 * coef), O)
    low = np.flatnonzero(tau < t / 2)
    start = indptr[rows]
    cnt = np.maximum(np.searchsorted(keys, rows * S + (O - tau), side="right") - start, 0)
    cnt[low] = 0  # read whole below
    found = [np.zeros(0, np.int64)]
    if cnt.sum():
        rep = np.repeat(start - np.r_[0, np.cumsum(cnt)[:-1]], cnt)
        found.append(cols[np.arange(int(cnt.sum())) + rep])
    if len(low):
        found.append(np.nonzero(np.abs(F[rows[low]]) >= tau[low][:, None])[1])
    return np.concatenate(found)


def screen_elements(job: dict, arrays: dict, elements: np.ndarray, solver: DCSolver) -> dict:
    """Near pairs exactly, far families by bound then exactly where needed, for a block of monitored elements."""
    F, indptr, cols, keys, gmax = (arrays[k] for k in ("F", "indptr", "cols", "keys", "gmax"))
    t, eps = job["t"], job["eps"]
    W = job["W"][elements]  # (n × nl) sparse rows of the monitored set
    nB = F.shape[1]
    ks, js, kf, kt = job["ks"], job["js"], job["kf"], job["kt"]
    best = {s: Best.new(nB) for s in SIDES}
    ub = job["ub"]
    stats = {"near_pairs": 0, "refined": 0, "near_cols": 0, "pre_existing": 0}
    # PTDF rows of the elements (slack reference): one transposed solve each
    nr = solver.nonref
    R = (W @ solver.mat.Bf)[:, nr].toarray().T
    Y = solver.lu.solve(np.asfortranarray(R), trans="T")
    Pe = np.zeros((len(elements), solver.case.nb))
    Pe[:, nr] = (Y if Y.ndim == 2 else Y[:, None]).T
    Wd = W.toarray()
    Lall = (Pe[:, kf] - Pe[:, kt] - Wd[:, ks]) / job["den"][None, :]
    P0 = job["P0"][elements]
    limc = job["limc"][elements]
    is_branch = job["branch"][elements] >= 0
    for i, e in enumerate(elements):
        L = Lall[i]
        post0 = P0[i] + L * job["f0k"]
        hp, hm = limc[i] - post0, limc[i] + post0
        stats["pre_existing"] += int(np.count_nonzero((hp < 0) | (hm < 0)))
        Fe = F[job["branch"][e]] if is_branch[i] else np.asarray(W[i] @ F).ravel()
        near = np.abs(L) >= eps
        jn = np.flatnonzero(near)
        # -- candidate buses of the near pairs: where |F_e| ≥ t/2 or |L F_k| ≥ t/2 --------------------------
        if is_branch[i]:
            k_e = job["branch"][e]
            own = cols[indptr[k_e]:indptr[k_e + 1]]
        else:
            own = np.flatnonzero(np.abs(Fe) >= t / 2)
        rows_k = [ks[jn]]
        rows_l = [L[jn]]
        multi = []
        for m, (C, Ainv, p0m) in enumerate(job["multi"]):
            Lv = (Pe[i, solver.topo.f[C]] - Pe[i, solver.topo.t[C]] - Wd[i, C]) @ Ainv
            multi.append((C, Lv, p0m[e]))
            rows_k.append(C)
            rows_l.append(Lv * len(C))  # each term must reach t / (2|C|) for the sum to reach t / 2
        Kc = np.concatenate(rows_k)
        Lc = np.abs(np.concatenate(rows_l))
        cand = np.unique(np.concatenate([own, index_candidates(F, indptr, cols, keys, job["index"], Kc, Lc, t)]))
        if len(cand) and (len(jn) or multi):
            stats["near_pairs"] += len(jn) + len(multi)
            stats["near_cols"] += len(cand)
            Fc = Fe[cand]
            parts_D, parts_p0, parts_c = [], [], []
            if len(jn):
                parts_D.append(Fc[None, :] + L[jn][:, None] * F[np.ix_(ks[jn], cand)])
                parts_p0.append(post0[jn])
                parts_c.append(js[jn])
            hp_l, hm_l = [hp[jn]], [hm[jn]]
            for m, (C, Lv, p0m) in enumerate(multi):
                parts_D.append((Fc + Lv @ F[np.ix_(C, cand)])[None, :])
                parts_p0.append(np.array([p0m]))
                parts_c.append(np.array([job["ns"] + job["multi_ids"][m]]))
                hp_l.append(np.array([limc[i] - p0m]))
                hm_l.append(np.array([limc[i] + p0m]))
            D = np.vstack(parts_D)
            p0r, cr = np.concatenate(parts_p0), np.concatenate(parts_c)
            g, ld = side_limits(D, np.concatenate(hp_l)[:, None], np.concatenate(hm_l)[:, None], t)
            best["gen"].fold(cand, g, D, p0r, int(e), cr)
            best["load"].fold(cand, ld, D, p0r, int(e), cr)
        # -- the far family: bound, then exact where the bound could win ---------------------------------------
        jf = np.flatnonzero(~near)
        if not len(jf):
            continue
        delta = eps * gmax
        reach = np.flatnonzero(np.abs(Fe) + delta >= t)
        if not len(reach):
            continue
        hpf, hmf = hp[jf], hm[jf]
        Hp = hpf[hpf >= 0].min() if (hpf >= 0).any() else np.inf
        Hm = hmf[hmf >= 0].min() if (hmf >= 0).any() else np.inf
        fe, dl = Fe[reach], delta[reach]
        up, dn = fe + dl, dl - fe  # the largest positive and negative D the family can reach at each bus
        with np.errstate(divide="ignore", invalid="ignore"):
            lb_gen = np.minimum(np.where(up >= t, Hp / up, np.inf), np.where(dn >= t, Hm / dn, np.inf))
            lb_load = np.minimum(np.where(up >= t, Hm / up, np.inf), np.where(dn >= t, Hp / dn, np.inf))
        need = (lb_gen < np.minimum(ub["gen"][reach], best["gen"].mw[reach])) | \
               (lb_load < np.minimum(ub["load"][reach], best["load"].mw[reach]))
        Rb = reach[need]
        if not len(Rb):
            continue
        stats["refined"] += len(Rb)
        Kf, Lf = ks[jf], L[jf]
        for s0 in range(0, len(Rb), 64):
            rb = Rb[s0:s0 + 64]
            D = Fe[rb][None, :] + Lf[:, None] * F[np.ix_(Kf, rb)]
            g, ld = side_limits(D, hpf[:, None], hmf[:, None], t)
            best["gen"].fold(rb, g, D, post0[jf], int(e), js[jf])
            best["load"].fold(rb, ld, D, post0[jf], int(e), js[jf])
    return {"best": best, "stats": stats}


_SOLVERS: dict = {}


def hosting_chunk(task: dict) -> dict:
    """One block of elements on a worker process (the shared arrays attached read-only)."""
    from ..cases import load_case
    from .network import topology
    from .parallel import _patched
    from .sensitivity_service import cached_solver

    case = _patched(load_case(task["case_id"]), task.get("patch"))
    key = (task["run"],)
    if _SOLVERS.get("key") != key:
        topo = topology(case, task["branch_on"], task["gen_on"])
        _SOLVERS.update(key=key, solver=cached_solver(case, topo))
    arrays = attach(task["run"], task["spec"])
    out = screen_elements(task["job"], arrays, task["elements"], _SOLVERS["solver"])
    out["n"] = len(task["elements"])
    return out


@dataclass
class Side:
    mw: np.ndarray  # capability per candidate bus, capped at max_mw
    capped: np.ndarray  # bool: no limit up to max_mw
    element: np.ndarray  # monitored-set row of the binding element (−1: capped)
    contingency: np.ndarray  # −1 base case
    tdf: np.ndarray  # the binding pair's distribution factor for an injection at the bus
    p0: np.ndarray  # its pre-injection flow, MW
    ac: list = field(default_factory=list)  # [{"index": i, **ac result}]


@dataclass
class HostingResult:
    screen: Screen
    buses: np.ndarray  # candidate bus indices
    gen: Side
    load: Side
    balance: str
    options: HostingOptions
    counts: dict
    timings: dict
    state: str = "done"

    def limiter(self, side: str, i: int) -> Limiter | None:
        s = getattr(self, side)
        e = int(s.element[i])
        if e < 0:
            return None
        c = int(s.contingency[i])
        lim = float(self.screen.limit(c)[e])
        sgn = 1.0 if side == "gen" else -1.0
        d = sgn * float(s.tdf[i])
        head = lim - s.p0[i] if d > 0 else lim + s.p0[i]
        return Limiter(e, c, float(s.mw[i]), d, float("nan"), float(s.p0[i]), lim, float(head))


def candidate_buses(case: Case, topo: Topology, opts: HostingOptions) -> np.ndarray:
    """The live buses to study: the listed ones (an unknown number is a ValueError naming it), else every bus at or
    above min_kv. None at all is a ValueError: an empty list is refused, never read as "every bus"."""
    if opts.buses is not None:
        if not opts.buses:
            raise ValueError("buses is an empty list: list at least one bus, or omit buses for every bus at or above "
                             "min_kv")
        idx = case.bus_idx_array(np.asarray(opts.buses, int))  # model.case.UnknownBus (a ValueError) names a bad one
        B = np.array([i for i in idx if topo.live[i]], int)
    else:
        B = np.flatnonzero(topo.live & (case.bus[:, BASE_KV] >= opts.min_kv - 1e-9))
    if not len(B):
        raise ValueError("no candidate buses: lower min_kv or list buses" if opts.buses is None else
                         "no candidate buses: every listed bus is in a dead island")
    return B


def hosting(case: Case, topo: Topology, solver: DCSolver, pg, pd, opts: HostingOptions, vg=None, qd=None,
            parallel: bool = True, cancel=None, progress=None) -> HostingResult:
    """The capability of every candidate bus to inject and to withdraw, with the pair that binds it."""
    from . import parallel as par

    T0 = time.perf_counter()
    tim: dict = {}
    sc = build_screen(case, topo, solver, pg, pd, opts, islanding="skip", skip_islanding_lists=True)
    B = candidate_buses(case, topo, opts)
    grp = make_group(case, topo.gen_on, "system", 0, basis=opts.balance)
    w = np.zeros(case.nb)
    w[grp.buses] = grp.weights
    nl, nB = case.nl, len(B)
    t = float(opts.min_tdf)
    use_pool = parallel and par.workers() > 1 and sc.mon.n > 2 * CHUNK
    sh = Shared() if use_pool else None
    try:
        # F[l, b]: flow on branch l per MW injected at candidate b and withdrawn by the balancing group
        t1 = time.perf_counter()
        F = sh.empty("F", (nl, nB), np.float64) if sh else np.empty((nl, nB))
        nr = solver.nonref
        yw = np.zeros(case.nb)
        yw[nr] = solver.lu.solve(w[nr])
        fw = np.asarray(solver.mat.Bf @ yw)
        off = ~topo.branch_on
        gmax = np.zeros(nB)  # max |F| per candidate bus
        for s0 in range(0, nB, 1024):
            b = B[s0:s0 + 1024]
            E = np.zeros((case.nb, len(b)))
            E[b, np.arange(len(b))] = 1.0
            Y = np.zeros_like(E)
            Y[nr] = lu_solve_columns(solver.lu, E[nr])
            blk = np.asarray(solver.mat.Bf @ Y) - fw[:, None]
            blk[off] = 0.0
            F[:, s0:s0 + len(b)] = blk
            gmax[s0:s0 + len(b)] = np.abs(blk).max(axis=0, initial=0.0)
        tim["ptdf_ms"] = (time.perf_counter() - t1) * 1e3
        t1 = time.perf_counter()
        indptr, cols, keys, index = build_index(F, gmax, t)
        if sh:
            arrays = {"F": F, "indptr": sh.put("indptr", indptr), "cols": sh.put("cols", cols),
                      "keys": sh.put("keys", keys), "gmax": sh.put("gmax", gmax)}
        else:
            arrays = {"F": F, "indptr": indptr, "cols": cols, "keys": keys, "gmax": gmax}
        tim["index_ms"] = (time.perf_counter() - t1) * 1e3
        # base case, exact, here: it is also each bus's first upper bound
        t1 = time.perf_counter()
        mon = sc.mon
        P0b = np.asarray(mon.W @ sc.f0)
        best = {s: Best.new(nB) for s in SIDES}

        def dense(p0, lim, ctg):
            """Every element against every candidate with the base distribution factors (base case, unit trips)."""
            for e0 in range(0, mon.n, 1024):
                es = np.arange(e0, min(e0 + 1024, mon.n))
                D = F[mon.branch[es]] if (mon.branch[es] >= 0).all() else np.asarray(mon.W[es] @ F)
                g, ld = side_limits(D, (lim[es] - p0[es])[:, None], (lim[es] + p0[es])[:, None], t)
                for s, v in (("gen", g), ("load", ld)):
                    r = np.argmin(v, axis=0)
                    v = v[r, np.arange(nB)]
                    bt = v < best[s].mw
                    best[s].mw[bt] = v[bt]
                    best[s].element[bt] = es[r[bt]]
                    best[s].contingency[bt] = ctg
                    best[s].tdf[bt] = D[r[bt], np.flatnonzero(bt)]
                    best[s].p0[bt] = p0[es[r[bt]]]

        dense(P0b, mon.limit, -1)
        tim["base_ms"] = (time.perf_counter() - t1) * 1e3
        # contingencies: the active singles and the (non-islanding) list entries
        ns = sc.ns
        js = np.flatnonzero(sc.active[:ns])
        ks = sc.ctgs.single[js]
        Bf = solver.mat.Bf
        Yk = sc.pf._transfer_solve(ks) if len(ks) else np.zeros((case.nb, 0))
        phikk = np.asarray(Bf[ks].multiply(Yk.T).sum(axis=1)).ravel() if len(ks) else np.zeros(0)
        multi, multi_ids = [], []
        for m in range(len(sc.ctgs.multi)):
            if not sc.active[ns + m]:
                continue
            d = sc.pf._multi_model(m)
            C = d["C"]
            if not len(C):
                continue  # a units-only entry moves no distribution factor: its post flows are the base PTDFs
            p0m = np.asarray(mon.W @ sc.pf.multi_post(m, sc.f0, sc.pg, sc.pd))
            multi.append((C, d["Ainv"], p0m))
            multi_ids.append(m)
        for m in range(len(sc.ctgs.multi)):  # units-only entries: base distribution factors, post-trip flows
            if sc.active[ns + m] and not len(sc.pf._multi_model(m)["C"]):
                dense(np.asarray(mon.W @ sc.pf.multi_post(m, sc.f0, sc.pg, sc.pd)), mon.limit_ctg, ns + m)
        ub = {s: np.minimum(best[s].mw, opts.max_mw) for s in SIDES}
        job = {"t": t, "eps": t * opts.near, "index": index, "W": mon.W.tocsr(), "ks": ks, "js": js, "kf": topo.f[ks], "kt": topo.t[ks],
               "den": 1.0 - phikk, "f0k": sc.f0[ks], "P0": P0b, "limc": mon.limit_ctg, "branch": mon.branch,
               "multi": multi, "multi_ids": multi_ids, "ns": ns, "ub": ub}
        # the elements, in blocks, on the pool
        t1 = time.perf_counter()
        blocks = [np.arange(e0, min(e0 + CHUNK, mon.n)) for e0 in range(0, mon.n, CHUNK)]
        stats = {"near_pairs": 0, "refined": 0, "near_cols": 0,
                 "pre_existing": int(np.count_nonzero(np.abs(P0b) > mon.limit))}
        state = "done"

        def fold(res):
            for s in SIDES:
                best[s].merge(res["best"][s])
            for k in stats:
                stats[k] += res["stats"][k]

        done = 0
        if use_pool:
            from concurrent.futures import FIRST_COMPLETED, wait

            common = {"case_id": case.id, "patch": case.meta.get("patch"), "branch_on": topo.branch_on,
                      "gen_on": topo.gen_on, "run": sh.run, "spec": sh.spec, "job": job}
            queue = iter(blocks)
            pending: set = set()
            nw = par.workers()

            def feed():
                while len(pending) < 2 * nw and not (cancel and cancel()):
                    b = next(queue, None)
                    if b is None:
                        return
                    pending.add(par.pool().submit(hosting_chunk, {**common, "elements": b}))

            feed()
            while pending:
                fin, rest = wait(pending, timeout=0.25, return_when=FIRST_COMPLETED)
                pending.clear()
                pending.update(rest)
                for f in fin:
                    r = f.result()
                    fold(r)
                    done += r["n"]
                    if progress:
                        progress(done, mon.n)
                feed()
            if cancel and cancel() and done < mon.n:
                state = "cancelled"
        else:
            for b in blocks:
                if cancel and cancel():
                    state = "cancelled"
                    break
                fold(screen_elements(job, arrays, b, solver))
                done += len(b)
                if progress:
                    progress(done, mon.n)
        tim["screen_ms"] = (time.perf_counter() - t1) * 1e3
    finally:
        if sh:
            sh.close()
    sides = {}
    for s in SIDES:
        bs = best[s]
        capped = ~(bs.mw < opts.max_mw)
        mw = np.where(capped, opts.max_mw, bs.mw)
        el = np.where(capped, -1, bs.element)
        sides[s] = Side(mw, capped, el, np.where(capped, -2, bs.contingency), np.where(capped, 0.0, bs.tdf),
                        np.where(capped, 0.0, bs.p0))
    counts = {"candidates": int(nB), "monitored": int(sc.mon.n), "contingencies": int(sc.active.sum()),
              "skipped": sc.skipped, "near_pairs": stats["near_pairs"], "refined": stats["refined"],
              "pre_existing": stats["pre_existing"],
              "elements_done": int(done)}
    res = HostingResult(sc, B, sides["gen"], sides["load"], opts.balance, opts, counts, tim, state)
    # AC confirmation of the best sites' binding pairs
    if opts.ac_top and state == "done" and vg is not None and qd is not None:
        t1 = time.perf_counter()
        items, where = [], []
        for s in SIDES:
            side = sides[s]
            ok = np.flatnonzero(side.element >= 0)
            top = ok[np.argsort(-side.mw[ok], kind="stable")][: opts.ac_top]
            for i in top:
                x = -w.copy()
                x[B[i]] += 1.0
                items.append((x if s == "gen" else -x, res.limiter(s, int(i))))
                where.append((s, int(i)))
        out = run_ac_tasks(case, topo, pg, vg, pd, qd, ac_tasks(sc, items, vg, qd), parallel=parallel, cancel=cancel)
        for (s, i), a in zip(where, out):
            if a is not None:
                getattr(res, s).ac.append({"index": i, **a})
        tim["ac_ms"] = (time.perf_counter() - t1) * 1e3
        if cancel and cancel():  # some confirmations were skipped: never a complete answer
            res.state = "cancelled"
    tim["total_ms"] = (time.perf_counter() - T0) * 1e3
    return res


__all__ = ["HostingOptions", "HostingResult", "Side", "hosting", "side_limits", "candidate_buses"]
