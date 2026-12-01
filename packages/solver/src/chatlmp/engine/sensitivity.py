"""Linear sensitivities on the DC model: PTDF (bus, area, zone or custom groups) and LODF.

All factors reuse the DCSolver's LU factorization, so a single transfer PTDF or one LODF column costs
one pair of triangular solves; the full matrices are built on demand and cached by the session.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from ..model.case import BUS_AREA, PD, PMAX, ZONE, Case
from .dcpf import DCSolver


@dataclass
class Group:
    """A weighted set of buses: an injection of 1 MW at the group is split by `weights` (sum 1)."""

    kind: str
    id: str
    label: str
    buses: np.ndarray
    weights: np.ndarray


def make_group(case: Case, gen_on: np.ndarray, kind: str, ident, basis: str = "gen") -> Group:
    """kind: "bus" (external bus number), "area", "zone" (number), "buses" (list of bus numbers) or "system"
    (the whole case; the id is ignored).

    Areas, zones and the system distribute the injection over in-service generators by capacity (basis="gen",
    PowerWorld's participation-factor default) or over loads by MW (basis="load"). The system's units exclude DC
    ties (fixed schedules), so it is the fleet that balances a new site.
    """
    if kind == "bus":
        if isinstance(ident, (list, tuple, np.ndarray)):
            raise ValueError(f"a bus endpoint is one bus number, not {list(ident)}: give several as kind buses")
        i = case.bus_index(ident)
        return Group(kind, str(ident), case.bus_names[i], np.array([i]), np.array([1.0]))
    if kind == "buses":
        ids = list(ident) if isinstance(ident, (list, tuple, np.ndarray)) else [ident]
        if not ids:
            raise ValueError("a buses endpoint needs at least one bus number")
        idx = np.array([case.bus_index(b) for b in ids], dtype=int)
        return Group(kind, ",".join(map(str, ids)), f"{len(idx)} buses", idx, np.full(len(idx), 1.0 / len(idx)))
    if kind == "system":
        in_group = np.ones(case.nb, bool)
        label = "System"
    else:
        col = BUS_AREA if kind == "area" else ZONE
        names = case.area_names if kind == "area" else case.zone_names
        try:
            in_group = case.bus[:, col] == int(ident)
        except (TypeError, ValueError):
            raise ValueError(f"{kind} {ident!r} is not a {kind} number") from None
        label = names.get(int(ident), f"{kind} {ident}")
    if basis == "load":
        w = np.where(in_group, np.clip(case.bus[:, PD], 0, None), 0.0)
    else:
        gb = case.gen_bus
        sel = gen_on & in_group[gb]
        if kind == "system":  # the balancing fleet: DC ties are fixed schedules, not units that respond
            sel &= np.array([f != "dctie" for f in case.gen_fuel], bool) if len(case.gen_fuel) == case.ng else True
        w = np.bincount(gb[sel], weights=case.gen[sel, PMAX], minlength=case.nb)
    if w.sum() <= 0:
        raise ValueError(f"{kind} {ident} has no {'load' if basis == 'load' else 'generation'} to carry a transfer")
    buses = np.flatnonzero(w > 0)
    return Group(kind, str(ident), label, buses, w[buses] / w.sum())


def check_transfer(case: Case, topo, source: Group, sink: Group) -> None:
    """Refuse a transfer that is not one (ValueError): the same buses at both ends with the same weights (every
    factor 0), an end with no bus in an energized island (a single bus, or a bus set with any dead bus: nothing
    reaches it), or ends with no island in common (no path carries the transfer)."""
    if np.array_equal(np.sort(source.buses), np.sort(sink.buses)):
        a, b = (dict(zip(g.buses.tolist(), g.weights.tolist())) for g in (source, sink))
        if all(abs(a[k] - b[k]) <= 1e-12 for k in a):
            raise ValueError(f"source and sink are the same buses ({source.label}): the transfer is zero")
    for side, g in (("source", source), ("sink", sink)):
        live = topo.live[g.buses]
        if not live.any() or (g.kind in ("bus", "buses") and not live.all()):
            if g.kind in ("bus", "buses"):
                dead = int(g.buses[~live][0])
                what = f"bus {int(case.bus[dead, 0])} ({case.bus_names[dead].strip()})"
            else:
                what = f"{g.kind} {g.id} ({g.label})"
            raise ValueError(f"the {side} {what} is in a dead island: no transfer reaches it")
    isl = [set(topo.island[g.buses[topo.live[g.buses]]].tolist()) for g in (source, sink)]
    if not isl[0] & isl[1]:
        raise ValueError(f"{source.label} and {sink.label} are in different islands: no transfer between them")


def transfer_ptdf(solver: DCSolver, source: Group, sink: Group) -> np.ndarray:
    """Fraction of a source→sink transfer carried by each branch (positive = from→to direction)."""
    x = np.zeros(solver.case.nb)
    np.add.at(x, source.buses, source.weights)
    np.add.at(x, sink.buses, -sink.weights)
    theta = solver.solve_vector(x)
    out = solver.mat.Bf @ theta
    out[~solver.topo.branch_on] = 0.0
    return out


def bus_ptdf(solver: DCSolver, branch: int) -> np.ndarray:
    """Shift factors of one branch w.r.t. every bus (injection at bus, withdrawal at the reference).

    Uses the transposed system: one solve with the branch's Bf row as right-hand side.
    """
    row = solver.mat.Bf[branch].toarray().ravel()
    y = np.zeros(solver.case.nb)
    y[solver.nonref] = solver.lu.solve(row[solver.nonref], trans="T")
    return y


def ptdf_matrix(solver: DCSolver) -> np.ndarray:
    """Full PTDF (branches × buses), slack-referenced; reference and dead-island columns are 0."""
    nb = solver.case.nb
    nr = solver.nonref
    X = np.zeros((nb, len(nr)))
    X[nr] = solver.lu.solve(np.eye(len(nr)))
    P = np.zeros((solver.case.nl, nb))
    P[:, nr] = solver.mat.Bf @ X
    P[~solver.topo.branch_on] = 0.0
    return P


_THREADS = None


def lu_solve_columns(lu, rhs: np.ndarray) -> np.ndarray:
    """Solve for many right-hand sides; wide blocks are split across threads (SuperLU releases the GIL,
    so this is ~8× faster on 15k-branch N-1 screens). Same triangular solves, same answers."""
    global _THREADS
    k = rhs.shape[1] if rhs.ndim == 2 else 1
    if k < 128:
        return lu.solve(np.asfortranarray(rhs))
    if _THREADS is None:
        import os
        from concurrent.futures import ThreadPoolExecutor

        _THREADS = ThreadPoolExecutor(max(1, min(8, (os.cpu_count() or 2) - 1)), thread_name_prefix="lu")
    step = max(32, -(-k // _THREADS._max_workers))
    parts = list(_THREADS.map(lambda j: lu.solve(np.asfortranarray(rhs[:, j:j + step])), range(0, k, step)))
    return np.hstack(parts)


def branch_ptdf_matrix(solver: DCSolver, branches: np.ndarray | None = None) -> np.ndarray:
    """Φ[l, k]: flow on l per 1 p.u. transfer from k's from-bus to its to-bus (columns for `branches`)."""
    case = solver.case
    ks = np.arange(case.nl) if branches is None else np.asarray(branches)
    nr = solver.nonref
    rhs = np.zeros((case.nb, len(ks)))
    rhs[solver.topo.f[ks], np.arange(len(ks))] += 1.0
    rhs[solver.topo.t[ks], np.arange(len(ks))] -= 1.0
    Y = np.zeros((case.nb, len(ks)))
    Y[nr] = lu_solve_columns(solver.lu, rhs[nr])
    Phi = solver.mat.Bf @ Y
    Phi[~solver.topo.branch_on] = 0.0
    return Phi


RADIAL_TOL = 1e-6


def lodf_columns(solver: DCSolver, branches: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """LODF columns for the given outaged branches and a mask of islanding (radial) outages.

    LODF[l, k] = Φ[l, k] / (1 − Φ[k, k]); LODF[k, k] = −1. Columns of islanding outages are left as
    Φ (they are handled separately by the contingency engine).
    """
    ks = np.asarray(branches)
    Phi = branch_ptdf_matrix(solver, ks)
    diag = Phi[ks, np.arange(len(ks))]
    denom = 1.0 - diag
    radial = np.abs(denom) < RADIAL_TOL
    L = Phi / np.where(radial, 1.0, denom)
    L[ks, np.arange(len(ks))] = -1.0
    return L, radial


def lodf(solver: DCSolver, branch: int) -> tuple[np.ndarray, bool]:
    L, radial = lodf_columns(solver, np.array([branch]))
    return L[:, 0], bool(radial[0])


__all__ = ["Group", "make_group", "transfer_ptdf", "bus_ptdf", "ptdf_matrix", "branch_ptdf_matrix", "lodf", "lodf_columns"]
