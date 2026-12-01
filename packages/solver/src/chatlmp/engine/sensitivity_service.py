"""The sensitivity service: PTDF, multi-element LODF and OTDF rows of one topology, solved from the network.

Everything reuses the topology's one LU factor of the reduced Bbus (cached per topology, like the session):

- **PTDF rows** of monitored branches M: one transposed solve per row (Bf[l] B⁻¹), cached per branch, so a
  contingency that shares monitored or outaged branches with another costs nothing extra.
- **Multi-element LODF** for an outage set C (any number of branches, the Woodbury identity):
  Φ = P[:, f_C] − P[:, t_C] (flow per unit transfer across each outaged branch), then

      LODF_{M,C} = Φ_{M,C} (I − Φ_{C,C})⁻¹,     f'_M = f_M + LODF_{M,C} f_C

  with LODF = −1 on the outaged branches themselves. One |C|×|C| solve per contingency.
- **OTDF** (post-contingency PTDF) rows: P'_M = P_M + LODF_{M,C} P_C.

An outage set that islands buses makes I − Φ_{C,C} singular. Those contingencies (and only those) are solved by
re-factorizing the post-contingency topology, which drops the cut-off buses (their columns are 0) and is just as
exact; the result says so (`islanded`).

The reference is the case slack by default, or a distributed reference (weights over buses, e.g. load, as ERCOT
uses): P_w = P − (P w) 1ᵀ. The identities hold for any reference because the shift is the same linear map on both
sides. `tests/test_sensitivity_service.py` checks every factor against brute-force re-solves to 1e-9.
"""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass

import numpy as np

from ..model.case import Case
from .dcpf import DCSolver
from .network import Topology, topology

SINGULAR_TOL = 1e-6  # |det(I − Φ_CC)| (scaled) below this: the outage set islands buses

_SOLVERS: OrderedDict = OrderedDict()


def cached_solver(case: Case, topo: Topology) -> DCSolver:
    """One LU factor per (case, topology), kept for the last 16 topologies (exact: the factor is the same)."""
    key = (id(case), topo.key)
    s = _SOLVERS.get(key)
    if s is not None and s.case is case:
        _SOLVERS.move_to_end(key)
        return s
    s = DCSolver(case, topo)
    _SOLVERS[key] = s
    if len(_SOLVERS) > 16:
        _SOLVERS.popitem(last=False)
    return s


@dataclass
class Otdf:
    """Post-contingency shift factors of monitored branches for one outage set."""

    rows: np.ndarray  # (len(monitored), nb), flow (p.u. of the injection) per unit injected at each bus
    lodf: np.ndarray  # (len(monitored), len(outage))
    islanded: np.ndarray  # buses cut off by the outage (empty when the Woodbury identity applied)
    method: str  # "base" | "woodbury" | "refactor"


class SensitivityService:
    """Shift factors of one topology. `reference`: None (the case slack) or weights over buses (summing to 1 over
    live buses; normalised here), the distributed reference."""

    def __init__(self, case: Case, topo: Topology | None = None, solver: DCSolver | None = None,
                 reference: np.ndarray | None = None):
        self.case = case
        self.topo = topo if topo is not None else (solver.topo if solver is not None else topology(case))
        self.solver = solver if solver is not None else cached_solver(case, self.topo)
        self.w = None if reference is None else self._weights(reference, self.topo.live)
        self._rows: dict[int, np.ndarray] = {}
        self.stats = {"row_solves": 0, "woodbury": 0, "refactor": 0}

    @staticmethod
    def _weights(w: np.ndarray, live: np.ndarray) -> np.ndarray:
        w = np.where(live, np.clip(np.asarray(w, float), 0.0, None), 0.0)
        s = w.sum()
        if s <= 0:
            raise ValueError("the reference weights are zero on every live bus")
        return w / s

    # ---- PTDF ---------------------------------------------------------------------------------------------
    def _slack_rows(self, branches: np.ndarray) -> np.ndarray:
        """Slack-referenced PTDF rows (cached per branch); out-of-service branches have zero rows."""
        branches = np.asarray(branches, int)
        need = [int(k) for k in dict.fromkeys(branches.tolist()) if int(k) not in self._rows]
        if need:
            s = self.solver
            nr = s.nonref
            R = s.mat.Bf[need][:, nr].toarray().T  # (len(nr), k)
            Y = s.lu.solve(np.asfortranarray(R), trans="T")
            if Y.ndim == 1:
                Y = Y[:, None]
            for j, k in enumerate(need):
                row = np.zeros(self.case.nb)
                if self.topo.branch_on[k]:
                    row[nr] = Y[:, j]
                self._rows[k] = row
            self.stats["row_solves"] += len(need)
        return np.array([self._rows[int(k)] for k in branches]).reshape(len(branches), self.case.nb)

    def _referenced(self, P: np.ndarray, w: np.ndarray | None) -> np.ndarray:
        return P if w is None else P - (P @ w)[:, None]

    def ptdf(self, branches) -> np.ndarray:
        """PTDF rows (len(branches) × nb) at the service's reference."""
        return self._referenced(self._slack_rows(np.atleast_1d(branches)), self.w)

    # ---- LODF and OTDF ------------------------------------------------------------------------------------
    def phi(self, monitored, outage) -> np.ndarray:
        """Φ[m, c]: flow on m per unit transfer from c's from-bus to its to-bus (reference-free)."""
        P = self._slack_rows(np.atleast_1d(monitored))
        C = np.asarray(outage, int)
        return P[:, self.topo.f[C]] - P[:, self.topo.t[C]]

    def lodf(self, monitored, outage) -> tuple[np.ndarray, bool]:
        """Multi-element LODF (len(monitored) × len(outage)) and whether the outage set islands buses (then the
        matrix is not defined and is returned as NaN)."""
        M = np.atleast_1d(np.asarray(monitored, int))
        C = self._live(outage)
        if len(C) == 0:
            return np.zeros((len(M), 0)), False
        A = np.eye(len(C)) - self.phi(C, C)
        if self._singular(A):
            return np.full((len(M), len(C)), np.nan), True
        L = np.linalg.solve(A.T, self.phi(M, C).T).T
        hit = M[:, None] == C[None, :]
        L[hit.any(1)] = -hit[hit.any(1)].astype(float)
        return L, False

    def otdf(self, monitored, outage=()) -> Otdf:
        """Post-contingency PTDF rows of `monitored` with every branch in `outage` open."""
        M = np.atleast_1d(np.asarray(monitored, int))
        C = self._live(outage)
        if len(C) == 0:
            return Otdf(self.ptdf(M), np.zeros((len(M), 0)), np.array([], int), "base")
        L, islands = self.lodf(M, C)
        if not islands:
            self.stats["woodbury"] += 1
            P = self._slack_rows(M) + L @ self._slack_rows(C)
            P[np.isin(M, C)] = 0.0
            return Otdf(self._referenced(P, self.w), L, np.array([], int), "woodbury")
        return self._refactor(M, C)

    def _refactor(self, M: np.ndarray, C: np.ndarray) -> Otdf:
        """Exact fallback for an islanding outage set: the post-contingency topology's own factor."""
        self.stats["refactor"] += 1
        on = self.topo.branch_on.copy()
        on[C] = False
        t2 = topology(self.case, on, self.topo.gen_on)
        s2 = cached_solver(self.case, t2)
        sub = SensitivityService(self.case, t2, s2)
        P = sub._slack_rows(M)
        if self.w is not None:
            w2 = np.where(t2.live, self.w, 0.0)
            P = self._referenced(P, w2 / w2.sum() if w2.sum() > 0 else None)
        islanded = np.flatnonzero(self.topo.live & ~t2.live)
        return Otdf(P, np.full((len(M), len(C)), np.nan), islanded, "refactor")

    def post_flows(self, base_flow: np.ndarray, monitored, outage) -> np.ndarray:
        """Post-contingency flows on `monitored` from pre-contingency flows (same units), via the LODF."""
        M = np.atleast_1d(np.asarray(monitored, int))
        C = self._live(outage)
        if len(C) == 0:
            return base_flow[M].copy()
        L, islands = self.lodf(M, C)
        if islands:
            raise ValueError("the outage set islands buses: re-solve the post-contingency topology instead")
        out = base_flow[M] + L @ base_flow[C]
        out[np.isin(M, C)] = 0.0
        return out

    def _live(self, outage) -> np.ndarray:
        C = np.unique(np.asarray(outage, int)) if len(outage) else np.array([], int)
        return C[self.topo.branch_on[C]] if len(C) else C

    @staticmethod
    def _singular(A: np.ndarray) -> bool:
        if A.size == 0:
            return False
        s = np.linalg.svd(A, compute_uv=False)
        return bool(s[-1] < SINGULAR_TOL)


__all__ = ["SensitivityService", "Otdf", "cached_solver"]
