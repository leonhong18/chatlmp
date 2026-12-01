"""The calibration gate's world: IEEE 118 split into two areas, a "true" case with known reactance perturbations, and
what a market would publish from it. Everything is computed from the public test case, nothing from any market.

- Area A (the market that publishes) is the buses numbered below 60; area B is the rest. The market publishes shift
  factors for branches of area A only, at area A's nodes, so area B's corridors are mostly unobservable by design.
- `build` picks perturbed corridors (seeded), gives a few of them a sourced tier, and writes the published rows on the
  requested reference: an unknown per-pair offset, or the load-weighted reference over area A.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
from chatlmp.model.case import BR_X, PD
from chatlmp_markets.losses import LossFactors, rereference
from chatlmp_markets.model._frozen import FrozenMap
from chatlmp_markets.network import OFFSET, Grid, Pair, Reference, ac_loss_factors, effective_reactance, published_reference

import ieee118

SEED, N_PERTURBED, N_BASE, N_CONTINGENCY = 11, 50, 60, 12


@dataclass
class World:
    case: object
    true_case: object
    group: np.ndarray
    th_true: np.ndarray
    pairs: list
    area_a: np.ndarray
    x_tier: list = field(default_factory=list)
    node_bus: dict = field(default_factory=dict)
    published_losses: LossFactors | None = None
    loss_weights: dict | None = None
    reference: Reference = OFFSET


def corridors(case) -> tuple[np.ndarray, int]:
    key = [(min(a, b), max(a, b), k) for a, b, k in zip(case.f, case.t, case.branch_kind)]
    gid = {k: i for i, k in enumerate(dict.fromkeys(key))}
    return np.array([gid[k] for k in key]), len(gid)


def node(case, b) -> str:
    return f"b{int(case.bus_ids[b])}"


def build(reference: str = "offset", seed: int = SEED) -> World:
    case = ieee118.load_case()
    rng = np.random.default_rng(seed)
    group, ng = corridors(case)
    th_true = np.zeros(ng)
    pick = rng.choice(ng, size=N_PERTURBED, replace=False)
    th_true[pick] = rng.uniform(-0.6, 0.6, size=N_PERTURBED)
    true = case.copy()
    true.branch[:, BR_X] = case.branch[:, BR_X] * np.exp(th_true[group])
    area_a = np.asarray(case.bus_ids) < 60
    inside = [k for k in range(case.nl) if area_a[case.f[k]] and area_a[case.t[k]]]
    grid = Grid(true)
    b = 1.0 / effective_reactance(true)
    if reference == "offset":
        ref, weights = OFFSET, None
    elif reference == "load":
        pd = case.bus[:, PD] * area_a
        weights = {int(i): float(pd[i]) for i in np.flatnonzero(pd > 0)}
        ref = published_reference(weights)
    else:
        raise ValueError(reference)
    r = ref.arrays
    obs = np.flatnonzero(area_a)
    pairs = []
    base = rng.permutation(inside)[:N_BASE]
    for j, k in enumerate(base):
        pairs.append(_row(grid, b, int(k), (), obs, rng, ref, r, f"m{int(k)}"))
    contingencies = 0
    for k in rng.permutation(inside):
        if contingencies == N_CONTINGENCY:
            break
        o = int(rng.choice(inside))
        out = tuple(int(c) for c in np.flatnonzero(group == group[o]))
        if int(k) in out:
            continue
        lu_o = grid.factor(b, np.array(out, int))
        if lu_o is None or lu_o.islanded.any():
            continue
        pairs.append(_row(grid, b, int(k), out, obs, rng, ref, r, f"m{int(k)}", key=f"m{int(k)}|o{o}"))
        contingencies += 1
    node_bus = {node(case, i): int(i) for i in range(case.nb)}
    ell, _ = ac_loss_factors(true)
    pub_nodes = {node(case, i): float(ell[i]) for i in np.flatnonzero(area_a) if np.isfinite(ell[i])}
    published_losses = LossFactors(FrozenMap(pub_nodes), "bus:slack")
    loss_w = None
    if weights is not None:  # the market states its factors against the same load-weighted reference as its shift factors
        loss_w = {node(case, i): w for i, w in weights.items()}
        published_losses = rereference(published_losses, loss_w, "weights:load")
    return World(case, true, group, th_true, pairs, area_a, node_bus=node_bus, published_losses=published_losses,
                 loss_weights=loss_w, reference=ref)


def _row(grid, b, k, out, obs, rng, ref, r, element, key=None):
    lu = grid.factor(b, np.array(out, int))
    row = b[k] * grid.solve(lu, grid.unit(k))
    if ref.kind == "offset":
        row = row + float(rng.uniform(-0.3, 0.3))  # the unknown per-pair reference offset
    elif r is not None:
        row = row - float(r[1] @ row[r[0]])
    ends = (int(grid.f[k]), int(grid.t[k])) if out == () else None
    return Pair(key or element, element, k, 1.0, tuple(out), obs, row[obs], ends, reference=ref)


class Adapter:
    """The gate's market: the pairs above, and optional topology events."""

    name = "two-area-118"

    def __init__(self, world: World, events=()):
        self.world, self.reference, self._events = world, world.reference, list(events)

    def pairs(self, case):
        return list(self.world.pairs), {"pairs": len(self.world.pairs)}

    def events(self, case, pairs):
        return list(self._events)
