"""Network matrices (MATPOWER conventions): Ybus/Yf/Yt for AC, Bbus/Bf for DC, islands and injections.

Everything works on the "working" state of a case: `branch_on` (bool per branch) and `gen_on` override
the case's status columns so a session can toggle equipment without copying arrays.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import scipy.sparse as sp
from scipy.sparse.csgraph import connected_components

from ..model.case import (
    BR_B,
    BR_R,
    BR_STATUS,
    BR_X,
    BS,
    BUS_TYPE,
    GEN_STATUS,
    GS,
    PD,
    PMAX,
    QD,
    REF,
    SHIFT,
    TAP,
    Case,
)


@dataclass
class Topology:
    """Index arrays for one switching state."""

    nb: int
    f: np.ndarray
    t: np.ndarray
    branch_on: np.ndarray  # bool per branch
    gen_on: np.ndarray  # bool per generator
    gen_bus: np.ndarray
    island: np.ndarray  # island label per bus
    live: np.ndarray  # bool per bus: in an island that has generation
    refs: np.ndarray  # one reference bus per live island
    ref: int  # the system reference (island of the case slack)

    @property
    def key(self) -> int:
        return hash((self.branch_on.tobytes(), self.gen_on.tobytes()))


def topology(case: Case, branch_on: np.ndarray | None = None, gen_on: np.ndarray | None = None) -> Topology:
    if branch_on is None:
        branch_on = case.branch[:, BR_STATUS] > 0
    if gen_on is None:
        gen_on = case.gen[:, GEN_STATUS] > 0
    f, t, gb = case.f, case.t, case.gen_bus
    nb = case.nb
    on = np.flatnonzero(branch_on)
    adj = sp.coo_matrix((np.ones(len(on)), (f[on], t[on])), shape=(nb, nb))
    _, labels = connected_components(adj, directed=False)
    # An island is live if it has in-service generation and load to serve; a generator cut off on its
    # own (an opened step-up transformer) trips with its island. A live island's reference is the case
    # slack if the slack is in it, otherwise its largest generator's bus.
    case_ref = case.ref_bus
    refs = []
    live = np.zeros(nb, dtype=bool)
    has_load = bus_has_load(case)
    for lab in np.unique(labels):
        buses = labels == lab
        r = part_ref(case, buses, gen_on, has_load, case_ref)
        if r < 0:
            continue
        live |= buses
        refs.append(r)
    # The system reference is the reference of the case slack's island (the largest island if the slack
    # has gone dead), so slack-referenced quantities (PTDF, λ) stay anchored to the main network.
    refs_arr = np.array(sorted(set(refs), key=lambda r: (labels[r] != labels[case_ref], -np.sum(labels == labels[r]), r)), dtype=int)
    ref = int(refs_arr[0]) if len(refs_arr) else case_ref
    return Topology(nb, f, t, branch_on.astype(bool), gen_on.astype(bool), gb, labels, live, refs_arr, ref)


def bus_has_load(case: Case) -> np.ndarray:
    """Buses with load to serve (the half of `topology()`'s liveness rule that is not generation)."""
    return (np.abs(case.bus[:, PD]) + np.abs(case.bus[:, QD])) > 0


def part_ref(case: Case, buses: np.ndarray, gen_on: np.ndarray, has_load: np.ndarray | None = None,
             case_ref: int | None = None) -> int:
    """`topology()`'s rule for one connected part (bool mask): −1 if it is dead (no in-service generation or no
    load), else its reference: the case slack if the slack is in it with a unit on, otherwise its largest unit's bus."""
    has_load = bus_has_load(case) if has_load is None else has_load
    gb = case.gen_bus
    if not np.any(gen_on & buses[gb]) or not has_load[buses].any():
        return -1
    case_ref = case.ref_bus if case_ref is None else case_ref
    if buses[case_ref] and np.any(gen_on & (gb == case_ref)):
        return case_ref
    return pick_ref(case, buses, gen_on)


def pick_ref(case: Case, buses: np.ndarray, gen_on: np.ndarray) -> int:
    """Reference for a set of buses (bool mask): the bus of its largest in-service generator."""
    gb = case.gen_bus
    gens = np.flatnonzero(gen_on & buses[gb])
    return int(gb[gens[np.argmax(case.gen[gens, PMAX])]])


def branch_admittances(case: Case, topo: Topology):
    """Per-branch two-port admittances (Ytt, Yff, Yft, Ytf) with taps and phase shifts."""
    br = case.branch
    stat = topo.branch_on.astype(float)
    ys = stat / (br[:, BR_R] + 1j * br[:, BR_X])
    bc = stat * br[:, BR_B]
    tap = np.where(br[:, TAP] == 0, 1.0, br[:, TAP]) * np.exp(1j * np.pi / 180 * br[:, SHIFT])
    ytt = ys + 1j * bc / 2
    yff = ytt / (tap * np.conj(tap))
    yft = -ys / np.conj(tap)
    ytf = -ys / tap
    return yff, yft, ytf, ytt


def make_ybus(case: Case, topo: Topology):
    nb, nl = case.nb, case.nl
    yff, yft, ytf, ytt = branch_admittances(case, topo)
    ysh = (case.bus[:, GS] + 1j * case.bus[:, BS]) / case.base_mva
    f, t = topo.f, topo.t
    i = np.arange(nl)
    Cf = sp.csr_matrix((np.ones(nl), (i, f)), shape=(nl, nb))
    Ct = sp.csr_matrix((np.ones(nl), (i, t)), shape=(nl, nb))
    Yf = sp.csr_matrix((np.r_[yff, yft], (np.r_[i, i], np.r_[f, t])), shape=(nl, nb))
    Yt = sp.csr_matrix((np.r_[ytf, ytt], (np.r_[i, i], np.r_[f, t])), shape=(nl, nb))
    Ybus = (Cf.T @ Yf + Ct.T @ Yt + sp.diags(ysh)).tocsr()
    return Ybus, Yf, Yt


@dataclass
class DCMatrices:
    Bbus: sp.csr_matrix
    Bf: sp.csr_matrix
    Pbusinj: np.ndarray  # p.u.
    Pfinj: np.ndarray  # p.u.
    b: np.ndarray  # series susceptance per branch (0 when out)
    A: sp.csr_matrix  # branch-bus incidence (+1 from, -1 to), all branches


def make_bdc(case: Case, topo: Topology) -> DCMatrices:
    """DC matrices: Pf = Bf θ + Pfinj and Pbus = Bbus θ + Pbusinj (MATPOWER makeBdc)."""
    nb, nl = case.nb, case.nl
    br = case.branch
    tap = np.where(br[:, TAP] == 0, 1.0, br[:, TAP])
    x = br[:, BR_X].copy()
    x[np.abs(x) < 1e-9] = 1e-9  # guard zero-impedance ties
    b = topo.branch_on / x / tap
    i = np.arange(nl)
    A = sp.csr_matrix((np.r_[np.ones(nl), -np.ones(nl)], (np.r_[i, i], np.r_[topo.f, topo.t])), shape=(nl, nb))
    Bf = sp.diags(b) @ A
    Bbus = (A.T @ Bf).tocsr()
    Pfinj = b * (-br[:, SHIFT] * np.pi / 180)
    Pbusinj = A.T @ Pfinj
    return DCMatrices(Bbus.tocsr(), Bf.tocsr(), Pbusinj, Pfinj, b, A)


def bus_injections(case: Case, topo: Topology, pg: np.ndarray, pd: np.ndarray | None = None,
                   qg: np.ndarray | None = None, qd: np.ndarray | None = None) -> np.ndarray:
    """Complex bus injection in p.u. (generation minus load), only from in-service generators."""
    nb = case.nb
    pd = case.bus[:, PD] if pd is None else pd
    qd = case.bus[:, QD] if qd is None else qd
    on = topo.gen_on
    P = np.bincount(topo.gen_bus[on], weights=pg[on], minlength=nb) - pd
    Q = -qd.astype(float).copy()
    if qg is not None:
        Q += np.bincount(topo.gen_bus[on], weights=qg[on], minlength=nb)
    return (P + 1j * Q) / case.base_mva


def bus_types(case: Case, topo: Topology) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(ref, pv, pq) index arrays for the live part of the network.

    As in MATPOWER, a bus is PV if it is declared PV (or is a declared slack that is not the chosen
    reference) and has an in-service generator; generators on declared-PQ buses are fixed P/Q
    injections. Each live island has one reference. Buses in dead islands are excluded.
    """
    nb = case.nb
    has_gen = np.zeros(nb, dtype=bool)
    has_gen[topo.gen_bus[topo.gen_on]] = True
    is_ref = np.zeros(nb, dtype=bool)
    is_ref[topo.refs] = True
    declared = case.bus[:, BUS_TYPE]
    regulating = (declared == 2) | (declared == REF)
    usable = topo.live & ~is_ref & (declared != 4)
    pv = np.flatnonzero(usable & has_gen & regulating)
    pq = np.flatnonzero(usable & ~(has_gen & regulating))
    return topo.refs.copy(), pv, pq


__all__ = ["Topology", "topology", "part_ref", "pick_ref", "make_ybus", "make_bdc", "bus_injections", "bus_types", "DCMatrices", "REF"]
