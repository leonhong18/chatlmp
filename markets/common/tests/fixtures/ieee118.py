"""IEEE 118 for the clearing gates: the MATPOWER case file (`case118/case118.m`, a public IEEE test case), loaded
through the core's own provider, given branch ratings that make several limits bind, and translated into a
`clearing.Problem` on the core's own shift factors and offer curves.

`to_problem` writes the core's DC OPF (`engine/opf.py`) in the clearing core's terms, entry for entry:
- each unit is a block offer of the core's `offer_curves` pieces (its quadratic cost cut into `segments` equal pieces
  at their midpoint prices, tie-broken; a piecewise-linear cost row its own pieces, given the case's gencost rows as
  the core's OPF gives them), with Pmin held fixed at the core's `offer_cost` there;
- each bus's load is Pd + Gs + base·Pbusinj, as the OPF's balance rows have it;
- each rated branch is two rows (both directions) on the core's PTDF (`engine/sensitivity.ptdf_matrix`, referenced
  to the case's slack bus), with F0 = base·Pfinj and a slack at the OPF's `VIOLATION_PENALTY`.
"""
from __future__ import annotations

from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent / "case118"
TIGHT = {7: 0.80, 50: 0.75, 37: 0.85, 35: 0.80, 96: 0.85, 106: 0.80}  # branch row -> share of its unconstrained flow


def load_case():
    """The case, from `case118/case118.m` (git-ignored: MATPOWER's case files are fetched on demand and never
    redistributed, as the core's docs/data.md says); the test skips, naming how to get it, when it is absent."""
    from chatlmp.cases.builtin import MatpowerProvider

    path = HERE / "case118.m"
    if not path.is_file():
        import pytest

        pytest.skip(f"IEEE 118 is not in {path}: fetch the public cases with `chatlmp cases fetch` and copy "
                    "cases/ieee118/case118.m from the data folder there (it is git-ignored, never committed)")
    prov = MatpowerProvider("ieee118", "IEEE 118-bus", "case118.m", "")
    prov.path = path
    return prov.load()


def rated_case():
    """The case with ratings: 1.25 × the unconstrained OPF flow (at least 60 MW) on every branch, and the TIGHT
    branches below their unconstrained flow, so several limits bind."""
    from chatlmp.engine.network import topology
    from chatlmp.engine.opf import solve_dc_opf
    from chatlmp.model.case import RATE_A

    case = load_case()
    topo = topology(case)
    case.branch[:, RATE_A] = 1e5
    r = solve_dc_opf(case, topo)
    f = np.abs(r.pf)
    rate = np.maximum(1.25 * f, 60.0)
    for k, share in TIGHT.items():
        rate[k] = share * f[k]
    case.branch[:, RATE_A] = np.round(rate, 3)
    return case, topology(case)


def bus_name(case, b: int) -> str:
    return f"b{int(case.bus_ids[b])}"


def to_problem(case, topo, *, areas=None, links=(), loss=None, offset=None, segments: int = 4, rows: bool = True):
    """The case as a clearing problem. `areas`: bus index -> area id (default: one area "A"); `links`: LinkSpecs
    between them; `loss`: bus index -> ℓ; `offset`: area -> MW."""
    from chatlmp.engine.dcpf import DCSolver
    from chatlmp.engine.network import make_bdc
    from chatlmp.engine.sensitivity import ptdf_matrix
    from chatlmp.model.case import GS, PD, PMAX, PMIN, RATE_A
    from chatlmp.model.costs import offer_cost, offer_curves, quadratic_coeffs

    from chatlmp_markets.clearing import AreaSpec, Node, Offer, Problem, Row, Segment

    base = case.base_mva
    m = make_bdc(case, topo)
    area_of = areas or {b: "A" for b in range(case.nb)}
    p = Problem()
    for a in sorted(set(area_of.values())):
        p.add_area(AreaSpec(a, offset=(offset or {}).get(a, 0.0)))
    live = np.flatnonzero(topo.live)
    load = case.bus[:, PD] + case.bus[:, GS] + base * np.asarray(m.Pbusinj).ravel()
    for b in live:
        p.add_node(Node(bus_name(case, b), area_of[b], loss=(loss or {}).get(b, 0.0), load=float(load[b])))
    gens = np.flatnonzero(topo.gen_on & topo.live[topo.gen_bus])
    c2, c1 = quadratic_coeffs(case.gencost, case.ng)
    lo = np.minimum(case.gen[gens, PMIN], case.gen[gens, PMAX])
    hi = case.gen[gens, PMAX]
    # the core's pieces per unit and piece (a piecewise-linear cost row offered as its own pieces, as the core's
    # `offer_curves` does), and its cost at Pmin above 0 MW, both read from the same gencost rows the core's OPF reads
    gc = case.gencost[gens]
    width, slope = offer_curves(c1[gens], c2[gens], lo, hi, segments, gencost=gc)
    at_min = offer_cost(c1[gens], c2[gens], lo, gc)
    for k, g in enumerate(gens):
        segs = tuple(Segment(float(width[k, s]), float(slope[k, s])) for s in range(width.shape[1]) if width[k, s] > 0)
        p.add_offer(Offer(f"g{g}", bus_name(case, topo.gen_bus[g]), segments=segs, min_mw=float(lo[k]),
                          max_mw=float(hi[k]), min_cost=float(at_min[k])))
    for l in links:
        p.add_link(l)
    if rows:
        P = ptdf_matrix(DCSolver(case, topo))
        rate = case.branch[:, RATE_A]
        mon = np.flatnonzero(topo.branch_on & (rate > 0) & topo.live[topo.f])
        pfinj = base * np.asarray(m.Pfinj).ravel()
        from chatlmp_markets.clearing import branch_rows

        for l in mon:
            sf = {bus_name(case, b): float(P[l, b]) for b in live if P[l, b] != 0.0}
            p.add_rows(branch_rows(f"br{l}", sf, float(rate[l]), f0=float(pfinj[l]), penalty="viol"))
    return p


def opf_penalty():
    from chatlmp.engine.opf import VIOLATION_PENALTY

    from chatlmp_markets.model import PenaltyClass

    return PenaltyClass("viol", ((0, VIOLATION_PENALTY),), "margin_mw")
