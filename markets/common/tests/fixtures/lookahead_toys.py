"""Small look-ahead cases: a builder and a brute force that does not use the LP.

A case is a few intervals with one load, two ramp-limited units A and B, and a flexible unit C. Every number is a whole
MW and every ramp a whole MW per interval, so the time-coupled problem has a whole-MW optimum (the ramp rows are
differences of two variables and the balance fixes C). The brute force enumerates A and B on the 1 MW grid by dynamic
programming and reads prices by finite differences in the first interval's load.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from chatlmp_markets.clearing import Curve, Lookahead, Node, Offer, Problem, Ramp, State

INF = math.inf
TIE = 1e-7


@dataclass(frozen=True)
class Unit:
    blocks: tuple[tuple[int, float], ...]  # (MW, $/MWh), cheapest first
    up: float = INF     # MW/min
    down: float = INF   # MW/min
    prior: int | None = None

    @property
    def max(self) -> int:
        return int(sum(w for w, _ in self.blocks))


@dataclass(frozen=True)
class Case:
    a: Unit
    b: Unit
    c: Unit
    loads: tuple[int, ...]
    minutes: tuple[int, ...]

    def with_load0(self, load: int) -> Case:
        return Case(self.a, self.b, self.c, (load, *self.loads[1:]), self.minutes)


def problem(case: Case, t: int, load: float | None = None) -> Problem:
    p = Problem(hours=case.minutes[t] / 60.0)
    p.add_area("A")
    p.add_node(Node("n", "A", load=float(case.loads[t] if load is None else load)))
    for name, u in (("a", case.a), ("b", case.b), ("c", case.c)):
        p.add_offer(Offer(name, "n", Curve.blocks(list(u.blocks))))
    return p


def lookahead(case: Case) -> Lookahead:
    ramps, prior = [], {}
    for name, u in (("a", case.a), ("b", case.b)):
        if u.up < INF or u.down < INF:
            ramps.append(Ramp(name, u.up if u.up < INF else 1e6, u.down if u.down < INF else 1e6))
        if u.prior is not None:
            prior[name] = float(u.prior)
    return Lookahead([problem(case, t) for t in range(len(case.loads))], ramps=ramps, initial=State(dispatch=prior))


def _cost(u: Unit) -> np.ndarray:
    out, mw, total = [0.0], 0, 0.0
    for w, price in u.blocks:
        for _ in range(int(w)):
            mw += 1
            total += price
            out.append(total)
    return np.asarray(out, float)


def _window(u: Unit, before: int, minutes: int) -> tuple[int, int]:
    up = u.max if u.up == INF else int(round(u.up * minutes))
    down = u.max if u.down == INF else int(round(u.down * minutes))
    return max(0, before - down), min(u.max, before + up)


@dataclass
class Brute:
    objective: float
    dispatch: list[dict[str, int]]
    unique: bool


def brute(case: Case) -> Brute:
    """The optimum of the horizon by exhaustive search on the 1 MW grid (no LP)."""
    a, b, c = case.a, case.b, case.c
    ca, cb, cc = _cost(a), _cost(b), _cost(c)
    n = len(case.loads)
    fa, fb = np.arange(a.max + 1), np.arange(b.max + 1)
    A, B = np.meshgrid(fa, fb, indexing="ij")
    F: list[np.ndarray] = [np.zeros(0)] * n
    for t in reversed(range(n)):
        mw_c = case.loads[t] - A - B
        ok = (mw_c >= 0) & (mw_c <= c.max)
        cost = np.full(A.shape, INF)
        cost[ok] = (case.minutes[t] / 60.0) * (ca[A[ok]] + cb[B[ok]] + cc[mw_c[ok]])
        if t < n - 1:
            nxt = F[t + 1]
            future = np.full(A.shape, INF)
            for i in range(A.shape[0]):
                a0, a1 = _window(a, i, case.minutes[t + 1])
                for j in range(A.shape[1]):
                    if cost[i, j] == INF:
                        continue
                    b0, b1 = _window(b, j, case.minutes[t + 1])
                    future[i, j] = nxt[a0:a1 + 1, b0:b1 + 1].min()
            cost = cost + future
        F[t] = cost
    a0, a1 = (0, a.max) if a.prior is None else _window(a, a.prior, case.minutes[0])
    b0, b1 = (0, b.max) if b.prior is None else _window(b, b.prior, case.minutes[0])
    F0 = F[0]
    win = F0[a0:a1 + 1, b0:b1 + 1]
    best = float(win.min())
    if not math.isfinite(best):
        return Brute(INF, [], False)
    # walk the optimum forward
    unique = int((win <= best + TIE).sum()) == 1
    i, j = np.unravel_index(int(win.argmin()), win.shape)
    i, j = int(i) + a0, int(j) + b0
    path = [dict(a=i, b=j, c=case.loads[0] - i - j)]
    for t in range(1, n):
        ai0, ai1 = _window(a, i, case.minutes[t])
        bj0, bj1 = _window(b, j, case.minutes[t])
        w = F[t][ai0:ai1 + 1, bj0:bj1 + 1]
        b_w = float(w.min())
        unique = unique and int((w <= b_w + TIE).sum()) == 1
        ii, jj = np.unravel_index(int(w.argmin()), w.shape)
        i, j = int(ii) + ai0, int(jj) + bj0
        path.append(dict(a=i, b=j, c=case.loads[t] - i - j))
    return Brute(best, path, unique)


def brute_price(case: Case) -> tuple[float, float]:
    """(left, right) derivatives of the optimal cost in the first interval's load, in $/MWh of that interval."""
    h0 = case.minutes[0] / 60.0
    v = brute(case).objective
    down = brute(case.with_load0(case.loads[0] - 1)).objective
    up = brute(case.with_load0(case.loads[0] + 1)).objective
    return (v - down) / h0, (up - v) / h0
