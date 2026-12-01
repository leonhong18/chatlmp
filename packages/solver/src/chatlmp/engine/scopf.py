"""Security-constrained network dispatch (SCOPF) with reserves: DC-OPF + N-1 rows from solved OTDFs + ERCOT AS.

    min  Σ energy offer cost + Σ AS offer cost − Σ AS demand value + Σ penalty · slack
    s.t. Σ_{g in island} p_g = Σ load_island                                  (dual: λ per island)
         −F_e − s ≤ g_e,c · p + k_e,c ≤ F_e + s     every (monitored element e, contingency c) row in the LP
         Σ_g r_g,q − Σ demand steps_q = 0                                      (dual: MCPC_q, `reserves.py`)
         p_g + Σ up-AS_g ≤ Pmax_g,  p_g − RegDown_g ≥ Pmin_g,  0 ≤ r_g,q ≤ capability_g,q

`g_e,c · p + k_e,c` is the exact post-contingency DC flow on e: g_e,c holds the element's post-contingency shift
factors at the units' buses, **solved from the loaded topology on every run** (`sensitivity_service.py`; the
design rule: no learned shift factor enters a solve):

- base case: PTDF rows;
- one branch k out: OTDF = PTDF_e + LODF_e,k · PTDF_k (Woodbury over the topology's one LU factor);
- an islanding branch (radial; included only with `islanding="include"`): the intact PTDF on the part that stays
  connected (a transfer there never crosses the bridge) and 0 on the buses cut off, whose load and generation are
  lost; the reference picks up the difference (PSS/E's default, as in the N-1 engine);
- a list contingency (`.con`: several branches and units): multi-element LODF, or the re-factorized
  post-contingency network when the set islands buses; a tripped unit's output is picked up by the reference.

**Constraint generation.** The LP starts with no network rows. Each iteration computes every monitored element's
flow in the base case and after every contingency at the LP's dispatch (blocked LODF arithmetic, exact), and adds
only the violated rows not yet in the LP (the worst `per_element` contingencies per element). It stops when nothing
outside the LP is violated: the LP is then a relaxation of the full formulation whose optimum is feasible for it,
so its dispatch and duals are optimal for the full formulation too (`certified`). `scopf_full.py` builds that full
formulation by brute force (one B-θ network per contingency); the tests and the lab compare them.

**Prices.** LMP_b = λ − Σ_rows μ_row · SF_row[b]: λ is the energy component at the chosen reference (the case slack,
or a load-weighted distributed reference: the decomposition changes, the LMPs do not); the rest is congestion. The
network is lossless, so there is no loss component. Rows that cannot be enforced are priced at Att. P penalties
(`PENALTY`, by base case or contingency and `kv_band`) or a uniform $/MWh.

Results are deterministic: HiGHS runs single-threaded, every set is built in index order, and the result carries
the hash of its inputs.
"""
from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass, field
from typing import Literal

import highspy
import numpy as np
import scipy.sparse as sp
from pydantic import BaseModel, ConfigDict, Field

from ..model.case import GS, PMAX, PMIN, RATE_A, RATE_B, Case
from ..model.costs import offer_cost, offer_curves, quadratic_coeffs
from .contingency import Contingency, is_bridge, split_after
from .dcpf import DCSolver
from .network import Topology
from .opf import cost_summary, offer_terms, status_label
from .reserves import PRODUCTS, UP, ReserveModel
from .sensitivity import RADIAL_TOL, lu_solve_columns
from .sensitivity_service import SensitivityService, cached_solver

ZERO = 1e-10  # shift factors below this are dropped from LP rows (HiGHS ignores |a| < 1e-9 anyway)


class ScopfOptions(BaseModel):
    """Inputs of one SCOPF run besides the network state (the API body, CLI flags and MCP tool schema)."""

    model_config = ConfigDict(extra="forbid")  # a misspelt option is refused, never run with the default

    contingencies: Literal["n1", "imported", "none"] = Field(
        "n1", description="n1: every in-service branch; imported: the case's .con list; none: base case only")
    monitored: Literal["all", "imported"] = Field(
        "all", description="all: every rated in-service branch; imported: the case's .mon set (branches, interfaces)")
    monitor_min_kv: float = Field(0.0, ge=0, description="monitor only branches at or above this kV")
    contingency_min_kv: float = Field(0.0, ge=0, description="N-1 only over branches at or above this kV")
    islanding: Literal["skip", "include"] = Field(
        "skip", description="single-branch outages that island buses: skipped (counted) or included with "
                            "the island's load and generation lost and picked up by the reference")
    rating: Literal["a", "b"] = Field(
        "a", description="post-contingency limit: rate A (normal) or rate B (emergency) where set")
    reserves: Literal["off", "fixed", "asdc"] = Field(
        "off", description="AS co-optimisation: off, fixed requirements, or ERCOT AS demand curves (NP 4.4.12)")
    as_requirement: dict[str, float] | None = Field(
        None, description="MW per product (REGUP, REGDN, RRS, ECRS, NSPIN); default: the 2026 AS Plan median")
    reference: Literal["slack", "load"] = Field(
        "slack", description="λ's reference: the case slack, or distributed over load (ERCOT's convention)")
    penalty: float | None = Field(
        None, gt=0, description="$/MWh on a violated row; default: Att. P penalties by kV and base/contingency")
    slack: Literal["element", "pair"] = Field(
        "element", description="element: an element's contingency rows share one violation slack, so an "
                               "unenforceable element pays its penalty once, on its worst contingency; pair: every "
                               "(element, contingency) row has its own")
    per_element: int = Field(3, ge=1, le=100, description="violated contingencies added per element per iteration")
    max_rows_per_iteration: int = Field(2000, ge=1)
    max_iterations: int = Field(40, ge=1, le=500)
    tol_mw: float = Field(1e-4, gt=0, description="a flow this far over its limit counts as a violation")
    segments: int = Field(4, ge=1, le=50, description="piecewise-linear segments per unit's cost curve")

    def key(self) -> str:
        return self.model_dump_json()


# ---- the monitored elements and the contingency set ---------------------------------------------------------
@dataclass
class Monitored:
    names: list[str]
    W: sp.csr_matrix  # (elements, nl): branch weights (a branch element is a unit row)
    limit: np.ndarray  # MW, base case
    limit_ctg: np.ndarray  # MW, after a contingency
    kv: np.ndarray
    branch: np.ndarray  # branch index, −1 for an interface

    @property
    def n(self) -> int:
        return len(self.names)


def monitored_set(case: Case, topo: Topology, opts: ScopfOptions) -> Monitored:
    kv = case.branch_kv()
    rate = case.branch[:, RATE_A]
    rate_b = case.branch[:, RATE_B]
    ok = topo.branch_on & (rate > 0) & topo.live[topo.f] & (kv >= opts.monitor_min_kv)
    itfs = []
    if opts.monitored == "imported":
        mon = case.meta.get("monitor")
        if mon is None:
            raise ValueError("this case has no imported monitored set (.mon)")
        ok &= np.asarray(mon.branches, bool)
        itfs = [i for i in mon.interfaces if i.get("rating")]
    br = np.flatnonzero(ok)
    rows, cols, vals = list(range(len(br))), br.tolist(), [1.0] * len(br)
    names = [case.branch_label(int(k)) for k in br]
    lim = rate[br].astype(float)
    lim_c = np.where(rate_b[br] > 0, rate_b[br], rate[br]) if opts.rating == "b" else lim.copy()
    kvs = kv[br].astype(float)
    extra_lim, extra_kv = [], []
    for i in itfs:
        b = np.asarray(i["branches"], int)
        r = len(names)
        rows += [r] * len(b)
        cols += b.tolist()
        vals += np.asarray(i["weights"], float).tolist()
        names.append(str(i["name"]))
        extra_lim.append(float(i["rating"]))
        extra_kv.append(float(kv[b].max()) if len(b) else 0.0)
    W = sp.csr_matrix((vals, (rows, cols)), shape=(len(names), case.nl))
    return Monitored(names, W, np.r_[lim, extra_lim], np.r_[lim_c, extra_lim], np.r_[kvs, extra_kv],
                     np.r_[br, -np.ones(len(itfs), int)].astype(int))


@dataclass
class CtgSet:
    single: np.ndarray  # branch per single-branch contingency
    single_names: list[str]
    multi: list[Contingency]  # several branches and/or units
    radial: np.ndarray  # bool per single: islands buses
    skipped: dict = field(default_factory=dict)  # reason -> count

    @property
    def n(self) -> int:
        return len(self.single) + len(self.multi)

    def name(self, c: int) -> str:
        if c < 0:
            return "BASE CASE"
        return self.single_names[c] if c < len(self.single) else self.multi[c - len(self.single)].name


# ---- exact post-contingency flows over one topology ---------------------------------------------------------
class PostFlows:
    """Every monitored element's flow in the base case and after each contingency, and the LP row of any pair.

    Singles share one matrix Lc (monitored branches × contingencies): post = f + Lc[:, j] · f_k, with Lc the LODF
    column (−1 on the outaged branch) or, for an islanding outage, the boundary transfer that replaces the island
    (`contingency.post_outage_flows`'s construction). Lc does not depend on the dispatch, so it is kept between
    iterations when it fits `cache_bytes`; otherwise each scan recomputes it block by block."""

    BLOCK = 1024

    def __init__(self, case: Case, topo: Topology, solver: DCSolver, mon: Monitored, ctgs: CtgSet,
                 cache_bytes: float = 2.0e9):
        self.case, self.topo, self.solver, self.mon, self.ctgs = case, topo, solver, mon, ctgs
        self.svc = SensitivityService(case, topo, solver)
        Wc = mon.W.tocsc()
        self.mb = np.flatnonzero(np.diff(Wc.indptr) > 0)  # branches any element reads
        self.Wm = Wc[:, self.mb].tocsr()
        # branch-only monitored sets in branch order map rows 1:1 (skip the sparse product)
        self.identity = bool((mon.branch >= 0).all() and np.array_equal(mon.branch, self.mb))
        self.row_of = np.full(case.nl, -1)
        self.row_of[self.mb] = np.arange(len(self.mb))
        self._radial_info: dict[int, dict] = {}
        self._cache = None
        self.cache_ok = len(self.mb) * max(len(ctgs.single), 1) * 8 <= cache_bytes
        self._multi: dict[int, dict] = {}
        self.stats = {"scan_ms": 0.0, "lc_ms": 0.0, "row_ms": 0.0}

    # -- singles ----------------------------------------------------------------------------------------------
    def classify(self) -> None:
        """Mark islanding singles (|1 − Φ_kk| < RADIAL_TOL and the branch splits its island), one block of LU solves."""
        ks = self.ctgs.single
        rad = np.zeros(len(ks), bool)
        for s in range(0, len(ks), self.BLOCK):
            b = ks[s:s + self.BLOCK]
            Y = self._transfer_solve(b)
            diag = np.asarray((self.solver.mat.Bf[b].multiply(Y.T)).sum(axis=1)).ravel()
            rad[s:s + len(b)] = np.abs(1.0 - diag) < RADIAL_TOL
        for j in np.flatnonzero(rad):
            rad[j] = is_bridge(self.topo, int(ks[j]))
        self.ctgs.radial = rad

    def _transfer_solve(self, ks: np.ndarray) -> np.ndarray:
        nb, nr = self.case.nb, self.solver.nonref
        rhs = np.zeros((nb, len(ks)))
        rhs[self.topo.f[ks], np.arange(len(ks))] += 1.0
        rhs[self.topo.t[ks], np.arange(len(ks))] -= 1.0
        Y = np.zeros((nb, len(ks)))
        Y[nr] = lu_solve_columns(self.solver.lu, rhs[nr])
        return Y

    def _radial(self, j: int) -> dict:
        """What an islanding single leaves (`contingency.split_after`) and the branches it de-energizes (cached)."""
        info = self._radial_info.get(j)
        if info is None:
            topo = self.topo
            k = int(self.ctgs.single[j])
            s = split_after(self.case, topo, k)
            dead = s.lost[topo.f] | s.lost[topo.t]
            dead[k] = True
            info = {"lost": s.lost, "E": s.E, "moved": s.moved, "dead": dead}
            self._radial_info[j] = info
        return info

    def _lc_block(self, js: np.ndarray) -> tuple[np.ndarray, list]:
        """Lc for singles `js` (monitored branches × len(js)) and the rows to zero per radial column."""
        t0 = time.perf_counter()
        ks = self.ctgs.single[js]
        rad = self.ctgs.radial[js]
        Bm = self.solver.mat.Bf[self.mb]
        Y = self._transfer_solve(ks)
        Phi = np.asarray(Bm @ Y)
        diag = np.asarray((self.solver.mat.Bf[ks].multiply(Y.T)).sum(axis=1)).ravel()
        Lc = Phi / np.where(rad, 1.0, 1.0 - diag)
        zero: list = [None] * len(js)
        r = np.flatnonzero(rad)
        if len(r):
            E = np.zeros((self.case.nb, len(r)))
            for c, jj in enumerate(r):
                for b, v in self._radial(int(js[jj]))["E"]:
                    E[b, c] += v
            Ye = np.zeros_like(E)
            Ye[self.solver.nonref] = lu_solve_columns(self.solver.lu, E[self.solver.nonref])
            cols = np.asarray(Bm @ Ye)
            for c, jj in enumerate(r):
                Lc[:, jj] = cols[:, c]
                zero[jj] = np.flatnonzero(self._radial(int(js[jj]))["dead"][self.mb])
        own = self.row_of[ks]
        hit = own >= 0
        Lc[own[hit], np.flatnonzero(hit)] = -1.0
        self.stats["lc_ms"] += (time.perf_counter() - t0) * 1e3
        return Lc, zero

    def _elements(self, post: np.ndarray) -> np.ndarray:
        return post if self.identity else np.asarray(self.Wm @ post)

    def _single_post(self, js: np.ndarray, f: np.ndarray, Lc: np.ndarray, zero: list) -> np.ndarray:
        post = Lc * f[self.ctgs.single[js]][None, :]
        post += f[self.mb][:, None]
        for jj, z in enumerate(zero):
            if z is not None:
                post[z, jj] = 0.0
        return post

    # -- list contingencies -----------------------------------------------------------------------------------
    def _multi_model(self, i: int) -> dict:
        d = self._multi.get(i)
        if d is not None:
            return d
        case, topo = self.case, self.topo
        c = self.ctgs.multi[i]
        C = self.svc._live(np.asarray(c.branches, int)) if len(c.branches) else np.array([], int)
        gens = np.array([g for g in c.gens if topo.gen_on[g] and topo.live[topo.gen_bus[g]]], int)
        d = {"C": C, "gens": gens, "islands": False}
        if len(C):
            A = np.eye(len(C)) - self.svc.phi(C, C)
            if self.svc._singular(A):
                from .network import topology

                on = topo.branch_on.copy()
                on[C] = False
                t2 = topology(case, on, topo.gen_on)
                lost = _lost_after(topo, t2)
                d |= {"islands": True, "t2": t2, "solver2": cached_solver(case, t2), "lost": lost,
                      "dead": lost[topo.f] | lost[topo.t] | ~on}
            else:
                Y = self._transfer_solve(C)
                d |= {"PhiC": np.asarray(self.solver.mat.Bf @ Y), "Ainv": np.linalg.inv(A)}
        if len(gens):
            buses = topo.gen_bus[gens]
            E = np.zeros((case.nb, len(gens)))
            E[buses, np.arange(len(gens))] = 1.0
            Ye = np.zeros_like(E)
            Ye[self.solver.nonref] = lu_solve_columns(self.solver.lu, E[self.solver.nonref])
            d["Pb"] = np.asarray(self.solver.mat.Bf @ Ye)  # (nl, gens): intact PTDF columns of their buses
        self._multi[i] = d
        return d

    def multi_post(self, i: int, f: np.ndarray, pg: np.ndarray, pd: np.ndarray) -> np.ndarray:
        """Post-contingency flow on every branch (MW) for list contingency i at dispatch pg."""
        d = self._multi_model(i)
        if d["islands"]:
            pg2 = pg.copy()
            pg2[d["gens"]] = 0.0
            pd2 = np.where(d["lost"], 0.0, pd)
            post = d["solver2"].solve(pg2, pd2).pf
            post[d["dead"]] = 0.0
            return post
        post = f.copy()
        C = d["C"]
        if len(C):
            post = post + d["PhiC"] @ (d["Ainv"] @ f[C])
            post[C] = 0.0
        if len(d["gens"]):
            Pb = d["Pb"]
            if len(C):
                Pb = Pb + d["PhiC"] @ (d["Ainv"] @ Pb[C])
                Pb[C] = 0.0
            post = post - Pb @ pg[d["gens"]]
        return post

    # -- the scan ---------------------------------------------------------------------------------------------
    def scan(self, f: np.ndarray, pg: np.ndarray, pd: np.ndarray, active: np.ndarray | None = None):
        """Yield (contingency ids, element flows (elements × len(ids))) over every active contingency."""
        t0 = time.perf_counter()
        ns = len(self.ctgs.single)
        js_all = np.arange(ns) if active is None else np.flatnonzero(active[:ns])
        if self.cache_ok:
            # Lc kept as the scan's own blocks (column slices of one big C-ordered matrix are strided copies)
            key = js_all.tobytes()
            if self._cache is None or self._cache[0] != key:
                self._cache = (key, [(js_all[s:s + self.BLOCK], *self._lc_block(js_all[s:s + self.BLOCK]))
                                     for s in range(0, len(js_all), self.BLOCK)])
            for js, Lc, zero in self._cache[1]:
                yield js, self._elements(self._single_post(js, f, Lc, zero))
        else:
            for s in range(0, len(js_all), self.BLOCK):
                js = js_all[s:s + self.BLOCK]
                Lc, zero = self._lc_block(js)
                yield js, self._elements(self._single_post(js, f, Lc, zero))
        for i in range(len(self.ctgs.multi)):
            if active is not None and not active[ns + i]:
                continue
            post = self.multi_post(i, f, pg, pd)
            yield np.array([ns + i]), np.asarray(self.mon.W @ post)[:, None]
        self.stats["scan_ms"] += (time.perf_counter() - t0) * 1e3

    def post_one(self, e: int, c: int, f: np.ndarray, pg: np.ndarray, pd: np.ndarray) -> float:
        """Exact flow on element e after contingency c (−1: base case)."""
        if c < 0:
            return float((self.mon.W[e] @ f)[0])
        ns = len(self.ctgs.single)
        if c >= ns:
            return float((self.mon.W[e] @ self.multi_post(c - ns, f, pg, pd))[0])
        Lc, zero = self._lc_block(np.array([c]))
        return float((self.Wm[e] @ self._single_post(np.array([c]), f, Lc, zero)[:, 0])[0])

    # -- LP rows ------------------------------------------------------------------------------------------------
    def row(self, e: int, c: int) -> tuple[np.ndarray, np.ndarray]:
        """(SF over buses, tripped units) of element e after contingency c: the exact post-contingency PTDF row at
        the slack reference (0 on buses cut off); a tripped unit's output moves to the reference."""
        t0 = time.perf_counter()
        w = self.mon.W[e]
        br, wt = w.indices, w.data
        ns = len(self.ctgs.single)
        tripped = np.array([], int)
        if c < 0:
            S = wt @ self.svc.ptdf(br)
        elif c < ns:
            k = int(self.ctgs.single[c])
            if self.ctgs.radial[c]:
                # the intact row, referenced in each live part to that part's own reference, 0 where de-energized
                info = self._radial(c)
                S = wt @ self.svc.ptdf(br)
                for part, r in info["moved"]:
                    S[part] -= float(S[r])
                S[info["lost"]] = 0.0
            else:
                S = wt @ self.svc.otdf(br, [k]).rows
        else:
            d = self._multi_model(c - ns)
            S = wt @ self.svc.otdf(br, d["C"]).rows if len(d["C"]) else wt @ self.svc.ptdf(br)
            if d["islands"]:
                S[d["lost"]] = 0.0
            tripped = d["gens"]
        self.stats["row_ms"] += (time.perf_counter() - t0) * 1e3
        return np.asarray(S, float).ravel(), tripped

    def terms(self, pairs: list[tuple[int, int]], pd: np.ndarray) -> list[tuple]:
        """Each (element, contingency)'s post-contingency flow over base-case quantities, exact for any dispatch:
        (branches, coefficients on their base-case flows, units, coefficients on their outputs, MW constant).

        The scan's own arithmetic, kept symbolic: a single is f_e + Lc_e,k·f_k (the LODF column, or for an islanding
        outage the boundary transfer that replaces the island), 0 on the elements it de-energizes; a list contingency
        is the multi-element LODF over its branches, less each tripped unit's output times its post-contingency
        shift factor. A list contingency that islands buses has no LODF: its flow is S·(the base-case injections)
        with S that of the re-factorized network (`row`), and the injections are the base flows' divergence, so
        every branch carries the coefficient S[from] − S[to]; the constant is what phase shifts drive. A model that
        has the base-case flows as variables (PyPSA's LOPF) writes the rows over them, so its bus balance duals are
        the LMPs."""
        t0, row_ms = time.perf_counter(), self.stats["row_ms"]
        case, topo = self.case, self.topo
        ns = len(self.ctgs.single)
        js = np.unique([c for _, c in pairs if 0 <= c < ns]).astype(int)
        lc = self._lc_columns(js) if len(js) else {}
        draw = pd + np.where(topo.live, case.bus[:, GS], 0.0)  # MW the loads draw, shunt conductance included
        out = []
        for e, c in pairs:
            w = self.mon.W[e]
            br, wt = w.indices.astype(int), w.data.astype(float)
            units, ucoef, const = np.array([], int), np.array([]), 0.0
            if c < 0:
                pass
            elif c < ns:
                col, dead = lc[c]
                r = self.row_of[br]
                alive = ~np.isin(r, dead) if dead is not None else np.ones(len(br), bool)
                br, wt = np.r_[br[alive], self.ctgs.single[c]], np.r_[wt[alive], wt[alive] @ col[r[alive]]]
            else:
                d = self._multi_model(c - ns)
                if d["islands"]:
                    # post = S·(injections less the tripped units) + φ: k is the flow at zero dispatch, −S·draw + φ
                    S, tripped = self.row(e, c)
                    k = self.post_one(e, c, np.zeros(case.nl), np.zeros(case.ng), pd)
                    on = np.flatnonzero(topo.branch_on)
                    br, wt = on, S[topo.f[on]] - S[topo.t[on]]
                    units, ucoef, const = tripped, -S[topo.gen_bus[tripped]], float(k + S @ draw)
                else:
                    C = d["C"]
                    keep = ~np.isin(br, C)
                    br, wt = br[keep], wt[keep]
                    if len(C):
                        M = d["PhiC"][br] @ d["Ainv"]  # flow on each kept branch per unit of base flow on C
                        br, wt = np.r_[br, C], np.r_[wt, wt @ M]
                    if len(d["gens"]):
                        Pb = d["Pb"]
                        if len(C):
                            Pb = Pb + d["PhiC"] @ (d["Ainv"] @ Pb[C])
                            Pb[C] = 0.0
                        units, ucoef = d["gens"], -(w.data @ Pb[w.indices])
            ub, inv = np.unique(br, return_inverse=True)
            out.append((ub, np.bincount(inv, weights=wt, minlength=len(ub)), units, ucoef, const))
        self.stats["row_ms"] = row_ms + (time.perf_counter() - t0) * 1e3  # `row` counted itself inside this
        return out

    def _lc_columns(self, js: np.ndarray) -> dict:
        """{single: (its Lc column over the monitored branches, the rows it de-energizes or None)}, from the scan's
        kept blocks where they hold it, else computed (one block of LU solves)."""
        out: dict = {}
        if self._cache is not None:
            for bj, Lc, zero in self._cache[1]:
                pos = np.searchsorted(bj, js)
                hit = (pos < len(bj)) & (bj[np.minimum(pos, len(bj) - 1)] == js)
                for j, p in zip(js[hit], pos[hit]):
                    out[int(j)] = (Lc[:, p], zero[p])
        miss = np.array([j for j in js if int(j) not in out], int)
        for s in range(0, len(miss), self.BLOCK):
            b = miss[s:s + self.BLOCK]
            Lc, zero = self._lc_block(b)
            for p, j in enumerate(b):
                out[int(j)] = (Lc[:, p].copy(), zero[p])
        return out


def _r(v, nd):
    v = float(v)
    return round(v, nd) if np.isfinite(v) else None


SUGGEST_KV = 345.0  # the voltage to suggest monitoring from when lower-voltage pairs sit on penalty slack


def result_notes(r: "ScopfResult", rows: list[dict]) -> list[str]:
    """What a reader must know before trusting `certified` and the prices, worded once for the API, the CLI and the
    MCP tool: pairs left on penalty slack (λ and the LMPs then carry penalty prices) and an empty monitored set (the
    run is a plain OPF). `rows` are `result_payload`'s pair rows, every one of them."""
    notes = []
    o = r.options
    if r.mon.n == 0:
        where = f" at or above {o.monitor_min_kv:g} kV" if o.monitor_min_kv > 0 else ""
        where += " in the case's imported monitored set" if o.monitored == "imported" else ""
        notes.append(f"Nothing monitored: this equals a plain OPF. No in-service branch has a rating{where}, so no "
                     "network limit, in the base case or after a contingency, constrains this dispatch and `certified` "
                     "holds trivially. Rate the branches (`branch_rating` edits)"
                     + (" or lower monitor_min_kv." if o.monitor_min_kv > 0 else "."))
    off = [d for d in rows if not d["enforced"]]
    if off:
        n = len(off)
        mw = max(d["violation"] or 0.0 for d in off)
        pen = float(o.penalty) if o.penalty is not None else max(d["penalty"] or 0.0 for d in off)
        price = f"{pen:,.0f}" if pen >= 1 else f"{pen:g}"
        one = n == 1
        note = (f"{n} pair{'' if one else 's'} on penalty slack: LMPs carry penalty prices. The dispatch leaves "
                f"{'this' if one else 'these'} (element, contingency) pair{'' if one else 's'} over "
                f"{'its limit' if one else 'their limits'} (up to {mw:,.1f} MW), so λ and the LMPs include violation "
                f"penalties (up to ${price}/MWh), not only offer prices. `certified` still means only that nothing "
                "outside the LP is violated (docs/scopf.md), not that this dispatch is secure.")
        top = float(np.max(r.mon.kv)) if r.mon.n else 0.0
        kv = min(SUGGEST_KV, top)
        if kv > o.monitor_min_kv and any(d["kv"] is not None and d["kv"] < kv for d in off):
            note += (f" To price from offers, monitor only higher voltages: monitor_min_kv {kv:g} "
                     f"(CLI `--monitor-min-kv {kv:g}`).")
        else:
            note += " Check those elements' ratings and the contingency set."
        notes.append(note)
    return notes


def _arr(a, nd):
    a = np.asarray(a, float)
    return [round(float(v), nd) if np.isfinite(v) else None for v in a]


def result_payload(case: Case, r: "ScopfResult", limit: int = 200) -> dict:
    """The machine-readable SCOPF result (stable keys; what the API, the CLI and the MCP tool return).

    `pairs`: one entry per (element, contingency) row with a non-zero shadow price or a violation, worst first;
    `shadow_price` is $/MWh ≥ 0 and `direction` says which limit binds (+1 from→to). Bus arrays are in case order."""
    mon, ctgs = r.mon, r.ctgs
    ns = len(ctgs.single)
    merged: dict = {}
    for p in r.pairs:
        q = merged.setdefault((p.element, p.ctg), {"mu": 0.0, "pair": p, "violation": 0.0})
        q["mu"] += p.mu
        q["violation"] = max(q["violation"], p.violation)
        if p.mu != 0.0 or p.violation > q["pair"].violation:
            q["pair"] = p
    gen_ids = case.meta.get("gen_ids") or []
    names = case.bus_names

    def gen_label(g):
        return f"Gen {gen_ids[g] if g < len(gen_ids) else g + 1} at {names[case.gen_bus[g]]}"

    def ctg_elements(c):
        if c < 0:
            return [], []
        if c < ns:
            return [int(ctgs.single[c])], []
        m = ctgs.multi[c - ns]
        return [int(b) for b in m.branches], [int(g) for g in m.gens]

    rows = []
    for (e, c), q in merged.items():
        if q["mu"] == 0.0 and q["violation"] <= 1e-6:
            continue
        p = q["pair"]
        br, gens = ctg_elements(c)
        rows.append({
            "element": mon.names[e], "branch": int(mon.branch[e]) if mon.branch[e] >= 0 else None,
            "element_branches": [int(k) for k in mon.W[e].indices], "kv": _r(mon.kv[e], 1),
            "contingency": ctgs.name(c), "contingency_id": int(c), "outaged_branches": br,
            "tripped_units": [gen_label(g) for g in gens], "tripped_gens": gens,
            "islanding": bool(c >= 0 and c < ns and ctgs.radial[c]),
            "shadow_price": _r(abs(q["mu"]), 4), "direction": int(np.sign(q["mu"]) or p.direction),
            "flow": _r(p.flow, 2), "limit": _r(p.limit, 2), "violation": _r(q["violation"], 3),
            "enforced": q["violation"] <= 1e-3, "penalty": _r(p.penalty, 0), "iteration": int(p.added)})
    rows.sort(key=lambda d: (-(d["shadow_price"] or 0), -(d["violation"] or 0), d["element"], d["contingency_id"]))
    res = None
    if r.reserves is not None:
        rv = r.reserves
        top = {}
        for q, a in rv["awards"].items():
            o = np.argsort(-a)[:10]
            top[q] = [{"unit": gen_label(int(g)), "gen": int(g), "mw": _r(a[g], 2)} for g in o if a[g] > 1e-6]
        res = {"mcpc": {q: _r(v, 4) for q, v in rv["mcpc"].items()},
               "cleared_mw": {q: _r(v, 2) for q, v in rv["cleared"].items()},
               "requirement_mw": {q: _r(v, 2) for q, v in rv["requirement"].items()},
               "demand": rv["demand"], "scale": _r(rv["scale"], 4), "cost": _r(rv["cost"], 2), "top_awards": top}
    pd = r.pd if r.pd is not None else np.zeros(case.nb)
    live = np.isfinite(r.lmp)
    off = [d for d in rows if not d["enforced"]]  # pairs left over their limit at the penalty: relaxed limits
    return {
        "status": status_label(r.status, len(off)), "solver_status": r.status,  # the OPF's wording (engine/opf.py)
        "certified": bool(r.certified), "inputs_hash": r.inputs_hash, "engine": r.engine,
        "objective": _r(r.objective, 2), "cost_per_h": _r(r.cost, 2),
        "lambda": _r(r.lam, 4), "lambda_slack": _r(r.lam_slack, 4), "reference": r.options.reference,
        "lmp_load_weighted": _r(np.nansum(r.lmp * pd) / max(pd[live].sum(), 1e-9), 4),
        "max_violation_mw": _r(r.max_violation, 4),
        "binding_pairs": sum(1 for d in rows if (d["shadow_price"] or 0) > 0),
        "unenforced_pairs": len(off),
        "relaxed_limits": len(off), "relaxed_mw": _r(sum(d["violation"] or 0.0 for d in off), 1),
        **cost_summary(r.options.segments, r.no_load, r.curved),  # the OPF's words: segments, no_load_per_h, note
        "notes": result_notes(r, rows),
        "pairs": rows[:limit], "pairs_total": len(rows),
        "bus": {"lmp": _arr(r.lmp, 4), "energy": _arr(r.energy, 4), "congestion": _arr(r.congestion, 4)},
        "gen": {"p": _arr(r.pg, 3)},
        "reserves": res, "counts": r.counts, "iterations": r.iterations,
        "timings": {k: round(v, 1) for k, v in r.timings.items()}, "options": r.options.model_dump(),
    }


def monitoring_notes(case: Case, mon: Monitored) -> list[str]:
    """Plain notes when a run monitored nothing, so no flow limit could bind (a SCOPF's `certified` is vacuous): the
    case carries no thermal rating at all, or the monitored set's filters leave none. Empty when something is
    monitored."""
    if mon.n:
        return []
    if not (case.branch[:, RATE_A] > 0).any():
        return [f"no branch in {case.id} has a thermal rating: nothing is monitored"]
    return ["no rated in-service branch passes the monitored set's filters (monitored, monitor_min_kv): nothing is "
            "monitored"]


def _lost_after(topo: Topology, t2: Topology) -> np.ndarray:
    """Buses live before an outage and de-energized after it (`t2`, the post-outage topology, decides: a part stays
    live with both generation and load)."""
    return topo.live & ~t2.live


# ---- the LP -------------------------------------------------------------------------------------------------
@dataclass
class Inputs:
    """The dispatch problem besides the network rows: units, costs, loads and reserves."""

    gens: np.ndarray  # units in the LP (in service, in a live island)
    lo: np.ndarray
    hi: np.ndarray
    slope: np.ndarray  # (len(gens), K) $/MWh per segment
    width: np.ndarray  # (len(gens), K) MW per segment
    const: float  # $/h at lo
    pd: np.ndarray  # MW per bus
    islands: list  # (island label, buses mask, demand MW)
    reserves: ReserveModel | None


def build_inputs(case: Case, topo: Topology, pd: np.ndarray, gencost: np.ndarray, pmax=None, pmin=None,
                 segments: int = 4, reserves: str = "off", as_requirement: dict | None = None) -> Inputs:
    gens = np.flatnonzero(topo.gen_on & topo.live[topo.gen_bus])
    c2, c1 = quadratic_coeffs(gencost, case.ng)
    pmax = case.gen[:, PMAX] if pmax is None else pmax
    pmin = case.gen[:, PMIN] if pmin is None else pmin
    lo = np.minimum(pmin[gens], pmax[gens])
    hi = pmax[gens].astype(float)
    rows = np.asarray(gencost)[gens]
    width, slope = offer_curves(c1[gens], c2[gens], lo, hi, segments, rows)
    const = float(np.sum(offer_cost(c1[gens], c2[gens], lo, rows)))
    demand = pd + case.bus[:, GS]
    islands = []
    for isl in np.unique(topo.island[topo.live]):
        mask = (topo.island == isl) & topo.live
        islands.append((int(isl), mask, float(demand[mask].sum())))
    res = None
    if reserves != "off":
        fuels = [case.gen_fuel[g] for g in gens]
        res = ReserveModel.studio(fuels, hi, c1[gens], c2[gens], lo, float(pd[topo.live].sum()), reserves,
                                  as_requirement)
    return Inputs(gens, lo, hi, slope, width, const, pd, islands, res)


class HighsLP:
    """A dispatch LP in HiGHS that grows by rows and columns (each re-solve warm-starts from the last basis), and what
    the constraint-generation loop asks of it. Two models implement it: the kernel's `LP` (assembled here) and PyPSA's
    LOPF (`pypsa_model/scopf.py`). A model sets

    - `h`, `ncol`, `nrow`: the HiGHS instance and its size;
    - `n`, `K`, `p_cols` (each LP unit's output column, in `Inputs.gens` order), `seg_cols` (its segments, unit-major);
    - `as_cols` (product -> (units as indices into `Inputs.gens`, award columns)), `as_rows` (product -> balance row,
      whose dual is the MCPC), `dem_cols` (product -> demand step columns);
    - `slacks` (slack group -> column, see `slack`);

    and implements `expressions` (the flow of each (element, contingency) row as LP columns) and `prices`."""

    engine = "kernel"

    def _add_rows(self, rows: list[tuple]) -> None:
        if not rows:
            return
        lo = np.array([r[0] for r in rows], float)
        up = np.array([r[1] for r in rows], float)
        starts = np.cumsum([0] + [len(r[2]) for r in rows[:-1]]).astype(np.int32)
        idx = np.concatenate([np.asarray(r[2], np.int32) for r in rows])
        val = np.concatenate([np.asarray(r[3], float) for r in rows])
        inf = highspy.kHighsInf
        self.h.addRows(len(rows), np.where(np.isfinite(lo), lo, -inf), np.where(np.isfinite(up), up, inf),
                       len(idx), starts, idx, val)

    def add_cols(self, cost: np.ndarray, lb: np.ndarray, ub: np.ndarray) -> np.ndarray:
        n = len(cost)
        inf = highspy.kHighsInf
        self.h.addCols(n, cost, lb, np.where(np.isfinite(ub), ub, inf), 0, np.array([], np.int32),
                       np.array([], np.int32), np.array([], float))
        cols = self.ncol + np.arange(n)
        self.ncol += n
        return cols

    def add_rows_csr(self, lo: np.ndarray, up: np.ndarray, A: sp.csr_matrix) -> np.ndarray:
        """Bulk rows lo ≤ A·x ≤ up (A over every column so far)."""
        A = sp.csr_matrix(A)
        inf = highspy.kHighsInf
        self.h.addRows(A.shape[0], np.where(np.isfinite(lo), lo, -inf), np.where(np.isfinite(up), up, inf), A.nnz,
                       A.indptr[:-1].astype(np.int32), A.indices.astype(np.int32), A.data.astype(float))
        idx = self.nrow + np.arange(A.shape[0])
        self.nrow += A.shape[0]
        return idx

    def slack(self, key, penalty: float) -> int:
        """The violation slack of a slack group (an element's base or contingency rows, or one pair)."""
        c = self.slacks.get(key)
        if c is None:
            c = int(self.add_cols(np.array([penalty]), np.zeros(1), np.array([np.inf]))[0])
            self.slacks[key] = c
        return c

    def add_flow_rows(self, cols: list, vals: list, rhs: np.ndarray, slack: list[int]) -> np.ndarray:
        """One-sided rows Σ vals·x[cols] − σ ≤ rhs (vals already signed by direction; coefficients under `ZERO` are
        dropped). Returns the row indices."""
        rows = []
        for i in range(len(rhs)):
            nz = np.flatnonzero(np.abs(vals[i]) > ZERO)
            rows.append((-np.inf, rhs[i], np.r_[cols[i][nz], slack[i]], np.r_[vals[i][nz], -1.0]))
        first = self.nrow
        self._add_rows(rows)
        self.nrow += len(rows)
        idx = first + np.arange(len(rows))
        self.flow_rows.extend(idx.tolist())
        return idx

    def solve(self) -> tuple[str, np.ndarray, np.ndarray, float]:
        h = self.h
        h.run()
        status = h.modelStatusToString(h.getModelStatus())
        if status in ("Not Set", "Unknown"):
            # a numerical stall, not a verdict (as in opf._solve_highs): unpresolved simplex, then interior point
            # with crossover, which ends on a vertex, so the duals are still basic
            h.clearSolver()
            h.setOptionValue("presolve", "off")
            h.run()
            status = h.modelStatusToString(h.getModelStatus())
            if status in ("Not Set", "Unknown"):
                h.clearSolver()
                h.setOptionValue("presolve", "on")
                h.setOptionValue("solver", "ipm")
                h.setOptionValue("run_crossover", "on")
                h.run()
                status = h.modelStatusToString(h.getModelStatus())
                h.setOptionValue("solver", "choose")
        sol = h.getSolution()
        return status, np.array(sol.col_value), np.array(sol.row_dual), float(h.getInfo().objective_function_value)

    def expressions(self, pf: "PostFlows", rows: list, x, flows, pd: np.ndarray) -> list[tuple]:
        """Per (element, contingency, direction) row: (S, cols, coef, k), the flow as Σ coef·x[cols] + k, with S the
        bus shift factors at the slack reference when the model writes rows over the units (None otherwise).
        `flows` holds each row's flow at the LP point `x` (None before the first solve)."""
        raise NotImplementedError

    def prices(self, y: np.ndarray, pairs: list["Pair"], inp: Inputs) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """(LMP per bus (nan dead), λ per island in `inp.islands` order at its reference bus, island per bus (−1
        dead)), after the pairs' μ are set."""
        raise NotImplementedError


class LP(HighsLP):
    """The kernel's dispatch LP, assembled directly for HiGHS. Its network rows are written over the units (the
    post-contingency shift factors at their buses, the loads' flow as the constant), so prices are λ per island less
    Σ μ·SF (`prices`).

    Columns: [p (units) | segments | AS awards | AS demand steps | row slacks...]."""

    def __init__(self, case: Case, topo: Topology, inp: Inputs, balance: bool = True):
        self.case, self.topo, self.inp = case, topo, inp
        n = len(inp.gens)
        K = inp.slope.shape[1]
        cost, lb, ub = [np.zeros(n)], [inp.lo], [inp.hi]
        cost.append(inp.slope.ravel())
        lb.append(np.zeros(n * K))
        ub.append(inp.width.ravel())
        self.n, self.K = n, K
        rows: list[tuple] = []  # (lower, upper, cols, vals)
        # p − Σ seg = lo
        for i in range(n):
            rows.append((inp.lo[i], inp.lo[i], np.r_[i, n + i * K + np.arange(K)], np.r_[1.0, -np.ones(K)]))
        self.bal_rows = []
        if balance:
            for _, mask, dem in inp.islands:
                cols = np.flatnonzero(mask[topo.gen_bus[inp.gens]])
                self.bal_rows.append(len(rows))
                rows.append((dem, dem, cols, np.ones(len(cols))))
        ncol = n + n * K
        self.as_cols: dict = {}
        self.as_rows: dict = {}
        self.dem_cols: dict = {}
        r = inp.reserves
        if r is not None:
            for qi, q in enumerate(PRODUCTS):
                gi = np.flatnonzero(r.cap[:, qi] > 1e-9)
                self.as_cols[q] = (gi, ncol + np.arange(len(gi)))
                cost.append(r.offer[gi, qi])
                lb.append(np.zeros(len(gi)))
                ub.append(r.cap[gi, qi])
                ncol += len(gi)
            for q in PRODUCTS:
                steps = r.curves.get(q, [])
                self.dem_cols[q] = ncol + np.arange(len(steps))
                cost.append(-np.array([s[1] for s in steps]))
                lb.append(np.zeros(len(steps)))
                ub.append(np.array([s[0] for s in steps]))
                ncol += len(steps)
            for q in PRODUCTS:
                gi, cols = self.as_cols[q]
                self.as_rows[q] = len(rows)
                rows.append((0.0, 0.0, np.r_[cols, self.dem_cols[q]], np.r_[np.ones(len(cols)), -np.ones(len(self.dem_cols[q]))]))
            # headroom: p + Σ up ≤ hi;  p − RegDown ≥ lo
            pos = {q: dict(zip(*self.as_cols[q])) for q in PRODUCTS}
            for i in range(n):
                ups = [pos[q][i] for q in UP if i in pos[q]]
                if ups:
                    rows.append((-np.inf, inp.hi[i], np.r_[i, ups], np.ones(1 + len(ups))))
                if i in pos["REGDN"]:
                    rows.append((inp.lo[i], np.inf, np.r_[i, pos["REGDN"][i]], np.r_[1.0, -1.0]))
        self.ncol = ncol
        self.nrow = len(rows)
        self.h = highspy.Highs()
        h = self.h
        h.setOptionValue("output_flag", False)
        h.setOptionValue("threads", 1)
        cost, lb, ub = np.concatenate(cost), np.concatenate(lb), np.concatenate(ub)
        h.addCols(ncol, cost, lb, np.where(np.isfinite(ub), ub, highspy.kHighsInf), 0, np.array([], np.int32),
                  np.array([], np.int32), np.array([], float))
        self._add_rows(rows)
        self.flow_rows: list[int] = []
        self.slacks: dict = {}
        self.p_cols = np.arange(n)
        self.seg_cols = n + np.arange(n * K)

    def expressions(self, pf: "PostFlows", rows: list, x, flows, pd: np.ndarray) -> list[tuple]:
        """Rows over the units: S·p with S the exact post-contingency shift factors at their buses (a tripped unit's
        0) and k the flow the loads and phase shifts cause, taken from the scan's flow at `x` when there is one (every
        row is affine in the dispatch), else computed at zero dispatch."""
        case, topo, gens = self.case, self.topo, self.inp.gens
        n = self.n
        out, f0 = [], None
        for i, (e, c, _d) in enumerate(rows):
            S, tripped = pf.row(e, c)
            g = S[topo.gen_bus[gens]]
            if len(tripped):
                g[np.isin(gens, tripped)] = 0.0
            if flows is not None:
                k = flows[i] - float(g @ x[:n])
            else:
                if f0 is None:
                    f0 = pf.solver.solve(np.zeros(case.ng), pd).pf
                k = pf.post_one(e, c, f0, np.zeros(case.ng), pd)
            out.append((S, self.p_cols, g, k))
        return out

    def prices(self, y: np.ndarray, pairs: list["Pair"], inp: Inputs) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """λ per island is its balance row's dual; LMP_b = λ − Σ_rows μ·SF_row[b]."""
        nb = self.case.nb
        lam_i = np.array([y[r] for r in self.bal_rows])
        lmp = np.full(nb, np.nan)
        isl_of = np.full(nb, -1)
        for i, (_, mask, _) in enumerate(inp.islands):
            lmp[mask] = lam_i[i]
            isl_of[mask] = i
        for p in pairs:
            if p.mu != 0.0:
                lmp = lmp - p.mu * np.where(isl_of >= 0, p.S, 0.0)
        return lmp, lam_i, isl_of


# ---- results --------------------------------------------------------------------------------------------------
@dataclass
class Pair:
    """One (monitored element, contingency, direction) row of the LP."""

    element: int
    ctg: int  # −1: base case
    direction: int  # +1: the from→to limit, −1: the to→from limit
    row: int  # LP row
    S: np.ndarray | None  # SF over buses (slack reference) when the row is written over the units (the kernel's LP)
    cols: np.ndarray  # LP columns of the flow (MW = coef·x[cols] + k)
    coef: np.ndarray  # the flow's coefficient on each (the kernel: SF over LP units, tripped units 0)
    k: float  # MW with those columns at 0
    limit: float
    penalty: float
    added: int  # iteration that added it
    flow: float = 0.0
    mu: float = 0.0  # $/MWh, signed: > 0 when the from→to limit binds (LMP = λ − Σ μ·SF)
    violation: float = 0.0


@dataclass
class ScopfResult:
    status: str
    certified: bool  # nothing outside the LP is violated: optimal for the full formulation
    objective: float  # LP objective ($/h; with AS demand value subtracted)
    cost: float  # energy + AS offer cost, $/h
    pg: np.ndarray  # MW per generator (0 off)
    flow: np.ndarray  # MW per branch, base case
    lmp: np.ndarray  # $/MWh per bus (nan dead)
    energy: np.ndarray  # $/MWh per bus: λ of its island at the reference
    congestion: np.ndarray
    lam: float  # system λ (the reference island)
    lam_slack: float  # the slack bus price
    pairs: list[Pair]
    mon: Monitored
    ctgs: CtgSet
    reserves: dict | None
    iterations: list[dict]
    counts: dict
    timings: dict
    options: ScopfOptions
    inputs_hash: str
    max_violation: float  # MW, worst violation outside the LP at the end (0 when certified)
    pd: np.ndarray | None = None  # MW per bus, the load it ran on
    post: PostFlows | None = None  # the run's post-contingency flow model (for `post_flows`)
    version: int = 0  # the session version it ran on
    engine: str = "kernel"  # whose model the LP was: "kernel" (`LP`) or "pypsa" (PyPSA's LOPF, pypsa_model/scopf.py)
    network: object = None  # engine "pypsa": the pypsa.Network with the results in its frames and the linopy model
    no_load: float = 0.0  # $/h: the dispatched units' cost at 0 MW, left out of `objective` and `cost` (`opf.offer_terms`)
    curved: bool = True  # some dispatched unit's cost is quadratic, so its offer curve approximates it

    def post_flows(self, c: int) -> np.ndarray:
        """Every branch's flow (MW) after contingency c at this dispatch (−1: the base case)."""
        from .contingency import post_outage_flows

        if c < 0:
            return self.flow.copy()
        pf = self.post
        ns = len(self.ctgs.single)
        if c >= ns:
            return pf.multi_post(c - ns, self.flow, self.pg, self.pd)
        return post_outage_flows(pf.solver, self.flow, np.array([self.ctgs.single[c]]))[0][:, 0]


# Att. P App. 1 Table 1-1 (DAM): base-case network constraints $350k-$1.05M/MWh and contingency constraints
# $300k-$1M/MWh, rising with voltage. Only the range ends are taken, so 115-138 kV sits at the middle.
PENALTY = {("base", "69 kV"): 350_000.0, ("base", "115-138 kV"): 700_000.0, ("base", "345 kV"): 1_050_000.0,
           ("ctg", "69 kV"): 300_000.0, ("ctg", "115-138 kV"): 650_000.0, ("ctg", "345 kV"): 1_000_000.0}
# a monitored row whose station kV is 0 or 1 is a generic (interface) constraint, not an element: the convention of
# ERCOT's posted shadow-price report (NP4-191); no ERCOT file ships with the core
GENERIC_KV = 2.0


def kv_band(kv: float) -> str:
    return "generic" if kv < GENERIC_KV else ("69 kV" if kv < 100 else ("115-138 kV" if kv < 200 else "345 kV"))


def penalty_for(base: bool, kv: float, uniform: float | None) -> float:
    if uniform is not None:
        return float(uniform)
    band = kv_band(kv)
    band = band if band in ("69 kV", "115-138 kV", "345 kV") else ("69 kV" if kv < 100 else "345 kV")
    return PENALTY[("base" if base else "ctg", band)]


def contingency_set(case: Case, topo: Topology, opts: ScopfOptions) -> CtgSet:
    kv = case.branch_kv()
    skipped: dict = {}
    if opts.contingencies == "none":
        return CtgSet(np.array([], int), [], [], np.array([], bool), skipped)
    if opts.contingencies == "n1":
        ks = np.flatnonzero(topo.branch_on & topo.live[topo.f] & (kv >= opts.contingency_min_kv))
        return CtgSet(ks, [case.branch_label(int(k)) for k in ks], [], np.zeros(len(ks), bool), skipped)
    lst = case.meta.get("contingencies")
    if not lst:
        raise ValueError("this case has no imported contingency list (.con)")
    single, names, multi = [], [], []
    for c in lst:
        br = [b for b in c.branches if topo.branch_on[b]]
        gens = [g for g in c.gens if topo.gen_on[g]]
        if not br and not gens:
            skipped["nothing in service"] = skipped.get("nothing in service", 0) + 1
        elif len(br) == 1 and not gens:
            single.append(br[0])
            names.append(c.name)
        else:
            multi.append(Contingency(c.name, tuple(br), tuple(gens)))
    return CtgSet(np.array(single, int), names, multi, np.zeros(len(single), bool), skipped)


def inputs_hash(case: Case, topo: Topology, inp: Inputs, opts: ScopfOptions, gencost: np.ndarray,
                engine: str = "kernel") -> str:
    """The hash of a run's inputs, and of its model when that is not the kernel's (two engines may differ in a
    dispatch that ties, never in the optimum)."""
    h = hashlib.sha256()
    h.update(case.id.encode())
    for a in (case.branch, case.bus, topo.branch_on, topo.gen_on, inp.pd, inp.lo, inp.hi, gencost):
        h.update(np.ascontiguousarray(a).tobytes())
    h.update(opts.key().encode())
    if engine != "kernel":
        h.update(engine.encode())
    return h.hexdigest()[:16]


@dataclass
class Prepared:
    """What a SCOPF run builds from the topology alone (monitored set, contingency set and its classification, the
    post-contingency flow model with its LODF blocks): reusable by every run on the same topology and options,
    e.g. the hours of a time series that share a topology. Reuse is exact: nothing here depends on the dispatch."""

    key: tuple
    mon: Monitored
    ctgs: CtgSet
    pf: PostFlows
    classify_ms: float
    runs: int = 0


def prepare(case: Case, topo: Topology, opts: ScopfOptions, solver: DCSolver | None = None) -> Prepared:
    solver = solver or cached_solver(case, topo)
    mon = monitored_set(case, topo, opts)
    ctgs = contingency_set(case, topo, opts)
    pf = PostFlows(case, topo, solver, mon, ctgs)
    t0 = time.perf_counter()
    pf.classify()
    return Prepared(prepared_key(case, topo, opts), mon, ctgs, pf, (time.perf_counter() - t0) * 1e3)


def prepared_key(case: Case, topo: Topology, opts: ScopfOptions) -> tuple:
    """Everything `prepare` reads: the case object (ratings, impedances), the switching state and the options that
    pick the monitored and contingency sets."""
    sets = opts.model_dump(include={"contingencies", "monitored", "monitor_min_kv", "contingency_min_kv", "rating"})
    return (id(case), topo.key, tuple(sorted(sets.items())))


def solve_scopf(case: Case, topo: Topology, pd: np.ndarray, gencost: np.ndarray, pmax=None, pmin=None,
                opts: ScopfOptions | None = None, solver: DCSolver | None = None, progress=None,
                cancel=None, prepared: Prepared | None = None, seed=None, model=None) -> ScopfResult:
    """Run the SCOPF by constraint generation. `progress(dict)` gets each iteration; `cancel()` → True stops.

    `prepared` reuses another run's topology work (`prepare`; it must match this topology and options) and keeps its
    LODF blocks for the next run. `seed` is a list of (element, contingency, direction) rows to put in the LP before
    the first solve, e.g. the previous hour's: the LP stays a relaxation of the full formulation, so the certified
    optimum is the same; only fewer iterations are needed (the time series' warm start).

    `model(inp, prepared, opts)` builds the LP the loop grows (a `HighsLP`); the default is the kernel's `LP`.
    `pypsa_model.scopf.lopf_model` builds it from PyPSA's own LOPF instead (engine "pypsa"). A model with a
    `finish(result fields, x, y)` method gets the solution at the end and returns fields of its own."""
    from .opf import OPFError

    opts = opts or ScopfOptions()
    T0 = time.perf_counter()
    solver = solver or cached_solver(case, topo)
    inp = build_inputs(case, topo, pd, gencost, pmax, pmin, opts.segments, opts.reserves, opts.as_requirement)
    reused = prepared is not None
    if prepared is None:
        prepared = prepare(case, topo, opts, solver)
    elif prepared.key != prepared_key(case, topo, opts):
        raise ValueError("the prepared SCOPF model belongs to another topology or option set")
    mon, ctgs, pf = prepared.mon, prepared.ctgs, prepared.pf
    ms_classify = prepared.classify_ms if prepared.runs == 0 else 0.0
    prepared.runs += 1
    pf.stats = {"scan_ms": 0.0, "lc_ms": 0.0, "row_ms": 0.0}
    active = np.ones(ctgs.n, bool)
    nrad = int(ctgs.radial.sum())
    if nrad and opts.islanding == "skip":
        active[:len(ctgs.single)] &= ~ctgs.radial
        ctgs.skipped["islanding"] = nrad
    t_model = time.perf_counter()
    lp = LP(case, topo, inp) if model is None else model(inp, prepared, opts)
    ms_model = (time.perf_counter() - t_model) * 1e3
    pairs: list[Pair] = []
    have: dict = {}  # pair_key(element, ctg, direction) -> pair
    nkey = ctgs.n + 1

    def pair_key(e, c, d):
        return (np.asarray(e, np.int64) * nkey + (np.asarray(c, np.int64) + 1)) * 2 + (np.asarray(d) > 0)
    iters: list[dict] = []
    gens = inp.gens
    full_pg = np.zeros(case.ng)
    max_viol = 0.0
    certified = False
    status = "Not run"
    x = y = None
    obj = 0.0
    tol = opts.tol_mw

    def group(e: int, c: int):
        return (e, c < 0) if opts.slack == "element" else (e, c)

    def add_rows(rows: list, it: int, flows=None) -> list:
        """LP rows for (element, contingency, direction) triples. `flows`: each pair's flow at the LP point x (None
        before the first solve); the model writes each row's flow over its own columns (`HighsLP.expressions`)."""
        C, V, R, SL, new = [], [], [], [], []
        for (e, c, d), (S, cols, coef, k) in zip(rows, lp.expressions(pf, rows, x, flows, pd)):
            lim = float(mon.limit[e] if c < 0 else mon.limit_ctg[e])
            pen = penalty_for(c < 0, float(mon.kv[e]), opts.penalty)
            new.append(Pair(e, c, d, -1, S, cols, coef, k, lim, pen, it))
            C.append(cols)
            V.append(d * coef)
            R.append(lim - d * k)
            SL.append(lp.slack(group(e, c), pen))
            have[int(pair_key(e, c, d))] = new[-1]
        if new:
            idx = lp.add_flow_rows(C, V, np.array(R), SL)
            for p_, r in zip(new, idx):
                p_.row = int(r)
            pairs.extend(new)
        return new

    seeded = 0
    if seed:
        rows = [(int(e), int(c), 1 if d > 0 else -1) for e, c, d in seed
                if 0 <= e < mon.n and -1 <= c < ctgs.n and (c < 0 or active[c])]
        rows = list(dict.fromkeys(rows))
        seeded = len(add_rows(rows, 0))

    def allowance(x, base: bool) -> np.ndarray:
        """Per element: the violation its shared slack already pays for (element mode), else 0."""
        a = np.zeros(mon.n)
        if opts.slack == "element":
            for (e, is_base), col in lp.slacks.items():
                if is_base == base:
                    a[e] = x[col]
        return a

    def solve_lp():
        status, x, y, obj = lp.solve()
        if status.lower() != "optimal":
            raise OPFError(f"SCOPF {status}: no feasible dispatch (load vs available capacity in live islands; "
                           "network rows are soft, so the energy or reserve balance is infeasible)")
        full_pg[:] = 0.0
        full_pg[gens] = x[lp.p_cols]
        return status, x, y, obj, solver.solve(full_pg, pd).pf

    def scan(x, f) -> np.ndarray:
        """Every violation of a row not in the LP, base case and post-contingency, for the dispatch `x` (flows `f`):
        rows of (violation, element, ctg, direction, flow)."""
        have_keys = np.fromiter(have.keys(), np.int64, len(have))
        found = []  # arrays (violation, element, ctg, direction, flow) per block

        def collect(ids: np.ndarray, post: np.ndarray, lim: np.ndarray):
            v = np.abs(post)
            v -= lim[:, None]
            ee, jj = np.nonzero(v > tol)
            if not len(ee):
                return
            flow = post[ee, jj]
            d = np.where(flow > 0, 1, -1)
            c = ids[jj]
            new = ~np.isin(pair_key(ee, c, d), have_keys)
            if new.any():
                found.append(np.c_[v[ee, jj], ee, c, d, flow][new])

        collect(np.array([-1]), np.asarray(mon.W @ f)[:, None], mon.limit + allowance(x, True))
        lim_c = mon.limit_ctg + allowance(x, False)
        for ids, post in pf.scan(f, full_pg, pd, active):
            collect(ids, post, lim_c)
        return np.vstack(found) if found else np.zeros((0, 5))

    for it in range(1, opts.max_iterations + 1):
        t0 = time.perf_counter()
        status, x, y, obj, f = solve_lp()
        t1 = time.perf_counter()
        V = scan(x, f)
        n_viol = len(V)
        add = np.zeros((0, 5))
        if n_viol:
            # the worst `per_element` per element (base-case rows always), then the worst overall
            o = np.lexsort((V[:, 2], -V[:, 0], V[:, 1]))
            V = V[o]
            first = np.r_[0, np.flatnonzero(np.diff(V[:, 1])) + 1]
            rank = np.arange(len(V)) - np.repeat(first, np.diff(np.r_[first, len(V)]))
            keep = (rank < opts.per_element) | (V[:, 2] < 0)
            add = V[keep]
            add = add[np.lexsort((add[:, 2], add[:, 1], -add[:, 0]))][:opts.max_rows_per_iteration]
        max_viol = float(V[:, 0].max()) if n_viol else 0.0
        t2 = time.perf_counter()
        rec = {"iteration": it, "lp_ms": round((t1 - t0) * 1e3, 1), "scan_ms": round((t2 - t1) * 1e3, 1),
               "violations": n_viol, "max_violation_mw": round(max_viol, 4), "rows": len(pairs), "added": 0,
               "objective": round(obj + inp.const, 2)}
        if not n_viol:
            certified = True
            iters.append(rec)
            if progress:
                progress(rec)
            break
        # a cancel stops on the LP just solved: rows added now would have no duals in the result
        stop = cancel is not None and cancel()
        if not stop:
            new = add_rows([(int(e), int(c), int(d)) for _, e, c, d, _ in add], it, add[:, 4])
            rec["added"] = len(new)
            rec["rows"] = len(pairs)
            rec["row_ms"] = round((time.perf_counter() - t2) * 1e3, 1)
        iters.append(rec)
        if progress:
            progress(rec)
        if stop:
            status = "Cancelled"
            break
    else:
        # the iteration cap: solve the LP with the rows the last iteration added, and scan what it returns, so the
        # violation and the certificate reported are the returned dispatch's (the last scan was of the LP before)
        t0 = time.perf_counter()
        status, x, y, obj, f = solve_lp()
        t1 = time.perf_counter()
        V = scan(x, f)
        max_viol = float(V[:, 0].max()) if len(V) else 0.0
        certified = not len(V)
        iters.append({"iteration": it + 1, "lp_ms": round((t1 - t0) * 1e3, 1),
                      "scan_ms": round((time.perf_counter() - t1) * 1e3, 1), "violations": len(V),
                      "max_violation_mw": round(max_viol, 4), "rows": len(pairs), "added": 0,
                      "objective": round(obj + inp.const, 2), "final": True})
    if not reused:
        pf._cache = None  # the LODF matrix can be gigabytes; post_flows() recomputes what it needs
    t_loop = time.perf_counter()
    res = _assemble(case, topo, inp, lp, pairs, x, y, obj, full_pg, f, solver, opts)
    res.update(status=status if certified else (status if status == "Cancelled" else "Iteration limit"),
               certified=certified, mon=mon, ctgs=ctgs, iterations=iters, options=opts,
               inputs_hash=inputs_hash(case, topo, inp, opts, gencost, lp.engine),
               max_violation=0.0 if certified else max_viol,
               pd=pd, post=pf, engine=lp.engine,
               **offer_terms(quadratic_coeffs(gencost, case.ng)[0][inp.gens], np.asarray(gencost)[inp.gens]))
    finish = getattr(lp, "finish", None)
    if finish is not None:
        res.update(finish(res, x, y))
    t_end = time.perf_counter()
    res["counts"] = {"monitored": mon.n, "contingencies": ctgs.n, "active": int(active.sum()),
                     "single": len(ctgs.single), "multi": len(ctgs.multi), "islanding": nrad,
                     "skipped": dict(ctgs.skipped), "rows": len(pairs), "iterations": len(iters),
                     "pairs_checked": int(mon.n * (1 + active.sum())), "lc_cached": pf.cache_ok, "seeded": seeded,
                     "prepared_reused": prepared.runs > 1}
    res["timings"] = {"total_ms": (t_end - T0) * 1e3, "classify_ms": ms_classify, "model_ms": ms_model,
                      "lp_ms": sum(r["lp_ms"] for r in iters), "scan_ms": pf.stats["scan_ms"],
                      "lodf_ms": pf.stats["lc_ms"], "rows_ms": pf.stats["row_ms"], "assemble_ms": (t_end - t_loop) * 1e3}
    return ScopfResult(**res)


def _assemble(case, topo, inp: Inputs, lp: HighsLP, pairs: list[Pair], x, y, obj, pg, f, solver, opts) -> dict:
    nb = case.nb
    for p in pairs:
        p.mu = -float(y[p.row]) * p.direction
        if abs(p.mu) < 1e-7:
            p.mu = 0.0
        p.flow = float(p.coef @ x[p.cols] + p.k)
        p.violation = max(0.0, p.direction * p.flow - p.limit)
    lmp, lam_i, isl_of = lp.prices(y, pairs, inp)
    energy = np.full(nb, np.nan)
    for i, (_, mask, _) in enumerate(inp.islands):
        if opts.reference == "load":
            w = np.clip(inp.pd, 0, None) * mask
            ref_price = float(np.dot(w, np.nan_to_num(lmp)) / w.sum()) if w.sum() > 0 else float(lam_i[i])
        else:
            ref_price = float(lam_i[i])
        energy[mask] = ref_price
    sys_i = int(isl_of[topo.ref]) if isl_of[topo.ref] >= 0 else 0
    lam = float(energy[inp.islands[sys_i][1]][0]) if len(inp.islands) else float("nan")
    reserves = None
    cost = inp.const + float(inp.slope.ravel() @ x[lp.seg_cols])
    if inp.reserves is not None:
        r = inp.reserves
        awards = {}
        mcpc = {}
        bought = {}
        as_cost = 0.0
        for qi, q in enumerate(PRODUCTS):
            gi, cols = lp.as_cols[q]
            a = np.zeros(case.ng)
            a[inp.gens[gi]] = x[cols]
            awards[q] = a
            as_cost += float(r.offer[gi, qi] @ x[cols])
            mcpc[q] = float(y[lp.as_rows[q]]) if lp.as_rows[q] >= 0 else 0.0  # −1: a product nobody offers or buys
            bought[q] = float(x[lp.dem_cols[q]].sum()) if len(lp.dem_cols[q]) else 0.0
        cost += as_cost
        reserves = {"mcpc": mcpc, "awards": awards, "cleared": bought, "requirement": dict(r.requirement),
                    "demand": r.demand, "scale": r.scale, "cost": as_cost}
    return {"objective": obj + inp.const, "cost": cost, "pg": pg.copy(), "flow": f, "lmp": lmp, "energy": energy,
            "congestion": lmp - energy, "lam": lam, "lam_slack": float(lam_i[sys_i]) if len(lam_i) else float("nan"),
            "pairs": pairs, "reserves": reserves}


__all__ = ["ScopfOptions", "ScopfResult", "solve_scopf", "prepare", "Prepared", "result_payload", "result_notes",
           "monitoring_notes", "monitored_set", "contingency_set", "PostFlows", "Pair",
           "build_inputs", "HighsLP", "LP", "Inputs", "penalty_for"]
