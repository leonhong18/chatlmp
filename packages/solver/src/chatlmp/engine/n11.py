"""N-1-1: the worst first outages of the DC N-1 screen, every second outage after each, the worst pairs in AC.

A pair (k1, k2) opens both branches with nothing re-dispatched in between (no operator action, RAS or conditional
dispatch), so the post-pair network is the same whichever opens first. What the order changes is the state a pair is
judged against: the first outage alone. A pair's *added* violation is what the second outage does on top of it, so a
first outage that already violates on its own (an N-1 finding, `n1`) is not counted again for every second outage.

**DC screen, exact for the DC model.** Φ[:, c] is the flow on every branch per unit transferred across branch c; one
multi-column solve on the base LU gives it for a block of second outages, and every first outage shares that block.
For C = (k1, k2) the Woodbury identity gives the post-pair flows with a 2×2 inverse in closed form:

    f' = f + Φ[:, C] (I − Φ[C, C])⁻¹ f[C]

A singular I − Φ[C, C] means the pair islands buses, and islands follow the N-1 screen's rule
(`contingency.split_after`): a part without both generation and load is de-energized, and each live part's reference
picks up what the opened branch carried into it. A second outage that islands buses on its own, after a first outage
that does not, splits the network exactly as it does in N-1; that is the post-outage response to its split's injection
change, from the base factor (`_Radial`). New islands, islands that hold the
reference, and every pair after a first outage that islands buses use the re-factorized post-first-outage network.

**Ranking.** Per monitored, rated branch, with L₁ the loading after the first outage and L the loading after the pair:
`new` counts branches with L over the limit and L₁ within it, `worsened` those over in both whose loading rose by more
than `worsened_pct`, and `added` sums (L − limit) over new ones plus (L − L₁) over worsened ones. Pairs rank by
`added`, then pairs that newly island buses (cut off by the pair but by neither outage alone) by the load and then
the generation they cut off, then by L.

**AC confirmation.** The top `ac_top` pairs are re-solved with full Newton-Raphson as an N-1 of their first outage's
own AC state: each first outage is solved once (warm from the base case and its reactive-limit state), then each
second outage opens from there, on the worker pool. `new`, `worsened` and `added` mean the same in AC as in DC.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field

import numpy as np

from ..model.case import RATE_A, VMAX, VMIN, Case
from .acpf import ACOptions, ACResult, ac_power_flow
from .contingency import ContingencyOptions, Monitor, Outage, dc_screen, post_outage_flows, split_after
from .dcpf import DCSolver
from .network import Topology, topology
from .sensitivity import RADIAL_TOL, branch_ptdf_matrix, lu_solve_columns

PAIR_COLUMNS = ("first", "second", "loading", "worst", "loading_first", "overloads", "new", "worsened", "added",
                "islanded", "new_islanded", "lost_mw", "lost_gen_mw", "method")


@dataclass
class N11Options:
    k: int = 25  # first outages: the worst K of the DC N-1 screen
    ac_top: int = 50  # pairs re-solved in AC (0: DC only)
    overload_pct: float = 100.0
    worsened_pct: float = 1.0  # an overload that rises by more than this many points counts as worsened
    monitor: Monitor | None = None  # branches (and, in AC, buses and voltage limits) that count; None: all rated
    block: int = 0  # second outages per block; 0 sizes it to the monitored set (about 12 MB per array and thread)


@dataclass
class N11Result:
    first: list[Outage]  # the first outages, worst DC N-1 first
    pairs: dict  # every screened pair, ranked: PAIR_COLUMNS arrays (`first` is the branch index)
    ac: dict = field(default_factory=dict)  # ranked pair row -> AC result
    first_ac: dict = field(default_factory=dict)  # first-outage branch -> {"converged", "max_loading", ...}
    screened: int = 0  # outages in the N-1 screen
    monitored: int = 0  # monitored, rated branches
    base: str = "dc"  # flows the screen started from: "ac" or "dc"
    state: str = "done"  # "done" or "cancelled" (then `pairs` holds the blocks screened so far)
    timings: dict = field(default_factory=dict)


# ---- the rank-2 update ---------------------------------------------------------------------------------------
def rank2_flows(f_rows: np.ndarray, phi1_rows: np.ndarray, phi2T: np.ndarray, phi11: float, phi12: np.ndarray,
                phi21: np.ndarray, phi22: np.ndarray, f1: float, f2: np.ndarray):
    """Post-pair flows on some rows for one first outage k1 and a block of second outages k2, one pair per row.

    phi1_rows = Φ[rows, k1], phi2T = Φ[rows, k2s]ᵀ (B × rows); phi11 = Φ[k1, k1], phi12 = Φ[k1, k2s],
    phi21 = Φ[k2s, k1], phi22 = Φ[k2s, k2s] (the diagonal); f1 and f2 the pre-outage flows on k1 and each k2.
    Returns (flows B × rows, det/(1 − Φ[k1, k1]) per pair, which is the post-first-outage 1 − Φ'[k2, k2]: near 0
    where the pair islands buses, whose rows are then not meaningful; 0 for every pair when k1 islands buses)."""
    a = 1.0 - phi11
    b, c, d = -phi12, -phi21, 1.0 - phi22
    det = a * d - b * c
    # k1 islanding buses on its own (a = 0) islands every pair: all flagged, nothing divided by 0
    reduced = det / a if abs(a) >= RADIAL_TOL else np.zeros_like(det)
    det = np.where(np.abs(reduced) < RADIAL_TOL, 1.0, det)
    x1 = (d * f1 - b * f2) / det
    x2 = (a * f2 - c * f1) / det
    out = phi2T * x2[:, None]
    out += x1[:, None] * phi1_rows[None, :]
    out += f_rows[None, :]
    return out, reduced


def pair_flows(solver: DCSolver, base_flow: np.ndarray, k1: int, seconds) -> np.ndarray:
    """Post-pair flows on every branch (nl × len(seconds)) by the rank-2 update of the base factor, with both outaged
    branches at 0. Exact for the DC model; NaN columns where the pair islands buses (`screen` handles those)."""
    ks = np.atleast_1d(np.asarray(seconds, int))
    phi1 = branch_ptdf_matrix(solver, np.array([k1]))[:, 0]
    phi2 = branch_ptdf_matrix(solver, ks)
    out, reduced = rank2_flows(base_flow, phi1, phi2.T, phi1[k1], phi2[k1], phi1[ks], phi2[ks, np.arange(len(ks))],
                               base_flow[k1], base_flow[ks])
    out = out.T.copy()
    out[k1] = 0.0
    out[ks, np.arange(len(ks))] = 0.0
    out[:, np.abs(reduced) < RADIAL_TOL] = np.nan
    return out


# ---- scoring ----------------------------------------------------------------------------------------------
def score(load: np.ndarray, load1: np.ndarray, opts: N11Options) -> dict:
    """Per pair (a row of `load`: % of rating per monitored branch, 0 where it does not count; overwritten here)
    against the first outage's loading `load1`: the worst branch (column) and its loading, the overload counts and
    the added severity."""
    pct, n = opts.overload_pct, load.shape[0]
    if load.shape[1] == 0:
        z = np.zeros(n, dtype=np.int64)
        return {"loading": np.full(n, np.nan), "worst_col": np.full(n, -1), "overloads": z, "new": z, "worsened": z,
                "added": np.zeros(n)}
    worst = load.argmax(axis=1)
    peak = load[np.arange(n), worst]
    # Branches already over after the first outage (usually a handful) are scored apart, so that a far-away second
    # outage, which moves them by a rounding error, adds nothing.
    hot = np.flatnonzero(load1 > pct)
    lh = load[:, hot]
    rise = lh - load1[None, hot]
    up = (rise > opts.worsened_pct) & (lh > pct)
    load[:, hot] = 0.0
    new = np.count_nonzero(load > pct, axis=1)
    np.subtract(load, pct, out=load)
    np.maximum(load, 0.0, out=load)
    added = load.sum(axis=1) + np.where(up, rise, 0.0).sum(axis=1)
    return {"loading": peak, "worst_col": worst, "overloads": new + np.count_nonzero(lh > pct, axis=1), "new": new,
            "worsened": np.count_nonzero(up, axis=1), "added": added}


def monitored_rows(case: Case, opts: N11Options) -> tuple[np.ndarray, np.ndarray]:
    """Branches that count (rated and monitored) and their 100/rating."""
    rate = case.branch[:, RATE_A]
    ok = rate > 0
    if opts.monitor is not None:
        ok &= opts.monitor.branches
    rows = np.flatnonzero(ok)
    return rows, 100.0 / rate[rows]


# ---- the DC screen ----------------------------------------------------------------------------------------
def first_outages(solver: DCSolver, base_flow: np.ndarray, pbus: np.ndarray, opts: N11Options):
    """The DC N-1 screen over every in-service branch (ranked worst first) and its worst K."""
    outs = dc_screen(solver, base_flow, np.flatnonzero(solver.topo.branch_on), pbus,
                     ContingencyOptions(overload_pct=opts.overload_pct, monitor=opts.monitor))
    outs = sorted(outs, key=lambda o: -o.severity)
    return outs, outs[: opts.k]


def _post_first_network(case: Case, topo: Topology, o: Outage) -> Topology:
    """The DC network after a first outage: the branch open and, when it islands buses, the island de-energized (its
    branches open, its units off), as the N-1 screen treats it."""
    on = topo.branch_on.copy()
    on[o.branch] = False
    gon = topo.gen_on
    if o.radial and o.islanded_buses:
        isl = np.zeros(case.nb, bool)
        isl[o.islanded_buses] = True
        on &= ~(isl[topo.f] | isl[topo.t])
        gon = gon & ~isl[topo.gen_bus]
    return topology(case, on, gon)


METHODS = ("woodbury", "island", "refactor")  # how a pair was screened (the `method` column)


class _Radial:
    """Second outages that island buses on their own (N-1 radial outages), for first outages that do not.

    Removing a branch that islands nothing cannot enlarge another branch's island (a bridge stays a bridge, and what it
    cuts off stays cut off only through it), so such a pair islands exactly the second outage's N-1 island. On the
    post-first-outage network that is the N-1 screen's radial case (`contingency.split_after`): the flow on k2 is taken
    up inside each part that stays live, by an injection change E (the same on both networks: the parts, their units
    and their references are). The response to E on that network is P E + LODF[:, k1] (P E)[k1], so one solve per
    second outage on the base factor serves every first outage. Islands that hold the reference go to the
    re-factorization instead."""

    def __init__(self, solver: DCSolver, outs: list[Outage], rows: np.ndarray, pos: np.ndarray, pd: np.ndarray,
                 gen: np.ndarray):
        case, topo = solver.case, solver.topo
        keep = [o for o in outs if o.radial and topo.ref not in set(o.islanded_buses)]
        self.k = np.array([o.branch for o in keep], int)
        self.mask = np.zeros(case.nl, bool)
        self.mask[self.k] = True
        n = len(keep)
        E = np.zeros((case.nb, n))
        zc, zr = [], []
        self.islanded = np.zeros(n, dtype=np.int64)
        self.lost, self.lost_gen = np.zeros(n), np.zeros(n)
        for c, o in enumerate(keep):
            s = split_after(case, topo, o.branch)  # the N-1 screen's own rule: what stays live, who picks up
            for b, v in s.E:
                E[b, c] += v
            isl = s.lost
            inside = pos[np.flatnonzero(isl[topo.f] | isl[topo.t])]
            inside = inside[inside >= 0]
            zc += [c] * len(inside)
            zr += inside.tolist()
            self.islanded[c] = int(isl.sum())
            self.lost[c] = float(pd[isl].sum())
            self.lost_gen[c] = float(gen[isl].sum())
        self.zero = (np.array(zc, int), np.array(zr, int))  # (pair, monitored branch) entries inside an island
        Y = np.zeros((case.nb, n))
        if n:
            Y[solver.nonref] = lu_solve_columns(solver.lu, E[solver.nonref])
        self.C = solver.mat.Bf @ Y  # nl × n: flow change per MW of each k2's from-end flow
        self.CT_rows = np.ascontiguousarray(self.C[rows].T)

    def flows(self, f1_rows: np.ndarray, f1: np.ndarray, lodf_rows: np.ndarray, k1: int) -> np.ndarray:
        """Post-pair flows (pairs × monitored rows) for first outage k1 (not islanding) and every radial k2."""
        into = f1[self.k]
        out = self.CT_rows * into[:, None]
        out += (into * self.C[k1])[:, None] * lodf_rows[None, :]
        out += f1_rows[None, :]
        return out


def screen(solver: DCSolver, base_flow: np.ndarray, pd: np.ndarray, pg: np.ndarray,
           outs: list[Outage], firsts: list[Outage], opts: N11Options, progress=None, cancel=lambda: False,
           threads: int = 1) -> tuple[dict, str, dict]:
    """Every second outage after each first outage. `pd` and `pg` (MW, per bus and per unit) give the load and the
    generation an island cuts off; `outs` is the whole N-1 screen (for the second outages' own islands); `threads` > 1
    scores first outages side by side (NumPy releases the GIL; the result is the same).
    Returns (pair columns in screening order, state, stats)."""
    case, topo = solver.case, solver.topo
    gen = np.bincount(topo.gen_bus, weights=np.where(topo.gen_on, pg, 0.0), minlength=case.nb)  # MW per bus
    rows, scale = monitored_rows(case, opts)
    pos = np.full(case.nl, -1)
    pos[rows] = np.arange(len(rows))
    own_isl = np.zeros(case.nl, dtype=np.int64)
    for o in outs:
        if o.radial:
            own_isl[o.branch] = len(o.islanded_buses)
    K = np.array([o.branch for o in firsts], int)
    cand = np.flatnonzero(topo.branch_on)
    # Post-first-outage flows: the N-1 screen's own columns (radial first outages included).
    F1 = post_outage_flows(solver, base_flow, K)[0] if len(K) else np.zeros((case.nl, 0))
    L1 = np.abs(F1[rows]) * scale[:, None]
    for i, k in enumerate(K):
        if pos[k] >= 0:
            L1[pos[k], i] = 0.0
    woodbury = [i for i, o in enumerate(firsts) if not o.radial]
    PhiK = branch_ptdf_matrix(solver, K[woodbury]) if woodbury else np.zeros((case.nl, 0))
    rad = _Radial(solver, outs, rows, pos, pd, gen) if woodbury else None
    block = opts.block or int(np.clip(1_500_000 // max(len(rows), 1), 64, 512))  # about 12 MB per array and thread
    blocks = [cand[s:s + block] for s in range(0, len(cand), block)]
    n_steps = len(blocks) + len(firsts)
    cols: dict[str, list] = {c: [] for c in PAIR_COLUMNS}
    singular: dict[int, list] = {i: [] for i in range(len(firsts))}
    stats = {"woodbury_pairs": 0, "island_pairs": 0, "refactored_pairs": 0}

    def scored(i, ks, load, islanded, lost, lost_gen, method: int) -> dict:
        """Score pairs (first outage i, second outages ks, `load` one row per pair) into pair columns."""
        k1 = K[i]
        if pos[k1] >= 0:
            load[:, pos[k1]] = 0.0
        hit = pos[ks] >= 0
        load[np.flatnonzero(hit), pos[ks[hit]]] = 0.0
        sc = score(load, L1[:, i], opts)
        wc = sc["worst_col"]
        found = wc >= 0  # nothing is rated or monitored on an unrated case
        return {"first": np.full(len(ks), k1), "second": ks, "loading": sc["loading"],
                "worst": rows[wc] if found.all() else np.full(len(ks), -1),
                "loading_first": L1[wc, i] if found.all() else np.full(len(ks), np.nan),
                **{c: sc[c] for c in ("overloads", "new", "worsened", "added")},
                "islanded": islanded, "new_islanded": np.maximum(islanded - own_isl[k1] - own_isl[ks], 0),
                "lost_mw": lost, "lost_gen_mw": lost_gen, "method": np.full(len(ks), method, dtype=np.int64)}

    def append(part: dict | None, counter: str) -> None:
        if part is not None:
            for c in PAIR_COLUMNS:
                cols[c].append(part[c])
            stats[counter] += len(part["first"])

    def woodbury_part(j, i, ks, PhiB, PBT):
        """Rank-2 updates of the base factor for first outage i and a block of second outages."""
        k1 = K[i]
        flows, reduced = rank2_flows(base_flow[rows], PhiK[rows, j], PBT, PhiK[k1, j], PhiB[k1], PhiK[ks, j],
                                     PhiB[ks, np.arange(len(ks))], base_flow[k1], base_flow[ks])
        other = (ks != k1) & ~rad.mask[ks]
        sing = np.abs(reduced) < RADIAL_TOL
        ok = other & ~sing
        if not ok.all():
            flows = flows[ok]
        part = None
        if len(flows):
            np.abs(flows, out=flows)
            flows *= scale[None, :]
            n = len(flows)
            part = scored(i, ks[ok], flows, np.zeros(n, dtype=np.int64), np.zeros(n), np.zeros(n), 0)
        return part, ks[sing & other]

    def island_part(i):
        """Second outages that island buses on their own: their N-1 island, on the post-first-outage network."""
        o = firsts[i]
        if o.radial or not len(rad.k):
            return None
        k1, j = int(o.branch), woodbury.index(i)
        lodf = PhiK[:, j] / (1.0 - PhiK[k1, j])
        lodf[k1] = -1.0
        load = rad.flows(F1[rows, i], F1[:, i], lodf[rows], k1)
        load[rad.zero] = 0.0
        np.abs(load, out=load)
        load *= scale[None, :]
        return scored(i, rad.k, load, rad.islanded.copy(), rad.lost.copy(), rad.lost_gen.copy(), 1)

    def refactor_part(i):
        """Pairs that island buses neither outage islands alone, second outages whose island holds the reference, and
        every pair after a first outage that islands buses: the post-first-outage network, re-factorized, with the
        N-1 screen's island handling for the second outage."""
        o = firsts[i]
        k1 = int(o.branch)
        ks = np.array(singular[i], int) if not o.radial else cand[cand != k1]
        if not len(ks):
            return None
        t1 = _post_first_network(case, topo, o)
        ks = ks[t1.branch_on[ks]]
        if not len(ks):
            return None
        post, radial, islands = post_outage_flows(DCSolver(case, t1), F1[:, i], ks)
        load = np.abs(post[rows].T) * scale[None, :]
        own = list(o.islanded_buses) if o.radial else []
        isl = [own + (list(islands[j]) if radial[j] else []) for j in range(len(ks))]
        return scored(i, ks, load, np.array([len(b) for b in isl], dtype=np.int64),
                      np.array([float(pd[b].sum()) if b else 0.0 for b in isl]),
                      np.array([float(gen[b].sum()) if b else 0.0 for b in isl]), 2)

    def run(pmap) -> str:
        step = 0
        for ks in blocks:
            if cancel():
                return "cancelled"
            if woodbury:
                PhiB = branch_ptdf_matrix(solver, ks)
                PBT = np.ascontiguousarray(PhiB[rows].T)
                for (part, sing), i in zip(pmap(lambda ji: woodbury_part(ji[0], ji[1], ks, PhiB, PBT),
                                                enumerate(woodbury)), woodbury):
                    singular[i].extend(sing.tolist())
                    append(part, "woodbury_pairs")
            step += 1
            if progress:
                progress(step, n_steps)
        if cancel():
            return "cancelled"
        for part in pmap(island_part, range(len(firsts))):
            append(part, "island_pairs")
        for i in range(len(firsts)):
            if cancel():
                return "cancelled"
            append(refactor_part(i), "refactored_pairs")
            step += 1
            if progress:
                progress(step, n_steps)
        return "done"

    if threads > 1 and len(firsts) > 1:
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(min(threads, len(firsts)), thread_name_prefix="n11") as ex:
            state = run(ex.map)
    else:
        state = run(map)
    return _concat(cols), state, stats


def _concat(cols: dict) -> dict:
    out = {c: np.concatenate(cols[c]) if cols[c] else np.zeros(0) for c in PAIR_COLUMNS}
    for c in ("first", "second", "worst", "overloads", "new", "worsened", "islanded", "new_islanded", "method"):
        out[c] = out[c].astype(np.int64)
    return out


def rank(pairs: dict, firsts: list[Outage]) -> dict:
    """Order pairs: added overload, then pairs that newly island buses (by the load cut off, then the generation),
    then post-pair loading; ties by first-outage rank and the second outage's index, so the order is deterministic.
    Pairs that add a violation (an overload or a new island) therefore come first, as one block."""
    if not len(pairs["first"]):
        return pairs
    first_rank = {o.branch: r for r, o in enumerate(firsts)}
    fr = np.array([first_rank[int(k)] for k in pairs["first"]])
    islands = pairs["new_islanded"] > 0
    order = np.lexsort((pairs["second"], fr, -np.nan_to_num(pairs["loading"], nan=-1.0),
                        -np.where(islands, pairs["lost_gen_mw"], 0.0), -np.where(islands, pairs["lost_mw"], 0.0),
                        -islands.astype(int), -pairs["added"]))
    return {c: v[order] for c, v in pairs.items()}


def violating(pairs: dict) -> np.ndarray:
    """Pairs that add a violation to their first outage: a new or worsened overload, or buses neither outage islands
    alone."""
    return (pairs["added"] > 0) | (pairs["new_islanded"] > 0)


# ---- AC confirmation --------------------------------------------------------------------------------------
def _q_start(base: ACResult, gen_on: np.ndarray):
    q_lim = [g for g in base.q_limited if gen_on[g]]
    return (q_lim, base.qg[q_lim]) if q_lim else None


def first_state(case: Case, topo: Topology, base_ac: ACResult, k1: int, pg, vg, pd, qd) -> tuple[Topology, ACResult]:
    """The AC state after a first outage alone, warm-started from the base case and its reactive-limit state."""
    on = topo.branch_on.copy()
    on[k1] = False
    t1 = topology(case, on, topo.gen_on)
    r = ac_power_flow(case, t1, pg=pg, vg=vg, pd=pd, qd=qd, opts=ACOptions(), V0=base_ac.V,
                      q_start=_q_start(base_ac, t1.gen_on))
    return t1, r


def _limits(case: Case, mon: Monitor | None):
    if mon is None:
        return np.ones(case.nb, bool), case.bus[:, VMIN], case.bus[:, VMAX]
    return mon.buses, mon.vmin, mon.vmax


def _main(t: Topology) -> np.ndarray:
    """The largest live part of the network. Buses cut off from it count as islanded, as in the DC screen, even where
    an island with its own units and load stays live in AC."""
    if not t.live.any():
        return t.live
    return t.live & (t.island == np.bincount(t.island[t.live]).argmax())


def ac_pair(case: Case, t1: Topology, r1: ACResult, k2: int, pg, vg, pd, qd, opts: N11Options) -> dict:
    """Open k2 on the first outage's AC state and score the result against that state."""
    on = t1.branch_on.copy()
    on[k2] = False
    t2 = topology(case, on, t1.gen_on)
    t0 = time.perf_counter()
    r = ac_power_flow(case, t2, pg=pg, vg=vg, pd=pd, qd=qd, opts=ACOptions(), V0=r1.V, q_start=_q_start(r1, t2.gen_on))
    out = {"converged": bool(r.converged), "iterations": int(r.iterations), "ms": round((time.perf_counter() - t0) * 1e3, 2),
           "islanded": int(np.sum(_main(t1) & ~_main(t2)))}
    if not r.converged:
        return {**out, "message": r.message}
    rows, _ = monitored_rows(case, opts)
    load = np.nan_to_num(r.loading[rows])
    load1 = np.nan_to_num(r1.loading[rows])
    load[~t2.branch_on[rows]] = 0.0
    sc = score(load[None, :], load1, opts)
    mon_bus, vmin, vmax = _limits(case, opts.monitor)
    live = t2.live & mon_bus
    bad = live & ((r.vm < vmin - 1e-6) | (r.vm > vmax + 1e-6))
    bad1 = t1.live & mon_bus & ((r1.vm < vmin - 1e-6) | (r1.vm > vmax + 1e-6))
    w = int(sc["worst_col"][0])
    return {**out, "loading": None if w < 0 else float(sc["loading"][0]), "worst": -1 if w < 0 else int(rows[w]),
            "overloads": int(sc["overloads"][0]), "new": int(sc["new"][0]), "worsened": int(sc["worsened"][0]),
            "added": float(sc["added"][0]), "voltage": int(bad.sum()), "voltage_new": int(np.sum(bad & ~bad1)),
            "vmin": float(r.vm[live].min()) if live.any() else None,
            "vmax": float(r.vm[live].max()) if live.any() else None}


def ac_chunk(task: dict) -> list[dict]:
    """Worker: second outages on one first outage's AC state (`items` = [(key, k2)]). Runs in a pool process."""
    from ..cases import load_case
    from .parallel import _patched

    case = _patched(load_case(task["case_id"]), task.get("patch"))
    t1 = topology(case, task["branch_on"], task["gen_on"])
    V = task["V"]
    r1 = ACResult(True, np.abs(V), np.angle(V, deg=True), task["pg"], task["qg"], np.zeros(0), np.zeros(0),
                  task["loading"], 0, q_limited=list(task["q_limited"]), V=V)
    mon = task.get("monitor")
    opts = N11Options(overload_pct=task["overload_pct"], worsened_pct=task["worsened_pct"],
                      monitor=None if mon is None else Monitor(**mon))
    return [{"key": key, **ac_pair(case, t1, r1, k2, task["pg"], task["vg"], task["pd"], task["qd"], opts)}
            for key, k2 in task["items"]]


def confirm(case: Case, topo: Topology, base_ac: ACResult, pairs: dict, n: int, pg, vg, pd, qd, opts: N11Options,
            parallel: bool = True, progress=None, cancel=lambda: False) -> tuple[dict, dict, str]:
    """AC for the first `n` ranked pairs. Returns ({row: result}, {first branch: its own AC state}, state)."""
    rows = list(range(min(n, len(pairs["first"]))))
    by_first: dict[int, list[int]] = {}
    for r in rows:
        by_first.setdefault(int(pairs["first"][r]), []).append(r)
    results: dict[int, dict] = {}
    firsts: dict[int, dict] = {}
    states: dict[int, tuple[Topology, ACResult]] = {}
    for k1, rs in by_first.items():
        if cancel():
            return results, firsts, "cancelled"
        t1, r1 = first_state(case, topo, base_ac, k1, pg, vg, pd, qd)
        firsts[k1] = {"converged": bool(r1.converged), "iterations": int(r1.iterations)}
        if r1.converged:
            ld = np.nan_to_num(r1.loading[monitored_rows(case, opts)[0]])
            firsts[k1]["max_loading"] = float(ld.max()) if len(ld) else None
            states[k1] = (t1, r1)
        else:
            for r in rs:  # the first outage alone already fails: say so rather than solve the pair
                results[r] = {"converged": False, "iterations": 0, "ms": 0.0, "islanded": 0,
                              "message": "the first outage alone does not converge in AC: " + r1.message}
    todo = [(r, int(pairs["first"][r]), int(pairs["second"][r])) for r in rows if r not in results]
    total, done = len(rows), len(results)
    if progress:
        progress(done, total)
    from . import parallel as par

    if parallel and len(todo) > 40 and par.workers() > 1:
        state = _confirm_pool(case, states, todo, results, pg, vg, pd, qd, opts, par, progress, done, total, cancel)
    else:
        state = "done"
        for r, k1, k2 in todo:
            if cancel():
                state = "cancelled"
                break
            t1, r1 = states[k1]
            results[r] = ac_pair(case, t1, r1, k2, pg, vg, pd, qd, opts)
            done += 1
            if progress:
                progress(done, total)
    return results, firsts, state


def _confirm_pool(case, states, todo, results, pg, vg, pd, qd, opts, par, progress, done, total, cancel) -> str:
    from concurrent.futures import FIRST_COMPLETED, wait

    nw = par.workers()
    size = int(np.clip(len(todo) // (nw * 4), 1, 8))
    groups: dict[int, list] = {}
    for r, k1, k2 in todo:
        groups.setdefault(k1, []).append((r, k2))
    common = {"case_id": case.id, "patch": case.meta.get("patch"), "pg": pg, "vg": vg, "pd": pd, "qd": qd,
              "overload_pct": opts.overload_pct, "worsened_pct": opts.worsened_pct,
              "monitor": None if opts.monitor is None else opts.monitor.payload()}
    tasks = []
    for k1, items in groups.items():
        t1, r1 = states[k1]
        head = {**common, "branch_on": t1.branch_on, "gen_on": t1.gen_on, "V": r1.V, "qg": r1.qg,
                "q_limited": r1.q_limited, "loading": r1.loading}
        tasks += [{**head, "items": items[i:i + size]} for i in range(0, len(items), size)]
    queue = iter(tasks)
    pending: set = set()
    state = "done"

    def feed():
        while len(pending) < nw + 4 and not cancel():
            t = next(queue, None)
            if t is None:
                return
            pending.add(par.pool().submit(ac_chunk, t))

    feed()
    while pending:
        fin, rest = wait(pending, timeout=0.25, return_when=FIRST_COMPLETED)
        pending.clear()
        pending.update(rest)
        for f in fin:
            for res in f.result():
                results[res.pop("key")] = res
                done += 1
        if progress and fin:
            progress(done, total)
        feed()
    if len(results) < total:
        state = "cancelled"
    return state


# ---- the whole study --------------------------------------------------------------------------------------
def run_n11(case: Case, topo: Topology, solver: DCSolver, base_flow: np.ndarray, pbus: np.ndarray,
            base_ac: ACResult | None, pg, vg, pd, qd, opts: N11Options | None = None, parallel: bool = True,
            progress=None, cancel=lambda: False) -> N11Result:
    """N-1-1 over the worst `opts.k` first outages: the DC screen of every pair, ranked, and the top `opts.ac_top` in AC
    (when `base_ac` converged). `base_flow` is the base case's real power flow (AC when it converged, else DC).
    `progress(done, total)` reports screen steps, then AC pairs; `cancel()` stops between blocks and chunks."""
    opts = opts or N11Options()
    pg, vg, pd, qd = (np.asarray(a, dtype=float) for a in (pg, vg, pd, qd))
    t0 = time.perf_counter()
    outs, firsts = first_outages(solver, base_flow, pbus, opts)
    t1 = time.perf_counter()
    ac_ok = base_ac is not None and base_ac.converged and opts.ac_top > 0
    n_ac = opts.ac_top if ac_ok else 0
    screen_total = [1]

    def screen_progress(done, total):
        screen_total[0] = total
        if progress:
            progress(done, total + n_ac)

    from . import parallel as par

    threads = min(8, par.workers()) if parallel else 1
    pairs, state, stats = screen(solver, base_flow, pd, pg, outs, firsts, opts, screen_progress, cancel, threads)
    pairs = rank(pairs, firsts)
    t2 = time.perf_counter()
    res = N11Result(firsts, pairs, screened=len(outs), monitored=len(monitored_rows(case, opts)[0]),
                    base="ac" if base_ac is not None and base_ac.converged else "dc", state=state)
    if ac_ok and state == "done" and len(pairs["first"]):
        n_ac = min(n_ac, len(pairs["first"]))

        def ac_progress(done, total):
            if progress:
                progress(screen_total[0] + done, screen_total[0] + total)

        res.ac, res.first_ac, res.state = confirm(case, topo, base_ac, pairs, n_ac, pg, vg, pd, qd, opts, parallel,
                                                  ac_progress, cancel)
    t3 = time.perf_counter()
    res.timings = {"n1_ms": (t1 - t0) * 1e3, "screen_ms": (t2 - t1) * 1e3, "ac_ms": (t3 - t2) * 1e3,
                   "total_ms": (t3 - t0) * 1e3, **stats}
    return res


__all__ = ["METHODS", "N11Options", "N11Result", "PAIR_COLUMNS", "pair_flows", "rank", "rank2_flows", "run_n11", "screen",
           "score", "violating"]
