"""N-1 contingency analysis: DC screening through LODF, then AC confirmation of the worst outages.

Screening is exact for the DC model: post-outage flows are f + LODF[:, k] · f_k for every outage at
once (blocked matrix arithmetic). An islanding (radial) outage, where LODF is undefined, leaves what
`topology()` gives for the network without the branch (`split_after`): a part with both generation and
load stays live with its own reference, which takes up the flow the branch carried into it, and a part
without both is de-energized with its load and units. The worst `ac_top_k` outages by DC severity (all of them by default: a full AC N-1) are then
re-solved with full Newton-Raphson, warm-started from the base case and its reactive-limit state, and
ranked by AC overloads and voltage violations. `N1Job` runs that sweep in the background with progress,
partial rankings and cancel.

The same job runs a contingency *list* (an imported PSS/E `.con`): each `Contingency` opens any set of branches
and trips any set of generators (the reference picks up their output, PSS/E's default). Single-branch entries go
through the LODF screen; the rest are screened by re-solving the DC network without them. A `Monitor` (an
imported `.mon`) restricts which branches and buses count as violations, with their own voltage limits, and adds
interfaces (weighted branch sums with an optional MW rating).

**Violations already in the base case are not the outage's.** An outage is scored, ranked and counted by what it adds:
a *new* violation (a branch, bus or interface within its limits in the base case and outside them after) or a
*worsened* one (already outside in the base case and materially further out after: a loading up by more than
`worsened_pct` points of its rating, N-1-1's rule, or a voltage more than `worsened_pu` further outside its limit).
A base-case violation the outage moves by less counts for nothing, as the transfer tool skips pre-existing violations
rather than letting them set a limit. Each outage keeps its raw lists (every element outside its limits, with its base
value beside it) and `severity_all`; `base_violations` counts what the base case already has.
"""
from __future__ import annotations

import threading
import time
from collections import Counter
from dataclasses import dataclass, field

import numpy as np
import scipy.sparse as sp
from scipy.sparse.csgraph import connected_components

from ..model.case import BASE_KV, RATE_A, VMAX, VMIN, Case
from .acpf import ACOptions, ACResult, ac_power_flow
from .dcpf import DCSolver
from .network import Topology, bus_has_load, part_ref
from .sensitivity import RADIAL_TOL, branch_ptdf_matrix, lu_solve_columns


@dataclass
class Contingency:
    """One contingency of a list: branches to open and generators to trip (row indices)."""

    name: str
    branches: tuple[int, ...] = ()
    gens: tuple[int, ...] = ()
    not_simulated: tuple[str, ...] = ()  # actions of its source file left out (load changes, ...), as written there


@dataclass
class Monitor:
    """The monitored set: which branches and buses count, the voltage limits, and interfaces.

    `interfaces`: [{"name", "branches": int array, "weights": float array (sign = from→to as listed),
    "rating": MW or None, "missing": the members its file lists that are not in the case (optional)}]."""

    branches: np.ndarray  # bool per branch
    buses: np.ndarray  # bool per bus
    vmin: np.ndarray
    vmax: np.ndarray
    interfaces: list = field(default_factory=list)

    @classmethod
    def everything(cls, case: Case) -> "Monitor":
        return cls(np.ones(case.nl, bool), np.ones(case.nb, bool), case.bus[:, VMIN].copy(), case.bus[:, VMAX].copy())

    def payload(self) -> dict:
        """Plain arrays for a worker process."""
        return {"branches": self.branches, "buses": self.buses, "vmin": self.vmin, "vmax": self.vmax,
                "interfaces": [{**i, "branches": np.asarray(i["branches"]), "weights": np.asarray(i["weights"])}
                               for i in self.interfaces]}

    def interface_flows(self, flow: np.ndarray) -> np.ndarray:
        return np.array([float(np.dot(i["weights"], flow[np.asarray(i["branches"], int)])) for i in self.interfaces])


@dataclass
class ContingencyOptions:
    ac_top_k: int = 10**6  # full AC N-1; a smaller K is the DC-shortlist fast screen
    overload_pct: float = 100.0
    block: int = 512
    include_radial: bool = True
    report_top: int = 8  # overloads listed per contingency
    monitor: Monitor | None = None  # None: every rated branch and every bus at the case's limits
    # A violation already in the base case counts again only if the outage makes it materially worse: a loading up by
    # more than this many points of the rating (N-1-1's `worsened_pct`), a voltage this many pu further outside its
    # limit (1% of nominal, the same share as one point of a rating). Smaller moves are the base case's, not the outage's.
    worsened_pct: float = 1.0
    worsened_pu: float = 0.01


@dataclass
class Outage:
    branch: int  # the (first) branch opened; -1 for a generator-only contingency
    radial: bool
    islanded_buses: list = field(default_factory=list)
    lost_mw: float = 0.0  # the load on the buses it cuts off, MW (as N-1-1's `lost_mw`)
    lost_gen_mw: float = 0.0  # the in-service generation on them, MW
    dc_max_loading: float = 0.0
    dc_worst_branch: int = -1
    # [(branch, loading%, base loading%, added: new or worsened)], the added ones first
    dc_overloads: list = field(default_factory=list)
    dc_new: int = 0  # DC overloads (and interfaces over) that were within their rating in the base case
    dc_worsened: int = 0  # DC overloads already in the base case that rose by more than `worsened_pct`
    ac: dict | None = None
    severity: float = 0.0
    index: int = -1  # position in the job (the key for worker results)
    name: str = ""  # a list contingency's name ("" for N-1: the branch label names it)
    branches: tuple = ()  # every branch opened (N-1: just `branch`)
    gens: tuple = ()  # generators tripped
    dc_interfaces: list = field(default_factory=list)  # [(interface, MW, % of rating)] over their rating
    not_simulated: tuple = ()  # a list contingency's actions that were left out (`Contingency.not_simulated`)

    @property
    def opened(self) -> tuple:
        return self.branches or ((self.branch,) if self.branch >= 0 else ())


@dataclass
class Split:
    """What opening an islanding branch k leaves, by `topology()`'s rule: each of the two parts of its island stays
    live if it has in-service generation and load, with its own reference (the island's, if it holds it); a part
    without both is de-energized, its load and its units with it.

    With the branch gone, each live part's reference takes up the flow k carried into or out of it at k's terminal on
    that side. `E` is that change of injections per MW of k's from-end flow; it stays inside each part, so it moves no
    flow across k in the intact network and the intact factor gives the post-outage flows exactly."""

    lost: np.ndarray  # bool per bus: live before the outage, de-energized after
    E: list  # [(bus, MW per MW of k's from-end flow)]
    moved: list  # [(part's bus mask, its reference)] for live parts whose reference is not the island's own
    bridge: bool = True  # False: k does not split its island after all (a meshed branch of near-zero reactance)

    @property
    def islanded(self) -> np.ndarray:
        return np.flatnonzero(self.lost)


def _from_side(topo: Topology, k: int) -> np.ndarray | None:
    """The buses on branch k's from side once it opens, or None if k is not a bridge of its island."""
    f, t = int(topo.f[k]), int(topo.t[k])
    nb = topo.nb
    on = topo.branch_on.copy()
    on[k] = False
    deg = np.bincount(np.r_[topo.f[on], topo.t[on]], minlength=nb)
    side_f = np.zeros(nb, bool)
    if deg[f] == 0:  # a bus on its own (most islanding outages): no graph search
        side_f[f] = True
        return side_f
    if deg[t] == 0:
        side_f = topo.island == topo.island[f]
        side_f[t] = False
        return side_f
    idx = np.flatnonzero(on)
    adj = sp.coo_matrix((np.ones(len(idx)), (topo.f[idx], topo.t[idx])), shape=(nb, nb))
    _, lab = connected_components(adj, directed=False)
    return None if lab[f] == lab[t] else (lab == lab[f]) & (topo.island == topo.island[f])


def is_bridge(topo: Topology, k: int) -> bool:
    """Whether opening branch k splits its island. |1 − Φ_kk| below RADIAL_TOL says so for every branch but a meshed
    one whose reactance is near zero (floored at 1e-9 p.u. in `make_bdc`), which has 1 − Φ_kk around 1e-8."""
    return _from_side(topo, k) is not None


def split_after(case: Case, topo: Topology, k: int) -> Split:
    """The `Split` of an islanding (radial) outage of branch k."""
    f, t = int(topo.f[k]), int(topo.t[k])
    nb = case.nb
    lost = np.zeros(nb, bool)
    if not topo.live[f]:
        return Split(lost, [], [])  # a dead island stays dead
    side_f = _from_side(topo, k)
    if side_f is None:
        return Split(lost, [], [], bridge=False)
    old = topo.island == topo.island[f]
    own = int(topo.refs[old[topo.refs]][0])  # the island's reference: the intact factor's
    has_load = bus_has_load(case)
    E, moved = [], []
    for part, m, sign in ((side_f, f, 1.0), (old & ~side_f, t, -1.0)):
        r = part_ref(case, part, topo.gen_on, has_load)
        if r < 0:
            lost |= part
            continue
        # k's from-end flow left the from side at f and entered the to side at t; the part's reference takes it up
        E += [(m, sign), (r, -sign)]
        if r != own:
            moved.append((part, r))
    return Split(lost, E, moved)


def post_outage_flows(solver: DCSolver, base_flow: np.ndarray, ks: np.ndarray):
    """Post-outage branch flows for each outage in `ks` (columns), exact for the DC model.

    Non-islanding outages use LODF. An islanding (radial) one leaves what `topology()` would (`split_after`): a part
    without both generation and load is de-energized (its branches carry 0), and each live part's reference takes up
    the flow the branch carried into it. Returns (flows nl×len(ks), radial mask, list of de-energized-bus arrays,
    None for a non-islanding outage).
    """
    case, topo = solver.case, solver.topo
    Phi = branch_ptdf_matrix(solver, ks)
    diag = Phi[ks, np.arange(len(ks))]
    denom = 1.0 - diag
    radial = np.abs(denom) < RADIAL_TOL
    L = Phi / np.where(radial, 1.0, denom)
    post = base_flow[:, None] + L * base_flow[ks][None, :]
    post[ks, np.arange(len(ks))] = 0.0
    islands: list = [None] * len(ks)
    rad = np.flatnonzero(radial)
    if len(rad):
        # One multi-column solve for every islanding outage in the block.
        E = np.zeros((case.nb, len(rad)))
        masks = []
        for c, j in enumerate(rad):
            s = split_after(case, topo, ks[j])
            for b, v in s.E:
                E[b, c] += v
            masks.append(s.lost if s.bridge else None)
            islands[j] = s.islanded if s.bridge else None
        Y = np.zeros((case.nb, len(rad)))
        Y[solver.nonref] = lu_solve_columns(solver.lu, E[solver.nonref])
        cols = solver.mat.Bf @ Y
        for c, j in enumerate(rad):
            k, lost = ks[j], masks[c]
            if lost is None:  # not a bridge after all: the LODF stays exact (1 − Φ_kk is small, not 0)
                radial[j] = False
                post[:, j] = base_flow + Phi[:, j] / denom[j] * base_flow[k]
            else:
                post[:, j] = base_flow + base_flow[k] * cols[:, c]
                post[lost[topo.f] | lost[topo.t], j] = 0.0
            post[k, j] = 0.0
    return post, radial, islands


def bus_generation(case: Case, gen_on: np.ndarray, pg: np.ndarray) -> np.ndarray:
    """In-service generation per bus, MW."""
    on = np.asarray(gen_on, bool)
    return np.bincount(case.gen_bus[on], weights=np.asarray(pg, float)[on], minlength=case.nb)


def dc_screen(solver: DCSolver, base_flow: np.ndarray, candidates: np.ndarray, pbus_mw: np.ndarray,
              opts: ContingencyOptions, pd: np.ndarray | None = None, pg_bus: np.ndarray | None = None) -> list[Outage]:
    """Screen every candidate outage. base_flow: from-end MW per branch (DC or AC real part). An islanding outage's
    `lost_mw` and `lost_gen_mw` are the load (`pd`, MW per bus) and the generation (`pg_bus`) on the buses it cuts off;
    without them, the parts of the net injection `pbus_mw` (each bus's load or generation, whichever it has more of)."""
    case = solver.case
    if pd is None or pg_bus is None:
        pd, pg_bus = np.maximum(-pbus_mw, 0.0), np.maximum(pbus_mw, 0.0)
    inv_rate = _inv_rate(case, opts)
    base_load = np.abs(base_flow) * inv_rate * 100
    base_itf = _itf_pct(opts.monitor, base_flow)
    out: list[Outage] = []
    for s in range(0, len(candidates), opts.block):
        ks = candidates[s : s + opts.block]
        post, radial, islands = post_outage_flows(solver, base_flow, ks)
        block = []
        for j, k in enumerate(ks):
            if radial[j]:
                isl = islands[j]
                block.append(Outage(int(k), True, [int(b) for b in isl], float(pd[isl].sum()),
                                    float(pg_bus[isl].sum())))
            else:
                block.append(Outage(int(k), False))
        out.extend(_score(block, post, base_load, inv_rate, opts, base_itf))
    return out


def _inv_rate(case: Case, opts: ContingencyOptions) -> np.ndarray:
    """1/RATE_A for rated, monitored branches; 0 elsewhere (they never count as overloaded)."""
    rate = case.branch[:, RATE_A]
    rated = rate > 0
    if opts.monitor is not None:
        rated = rated & opts.monitor.branches
    return np.where(rated, 1.0 / np.where(rated, rate, 1.0), 0.0)


def _score(outs: list[Outage], post: np.ndarray, base_load: np.ndarray, inv_rate: np.ndarray, opts,
           base_itf: np.ndarray | None = None) -> list[Outage]:
    """Score a block of outages (one column of post-outage flows each), vectorized over the block. Only what an
    outage adds counts in its severity (`dc_new`, `dc_worsened`; the module docstring); `dc_overloads` lists every
    overload, the added ones first. `base_itf`: each interface's base-case % of rating (`_itf_pct`)."""
    pct = opts.overload_pct
    cols = np.arange(len(outs))
    load = np.abs(np.ascontiguousarray(post.T)) * (inv_rate * 100)  # one row per outage
    if all(len(o.opened) == 1 for o in outs):
        load[cols, [o.opened[0] for o in outs]] = 0.0
    else:
        for j, o in enumerate(outs):
            load[j, list(o.opened)] = 0.0
    worst = load.argmax(axis=1)
    peak = load[cols, worst]
    over = load > pct
    # Branches already over in the base case (usually a handful) are scored apart, by how much the outage adds.
    hot = np.flatnonzero(base_load > pct)
    rise = load[:, hot] - base_load[hot]
    up = rise > opts.worsened_pct
    # Severity: summed % overload the outage adds, plus the worst loading as a tiebreak for the AC shortlist.
    fresh = np.where(over, load - pct, 0.0)
    fresh[:, hot] = 0.0
    excess = fresh.sum(axis=1) + np.where(up, rise, 0.0).sum(axis=1)
    n_new = np.count_nonzero(fresh, axis=1)
    n_up = np.count_nonzero(up, axis=1)
    added = over.copy()
    added[:, hot] = up
    cs, rows = np.nonzero(over)  # grouped by outage
    starts = np.searchsorted(cs, cols)
    ends = np.searchsorted(cs, cols, side="right")
    for j, o in enumerate(outs):
        o.dc_max_loading = float(peak[j])
        o.dc_worst_branch = int(worst[j])
        if ends[j] > starts[j]:
            idx = rows[starts[j]:ends[j]]
            order = idx[np.lexsort((-load[j, idx], ~added[j, idx]))][: opts.report_top]
            o.dc_overloads = [(int(l), float(load[j, l]), float(base_load[l]), bool(added[j, l])) for l in order]
        o.severity = float(excess[j]) + o.dc_max_loading * 1e-3
        o.dc_new, o.dc_worsened = int(n_new[j]), int(n_up[j])
    mon = opts.monitor
    if mon is not None and any(i.get("rating") for i in mon.interfaces):
        b = np.zeros(len(mon.interfaces)) if base_itf is None else np.nan_to_num(base_itf)
        for j, o in enumerate(outs):
            o.dc_interfaces = _interfaces_over(mon, post[:, j], pct)
            for i, _, p in o.dc_interfaces:
                if b[i] <= pct:
                    o.dc_new += 1
                    o.severity += p - pct
                elif p - b[i] > opts.worsened_pct:
                    o.dc_worsened += 1
                    o.severity += p - b[i]
    return outs


def _itf_pct(mon: Monitor | None, flow: np.ndarray) -> np.ndarray | None:
    """Each interface's |flow| as % of its rating (NaN without one); None without a monitored set."""
    if mon is None or not mon.interfaces:
        return None
    mw = mon.interface_flows(flow)
    r = np.array([i.get("rating") or np.nan for i in mon.interfaces], dtype=float)
    return np.abs(mw) / r * 100


def _interfaces_over(mon: Monitor, flow: np.ndarray, pct: float) -> list:
    out = []
    for i, (itf, mw) in enumerate(zip(mon.interfaces, mon.interface_flows(flow))):
        r = itf.get("rating")
        if r and abs(mw) / r * 100 > pct:
            out.append((i, float(mw), float(abs(mw) / r * 100)))
    return out


def dc_screen_list(solver: DCSolver, base_flow: np.ndarray, dc_base: np.ndarray, pg: np.ndarray, pd: np.ndarray,
                   contingencies: list[Contingency], pbus_mw: np.ndarray, opts: ContingencyOptions) -> list[Outage]:
    """Screen a contingency list. Single-branch entries use the LODF screen (exact for DC); the rest re-solve
    the DC network without their elements, the reference picking up tripped generation, and apply the change
    to `base_flow` (AC real power or DC). `dc_base` is the intact DC flow."""
    from .network import topology as make_topology

    case, topo = solver.case, solver.topo
    out: list[Outage | None] = [None] * len(contingencies)
    singles = [i for i, c in enumerate(contingencies) if len(c.branches) == 1 and not c.gens]
    if singles:
        ks = np.array([contingencies[i].branches[0] for i in singles])
        live = topo.branch_on[ks]
        screened = dc_screen(solver, base_flow, ks[live], pbus_mw, opts, pd, bus_generation(case, topo.gen_on, pg))
        for i, o in zip([i for i, ok in zip(singles, live) if ok], screened):
            out[i] = o
    inv_rate = _inv_rate(case, opts)
    base_load = np.abs(base_flow) * inv_rate * 100
    base_itf = _itf_pct(opts.monitor, base_flow)
    for i, c in enumerate(contingencies):
        if out[i] is not None:
            continue
        on = topo.branch_on.copy()
        on[list(c.branches)] = False
        gon = topo.gen_on.copy()
        gon[list(c.gens)] = False
        t2 = make_topology(case, on, gon)
        post = base_flow.copy()
        if t2.live.any():
            r = DCSolver(case, t2).solve(np.where(gon, pg, 0.0), pd)
            post = base_flow + (r.pf - dc_base)
        dead = ~(t2.live[t2.f] & t2.live[t2.t]) | ~on
        post[dead] = 0.0
        lost = topo.live & ~t2.live
        branches = tuple(int(k) for k in c.branches)
        o = Outage(branches[0] if branches else -1, bool(lost.any()), [int(b) for b in np.flatnonzero(lost)],
                   float(pd[lost].sum()), float(bus_generation(case, gon, pg)[lost].sum()))
        o.branches = branches
        out[i] = _score([o], post[:, None], base_load, inv_rate, opts, base_itf)[0]
    for i, (o, c) in enumerate(zip(out, contingencies)):
        o.index, o.name, o.not_simulated = i, c.name, tuple(c.not_simulated)
        o.branches, o.gens = tuple(int(k) for k in c.branches), tuple(int(g) for g in c.gens)
    return out


def ac_confirm(case: Case, topo: Topology, base_ac: ACResult, outage: Outage, pg, vg, pd, qd,
               opts: ContingencyOptions, ac_opts: ACOptions | None = None) -> dict:
    on = topo.branch_on.copy()
    on[list(outage.opened)] = False
    gen_on = topo.gen_on
    if outage.gens:
        gen_on = gen_on.copy()
        gen_on[list(outage.gens)] = False
        pg = np.where(gen_on, pg, 0.0)
    from .network import topology as make_topology

    t2 = make_topology(case, on, gen_on)
    t0 = time.perf_counter()
    q_lim = [g for g in base_ac.q_limited if gen_on[g]]
    q_start = (q_lim, base_ac.qg[q_lim]) if q_lim else None
    r = ac_power_flow(case, t2, pg=pg, vg=vg, pd=pd, qd=qd, opts=ac_opts or ACOptions(), V0=base_ac.V, q_start=q_start)
    dt = (time.perf_counter() - t0) * 1e3
    rate = case.branch[:, RATE_A]
    mon = opts.monitor
    res = {"converged": r.converged, "iterations": r.iterations, "ms": round(dt, 2)}
    if not r.converged:
        res.update({"max_loading": None, "overloads": [], "voltage": [], "severity": 1e6, "severity_all": 1e6,
                    "message": r.message, "new": 1, "worsened": 0, "voltage_added": 0, "interfaces": []})
        return res
    pct = opts.overload_pct
    rated = (rate > 0) if mon is None else (rate > 0) & mon.branches
    load = np.where(rated, r.loading, 0.0)
    load = np.nan_to_num(load)
    over = np.flatnonzero(load > pct)
    live = t2.live if mon is None else t2.live & mon.buses
    vmin, vmax = (case.bus[:, VMIN], case.bus[:, VMAX]) if mon is None else (mon.vmin, mon.vmax)
    vm = r.vm
    low = np.flatnonzero(live & (vm < vmin - 1e-6))
    high = np.flatnonzero(live & (vm > vmax + 1e-6))
    itf = []
    if mon is not None and mon.interfaces:
        itf = _interfaces_over(mon, r.sf.real, pct)
    # What the outage adds to the base case (the module docstring): a violation at an element within its limits there
    # (new, PowerWorld's "new" filter), or one already outside them that it makes materially worse (worsened). Each
    # adds its excess beyond the limit (new) or beyond its base value (worsened) to the severity. Without a base
    # solution every violation is new.
    has_base = len(base_ac.loading) == case.nl
    base_load = np.nan_to_num(np.where(rate > 0, base_ac.loading, 0.0)) if has_base else np.zeros(case.nl)
    bvm = base_ac.vm if has_base else None
    b_itf = np.zeros(len(mon.interfaces)) if itf else None
    if has_base and itf:
        b_itf = np.nan_to_num(_itf_pct(mon, base_ac.sf.real))
    ref_load = np.where(base_load > pct, base_load, pct)  # what an overload is measured from
    over_new = over[base_load[over] <= pct]
    over_up = over[(base_load[over] > pct) & (load[over] - base_load[over] > opts.worsened_pct)]
    was_low = np.zeros(case.nb, bool) if bvm is None else bvm < vmin - 1e-6
    was_high = np.zeros(case.nb, bool) if bvm is None else bvm > vmax + 1e-6
    ref_low = np.where(was_low, bvm if bvm is not None else vmin, vmin)  # a bus already out is measured from its base
    ref_high = np.where(was_high, bvm if bvm is not None else vmax, vmax)
    low_new, high_new = low[~was_low[low]], high[~was_high[high]]
    low_up = low[was_low[low] & (ref_low[low] - vm[low] > opts.worsened_pu)]
    high_up = high[was_high[high] & (vm[high] - ref_high[high] > opts.worsened_pu)]
    itf_new = [(i, p) for i, _, p in itf if b_itf[i] <= pct]
    itf_up = [(i, p) for i, _, p in itf if b_itf[i] > pct and p - b_itf[i] > opts.worsened_pct]
    added_br = np.concatenate([over_new, over_up])
    added_bus = set(np.concatenate([low_new, low_up, high_new, high_up]).tolist())
    is_added = np.zeros(case.nl, bool)
    is_added[added_br] = True
    # every violation stays listed (the added ones first, then by size), each with its base-case value beside it
    order = over[np.lexsort((-load[over], ~is_added[over]))][: opts.report_top]
    volt = [(int(b), float(vm[b]), float(lim[b]), None if bvm is None else float(bvm[b]), int(b) in added_bus)
            for bs, lim in ((low, vmin), (high, vmax)) for b in bs]
    volt.sort(key=lambda v: (not v[4], -abs(v[1] - v[2])))
    vsev = float(np.sum(vmin[low] - vm[low]) + np.sum(vm[high] - vmax[high]))
    vsev_added = float(np.sum(ref_low[low_new] - vm[low_new]) + np.sum(ref_low[low_up] - vm[low_up])
                       + np.sum(vm[high_new] - ref_high[high_new]) + np.sum(vm[high_up] - ref_high[high_up]))
    new_bus = np.concatenate([low_new, high_new])
    # the new branch and bus violations by nominal kV (the lists above are cut to `report_top`; these are not)
    new_kv = Counter(float(k) for k in case.branch_kv()[over_new]) + Counter(float(k) for k in case.bus[new_bus, BASE_KV])
    res.update({
        "new": int(len(over_new) + len(new_bus) + len(itf_new)),
        "worsened": int(len(over_up) + len(low_up) + len(high_up) + len(itf_up)),
        "voltage_added": len(added_bus),
        "new_kv": dict(new_kv),
        "interfaces": itf,
        "max_loading": float(load.max()),
        "worst_branch": int(np.argmax(load)),
        # [(branch, loading%, base loading%, added)] and [(bus, vm, limit, base vm, added)], the added ones first
        "overloads": [(int(l), float(load[l]), float(base_load[l]) if has_base else None, bool(is_added[l]))
                      for l in order],
        "voltage": volt[: opts.report_top],
        "vmin": float(vm[live].min()) if live.any() else None,
        "vmax": float(vm[live].max()) if live.any() else None,
        # what ranks the outage: the violation it adds; `severity_all` also counts what the base case already had
        "severity": float(np.sum(load[added_br] - ref_load[added_br])) + 1000.0 * vsev_added
        + sum(p - pct for _, p in itf_new) + sum(p - b_itf[i] for i, p in itf_up),
        "severity_all": float(np.sum(load[over] - pct)) + 1000.0 * vsev + sum(p - pct for _, _, p in itf),
    })
    return res


def base_violations(case: Case, topo: Topology, base_ac: ACResult | None, base_flow: np.ndarray,
                    opts: ContingencyOptions) -> dict:
    """The violations the base case already has, on the monitored set: AC overloads, buses outside their voltage limits
    and interfaces over their rating with a solved AC base, else the overloads and interfaces of `base_flow` (DC)."""
    mon = opts.monitor
    pct = opts.overload_pct
    if base_ac is not None and base_ac.converged and len(base_ac.loading) == case.nl:
        rate = case.branch[:, RATE_A]
        rated = (rate > 0) if mon is None else (rate > 0) & mon.branches
        n_over = int(np.sum(np.nan_to_num(np.where(rated, base_ac.loading, 0.0)) > pct))
        live = topo.live if mon is None else topo.live & mon.buses
        vmin, vmax = (case.bus[:, VMIN], case.bus[:, VMAX]) if mon is None else (mon.vmin, mon.vmax)
        n_volt = int(np.sum(live & ((base_ac.vm < vmin - 1e-6) | (base_ac.vm > vmax + 1e-6))))
        flow = base_ac.sf.real
    else:
        n_over = int(np.sum(np.abs(base_flow) * _inv_rate(case, opts) * 100 > pct))
        n_volt = 0
        flow = base_flow
    itf = _itf_pct(mon, flow)
    n_itf = 0 if itf is None else int(np.sum(np.nan_to_num(itf) > pct))
    return {"overloads": n_over, "voltage": n_volt, "interfaces": n_itf}


def rank_key(o: Outage):
    """AC-solved outages first, then the DC-only rest; within each, by severity (only the violations the outage adds or
    worsens: a base-case violation it leaves as it was does not rank it) with the load the outage cuts off
    counted in it (1 MW of load cut off weighs as 1 point of overload, % of a rating: losing load is a violation of its
    own, so an islanding outage no longer ranks by its overloads alone), then the load cut off, then the generation
    cut off (as N-1-1 orders pairs that island buses, docs/n11.md), then loading, and last the outage's index.
    Severities are compared to 1e-6, so the last bits of a float (a pool and a serial run of one N-1 can differ there)
    do not reorder near-equal outages."""
    viol = o.ac["severity"] if o.ac is not None else o.severity - o.dc_max_loading * 1e-3

    def r(x: float) -> float:
        return -round(float(x), 6)

    return (0 if o.ac is not None else 1, r(viol + o.lost_mw), r(o.lost_mw), r(o.lost_gen_mw), r(o.dc_max_loading),
            o.index)


class N1Job:
    """A cancellable N-1 sweep: the DC screen runs up front, then the AC solves stream in DC-severity order.

    `run()` attaches AC results to the outages as worker chunks land, so `ranked()` is a valid partial
    ranking at any moment (the worst DC outages get their AC answer first) and `progress()` gives an
    ETA from the measured rate. `cancel()` drops the queued chunks; the ones already running finish.
    A full sweep (`ac_top_k` at or above the outage count) is exact; a cancelled one says how far it got.
    """

    def __init__(self, case: Case, topo: Topology, solver: DCSolver, base_flow: np.ndarray, pbus_mw: np.ndarray,
                 base_ac: ACResult | None, pg, vg, pd, qd, opts: ContingencyOptions | None = None,
                 candidates: np.ndarray | None = None, contingencies: list[Contingency] | None = None,
                 dc_base: np.ndarray | None = None):
        self.opts = opts or ContingencyOptions()
        self.case, self.topo, self.base_ac = case, topo, base_ac
        self.pg, self.vg, self.pd, self.qd = (np.array(a, dtype=float) for a in (pg, vg, pd, qd))
        self._screen_args = (solver, base_flow, pbus_mw, dc_base)
        self.contingencies = contingencies  # None: N-1 over `candidates` (every in-service branch)
        self.candidates = np.flatnonzero(topo.branch_on) if candidates is None else np.asarray(candidates)
        self.screened = len(self.candidates) if contingencies is None else len(contingencies)
        self.outages: list[Outage] = []
        self.targets: list[Outage] = []
        self.dc_ms = 0.0
        self.ac_ok = base_ac is not None and base_ac.converged and self.opts.ac_top_k > 0
        n = self.screened if self.opts.include_radial else None  # radial outages may be dropped by the screen
        self.total = min(self.opts.ac_top_k, n) if self.ac_ok and n is not None else 0
        self.done = 0
        self.state = "pending"
        self.started = self.finished = None
        self.ac_ms = 0.0
        self.error: str | None = None
        self.base_violations: dict | None = None  # what the base case already violates (`base_violations`)
        self.ms_estimate: float | None = None  # expected wall ms per outage across the pool (set by the session)
        self.base = "ac" if self.ac_ok else "dc"  # flows the screen started from; set by the session
        self.version: int | None = None  # session state the job was built on
        self.mode = "full" if self.ac_ok and self.opts.ac_top_k >= self.screened else ("top" if self.ac_ok else "dc")
        self._cancel = threading.Event()
        self._lock = threading.Lock()

    def screen(self) -> None:
        """The DC screen (LODF), which also fixes the AC order: worst DC outages first."""
        t0 = time.perf_counter()
        solver, base_flow, pbus_mw, dc_base = self._screen_args
        self.base_violations = base_violations(self.case, self.topo, self.base_ac if self.ac_ok else None, base_flow,
                                               self.opts)
        if self.contingencies is None:
            outages = dc_screen(solver, base_flow, self.candidates, pbus_mw, self.opts, self.pd,
                                bus_generation(self.case, self.topo.gen_on, self.pg))
            if not self.opts.include_radial:
                outages = [o for o in outages if not o.radial]
        else:
            if dc_base is None:
                dc_base = solver.solve(self.pg, self.pd).pf
            outages = dc_screen_list(solver, base_flow, dc_base, self.pg, self.pd, self.contingencies, pbus_mw,
                                     self.opts)
        for i, o in enumerate(outages):
            o.index = i
        outages.sort(key=lambda o: -o.severity)
        with self._lock:
            self.outages = outages
            self.targets = outages[: self.opts.ac_top_k] if self.ac_ok else []
            self.total = len(self.targets)
        self.dc_ms = (time.perf_counter() - t0) * 1e3
        self._screen_args = None

    # ---- control ---------------------------------------------------------------------------------
    def cancel(self) -> None:
        self._cancel.set()

    @property
    def cancelled(self) -> bool:
        return self._cancel.is_set()

    def run(self, parallel: bool = True, progress=None) -> "N1Job":
        self.state = "screening"
        try:
            self.screen()
            if not self.total or self.cancelled:
                self.state = "cancelled" if self.cancelled and self.total else "done"
                return self
            self.state = "running"
            self.started = time.perf_counter()
            from . import parallel as par

            if parallel and self.total > 40 and par.workers() > 1:
                self._run_pool(par, progress)
            else:
                self._run_serial(progress)
            self.state = "cancelled" if self.cancelled and self.done < self.total else "done"
        except Exception:
            self.state = "failed"
            raise
        finally:
            if self.started:
                self.finished = time.perf_counter()
                self.ac_ms = (self.finished - self.started) * 1e3
        return self

    def _attach(self, results: list[tuple[Outage, dict]], progress) -> None:
        with self._lock:
            for o, res in results:
                o.ac = res
            self.done += len(results)
        if progress:
            progress(self.done, self.total)

    def _run_serial(self, progress) -> None:
        for i, o in enumerate(self.targets):
            if self.cancelled:
                return
            res = ac_confirm(self.case, self.topo, self.base_ac, o, self.pg, self.vg, self.pd, self.qd, self.opts)
            self._attach([(o, res)], progress if (i % 5 == 4 or i == self.total - 1) else None)

    def _run_pool(self, par, progress) -> None:
        from concurrent.futures import FIRST_COMPLETED, wait

        nw = par.workers()
        # Contiguous chunks in severity order (the worst outages are solved first), fed to the pool a few at
        # a time: progress stays smooth and a cancel lands within about one chunk's solve time.
        size = int(np.clip(self.total // (nw * 16), 4, 16))
        chunks = [self.targets[i:i + size] for i in range(0, self.total, size)]
        by_index = {o.index: o for o in self.targets}
        b = self.base_ac
        common = {"case_id": self.case.id, "patch": self.case.meta.get("patch"), "branch_on": self.topo.branch_on, "gen_on": self.topo.gen_on, "V": b.V,
                  "pg": self.pg, "qg": b.qg, "q_limited": b.q_limited, "vg": self.vg, "pd": self.pd, "qd": self.qd,
                  "base_loading": b.loading, "base_sf": b.sf,
                  "overload_pct": self.opts.overload_pct,
                  "monitor": None if self.opts.monitor is None else self.opts.monitor.payload()}
        queue = iter(chunks)
        pending: set = set()

        def feed():
            while len(pending) < nw + 4 and not self.cancelled:
                ch = next(queue, None)
                if ch is None:
                    return
                items = [(o.index, list(o.opened), list(o.gens)) for o in ch]
                pending.add(par.pool().submit(par.ac_chunk, {**common, "items": items}))

        feed()
        while pending:
            done, rest = wait(pending, timeout=0.25, return_when=FIRST_COMPLETED)
            pending.clear()
            pending.update(rest)
            for f in done:
                self._attach([(by_index[r.pop("key")], r) for r in f.result()], progress)
            feed()

    # ---- views -----------------------------------------------------------------------------------
    def ranked(self) -> list[Outage]:
        with self._lock:
            return sorted(self.outages, key=rank_key)

    def progress(self) -> dict:
        now = time.perf_counter()
        elapsed = ((self.finished or now) - self.started) if self.started else 0.0
        eta = None
        if self.state == "running" and self.done:
            rate = elapsed / self.done
            if self.ms_estimate:
                # The worst DC outages go first and take the most iterations, so the early rate runs slow:
                # lean on the uniform-sample estimate until a third of the sweep is in.
                w = min(1.0, self.done / max(1.0, self.total / 3))
                rate = w * rate + (1 - w) * self.ms_estimate / 1e3
            eta = rate * (self.total - self.done)
        elif self.state in ("pending", "screening") and self.ms_estimate:
            eta = self.ms_estimate * self.total / 1e3
        return {"state": self.state, "done": self.done, "total": self.total, "elapsed_s": round(elapsed, 2),
                "eta_s": None if eta is None else round(eta, 1)}

    def result(self) -> dict:
        if self.started and not self.finished:
            self.ac_ms = (time.perf_counter() - self.started) * 1e3
        return {
            "outages": self.ranked(),
            "screened": self.screened,
            "ac_confirmed": self.done,
            "base_violations": self.base_violations,
            "timings": {"dc_ms": self.dc_ms, "ac_ms": self.ac_ms, "total_ms": self.dc_ms + self.ac_ms},
        }


def run_n1(case: Case, topo: Topology, solver: DCSolver, base_flow: np.ndarray, pbus_mw: np.ndarray,
           base_ac: ACResult | None, pg, vg, pd, qd, opts: ContingencyOptions | None = None,
           candidates: np.ndarray | None = None, progress=None, parallel: bool = True,
           contingencies: list[Contingency] | None = None) -> dict:
    """N-1 sweep (or a contingency list), blocking. `opts.ac_top_k` AC-confirms that many outages in DC-severity
    order; a value at or above the number of outages is a full AC sweep (exact), solved across the worker pool."""
    job = N1Job(case, topo, solver, base_flow, pbus_mw, base_ac, pg, vg, pd, qd, opts, candidates, contingencies)
    return job.run(parallel, progress).result()


def estimate_ms_per_outage(case: Case, topo: Topology, base_ac: ACResult, pg, vg, pd, qd, sample: int = 4) -> float:
    """Wall time of one warm-started AC outage solve, measured on a few spread-out branches."""
    ks = np.flatnonzero(topo.branch_on)
    ks = ks[np.linspace(0, len(ks) - 1, min(sample, len(ks))).astype(int)]
    opts = ContingencyOptions()
    t0 = time.perf_counter()
    for k in ks:
        ac_confirm(case, topo, base_ac, Outage(int(k), False), pg, vg, pd, qd, opts)
    return (time.perf_counter() - t0) * 1e3 / max(len(ks), 1)
