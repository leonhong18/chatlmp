"""The clearing core's gate: a synthetic two-area case joined by a lossy controllable DC link agrees with a brute-force
optimum, in cost and in both areas' prices.

The brute force does not use an LP. For a signed link flow f (A→B positive, loss taken at the receiving end), each
area must supply its load plus what it sends, less what it receives net of the link's loss; its cheapest cost is its
merit order. The total cost V(f) is piecewise linear in f, so its minimum sits on a breakpoint: an end of a loss
piece, a limit, zero, or a flow at which one area's quantity crosses one of its blocks' ends. Every such flow is
enumerated. Prices are the brute force's finite differences of the optimal cost with respect to each area's load
(the definition of λ), compared wherever the left and right derivatives agree.
"""
from __future__ import annotations

import itertools
import math

import numpy as np
import pytest

from chatlmp_markets.clearing import AreaSpec, Curve, LinkSpec, Node, Offer, Problem, ThreePart

INF = math.inf


# ---- the brute force -------------------------------------------------------------------------------------------
_MERIT: dict = {}


def merit(blocks, q, must=0.0, must_cost=0.0):
    """Cheapest cost of supplying q MW from (width, price) blocks after `must` MW already running."""
    q = q - must
    if q < -1e-9:
        return INF
    key = tuple(blocks)
    m = _MERIT.get(key)
    if m is None:
        o = sorted(blocks, key=lambda b: b[1])
        w = np.array([x[0] for x in o], float)
        pr = np.array([x[1] for x in o], float)
        m = _MERIT[key] = (np.r_[0.0, np.cumsum(w)], np.r_[0.0, np.cumsum(w * pr)], pr)
    cw, cc, pr = m
    q = max(q, 0.0)
    if q > cw[-1] + 1e-9:
        return INF
    k = min(int(np.searchsorted(cw, q, side="right")) - 1, len(pr) - 1)
    return must_cost + cc[k] + (q - cw[k]) * pr[k]


def loss_curve(pts):
    xs = np.array([p[0] for p in pts], float)
    ls = np.array([p[1] for p in pts], float)
    return xs, ls


def loss_of(pts, x):
    xs, ls = loss_curve(pts)
    if x <= xs[-1]:
        return float(np.interp(x, xs, ls))
    m = (ls[-1] - ls[-2]) / (xs[-1] - xs[-2])
    return float(ls[-1] + m * (x - xs[-1]))


def g_inv(pts, y, lim):
    """x >= 0 with x − loss(x) = y (delivered MW → sent MW)."""
    xs = np.r_[np.array([p[0] for p in pts], float), max(lim, pts[-1][0]) + 1.0]
    gs = np.array([x - loss_of(pts, x) for x in xs])
    return float(np.interp(y, gs, xs)) if gs[0] <= y <= gs[-1] else None


def V(c, f, load_a=None, load_b=None, commit=None):
    la = c["load_a"] if load_a is None else load_a
    lb = c["load_b"] if load_b is None else load_b
    x = abs(f)
    deliv = x - loss_of(c["loss"], x)
    qa, qb = (la + x, lb - deliv) if f >= 0 else (la - deliv, lb + x)
    ma, mca, blocks_a = 0.0, 0.0, list(c["a"])
    mb, mcb, blocks_b = 0.0, 0.0, list(c["b"])
    for k, u in enumerate(c.get("units_b", ())):
        if commit is not None and commit[k]:
            mb += u["min"]
            mcb += u["start"] + u["no_load"] + u["min"] * u["min_price"]
            blocks_b += u["blocks"]
    return merit(blocks_a, qa, ma, mca) + merit(blocks_b, qb, mb, mcb)


def candidates(c, load_a, load_b, commit=None):
    bounds_a = np.cumsum([0.0] + [w for w, _ in sorted(c["a"], key=lambda b: b[1])])
    blocks_b = list(c["b"])
    must_b = 0.0
    for k, u in enumerate(c.get("units_b", ())):
        if commit is not None and commit[k]:
            must_b += u["min"]
            blocks_b += u["blocks"]
    bounds_b = must_b + np.cumsum([0.0] + [w for w, _ in sorted(blocks_b, key=lambda b: b[1])])
    out = {0.0, c["lim_ab"], -c["lim_ba"]}
    out |= {x for x, _ in c["loss"]} | {-x for x, _ in c["loss"]}
    for ba in bounds_a:
        out.add(ba - load_a)                      # f >= 0: A supplies load_a + f
        x = g_inv(c["loss"], load_a - ba, c["lim_ba"])
        if x is not None:
            out.add(-x)                           # f < 0: A supplies load_a − g(x)
    for bb in bounds_b:
        out.add(-(bb - load_b))                   # f < 0: B supplies load_b + x
        x = g_inv(c["loss"], load_b - bb, c["lim_ab"])
        if x is not None:
            out.add(x)                            # f >= 0: B supplies load_b − g(f)
    return [f for f in out if -c["lim_ba"] - 1e-9 <= f <= c["lim_ab"] + 1e-9]


def brute(c, load_a=None, load_b=None):
    la = c["load_a"] if load_a is None else load_a
    lb = c["load_b"] if load_b is None else load_b
    combos = list(itertools.product((0, 1), repeat=len(c.get("units_b", ())))) or [None]
    best = (INF, None, None)
    for commit in combos:
        for f in candidates(c, la, lb, commit):
            v = V(c, f, la, lb, commit)
            if v < best[0] - 1e-9:
                best = (v, f, commit)
    return best


def brute_price(c, area, commit, eps=1e-4):
    """(left, right) derivative of the optimal cost with respect to one area's load, commitment held."""
    def opt(da):
        la = c["load_a"] + (da if area == "A" else 0.0)
        lb = c["load_b"] + (da if area == "B" else 0.0)
        return min(V(c, f, la, lb, commit) for f in candidates(c, la, lb, commit))
    v0 = opt(0.0)
    return (v0 - opt(-eps)) / eps, (opt(eps) - v0) / eps


# ---- the cases -------------------------------------------------------------------------------------------------
def case(seed: int, units: bool = False) -> dict:
    rng = np.random.default_rng(seed)

    def blocks(n, lo, hi):
        return [(float(rng.uniform(20, 120)), float(round(rng.uniform(lo, hi), 2))) for _ in range(n)]

    a, b = blocks(int(rng.integers(3, 6)), 5, 60), blocks(int(rng.integers(3, 6)), 15, 90)
    m1 = float(rng.uniform(0.0, 0.04))
    m2 = m1 + float(rng.uniform(0.0, 0.06))
    x1 = float(rng.uniform(20, 80))
    x2 = x1 + float(rng.uniform(40, 150))
    c = {"a": a, "b": b, "load_a": float(rng.uniform(0.2, 0.7) * sum(w for w, _ in a)),
         "load_b": float(rng.uniform(0.2, 0.7) * sum(w for w, _ in b)),
         "lim_ab": float(rng.uniform(30, 200)), "lim_ba": float(rng.uniform(30, 200)),
         "loss": [(0.0, 0.0), (x1, m1 * x1), (x2, m1 * x1 + m2 * (x2 - x1))]}
    if units:
        c["units_b"] = [{"min": float(rng.uniform(10, 40)), "min_price": float(round(rng.uniform(10, 30), 2)),
                         "start": float(rng.uniform(0, 600)), "no_load": float(rng.uniform(0, 300)),
                         "blocks": blocks(2, 10, 35)} for _ in range(2)]
    return c


def problem(c, load_a=None, load_b=None) -> Problem:
    p = Problem()
    p.add_area(AreaSpec("A"))
    p.add_area(AreaSpec("B"))
    p.add_node(Node("a", "A", load=c["load_a"] if load_a is None else load_a))
    p.add_node(Node("b", "B", load=c["load_b"] if load_b is None else load_b))
    for k, (w, pr) in enumerate(c["a"]):
        p.add_offer(Offer(f"a{k}", "a", Curve.blocks([(w, pr)])))
    for k, (w, pr) in enumerate(c["b"]):
        p.add_offer(Offer(f"b{k}", "b", Curve.blocks([(w, pr)])))
    for k, u in enumerate(c.get("units_b", ())):
        top = u["min"] + sum(w for w, _ in u["blocks"])
        p.add_offer(Offer(f"u{k}", "b", Curve.blocks(sorted(u["blocks"], key=lambda x: x[1]), start=u["min"]),
                          max_mw=top,
                          three_part=ThreePart(u["start"], u["no_load"], u["min"], u["min"] * u["min_price"])))
    p.add_link(LinkSpec("dc", "dc", "A", "B", c["lim_ab"], c["lim_ba"], loss=tuple(map(tuple, c["loss"]))))
    return p


SEEDS = range(40)


@pytest.mark.parametrize("seed", SEEDS)
def test_two_area_lossy_dc_link_agrees_with_the_brute_force(seed):
    c = case(seed)
    v, f, _ = brute(c)
    assert math.isfinite(v)
    s = problem(c).solve()
    assert s.ok, s.status
    assert s.objective == pytest.approx(v, rel=1e-9, abs=1e-6)
    # the solution is feasible and its cost is its own: the brute force's V at the LP's flow
    assert V(c, s.flows["dc"]) == pytest.approx(s.objective, rel=1e-9, abs=1e-6)
    assert s.link_loss["dc"] == pytest.approx(loss_of(c["loss"], abs(s.flows["dc"])), abs=1e-7)
    for area in ("A", "B"):
        left, right = brute_price(c, area, None)
        lam = s.lam[area]
        if abs(right - left) < 1e-6:
            assert lam == pytest.approx(right, abs=1e-5), (area, left, right)
        else:  # a degenerate price: any value between the one-sided derivatives is a valid dual
            assert left - 1e-5 <= lam <= right + 1e-5, (area, left, right, lam)


def test_the_cases_exercise_both_directions_limits_and_loss_pieces():
    flows, at_limit, interior = [], 0, 0
    for seed in SEEDS:
        c = case(seed)
        s = problem(c).solve()
        flows.append(s.flows["dc"])
        if abs(s.flows["dc"]) >= min(c["lim_ab"], c["lim_ba"]) - 1e-6 and abs(s.link_mu["dc"]) > 1e-6:
            at_limit += 1
        if abs(s.link_mu["dc"]) < 1e-9 and abs(s.flows["dc"]) > 1e-6:
            interior += 1
    assert min(flows) < 0 < max(flows)
    assert at_limit >= 3 and interior >= 3


def test_link_shadow_price_is_the_price_spread_net_of_marginal_loss():
    for seed in SEEDS:
        c = case(seed)
        s = problem(c).solve()
        f = s.flows["dc"]
        if abs(f) < 1e-6:
            continue
        lk = problem(c).links["dc"]
        pieces = lk.pieces(1 if f > 0 else -1)
        # the marginal loss at the flow, unless the flow sits on a piece boundary (then the spread is degenerate)
        edges = np.cumsum([w for w, _ in pieces])
        if np.min(np.abs(edges - abs(f))) < 1e-6:
            continue
        m = pieces[int(np.searchsorted(edges, abs(f)))][1]
        send, recv = ("A", "B") if f > 0 else ("B", "A")
        spread = s.lam[recv] * (1 - m) - s.lam[send]
        assert spread == pytest.approx(np.sign(f) * s.link_mu["dc"], abs=1e-6)


@pytest.mark.parametrize("seed", range(12))
def test_three_part_offers_mip_agrees_with_the_brute_force_and_prices_follow_the_fixed_commitment(seed):
    c = case(100 + seed, units=True)
    v, f, commit = brute(c)
    s = problem(c).solve()
    assert s.ok, s.status
    assert s.objective == pytest.approx(v, rel=1e-9, abs=1e-6)
    assert "dispatch: coarse (MIP)" in s.info["passes"] and "dispatch: fixed integers" in s.info["passes"]
    got = tuple(s.commitment[f"u{k}"] for k in range(2))
    # alternative optima can commit differently at equal cost; price the commitment the solve chose
    assert V(c, s.flows["dc"], commit=got) == pytest.approx(v, rel=1e-9, abs=1e-6)
    for area in ("A", "B"):
        left, right = brute_price(c, area, got)
        lam = s.lam[area]
        if abs(right - left) < 1e-6:
            assert lam == pytest.approx(right, abs=1e-5)
        else:
            assert left - 1e-5 <= lam <= right + 1e-5


def test_negative_prices_do_not_burn_energy_on_the_lossy_link():
    """With must-take supply at a negative price, an LP can carry flow both ways at once to waste it as loss. The
    auto rule detects that and re-solves with a direction binary; the result equals the brute force, which only
    knows one signed flow."""
    c = {"a": [(400.0, -50.0)], "b": [(200.0, 30.0)], "load_a": 100.0, "load_b": 120.0,
         "lim_ab": 150.0, "lim_ba": 150.0, "loss": [(0.0, 0.0), (50.0, 2.0), (150.0, 12.0)]}
    p = problem(c)
    s = p.solve()
    v, f, _ = brute(c)
    assert s.ok
    assert s.info["circulation_resolved"] == ["dc"]
    assert s.objective == pytest.approx(v, abs=1e-6)
    assert s.flows["dc"] == pytest.approx(f, abs=1e-6)
    # with the binary forbidden, the LP does burn energy (cheaper than the physical optimum)
    p2 = problem(c)
    p2.links["dc"] = LinkSpec("dc", "dc", "A", "B", 150.0, 150.0, loss=tuple(map(tuple, c["loss"])), exclusive=False)
    s2 = p2.solve()
    assert s2.objective < v - 1.0


def sloped_case(seed):
    rng = np.random.default_rng(500 + seed)
    a = [((0.0, float(rng.uniform(8, 15))), (float(rng.uniform(150, 250)), float(rng.uniform(40, 70))))]
    b = [((0.0, float(rng.uniform(20, 30))), (float(rng.uniform(100, 200)), float(rng.uniform(60, 120))))]
    return {"a_curves": a, "b_curves": b, "load_a": float(rng.uniform(40, 120)), "load_b": float(rng.uniform(60, 140)),
            "lim_ab": float(rng.uniform(40, 120)), "lim_ba": float(rng.uniform(40, 120)),
            "loss": [(0.0, 0.0), (40.0, 0.8), (120.0, 4.0)]}


@pytest.mark.parametrize("seed", range(6))
def test_sloped_offers_agree_with_a_fine_brute_force_to_the_cutters_tolerance(seed):
    """Linear-price (sloped) curves through the two-pass cutter, against the brute force on the same curves cut into
    0.01 MW blocks: prices within the cutter's half a cent, cost within a cent per MW traded."""
    c = sloped_case(seed)
    fine = dict(c)
    for side in ("a", "b"):
        blocks = []
        for pts in c[f"{side}_curves"]:
            seg = Curve(pts, "slope").segments(0.0, pts[-1][0])
            for sgm in seg:
                n = int(math.ceil(sgm.width / 0.01))
                cuts = np.linspace(0, sgm.width, n + 1)
                blocks += [(float(w), float(sgm.price + sgm.slope * m))
                           for w, m in zip(np.diff(cuts), 0.5 * (cuts[1:] + cuts[:-1]))]
        fine[side] = blocks
    p = Problem()
    p.add_area("A")
    p.add_area("B")
    p.add_node("a", "A", load=c["load_a"])
    p.add_node("b", "B", load=c["load_b"])
    for side in ("a", "b"):
        for k, pts in enumerate(c[f"{side}_curves"]):
            p.add_offer(Offer(f"{side}{k}", side, Curve(pts, "slope")))
    p.add_link(LinkSpec("dc", "dc", "A", "B", c["lim_ab"], c["lim_ba"], loss=tuple(c["loss"])))
    s = p.solve()
    assert s.ok
    assert "dispatch: fine" in s.info["passes"]
    lo, hi = -c["lim_ba"], c["lim_ab"]
    for _ in range(200):  # ternary search: V is convex in f
        m1, m2 = lo + (hi - lo) / 3, hi - (hi - lo) / 3
        if V(fine, m1) <= V(fine, m2):
            hi = m2
        else:
            lo = m1
    f_star = 0.5 * (lo + hi)
    v = V(fine, f_star)
    assert s.objective == pytest.approx(v, abs=0.01 * max(1.0, abs(f_star)))
    for area in ("A", "B"):
        eps = 0.05
        la, lb = c["load_a"], c["load_b"]

        def opt(d):
            g = dict(fine)
            g["load_a"], g["load_b"] = la + (d if area == "A" else 0), lb + (d if area == "B" else 0)
            lo_, hi_ = -c["lim_ba"], c["lim_ab"]
            for _ in range(200):
                m1, m2 = lo_ + (hi_ - lo_) / 3, hi_ - (hi_ - lo_) / 3
                if V(g, m1) <= V(g, m2):
                    hi_ = m2
                else:
                    lo_ = m1
            return V(g, 0.5 * (lo_ + hi_))
        price = (opt(eps) - opt(-eps)) / (2 * eps)
        assert s.lam[area] == pytest.approx(price, abs=0.011)
