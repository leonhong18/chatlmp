"""Per-market slices of the Western core, with reduced rings.

A slice keeps every bus of its market's areas (`SliceSpec.detailed`) and of the assignment's gaps inside them (unassigned
buses whose group touches only the market: `unassigned_inside`) and, of the other areas, the buses at or above the
kV floor of their ring (`Ring`; a ring is how many area-to-area ties separate an area from the market, by the AC area
graph; another unassigned bus is one ring beyond the nearest area its run of unassigned buses touches, and
`(unassigned)` is never a node of that graph: `_unassigned_hops`). The report counts unassigned buses and load
(`unassigned`). Everything else is eliminated by Kron reduction of the DC network: equivalent branches among the kept buses and
a Ward redistribution of the eliminated injections. Against the full network under the same injections, the kept buses'
angles are unchanged (`exactness`), so the slice is DC-exact as long as the equivalents are all kept; the pruning floor
is reported, and an AC model of a slice is a separate problem (no AC equivalents are made).

Generators and loads inside a slice are the region builder's placeholders until a market package replaces them. Equivalent
branches have a nominal rating and the kind `equivalent`, and a DC link is listed in `case.meta["dc_links"]`, because
the core's case has no field for one; a DC link's flow enters a DC solve as a fixed schedule (zero here).
"""
from __future__ import annotations

from collections import defaultdict, deque
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field

import heapq

import numpy as np
import scipy.sparse as sp
from scipy.sparse.csgraph import connected_components
from scipy.sparse.linalg import splu

from chatlmp.engine.dcpf import dc_power_flow
from chatlmp.engine.network import topology
from chatlmp.model.case import (BR_STATUS, BR_X, BUS_AREA, BUS_I, BUS_TYPE, F_BUS, GEN_BUS, GEN_STATUS, PD, PG, PMAX, PV, RATE_A, RATE_B, RATE_C,
                                REF, T_BUS, TAP, Case)
from chatlmp.model.costs import studio_gencost

from ..slices import boundary_meta
from .region import MARKET_AREA, SPP_WEST

UNASSIGNED = "(unassigned)"
EQ_RATE_MVA = 9999.0
MIN_EQ_B = 1e-4  # an equivalent whose |b| is below this (per unit) is dropped
# an eliminated bus whose branches' susceptances sum to less than this share of their magnitudes is refused: dividing
# its injection by that sum would move more than 1e8 times the injection onto its neighbours (the square root of the
# float epsilon, the usual bar for a pivot that round-off decides)
MIN_PIVOT_SHARE = 1e-8


@dataclass(frozen=True)
class Ring:
    """Areas within `max_hops` of the market keep their buses at `min_kv` and above."""

    max_hops: int
    min_kv: float


@dataclass(frozen=True)
class SliceSpec:
    name: str
    detailed: frozenset[str]
    rings: tuple[Ring, ...]
    note: str = ""

    def floor(self, hops: int) -> float:
        for r in sorted(self.rings, key=lambda r: r.max_hops):
            if hops <= r.max_hops:
                return r.min_kv
        return self.rings[-1].min_kv


SLICES: tuple[SliceSpec, ...] = (
    SliceSpec("caiso", MARKET_AREA, (Ring(99, 230.0),), "CAISO Market Area (CISO, EDAM, WEIM) detailed; the rest at 230 kV and up"),
    SliceSpec("spp-west", SPP_WEST, (Ring(1, 230.0), Ring(99, 345.0)), "WACM and WAUW detailed; neighbours at 230 kV, the rest at 345 kV"),
)


def area_graph(case: Case, areas: np.ndarray) -> dict[str, set[str]]:
    """Which areas share an in-service AC branch, directly or through buses with no area. `UNASSIGNED` is never a node:
    it labels scattered buses, not one place, so it would join areas that touch none of the same buses. A connected
    run of unassigned buses joins the areas at its ends, which are physically adjacent through it."""
    g: dict[str, set[str]] = defaultdict(set)
    f, t, un, _, touching = _unassigned_runs(case, areas)
    named = ~un[f] & ~un[t]
    for a, b in zip(areas[f[named]], areas[t[named]]):
        if a != b:
            g[a].add(b)
            g[b].add(a)
    for names in touching.values():
        for a in names:
            g[a] |= names - {a}
    return g


def _unassigned_runs(case: Case, areas: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, dict[int, set[str]]]:
    """The in-service branches' ends (f, t), which buses are `UNASSIGNED`, each bus's run (the unassigned buses joined
    through unassigned buses only), and the areas each run touches."""
    on = case.branch[:, BR_STATUS] > 0
    f, t = case.f[on], case.t[on]
    un = np.asarray(areas == UNASSIGNED, bool)
    inner = un[f] & un[t]
    n = len(areas)
    _, run = connected_components(sp.coo_matrix((np.ones(int(inner.sum())), (f[inner], t[inner])), shape=(n, n)), directed=False)
    touching: dict[int, set[str]] = defaultdict(set)
    edge = un[f] != un[t]
    for x, y in zip(f[edge], t[edge]):
        u, a = (x, y) if un[x] else (y, x)
        touching[int(run[u])].add(areas[a])
    return f, t, un, run, touching


def _unassigned_hops(case: Case, areas: np.ndarray, hops: Mapping[str, int]) -> np.ndarray:
    """Per bus, an unassigned bus's distance from the market: one more than the nearest area its run touches (99 when
    it touches none, or none with a distance); 0 for every other bus."""
    _, _, un, run, touching = _unassigned_runs(case, areas)
    out = np.zeros(len(areas), int)
    for i in np.flatnonzero(un):
        near = [hops[a] for a in touching.get(int(run[i]), ()) if a in hops]
        out[i] = min(near) + 1 if near else 99
    return out


def area_hops(graph: Mapping[str, set[str]], detailed: Iterable[str]) -> dict[str, int]:
    """Each area's distance from the market by the area graph (a market area is 0)."""
    dist = {a: 0 for a in detailed}
    q = deque(dist)
    while q:
        a = q.popleft()
        for b in graph.get(a, ()):
            if b not in dist:
                dist[b] = dist[a] + 1
                q.append(b)
    return dist


@dataclass
class Reduction:
    keep: np.ndarray  # kept bus indices (case numbering)
    dropped: np.ndarray  # eliminated buses in components with no kept neighbour
    eq_f: np.ndarray  # equivalent branches (case numbering)
    eq_t: np.ndarray
    eq_b: np.ndarray  # susceptance, per unit, nonzero (negative where a series capacitor makes the equivalent one)
    injection: np.ndarray  # ΔP (MW) added at each case bus: the Ward redistribution
    pruned: int = 0
    # per dropped bus, the injection (MW) it held when dropped: the net injection of its eliminated component, which the
    # slice loses
    dropped_mw: np.ndarray = field(default_factory=lambda: np.zeros(0))


def susceptance(case: Case) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """In-service branches' (f, t, b = 1 / (x·tap)); a zero tap counts as 1."""
    on = np.flatnonzero((case.branch[:, BR_STATUS] > 0) & (case.branch[:, BR_X] != 0))
    tap = case.branch[on, TAP].copy()
    tap[tap == 0] = 1.0
    return case.f[on], case.t[on], 1.0 / (case.branch[on, BR_X] * tap)


def net_injection(case: Case) -> np.ndarray:
    """Pg − Pd per bus, MW, over the units in service (an off-line unit's PG is not an injection, as in the core's DC
    solve)."""
    p = -case.bus[:, PD].astype(float)
    on = case.gen[:, GEN_STATUS] > 0
    np.add.at(p, case.gen_bus[on], case.gen[on, PG])
    return p


def bus_matrix(n: int, f: np.ndarray, t: np.ndarray, b: np.ndarray) -> sp.csr_matrix:
    return sp.coo_matrix((np.r_[b, b, -b, -b], (np.r_[f, t, f, t], np.r_[f, t, t, f])), shape=(n, n)).tocsr()


def reduce_dc(case: Case, keep_mask: np.ndarray, injection: np.ndarray | None = None, min_eq_b: float = MIN_EQ_B) -> Reduction:
    """Eliminate every bus not in `keep_mask`, one at a time, lowest degree first: Kron reduction as Gaussian elimination.
    Eliminating bus e joins its neighbours i, j by b_ei·b_ej/Σb and moves its injection to them in proportion. A new
    equivalent whose |b| is below `min_eq_b` (per unit) is not made (`MIN_EQ_B`), which is what keeps the fill sparse;
    with `min_eq_b=0` the kept buses' angles are exact (a Schur complement), whatever the signs: a series capacitor
    (x < 0) gives negative terms and can give a negative equivalent, which is kept like any other. A bus whose Σb is near
    zero against its terms (`MIN_PIVOT_SHARE`) is refused with a `ValueError`, since its elimination would be decided by
    round-off. A bus left with no neighbours is dropped."""
    n = case.nb
    p = net_injection(case).copy() if injection is None else injection.astype(float).copy()
    f, t, b = susceptance(case)
    adj: list[dict[int, float]] = [{} for _ in range(n)]
    for u, v, w in zip(f.tolist(), t.tolist(), b.tolist()):
        if u != v and not (keep_mask[u] and keep_mask[v]):  # kept-to-kept branches stay as they are
            adj[u][v] = adj[u].get(v, 0.0) + w
            adj[v][u] = adj[v].get(u, 0.0) + w
    delta = np.zeros(n)
    elim = np.flatnonzero(~keep_mask).tolist()
    heap = [(len(adj[e]), e) for e in elim]
    heapq.heapify(heap)
    done = np.zeros(n, bool)
    is_elim = ~keep_mask
    pruned = 0
    dropped: list[int] = []
    dropped_mw: list[float] = []
    while heap:
        d, e = heapq.heappop(heap)
        if done[e] or d != len(adj[e]):
            if not done[e]:
                heapq.heappush(heap, (len(adj[e]), e))
            continue
        done[e] = True
        nb = adj[e]
        if not nb:
            dropped.append(e)
            dropped_mw.append(float(p[e]))
            continue
        total = sum(nb.values())
        size = sum(abs(w) for w in nb.values())
        if abs(total) <= MIN_PIVOT_SHARE * size:
            raise ValueError(f"bus {e} (case index): its branches' susceptances sum to {total:.3g} per unit against {size:.3g} in "
                             "magnitude (a series capacitor cancelling a line), so eliminating it would move its injection "
                             "onto its neighbours scaled by about 1/0; keep the bus in the slice or check the reactances")
        items = list(nb.items())
        share = p[e] / total
        for i, bi in items:
            p[i] += share * bi
            delta[i] += share * bi
            del adj[i][e]
        for x in range(len(items)):
            i, bi = items[x]
            for y in range(x + 1, len(items)):
                j, bj = items[y]
                w = bi * bj / total
                if abs(w) >= min_eq_b:
                    adj[i][j] = adj[i].get(j, 0.0) + w
                    adj[j][i] = adj[j].get(i, 0.0) + w
                else:
                    pruned += 1
        adj[e] = {}
        for i, _ in items:
            if is_elim[i] and not done[i]:
                heapq.heappush(heap, (len(adj[i]), i))
    eq_f, eq_t, eq_b = [], [], []
    for i in np.flatnonzero(keep_mask).tolist():
        for j, w in adj[i].items():
            if j > i and keep_mask[j] and w != 0.0:  # terms of opposite sign that cancel exactly leave no branch
                eq_f.append(i)
                eq_t.append(j)
                eq_b.append(w)
    return Reduction(keep=np.flatnonzero(keep_mask), dropped=np.array(dropped, dtype=int), eq_f=np.array(eq_f, dtype=int), eq_t=np.array(eq_t, dtype=int),
                     eq_b=np.array(eq_b, dtype=float), injection=delta, pruned=pruned, dropped_mw=np.array(dropped_mw, dtype=float))


def unassigned_inside(case: Case, areas: np.ndarray, detailed: Iterable[str]) -> np.ndarray:
    """Per bus: unassigned, in a run of unassigned buses (joined by in-service branches through unassigned buses only:
    `_unassigned_runs`, the runs that also give every other unassigned bus its ring) whose assigned neighbours are all
    in `detailed`. Such a run is a gap in the assignment inside the market, not a ring; a run that also touches another
    area, or touches nothing, is not."""
    _, _, un, run, touching = _unassigned_runs(case, areas)
    out = np.zeros(len(areas), bool)
    if not un.any():
        return out
    want = set(detailed)
    inside = [r for r, names in touching.items() if names and names <= want]
    out[un] = np.isin(run[un], inside)
    return out


def slice_case(case: Case, areas: np.ndarray, spec: SliceSpec, dc_links: Sequence[dict] = (), min_eq_b: float = MIN_EQ_B) -> tuple[Case, dict]:
    """The slice as a core `Case` (kept bus numbering) and its report. `areas`: the area of each case bus (`UNASSIGNED`
    when none); `dc_links`: each with `name`, `kind`, `rating_mw`, `buses` (case bus index or None per end). Unassigned
    buses inside the market (`unassigned_inside`) are kept in detail; the others are ring buses one ring beyond the
    nearest area their run touches (`_unassigned_hops`). The report's `unassigned` counts every unassigned bus and its load: kept, inside the market, eliminated."""
    graph = area_graph(case, areas)
    hops = area_hops(graph, spec.detailed)
    kv = case.bus[:, 9]  # BASE_KV
    hop_of = np.array([0 if a in spec.detailed else max(hops.get(a, 99), 1) for a in areas])
    hop_of = np.where(areas == UNASSIGNED, _unassigned_hops(case, areas, hops), hop_of)  # no area: its run's neighbours decide
    floor = np.array([spec.floor(int(h)) if h else 0.0 for h in hop_of])
    keep = kv >= floor
    keep[hop_of == 0] = True
    gap = unassigned_inside(case, areas, spec.detailed)
    keep[gap] = True
    for d in dc_links:
        for b in d["buses"]:
            if b is not None:
                keep[int(b)] = True  # a DC link's AC end stays, so its schedule has somewhere to land
    if not keep.any():
        raise ValueError(f"slice {spec.name}: no bus is kept (the market's areas are not in this case)")
    red = reduce_dc(case, keep, min_eq_b=min_eq_b)
    idx = red.keep
    new = -np.ones(case.nb, dtype=int)
    new[idx] = np.arange(len(idx))
    in_br = np.flatnonzero(keep[case.f] & keep[case.t])
    bus = case.bus[idx].copy()
    bus[:, BUS_I] = np.arange(1, len(idx) + 1)
    bus[:, PD] = bus[:, PD] - red.injection[idx]  # Ward: an eliminated injection lands on the boundary as negative load
    bus[:, BUS_TYPE] = 1
    gkeep = np.flatnonzero(keep[case.gen_bus])
    gen = case.gen[gkeep].copy()
    gen[:, GEN_BUS] = new[case.gen_bus[gkeep]] + 1
    branch = case.branch[in_br].copy()
    branch[:, F_BUS] = new[case.f[in_br]] + 1
    branch[:, T_BUS] = new[case.t[in_br]] + 1
    eq = np.zeros((len(red.eq_b), case.branch.shape[1]))
    eq[:, F_BUS], eq[:, T_BUS] = new[red.eq_f] + 1, new[red.eq_t] + 1
    eq[:, BR_X] = 1.0 / red.eq_b
    eq[:, RATE_A] = eq[:, RATE_B] = eq[:, RATE_C] = EQ_RATE_MVA
    eq[:, BR_STATUS] = 1.0
    branch_all = np.vstack([branch, eq]) if len(eq) else branch
    kinds = list(case.branch_kind[in_br]) + ["equivalent"] * len(eq) if case.branch_kind is not None else None
    ckts = [case.branch_ckt[i] for i in in_br] + ["eq"] * len(eq) if case.branch_ckt else ["1"] * len(in_br) + ["eq"] * len(eq)
    # the slack is the largest in-service generator of the market itself, when it has one
    if len(gen):
        in_market = hop_of[case.gen_bus[gkeep]] == 0
        cand = np.flatnonzero(in_market) if in_market.any() else np.arange(len(gen))
        slack = int(gen[cand[np.argmax(gen[cand, PMAX])], GEN_BUS]) - 1
        bus[np.unique(gen[:, GEN_BUS].astype(int) - 1), BUS_TYPE] = PV
        bus[slack, BUS_TYPE] = REF
    links = []
    for d in dc_links:
        m = [None if b is None else int(new[int(b)]) if new[int(b)] >= 0 else None for b in d["buses"]]
        links.append({**d, "buses": m, "in_slice": all(x is not None for x in m) if d["kind"] == "internal" else m[0] is not None})
    sub = case.bus_sub[idx] if case.bus_sub is not None else None
    out = Case(id=f"{case.id}-{spec.name}", name=f"{case.name} {spec.name}", base_mva=case.base_mva, bus=bus, gen=gen, branch=branch_all,
               bus_names=[case.bus_names[i] for i in idx] if case.bus_names else [], bus_lon=None if case.bus_lon is None else case.bus_lon[idx],
               bus_lat=None if case.bus_lat is None else case.bus_lat[idx], geo=case.geo, bus_sub=sub,
               sub_names={k: v for k, v in case.sub_names.items() if sub is None or k in set(sub.tolist())},
               # the areas the slice holds buses of (the core's map lists every area of the interconnection)
               area_names={k: v for k, v in case.area_names.items() if int(k) in {int(a) for a in bus[:, BUS_AREA]}},
               branch_kind=None if kinds is None else np.array(kinds, dtype=object), branch_ckt=ckts,
               gen_fuel=[case.gen_fuel[i] for i in gkeep] if case.gen_fuel else [],
               meta={"caveats": list(case.meta.get("caveats", [])) + ["Slice of the Western core: rings are DC equivalents; no AC equivalent is made."],
                     # the ODbL attribution travels with every case built from OpenStreetMap, slices included
                     **{k: case.meta[k] for k in ("attribution", "terms") if k in case.meta},
                     "slice": {"name": spec.name, "detailed": sorted(spec.detailed), "rings": [(r.max_hops, r.min_kv) for r in spec.rings], "note": spec.note},
                     "dc_links": links, "boundary": boundary_meta(bus[:, PD], case.bus[idx, PD])})
    out.gencost = studio_gencost(out)
    un = np.asarray(areas == UNASSIGNED, bool)
    pd_mw = case.bus[:, PD].astype(float)
    rep = {"name": spec.name, "buses": int(len(idx)), "detailed_buses": int((hop_of[idx] == 0).sum()),
           "ring_buses": int(((hop_of[idx] > 0) & ~gap[idx]).sum()),
           "unassigned": {"buses": int(un.sum()), "load_mw": round(float(pd_mw[un].sum()), 1), "inside_market": int(gap.sum()),
                          "kept": int((un & keep).sum()), "eliminated": int((un & ~keep).sum()),
                          "eliminated_load_mw": round(float(pd_mw[un & ~keep].sum()), 1)},
           "eliminated_buses": int(case.nb - len(idx)), "dropped_buses": int(len(red.dropped)),
           "dropped_injection_mw": round(float(np.abs(red.dropped_mw).sum()), 1),
           "branches": int(len(in_br)), "equivalents": int(len(eq)), "equivalents_pruned": red.pruned,
           "gens": int(len(gkeep)), "hops": {a: hops.get(a) for a in sorted(set(areas)) if a != UNASSIGNED}, "dc_links": links,
           "exactness": exactness(case, keep, out)}
    return out, rep


def solve_dc(case: Case) -> dict:
    """A DC power flow on a slice or core, through the core's solver: balance, angles, flows, islands."""
    topo = topology(case)
    r = dc_power_flow(case, topo)
    labels = np.asarray(topo.island)
    live = np.asarray(topo.live, bool)
    sizes = sorted(np.bincount(labels), reverse=True)
    rate = case.branch[:, RATE_A]
    load = np.abs(r.pf) / np.maximum(rate, 1e-6) * 100
    return {"islands": int(len(sizes)), "island_sizes": [int(s) for s in sizes[:10]], "live_islands": int(len(np.unique(labels[live]))),
            "dead_buses": int((~live).sum()),
            "balance_mw": round(float(r.pbus[live].sum()), 6) if r.pbus is not None else None,
            "angle_range_deg": round(float(np.degrees(np.nanmax(r.theta[live]) - np.nanmin(r.theta[live]))), 2),
            "max_flow_mw": round(float(np.abs(r.pf).max()), 1), "overloads": int((load > 100).sum())}


def _angles(n: int, f: np.ndarray, t: np.ndarray, b: np.ndarray, p: np.ndarray, ref: int) -> np.ndarray:
    B = bus_matrix(n, f, t, b)
    idx = np.flatnonzero(np.arange(n) != ref)
    theta = np.zeros(n)
    theta[idx] = splu(B[idx, :][:, idx].tocsc()).solve(p[idx])
    return theta


def exactness(core: Case, keep: np.ndarray, slice_: Case) -> dict:
    """The largest difference in MW on kept original branches between the full network and the slice, under the core's
    own injections with the same reference bus (the equivalents' only approximation is `MIN_EQ_B`). `keep`: the kept-bus
    mask the slice was built with; the core must be one connected island."""
    base = core.base_mva
    f, t, b = susceptance(core)
    ref_new = int(np.flatnonzero(slice_.bus[:, BUS_TYPE] == REF)[0])
    idx = np.flatnonzero(keep)
    ref_old = int(idx[ref_new])
    full = _angles(core.nb, f, t, b, net_injection(core) / base, ref_old)
    sf, st, sb = susceptance(slice_)
    sl = _angles(slice_.nb, sf, st, sb, net_injection(slice_) / base, ref_new)
    new_of = -np.ones(core.nb, int)
    new_of[idx] = np.arange(slice_.nb)
    kb = keep[f] & keep[t]
    fo, to, bo = new_of[f[kb]], new_of[t[kb]], b[kb]
    err = np.abs(base * ((full[f[kb]] - full[t[kb]]) * bo) - base * ((sl[fo] - sl[to]) * bo))
    return {"branches_compared": int(len(err)), "max_mw": round(float(err.max()), 4) if len(err) else 0.0,
            "p95_mw": round(float(np.percentile(err, 95)), 4) if len(err) else 0.0,
            "max_angle_diff_rad": round(float(np.abs(sl - full[idx]).max()), 6)}


__all__ = ["Ring", "SliceSpec", "SLICES", "Reduction", "UNASSIGNED", "reduce_dc", "slice_case", "solve_dc", "exactness", "area_graph", "area_hops",
           "net_injection", "susceptance", "bus_matrix", "unassigned_inside"]
