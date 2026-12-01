"""Per-market slices of a core network, with reduced rings.

Routine work runs on a market's slice, not the whole interconnection. A slice keeps the market's own areas in full,
keeps the ring areas it names at or above a chosen voltage, and eliminates everything else by a DC network reduction
computed from the full core:

    S = B_RE B_EE⁻¹ B_ER        (Schur complement of the eliminated buses E onto the retained buses R)

so loop flow through the eliminated system survives as equivalent branches between the retained buses at the frontier.
Each eliminated bus's injection moves onto the frontier with the same reduction (`equivalent_injections`), so a DC
solve of the slice reproduces the core's flows on every retained branch (`check`), to the extent the small equivalent
branches kept. Areas named in `SliceSpec.inject` are cut off at their ties, with the core's flow fixed there as an
injection (MISO's market treatment of Manitoba).

The reduction is linear and exact for the retained buses' response to injections at retained buses when no equivalent
branch is dropped; dropping weak ones is the only approximation and it is measured (`SliceReport.flow_error_mw`, the
PTDF error). It carries no AC information: a slice for AC work needs its external system built differently.
"""
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

import numpy as np
import scipy.sparse as sp
import scipy.sparse.linalg as spla
from scipy.sparse.csgraph import connected_components

from chatlmp.engine.dcpf import dc_power_flow
from chatlmp.engine.network import make_bdc, topology
from chatlmp.model.case import ANGMAX, ANGMIN, BASE_KV, BR_B, BR_R, BR_STATUS, BR_X, BUS_AREA, BUS_I, BUS_TYPE, F_BUS, GEN_BUS, GEN_STATUS, PD, PG, PMAX, QD, RATE_A, RATE_B, RATE_C, REF, T_BUS, TAP, Case

UNASSIGNED = "UNASSIGNED"
# The core's name for a bus on a line that is not a station (`chatlmp.osm_region`: "Junction <n> <kV>")
_JUNCTION = re.compile(r"^Junction \d+ ")


@dataclass(frozen=True)
class SliceSpec:
    """A market's slice. `detail`: the areas kept in full. `ring`: area → the kV at or above which it stays physical
    (0: all of it); other buses of ring areas are eliminated, like everything else outside the slice. `inject`: areas cut
    off at their ties, with the core's tie flows as fixed injections."""

    name: str
    detail: tuple[str, ...]
    ring: Mapping[str, float] = field(default_factory=dict)
    inject: tuple[str, ...] = ()
    note: str = ""


# The slices, per market. Ring voltages are the "reduced" and "coarser" levels: a ring area keeps its bulk system
# physically at this level, so ties and loop paths stay real, and the rest of the ring is eliminated.
RING_230 = 230.0
RING_345 = 345.0
RING_EAST_DEFAULT = {"AECI": RING_230, "DUK": RING_230, "CPLE": RING_230, "CPLW": RING_230, "SCEG": RING_230, "SC": RING_230, "TVA": RING_230,
                     "LGEE": RING_230, "SOCO": RING_230, "AEC": RING_230, "SIKE": RING_230, "SPA": RING_230, "ISONE": RING_230, "FRCC": RING_345,
                     "MHEB": RING_230, "SPC": RING_230, "NBSO": RING_345, "NSPI": RING_345}

SPECS: tuple[SliceSpec, ...] = (
    SliceSpec("pjm", ("PJM",), {**RING_EAST_DEFAULT, "MISO": RING_230, "NYISO": RING_230, "IESO": RING_345, "SPP": RING_345},
              note="PJM with MISO, NYISO, TVA, LG&E/KU and the Carolinas as a physical 230 kV ring; the rest reduced"),
    SliceSpec("miso", ("MISO",), {**RING_EAST_DEFAULT, "PJM": RING_345, "SPP": RING_345, "NYISO": RING_345, "IESO": RING_345, "MHEB": 0.0},
              inject=("MHEB",), note="MISO with the rest of the interconnection at 345 kV and up; Manitoba cut at its ties as fixed injections"),
    SliceSpec("spp", ("SPP",), {**RING_EAST_DEFAULT, "MISO": RING_230, "AECI": 0.0, "SPA": 0.0, "SIKE": 0.0, "PJM": RING_345, "NYISO": RING_345, "IESO": RING_345},
              note="SPP East with AECI, SPA and Sikeston physical in full, MISO at 230 kV and up; DC ties are fixed injections the market adds"),
    SliceSpec("nyiso", ("NYISO",), {**RING_EAST_DEFAULT, "PJM": RING_230, "ISONE": RING_230, "IESO": RING_230, "MISO": RING_345, "SPP": RING_345},
              note="NYISO with PJM, ISO-NE and IESO at 230 kV and up. Phase shifters are not modelled as controls here (DC, zero shift): "
                   "Ramapo's and those on the PJM-New York lines into New York City"),
    SliceSpec("ieso", ("IESO",), {"MISO": RING_230, "NYISO": RING_230, "PJM": RING_345, "SPP": RING_345, "ISONE": RING_345, "TVA": RING_345,
                                  "MHEB": RING_230, "SPC": RING_345, "LGEE": RING_345, "SOCO": RING_345, "DUK": RING_345, "CPLE": RING_345},
              note="Ontario with the Michigan and New York ties at 230 kV and up; the Michigan-Ontario phase shifters and the New York ties' PARs are not controls here (DC, zero shift)"),
)

SPEC_BY_NAME = {s.name: s for s in SPECS}
MARKETS = ("pjm", "miso", "spp", "nyiso", "ieso")  # the slices that are one market's case: every slice the East build makes
AC_SUFFIX = "-ac"


def ac_spec(spec: SliceSpec, area_names) -> SliceSpec:
    """The physical-branches variant of a market's slice, `<name>-ac`: its detail areas in full and every other area
    (the ring included) cut at its ties, the core's flows fixed there as injections. Nothing is eliminated, so no
    equivalent branch is made: every branch is a physical one with the typical R, X and B of its class, so an AC solve
    can be run on it; at the placeholder injections it does not converge yet. What it gives up is the ring: loop flow
    through the neighbours is frozen at the core's base case."""
    return SliceSpec(spec.name + AC_SUFFIX, tuple(spec.detail), {},
                     inject=tuple(sorted({str(a) for a in area_names} - set(spec.detail))),
                     note=f"{', '.join(spec.detail)} in full with physical branches only; every other area cut at its ties "
                          "as fixed injections (the core's flows); the buses joining its separate parts kept physically; "
                          "AC does not converge on it yet at the placeholder injections")


def connectors(core: Case, areas: np.ndarray, detail) -> np.ndarray:
    """The buses outside `detail` that join a market's separate parts into one network: for each part of the market's
    own buses (connected through its own in-service branches) other than the largest, the buses on a shortest path (in
    hops, over every in-service branch of the core) from it to the largest. Area labels follow substations and evidence,
    not the network, so a market's buses can form pockets that reach the rest of it only through a neighbour's yard;
    cut at its ties, each such pocket would be an island of its own. Sorted bus indices; empty when the market is one
    part already."""
    from scipy.sparse.csgraph import dijkstra

    nb = core.nb
    mine = np.isin(areas, list(detail))
    if not mine.any():
        return np.zeros(0, int)
    on = core.branch[:, BR_STATUS] > 0
    f, t = core.f[on], core.t[on]
    inner = mine[f] & mine[t]
    _, part = connected_components(sp.coo_matrix((np.ones(int(inner.sum())), (f[inner], t[inner])), shape=(nb, nb)), directed=False)
    sizes = np.bincount(part[mine], minlength=part.max() + 1)
    main = int(np.argmax(sizes))
    if (sizes > 0).sum() <= 1:
        return np.zeros(0, int)
    # one search from all of the largest part at once: a source node joined to each of its buses
    src = nb
    seeds = np.flatnonzero(mine & (part == main))
    rows = np.r_[f, t, np.full(len(seeds), src)]
    cols = np.r_[t, f, seeds]
    graph = sp.csr_matrix((np.ones(len(rows)), (rows, cols)), shape=(nb + 1, nb + 1))
    dist, pred = dijkstra(graph, directed=False, indices=src, unweighted=True, return_predecessors=True)
    keep: set[int] = set()
    for p in np.unique(part[mine]):
        if p == main:
            continue
        buses = np.flatnonzero(mine & (part == p))
        b = int(buses[np.argmin(dist[buses])])
        if not np.isfinite(dist[b]):
            continue  # not connected to the largest part at all (the core is one island, so this does not happen)
        while b != src and not (mine[b] and part[b] == main):
            if not mine[b]:
                keep.add(b)
            b = int(pred[b])
    return np.array(sorted(keep), dtype=int)


def ac_areas(core: Case, areas: np.ndarray, detail) -> tuple[np.ndarray, np.ndarray]:
    """`areas` with `connectors` relabelled into the market (the first of `detail`), for `ac_spec`'s slice to keep them
    physically, and the connector indices. Only this copy changes: the slice's own buses keep their true areas."""
    joins = connectors(core, areas, detail)
    out = np.array(areas, dtype=object, copy=True)
    if len(joins):
        out[joins] = sorted(detail)[0]
    return out, joins


BOUNDARY_RULE = ("each listed bus's load (PD) is its own load from the core plus `mw`, which stands for the system outside "
                 "the slice (Ward-equivalent injections of the reduced buses and the fixed flows of cut ties): to put new "
                 "load on the case, set PD to that load and add `mw` back, or the outside system is erased")


def boundary_meta(slice_pd, core_pd) -> dict:
    """The part of each slice bus's load that stands for the outside system (slice PD minus the core's PD at the same
    bus), as `{"rule", "bus" (slice bus numbers, 1-based), "mw"}` for `case.meta["boundary"]`: a verifier or market
    package that replaces the load keeps it (`BOUNDARY_RULE`)."""
    d = np.asarray(slice_pd, float) - np.asarray(core_pd, float)
    nz = np.flatnonzero(np.abs(d) > 1e-6)
    return {"rule": BOUNDARY_RULE, "bus": [int(i) + 1 for i in nz], "mw": [float(x) for x in d[nz]],
            "total_mw": float(d[nz].sum())}


def connector_buses(retained: np.ndarray, joins: np.ndarray) -> list[int]:
    """The slice bus numbers (1-based) of an AC case's connector buses (`ac_areas`), from the sorted core indices the
    slice retained (`extras["R"]`): other areas' buses kept, with their own load, only to join the market's pockets."""
    pos = np.searchsorted(np.asarray(retained), np.asarray(joins, dtype=int))
    return sorted(int(p) + 1 for p, j in zip(pos, joins) if p < len(retained) and retained[p] == j)


@dataclass
class SliceReport:
    name: str
    buses: int
    branches: int
    retained_buses: int
    detail_buses: int
    eliminated_buses: int
    frontier_buses: int
    equivalent_branches: int
    dropped_equivalent_share: float  # of total equivalent susceptance
    flow_error_mw: float  # largest |slice − core| flow on a retained branch
    islands: int
    max_angle_deg: float
    notes: list[str] = field(default_factory=list)


def _bus_areas(case: Case) -> np.ndarray:
    names = case.area_names
    return np.array([names.get(int(a), UNASSIGNED) for a in case.bus[:, 6]], dtype=object)


def retained_mask(case: Case, spec: SliceSpec, areas: np.ndarray | None = None) -> np.ndarray:
    areas = _bus_areas(case) if areas is None else areas
    kv = case.bus[:, BASE_KV]
    keep = np.isin(areas, list(spec.detail))
    for a, level in spec.ring.items():
        if a in spec.inject:
            continue
        keep |= (areas == a) & (kv >= level)
    return keep


def equivalent(core: Case, keep: np.ndarray, *, inject: np.ndarray | None = None, tol: float = 1e-4,
               max_per_bus: int = 40) -> dict:
    """The DC reduction of everything outside `keep` onto the retained buses. `inject` is a bool per bus: buses cut off,
    their tie flows fixed. Returns the reduced quantities: retained index, the equivalent branches (`f`, `t`, `b`),
    the equivalent injections (MW) per retained bus, the core solution."""
    nb = core.nb
    topo = topology(core)
    sol = dc_power_flow(core, topo)
    mat = make_bdc(core, topo)
    P = (mat.Bbus @ sol.theta + mat.Pbusinj)  # p.u.
    inj = np.zeros(nb, bool) if inject is None else inject
    # the injected areas leave the network: tie flows move onto the retained end as injections
    on = topo.branch_on & ~(inj[core.f] | inj[core.t])
    # branches with exactly one end in an injected area: their flow becomes an injection
    tie = topo.branch_on & (inj[core.f] ^ inj[core.t])
    Pinj_add = np.zeros(nb)
    flows = (mat.Bf @ sol.theta + mat.Pfinj)
    for i in np.flatnonzero(tie):
        f, t, pf = int(core.f[i]), int(core.t[i]), float(flows[i])
        # the retained end's injection no longer includes the flow it sent over the cut tie (pf from f to t)
        if inj[t]:
            Pinj_add[f] -= pf
        else:
            Pinj_add[t] += pf
    # Bbus without the injected-area branches
    b = np.where(on, mat.b, 0.0)
    Bbus = (mat.A.T @ sp.diags(b) @ mat.A).tocsr()
    retained = keep & ~inj
    eliminated = ~keep & ~inj
    R = np.flatnonzero(retained)
    E = np.flatnonzero(eliminated)
    rpos = {int(b_): i for i, b_ in enumerate(R)}
    if len(E):
        B_EE = Bbus[E][:, E].tocsc()
        B_RE = Bbus[R][:, E].tocsr()
        frontier = np.unique(B_RE.tocoo().row)
        lu = spla.splu(B_EE + sp.identity(len(E), format="csc") * 1e-12)
        B_FE = B_RE[frontier]
        D = np.zeros((len(frontier), len(frontier)))
        B_EF = B_FE.T.tocsc()
        batch = 200
        for s in range(0, len(frontier), batch):
            e = min(s + batch, len(frontier))
            x = lu.solve(B_EF[:, s:e].toarray())
            D[:, s:e] = -(B_FE @ x)
        D = (D + D.T) / 2
        # the equivalent injections: Ward: moved to the frontier
        P_E = P[E] + Pinj_add[E]  # an eliminated bus keeps the balance its cut tie used to carry
        add = -(B_RE @ lu.solve(P_E))
        Padd = np.zeros(len(R))
        Padd += add
    else:
        frontier = np.array([], dtype=int)
        D = np.zeros((0, 0))
        Padd = np.zeros(len(R))
    # the equivalent branches between frontier buses: kept if strong enough, or if the ring needs it to stay connected
    n_f = len(frontier)
    keep_mask = np.zeros((n_f, n_f), bool)
    diag = np.abs(np.diag(D))
    if n_f:
        off = D.copy()
        np.fill_diagonal(off, 0.0)
        b_eq = -off  # D's off-diagonals are negative of the equivalent's b_ij
        thresh = np.minimum.outer(diag, diag) * tol
        keep_mask = b_eq > thresh
        np.fill_diagonal(keep_mask, False)
        # cap per bus: strongest `max_per_bus`, symmetric
        for i in range(n_f):
            idx = np.flatnonzero(keep_mask[i])
            if len(idx) > max_per_bus:
                drop = idx[np.argsort(b_eq[i, idx])[:-max_per_bus]]
                keep_mask[i, drop] = False
        keep_mask = keep_mask | keep_mask.T
    return {"R": R, "E": E, "frontier": frontier, "rpos": rpos, "Bbus": Bbus, "D": D, "keep": keep_mask, "Padd": Padd * core.base_mva,
            "Pinj_add": Pinj_add[R] * core.base_mva, "sol": sol, "mat": mat, "P": P * core.base_mva, "on": on, "inj": inj}


def slice_caveat(equivalents: int, eliminated: int, cut: Sequence[str]) -> str:
    """The caveat a slice's case carries, saying how the system outside it is represented: reduced to DC equivalent
    branches (a market's DC slice), or not at all (physical branches only, as a market's `-ac` case), with the areas cut
    at their ties as fixed injections named (or counted, past three)."""
    if cut:
        who = ", ".join(cut) if len(cut) <= 3 else f"{len(cut)} other areas"
        cut_text = f"{who} cut at {'its' if len(cut) == 1 else 'their'} ties, the core's flows fixed there as injections"
    else:
        cut_text = ""
    if equivalents:
        parts = ["A slice: the system outside it reduced to DC equivalents from the full core", cut_text]
    else:
        parts = ["A slice: physical branches only, no equivalent branch", cut_text,
                 "the injections of the buses outside it moved onto its edge" if eliminated else ""]
    return "; ".join(p for p in parts if p) + "; placeholder injections"


def build_slice(core: Case, spec: SliceSpec, areas: np.ndarray | None = None, *, tol: float = 1e-4, max_per_bus: int = 40) -> tuple[Case, SliceReport, dict]:
    """A market's slice as a `Case`, its report and the reduction's quantities (see `equivalent`)."""
    areas = _bus_areas(core) if areas is None else areas
    keep = retained_mask(core, spec, areas)
    inj = np.isin(areas, list(spec.inject)) if spec.inject else np.zeros(core.nb, bool)
    if inj.any():
        keep &= ~inj
    q = equivalent(core, keep, inject=inj, tol=tol, max_per_bus=max_per_bus)
    R, frontier, D, keep_mask, rpos = q["R"], q["frontier"], q["D"], q["keep"], q["rpos"]
    n_f = len(frontier)
    dropped = 0.0
    total_b = 0.0
    if n_f:
        off = -D.copy()
        np.fill_diagonal(off, 0.0)
        iu = np.triu_indices(n_f, 1)
        total_b = float(np.abs(off[iu]).sum())
        kept_f, kept_t = np.where(np.triu(keep_mask, 1))
        dropped = total_b - float(np.abs(off[kept_f, kept_t]).sum())
        eq_f, eq_t, eq_b = kept_f, kept_t, off[kept_f, kept_t]
    else:
        eq_f, eq_t, eq_b = np.zeros(0, int), np.zeros(0, int), np.zeros(0)
    # keep the retained network connected: if dropping weak equivalents splits it, add the strongest dropped links back
    nR = len(R)
    on_r = q["on"] & keep[core.f] & keep[core.t]
    idx_r = -np.ones(core.nb, int)
    idx_r[R] = np.arange(nR)
    row = np.r_[idx_r[core.f[on_r]], frontier[eq_f] if n_f else np.zeros(0, int)]
    col = np.r_[idx_r[core.t[on_r]], frontier[eq_t] if n_f else np.zeros(0, int)]
    A = sp.coo_matrix((np.ones(len(row)), (row, col)), shape=(nR, nR))
    ncomp, labels = connected_components(A, directed=False)
    added = 0
    if ncomp > 1 and n_f:
        off2 = -D.copy()
        np.fill_diagonal(off2, 0.0)
        order = np.argsort(-off2, axis=None)
        comp_of = labels.copy()
        ptrs = [(int(i) // n_f, int(i) % n_f) for i in order[: min(5_000_000, n_f * n_f)]]
        parent = {}

        def find(x):
            while parent.setdefault(x, x) != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        for lab in set(int(c) for c in comp_of):
            find(lab)
        for i, j in ptrs:
            if i >= j or off2[i, j] <= 0:
                continue
            a, b = find(int(comp_of[frontier[i]])), find(int(comp_of[frontier[j]]))
            if a == b:
                continue
            parent[a] = b
            eq_f = np.r_[eq_f, i]
            eq_t = np.r_[eq_t, j]
            eq_b = np.r_[eq_b, off2[i, j]]
            added += 1
            if len({find(int(c)) for c in set(int(c) for c in comp_of)}) == 1:
                break
    # the slice's case
    from chatlmp.model.costs import studio_gencost

    br_keep = np.flatnonzero(on_r)
    nl = len(br_keep)
    eq_n = len(eq_f)
    branch = np.zeros((nl + eq_n, core.branch.shape[1]))
    branch[:nl] = core.branch[br_keep]
    branch[:nl, F_BUS] = idx_r[core.f[br_keep]] + 1
    branch[:nl, T_BUS] = idx_r[core.t[br_keep]] + 1
    base = core.base_mva
    if eq_n:
        f_b = frontier[eq_f]
        t_b = frontier[eq_t]
        branch[nl:, F_BUS] = f_b + 1
        branch[nl:, T_BUS] = t_b + 1
        x_eq = 1.0 / np.maximum(np.abs(eq_b), 1e-12)
        branch[nl:, BR_R] = 0.0
        branch[nl:, BR_X] = x_eq
        branch[nl:, BR_B] = 0.0
        branch[nl:, TAP] = 0.0
        branch[nl:, BR_STATUS] = 1
        branch[nl:, ANGMIN], branch[nl:, ANGMAX] = -360, 360
    bus = core.bus[R].copy()
    bus[:, BUS_I] = np.arange(1, nR + 1)
    kind = np.r_[np.array(core.branch_kind, dtype=object)[br_keep], np.array(["equivalent"] * eq_n, dtype=object)]
    gen_keep = np.flatnonzero(keep[core.gen_bus])
    gen = core.gen[gen_keep].copy()
    gen[:, GEN_BUS] = idx_r[core.gen_bus[gen_keep]] + 1
    # injections: keep each retained bus's solved injection plus the equivalents and any tied-off flows; only units in
    # service count, as in the core's solve and the slice's own (an off-line unit's PG is not an injection)
    on_g = core.gen[gen_keep, GEN_STATUS] > 0
    pg_bus = np.bincount(core.gen_bus[gen_keep], weights=core.gen[gen_keep, PG] * on_g, minlength=core.nb)[R]
    Psol = q["P"][R]
    bus[:, PD] = pg_bus - (Psol + q["Padd"] + q["Pinj_add"])
    bus[:, QD] = 0.0
    # the slack: the largest unit in the detail areas
    det = np.isin(areas[R], list(spec.detail))
    pmax_bus = np.bincount(core.gen_bus[gen_keep], weights=core.gen[gen_keep, PMAX], minlength=core.nb)[R]
    pmax_d = np.where(det, pmax_bus, 0.0)
    slack = int(np.argmax(pmax_d))
    if pmax_d[slack] <= 0:  # no generator placed in the detail area: any bus with a generator, else the first detail bus
        slack = int(np.argmax(pmax_bus)) if pmax_bus.max() > 0 else int(np.flatnonzero(det)[0])
    bus[bus[:, BUS_TYPE] == REF, BUS_TYPE] = 1
    bus[slack, BUS_TYPE] = REF
    ckt = list(np.array(core.branch_ckt, dtype=object)[br_keep]) + [f"eq{k}" for k in range(eq_n)]
    # the areas the slice holds buses of (the core's map lists every area of the interconnection)
    present = {int(a) for a in bus[:, BUS_AREA]}
    caveat = slice_caveat(eq_n, len(q["E"]), sorted({str(a) for a in np.asarray(areas)[inj]}) if inj.any() else [])
    case = Case(id=f"{core.id}:{spec.name}", name=f"{core.name} {spec.name} slice", base_mva=core.base_mva, bus=bus, gen=gen, branch=branch,
                bus_names=[core.bus_names[i] for i in R], bus_lon=core.bus_lon[R], bus_lat=core.bus_lat[R], geo=core.geo,
                bus_sub=core.bus_sub[R] if core.bus_sub is not None else None, sub_names=core.sub_names,
                area_names={k: v for k, v in core.area_names.items() if int(k) in present},
                branch_kind=kind, branch_ckt=ckt, gen_fuel=[core.gen_fuel[i] for i in gen_keep],
                meta={"caveats": list(core.meta.get("caveats", [])) + [caveat],
                      # the ODbL attribution travels with every case built from OpenStreetMap, slices included
                      **{k: core.meta[k] for k in ("attribution", "terms") if k in core.meta},
                      "slice": {"spec": spec.name, "detail": spec.detail, "ring": dict(spec.ring), "inject": spec.inject, "note": spec.note},
                      "boundary": boundary_meta(bus[:, PD], core.bus[R, PD])})
    case.gencost = studio_gencost(case)
    # solve and compare
    topo_s = topology(case)
    sol_s = dc_power_flow(case, topo_s)
    pf_core = (q["mat"].Bf @ q["sol"].theta + q["mat"].Pfinj) * base
    pf_s = sol_s.pf[:nl]
    err = float(np.max(np.abs(pf_s - pf_core[br_keep]))) if nl else 0.0
    report = SliceReport(name=spec.name, buses=nR, branches=nl + eq_n, retained_buses=nR, detail_buses=int(det.sum()),
                         eliminated_buses=int(len(q["E"])), frontier_buses=int(n_f), equivalent_branches=int(eq_n),
                         dropped_equivalent_share=float(dropped / total_b) if total_b else 0.0, flow_error_mw=err,
                         islands=int(len(np.unique(topo_s.island))), max_angle_deg=float(np.degrees(np.ptp(sol_s.theta))),
                         notes=[f"{added} equivalent links added back to keep the slice connected"] if added else [])
    extras = dict(q)
    extras.update({"eq_f": eq_f, "eq_t": eq_t, "eq_b": eq_b, "br_keep": br_keep, "sol_s": sol_s, "topo_s": topo_s, "case": case, "pf_core": pf_core[br_keep]})
    return case, report, extras


def ptdf_error(core: Case, slice_case: Case, retained: np.ndarray, br_keep: np.ndarray, pairs: Sequence[tuple[int, int]]) -> float:
    """The largest |PTDF error| on the slice's retained branches for 1 MW transfers between pairs of core bus indices
    (both retained, 0-based); `retained` is the sorted core bus index of each slice bus (`extras["R"]`)."""
    topo = topology(core)
    mat = make_bdc(core, topo)
    n = core.nb
    ref = topo.ref
    idx = np.array([i for i in range(n) if i != ref])
    Bred = mat.Bbus[idx][:, idx].tocsc()
    lu = spla.splu(Bred)
    tops = topology(slice_case)
    mats = make_bdc(slice_case, tops)
    nb_s = slice_case.nb
    rs = tops.ref
    idxs = np.array([i for i in range(nb_s) if i != rs])
    Bs = mats.Bbus[idxs][:, idxs].tocsc()
    lus = spla.splu(Bs)
    pos = {int(b): i for i, b in enumerate(retained)}
    worst = 0.0
    nl = len(br_keep)
    Bf_core = mat.Bf[br_keep]
    Bf_s = mats.Bf[:nl]
    for a, b in pairs:
        sa, sb = pos.get(a), pos.get(b)
        if sa is None or sb is None:
            continue
        p = np.zeros(n)
        p[a], p[b] = 1.0, -1.0
        th = np.zeros(n)
        th[idx] = lu.solve(p[idx])
        fl = Bf_core @ th
        ps = np.zeros(nb_s)
        ps[sa], ps[sb] = 1.0, -1.0
        ths = np.zeros(nb_s)
        ths[idxs] = lus.solve(ps[idxs])
        fls = Bf_s @ ths
        worst = max(worst, float(np.max(np.abs(fl - fls))) if nl else 0.0)
    return worst


def dc_ties_for_slice(spec: SliceSpec, case: Case, ties: Sequence, areas: np.ndarray | None = None, reach_km: float = 40.0,
                      match_km: float = 5.0) -> list[dict]:
    """The DC elements with a terminal area in this slice, each tied to the nearest retained station bus at a level near
    its AC terminal voltage: a list for the market package to apply as fixed injections, placeholders here (no operating
    point).

    An element's point stands for its terminal, so only a station within `match_km` of it is matched. A junction on a line
    is never a terminal, and a station farther off is not matched either: the row says `matched` False, names no bus, and
    its note names the nearest station and how far it is. A ring area's element with no station within `reach_km` lies
    outside this slice's retained network and is left out."""
    areas = _bus_areas(case) if areas is None else areas
    kv = case.bus[:, BASE_KV]
    rows = []
    in_slice = set(spec.detail) | set(spec.ring)
    here = np.isin(areas, list(in_slice)) & np.array([not _JUNCTION.match(str(n)) for n in case.bus_names], bool)
    for t in ties:
        ends = [a.strip() for a in t.between.split("/")]
        if not (set(ends) & in_slice):
            continue
        dist = np.hypot((case.bus_lon - t.lon) * np.cos(np.radians(t.lat)), case.bus_lat - t.lat) * 111.0
        mask = here & (np.abs(kv - t.ac_kv) <= 0.3 * t.ac_kv) if t.ac_kv else here
        if not mask.any():
            mask = here
        d = np.where(mask, dist, np.inf)
        b = int(np.argmin(d))
        near = float(d[b])
        if not (near <= reach_km) and not (set(ends) & set(spec.detail)):
            continue  # a ring area's DC tie that lies outside this slice's retained network: not this slice's concern
        matched = near <= match_km
        note = t.note
        if not matched:
            why = (f"unmatched: the nearest station bus, {case.bus_names[b]}, is {near:.1f} km away (a match is within {match_km:g} km)"
                   if np.isfinite(near) else "unmatched: no station bus in this slice")
            note = f"{note}; {why}" if note else why
        rows.append({"name": t.name, "kind": t.kind, "between": t.between, "nominal_mw": t.mw,
                     "bus": int(case.bus[b, BUS_I]) if matched else None, "bus_name": case.bus_names[b] if matched else None,
                     "bus_kv": float(kv[b]) if matched else None, "distance_km": round(near, 1) if np.isfinite(near) else None,
                     "matched": matched, "fixed_injection_mw": 0.0, "note": note})
    return rows


__all__ = ["RING_230", "RING_345", "SPECS", "SPEC_BY_NAME", "SliceReport", "SliceSpec", "UNASSIGNED", "build_slice", "dc_ties_for_slice", "equivalent", "ptdf_error", "retained_mask"]
