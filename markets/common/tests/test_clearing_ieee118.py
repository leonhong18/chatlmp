"""The clearing core's gates on IEEE 118 (fixtures/ieee118.py):
- a single lossless area reproduces the core's `engine/opf.py` LMPs on the same case to 1e-6;
- the case split into two areas solves with consistent prices.

"Consistent" is checked four ways: (1) an unconstrained lossless transfer between the two areas reproduces the
one-area prices exactly; (2) a binding transfer limit gives the same LMPs as one area with the equivalent interface
row (net export ≤ the limit), with the price spread equal to the link's shadow price and to the interface dual;
(3) with exogenous loss factors and loss offsets, every offer piece is dispatched consistently with its node's
assembled price (KKT: full below it, empty above it, partial at it), each balance row holds with the lossy
coefficients, and the components sum to the LMP; (4) re-expressing each area against its own reference bus leaves
every LMP unchanged and puts that bus's price in the energy component.
"""
from __future__ import annotations

import numpy as np
import pytest

import ieee118 as T

from chatlmp_markets.clearing import LinkSpec, Row, SolveOptions, assemble, identity_residual


@pytest.fixture(scope="module")
def rated():
    return T.rated_case()


@pytest.fixture(scope="module")
def opts():
    return SolveOptions(classes=[T.opf_penalty()])


def names(case):
    return [T.bus_name(case, b) for b in range(case.nb)]


def split(case):
    """West (bus numbers up to 59) and East (the rest): both have generation, joined by AC ties."""
    return {b: ("W" if case.bus_ids[b] <= 59 else "E") for b in range(case.nb)}


def test_single_lossless_area_reproduces_the_core_opf_lmps(rated, opts):
    from chatlmp.engine.opf import solve_dc_opf

    case, topo = rated
    r = solve_dc_opf(case, topo)
    assert r.status == "Optimal" and int((r.mu > 0).sum()) >= 4, "the rated case must congest"
    s = T.to_problem(case, topo).solve(opts)
    assert s.ok
    lmp = np.array([s.lmp(n) for n in names(case)])
    assert np.max(np.abs(lmp - r.lmp)) < 1e-6
    assert max(r.lmp) - min(r.lmp) > 3.0  # the prices really separate
    assert s.objective == pytest.approx(r.objective, rel=1e-9)
    pg = np.array([s.dispatch[f"g{g}"] for g in range(case.ng)])
    assert np.max(np.abs(pg - r.pg)) < 1e-6
    # shadow prices: the OPF's per-branch μ against the binding direction's row
    for l in np.flatnonzero(r.mu > 0):
        row = f"br{l}:+" if r.mu_dir[l] > 0 else f"br{l}:-"
        assert s.mu[row] == pytest.approx(r.mu[l], abs=1e-6)
    assert s.lam["A"] == pytest.approx(r.lam, abs=1e-6)
    # the definition rows' duals are the same LMPs
    for n, v in s.node_price.items():
        assert v == pytest.approx(s.lmp(n), abs=1e-9)
    # no penalty prices anything
    assert not any(s.penalty_priced.values())


def test_piecewise_linear_costs_reproduce_the_core_opf_too(rated, opts):
    """The core offers a piecewise-linear (model 1) cost row as its own pieces, each at its own
    slope, where it used to take the curve's mean slope. Six units of the rated IEEE 118 get a convex three-point curve
    (Pmin, the midpoint and Pmax, the polynomial's own costs there), so the case mixes both models; the fixture, given
    the case's gencost rows, writes them as the core's OPF does: the same LMPs to 1e-6, dispatch and objective."""
    import dataclasses

    from chatlmp.engine.opf import solve_dc_opf
    from chatlmp.model.case import PMAX, PMIN
    from chatlmp.model.costs import quadratic_coeffs

    case, topo = rated
    c2, c1 = quadratic_coeffs(case.gencost, case.ng)
    gc = np.zeros((case.ng, 4 + 2 * 3))
    gc[:, : case.gencost.shape[1]] = case.gencost
    stepped = [g for g in np.argsort(-case.gen[:, PMAX])[:6]]
    for g in stepped:
        lo, hi = float(min(case.gen[g, PMIN], case.gen[g, PMAX])), float(case.gen[g, PMAX])
        xs = [lo, (lo + hi) / 2, hi]
        gc[g] = [1, 0, 0, 3, *[v for x in xs for v in (x, c2[g] * x * x + c1[g] * x)]]
    pwl = dataclasses.replace(case, gencost=gc)
    r = solve_dc_opf(pwl, topo)
    assert r.status == "Optimal"
    s = T.to_problem(pwl, topo).solve(opts)
    assert s.ok
    lmp = np.array([s.lmp(n) for n in names(pwl)])
    assert np.max(np.abs(lmp - r.lmp)) < 1e-6
    assert s.objective == pytest.approx(r.objective, rel=1e-9)
    pg = np.array([s.dispatch[f"g{g}"] for g in range(pwl.ng)])
    assert np.max(np.abs(pg - r.pg)) < 1e-6
    # the stepped units really are offered differently from their polynomial: two pieces, not four
    p = T.to_problem(pwl, topo)
    assert all(len(p.offers[f"g{g}"].segments) == 2 for g in stepped if case.gen[g, PMAX] > case.gen[g, PMIN])


def test_two_areas_with_an_unconstrained_tie_reproduce_the_one_area_prices(rated, opts):
    case, topo = rated
    one = T.to_problem(case, topo).solve(opts)
    two = T.to_problem(case, topo, areas=split(case),
                       links=[LinkSpec("tie", "ac_transfer", "W", "E", 1e5, 1e5)]).solve(opts)
    assert two.ok
    assert two.lam["W"] == pytest.approx(two.lam["E"], abs=1e-9)
    for n in names(case):
        assert two.lmp(n) == pytest.approx(one.lmp(n), abs=1e-6)
    west = sum(one.injection[T.bus_name(case, b)] for b, a in split(case).items() if a == "W")
    assert two.flows["tie"] == pytest.approx(west, abs=1e-6)  # the transfer is the physical net export


def test_a_binding_tie_limit_prices_like_the_equivalent_interface_row(rated, opts):
    case, topo = rated
    area = split(case)
    one = T.to_problem(case, topo).solve(opts)
    west = sum(one.injection[T.bus_name(case, b)] for b, a in area.items() if a == "W")
    lim = round(0.6 * abs(west), 3)
    two = T.to_problem(case, topo, areas=area, links=[LinkSpec("tie", "ac_transfer", "W", "E", lim, lim)]).solve(opts)
    assert two.ok
    assert abs(two.flows["tie"]) == pytest.approx(lim, abs=1e-6)
    p1 = T.to_problem(case, topo)
    sgn = float(np.sign(west))
    p1.add_row(Row("interface", {T.bus_name(case, b): sgn for b, a in area.items() if a == "W"}, lim,
                   kind="aggregate"))
    iface = p1.solve(opts)
    for n in names(case):
        assert two.lmp(n) == pytest.approx(iface.lmp(n), abs=1e-6)
    spread = two.lam["E"] - two.lam["W"]
    assert abs(spread) > 1.0
    assert spread == pytest.approx(two.link_mu["tie"], abs=1e-6)  # μ ≥ 0 when the W→E limit binds
    assert abs(spread) == pytest.approx(iface.eta["interface"], abs=1e-6)
    assert two.objective == pytest.approx(iface.objective, rel=1e-9)


def test_lossy_two_area_prices_are_consistent_with_the_dispatch(rated, opts):
    case, topo = rated
    area = split(case)
    rng = np.random.default_rng(118)
    loss = {b: float(rng.uniform(-0.03, 0.05)) for b in range(case.nb)}
    loss[int(topo.ref)] = 0.0
    lim = 400.0
    offset = {"W": 35.0, "E": 42.0}
    p = T.to_problem(case, topo, areas=area, links=[LinkSpec("tie", "ac_transfer", "W", "E", lim, lim)], loss=loss,
                     offset=offset)
    s = p.solve(opts)
    assert s.ok
    pr = assemble(s)
    assert identity_residual(pr) < 1e-9
    for n, comp in pr.items():
        a = p.nodes[n].area
        assert comp["energy"] == pytest.approx(s.lam[a])
        assert comp["loss"] == pytest.approx(-s.lam[a] * p.nodes[n].loss)
        assert comp["lmp"] == pytest.approx(s.lmp(n), abs=1e-9)
    # KKT on every offer piece at its node's assembled price
    for o in p.offers.values():
        price = pr[o.node]["lmp"]
        x = s.dispatch[o.id] - o.lo
        for seg in o.pieces():
            take = min(max(x, 0.0), seg.width)
            x -= seg.width
            if seg.price < price - 1e-6:
                assert take == pytest.approx(seg.width, abs=1e-6)
            elif seg.price > price + 1e-6:
                assert take == pytest.approx(0.0, abs=1e-6)
    # each balance row holds with the lossy coefficients and the loss offset
    for a in ("W", "E"):
        lhs = sum((1 - p.nodes[n].loss) * s.injection[n] for n in p.nodes if p.nodes[n].area == a)
        lhs += (-1.0 if a == "W" else 1.0) * s.flows["tie"]
        assert lhs == pytest.approx(offset[a], abs=1e-6)
    # losses move prices: the lossy run differs from the lossless one
    lossless = T.to_problem(case, topo, areas=area, links=[LinkSpec("tie", "ac_transfer", "W", "E", lim, lim)]).solve(opts)
    assert max(abs(s.lmp(n) - lossless.lmp(n)) for n in p.nodes) > 0.5


def test_reexpressing_each_area_against_its_own_reference_bus_keeps_every_lmp(rated, opts):
    case, topo = rated
    area = split(case)
    rng = np.random.default_rng(7)
    loss = {b: float(rng.uniform(-0.02, 0.04)) for b in range(case.nb)}
    p = T.to_problem(case, topo, areas=area, links=[LinkSpec("tie", "ac_transfer", "W", "E", 400.0, 400.0)],
                     loss=loss)
    s = p.solve(opts)
    refs = {"W": {"b12": 1.0}, "E": {"b80": 1.0}}
    base = assemble(s)
    moved = assemble(s, references=refs)
    for n in p.nodes:
        assert moved[n]["lmp"] == pytest.approx(base[n]["lmp"], abs=1e-9)
    for a, w in refs.items():
        (bus,) = w
        assert moved[bus]["energy"] == pytest.approx(base[bus]["lmp"], abs=1e-9)
        assert moved[bus]["loss"] == pytest.approx(0.0, abs=1e-9)
        assert moved[bus]["congestion"] == pytest.approx(0.0, abs=1e-9)
    # a load-weighted reference: the energy price is the weighted LMP
    w = {n: p.nodes[n].load for n in p.nodes if p.nodes[n].area == "E" and p.nodes[n].load > 0}
    lw = assemble(s, references={"E": w})
    tot = sum(w.values())
    assert lw["b80"]["energy"] == pytest.approx(sum(v / tot * base[n]["lmp"] for n, v in w.items()), abs=1e-9)
    assert identity_residual(lw) < 1e-9
