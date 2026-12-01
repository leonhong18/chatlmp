"""DC power flow with a cached sparse LU factorization (one per switching state)."""
from __future__ import annotations

import time
from dataclasses import dataclass, field

import numpy as np
import scipy.sparse.linalg as spla

from ..model.case import GS, PD, PG, RATE_A, VA, Case
from .network import DCMatrices, Topology, make_bdc


@dataclass
class DCResult:
    theta: np.ndarray  # rad
    pf: np.ndarray  # MW, from-end flow per branch (0 when out)
    pg: np.ndarray  # MW per generator after the references absorb the imbalance
    pbus: np.ndarray  # MW net injection per bus
    loading: np.ndarray  # % of RATE_A (nan if unrated)
    timings: dict = field(default_factory=dict)
    engine: str = "kernel"  # "kernel" | "pypsa" (pypsa_model/solve.py)

    @property
    def max_loading(self) -> float:
        v = self.loading[np.isfinite(self.loading)]
        return float(v.max()) if len(v) else 0.0


class DCSolver:
    """Factorizes the reduced Bbus once; each solve is two triangular sweeps."""

    def __init__(self, case: Case, topo: Topology):
        t0 = time.perf_counter()
        self.case, self.topo = case, topo
        self.mat: DCMatrices = make_bdc(case, topo)
        is_ref = np.zeros(case.nb, dtype=bool)
        is_ref[topo.refs] = True
        self.nonref = np.flatnonzero(topo.live & ~is_ref)
        self.ref = topo.refs
        B = self.mat.Bbus
        self.Brr = B[self.nonref][:, self.nonref].tocsc()
        self.Brref = B[self.nonref][:, self.ref].tocsc()
        self.lu = spla.splu(self.Brr, permc_spec="MMD_AT_PLUS_A")
        self.factor_ms = (time.perf_counter() - t0) * 1e3
        self.va_ref = np.deg2rad(case.bus[self.ref, VA])

    def angles(self, pbus_pu: np.ndarray) -> np.ndarray:
        """Bus angles (rad) for a net injection vector in p.u. (before Pbusinj/Gs corrections)."""
        rhs = pbus_pu[self.nonref] - self.mat.Pbusinj[self.nonref] - self.case.bus[self.nonref, GS] / self.case.base_mva
        rhs = rhs - self.Brref @ self.va_ref
        theta = np.zeros(self.case.nb)
        theta[self.ref] = self.va_ref
        theta[self.nonref] = self.lu.solve(rhs)
        return theta

    def solve_vector(self, x: np.ndarray) -> np.ndarray:
        """Solve Brr y = x[nonref] (no corrections); returns full-length y with zeros at refs/dead buses."""
        y = np.zeros(self.case.nb)
        y[self.nonref] = self.lu.solve(x[self.nonref])
        return y

    def solve(self, pg: np.ndarray, pd: np.ndarray | None = None) -> DCResult:
        t0 = time.perf_counter()
        case, topo = self.case, self.topo
        base = case.base_mva
        pd = case.bus[:, PD] if pd is None else pd
        on = topo.gen_on & topo.live[topo.gen_bus]  # generators in dead islands trip
        pg_bus = np.bincount(topo.gen_bus[on], weights=pg[on], minlength=case.nb)
        pbus = (pg_bus - pd) / base
        theta = self.angles(pbus)
        pf = (self.mat.Bf @ theta + self.mat.Pfinj) * base
        pf[~topo.branch_on] = 0.0
        # Reference buses absorb their island's imbalance.
        pcalc = (self.mat.Bbus @ theta + self.mat.Pbusinj) * base + case.bus[:, GS]
        pg_out = np.where(on & topo.live[topo.gen_bus], pg, 0.0).astype(float)
        for r in self.ref:
            gens = np.flatnonzero(on & (topo.gen_bus == r))
            if len(gens):
                delta = pcalc[r] + pd[r] - pg_bus[r]
                pg_out[gens[0]] += delta
        pbus_mw = pcalc.copy()
        pbus_mw[~topo.live] = 0.0
        rate = case.branch[:, RATE_A]
        with np.errstate(divide="ignore", invalid="ignore"):
            loading = np.where(rate > 0, np.abs(pf) / rate * 100.0, np.nan)
        dt = (time.perf_counter() - t0) * 1e3
        return DCResult(theta, pf, pg_out, pbus_mw, loading, {"factor_ms": self.factor_ms, "solve_ms": dt})


def dc_power_flow(case: Case, topo: Topology, pg: np.ndarray | None = None, pd: np.ndarray | None = None) -> DCResult:
    pg = case.gen[:, PG] if pg is None else pg
    return DCSolver(case, topo).solve(pg, pd)
