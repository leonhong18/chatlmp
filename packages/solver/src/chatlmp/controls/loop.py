"""The outer control loop, on any AC solver behind `ACNetwork` (see the package docstring)."""
from __future__ import annotations

import math
import time
from dataclasses import dataclass
from typing import Any, Protocol

import numpy as np
import scipy.sparse as sp
import scipy.sparse.linalg as spla

from .devices import ControlResult, Controls, ControlState

TOL = 1e-6  # p.u.: a controlled voltage this far outside its band counts as outside
TOL_CONT = 1e-5  # p.u.: a continuous device stops within this of its band
SAFETY = 0.8  # share of the gap one jump of a discrete device may cover
ON_GRID = 1e-3  # a tap within this share of a step of a tap position is at that position
MAX_ROUNDS = 40
MAX_ADJOINT = 256  # controlled buses of discrete devices per round whose sensitivity is computed; the others step once
BACKTRACK = 4  # halvings of a round's moves when its re-solve diverges


@dataclass
class Solved:
    """One AC solution, in the controls' bus indexing (case rows)."""

    converged: bool
    V: np.ndarray  # complex bus voltages (p.u.)
    Y: sp.spmatrix  # bus admittance matrix (p.u.) at the positions solved
    pv: np.ndarray  # buses whose voltage magnitude a generator holds (not at a reactive limit)
    pq: np.ndarray  # buses with both P and Q given (the reference buses are neither)
    live: np.ndarray  # bool per bus: energized
    raw: Any = None  # the solver's own result

    @property
    def vm(self) -> np.ndarray:
        return np.where(self.live, np.abs(self.V), 0.0)

    @property
    def held(self) -> np.ndarray:
        """Bool per bus: its voltage magnitude is not free (a reference or a regulating generator)."""
        free = np.zeros(len(self.V), dtype=bool)
        free[self.pq] = True
        return self.live & ~free


class ACNetwork(Protocol):
    """What the loop needs from an AC model whose devices are those of `Controls` (case rows for buses)."""

    base_mva: float  # MVA base of `Solved.Y` (the MVAr of a shunt position divide by it)

    def solve(self, state: ControlState, warm: Solved | None) -> Solved:
        """Solve at the tap ratios and shunt admittances of `state`; `warm` is the previous solution (None for the
        first solve, which must be the network as given)."""
        ...

    def tap_on(self) -> np.ndarray:
        """Bool per tap changer: its branch is in service."""
        ...

    def tap_terms(self, solved: Solved, i: np.ndarray) -> tuple:
        """(f, t, yff, yft, ytf, tap) of tap changers `i` at the solved positions: f is the bus on the tap side,
        yff, yft, ytf the two-port admittances (p.u.) with the tap included, tap the ratio."""
        ...


def run(net: ACNetwork, ctl: Controls, init: ControlState) -> tuple[Solved, ControlResult]:
    """Solve `net` with its controls acting. Returns the last converged solution (or the first, diverged one) and
    what the controls did."""
    first = net.solve(init, None)
    state = init.copy()
    taps, shunts = _Devices(ctl.n_ltc), _Devices(ctl.n_shunt)
    if not first.converged:
        return first, _finish(net, ctl, init, state, first, taps, shunts, False, 0, 0.0,
                              "the AC solve did not converge, so no control acted")
    sol, settled, message, rounds, ms = first, False, "", 0, 0.0
    for rnd in range(1, MAX_ROUNDS + 1):
        t0 = time.perf_counter()
        moves, stuck = _round(net, ctl, state, sol, taps, shunts)
        ms += (time.perf_counter() - t0) * 1e3
        if moves is None:
            if stuck:
                message = (f"{stuck} continuous shunt(s) outside their band could not move (no usable sensitivity at "
                           "their controlled bus); nothing else moves")
            else:
                settled = True
                message = ("every controlled voltage is inside its band" if rnd == 1
                           else "settled: nothing left to move")
            break
        prev = state.copy()
        state = ControlState(*moves)
        nxt = net.solve(state, sol)
        rounds = rnd
        for _ in range(BACKTRACK):  # a re-solve that diverges retries with the round's moves halved
            if nxt.converged:
                break
            half = _halfway(ctl, prev, state)
            if half is None:
                break
            state = half
            nxt = net.solve(state, sol)
        if not nxt.converged:
            state = prev  # keep the last converged solution and the positions it was solved at
            taps.restore()
            shunts.restore()
            rounds = rnd - 1  # this round's moves were discarded
            message = f"the re-solve after round {rnd}'s moves did not converge; kept the positions before them"
            break
        taps.recount(ctl, prev.tap, state.tap, True)
        shunts.recount(ctl, prev.b, state.b, False)
        sol = nxt
    else:
        message = f"stopped after {MAX_ROUNDS} rounds with devices still moving"
    return sol, _finish(net, ctl, init, state, sol, taps, shunts, settled, rounds, ms, message)


class _Devices:
    """Per-device bookkeeping of one kind (taps or shunts) across rounds."""

    def __init__(self, n: int):
        self.last = np.zeros(n, dtype=np.int64)  # direction of the last move (+1 up, −1 down, 0 none yet)
        self.reversals = np.zeros(n, dtype=np.int64)
        self.hunting = np.zeros(n, dtype=bool)
        self.moves = np.zeros(n, dtype=np.int64)
        self._saved: tuple = ()

    def save(self) -> None:
        self._saved = (self.last.copy(), self.reversals.copy(), self.hunting.copy(), self.moves.copy())

    def restore(self) -> None:
        self.last, self.reversals, self.hunting, self.moves = self._saved

    def recount(self, ctl: Controls, before: np.ndarray, after: np.ndarray, tap: bool) -> None:
        """Set this round's move counts from the positions actually solved (a backtrack may have shortened them)."""
        base = self._saved[3]
        for i in np.flatnonzero(np.abs(after - before) > 1e-12):
            if tap:
                self.moves[i] = base[i] + max(1, round(abs(after[i] - before[i]) / ctl.t_step[i]))
            elif ctl.s_cont[i]:
                self.moves[i] = base[i] + 1
            else:
                st = ctl.s_states[i]
                self.moves[i] = base[i] + max(1, int(np.sum((st > min(before[i], after[i]) + 1e-9)
                                                            & (st <= max(before[i], after[i]) + 1e-9))))
        for i in np.flatnonzero(np.abs(after - before) <= 1e-12):
            self.moves[i] = base[i]

    def turn(self, i: int, d: int) -> bool:
        """Record a move of device i in direction d; False when that makes it hunt (it then stays put)."""
        if self.last[i] and d != self.last[i]:
            self.reversals[i] += 1
            if self.reversals[i] >= 2:
                self.hunting[i] = True
                return False
        self.last[i] = d
        return True


def _halfway(ctl: Controls, a: ControlState, b: ControlState) -> ControlState | None:
    """Positions halfway from `a` toward `b` (whole steps and states for discrete devices, every moved device still
    moving at least one), or None when no move can shrink further."""
    tap, sh = b.tap.copy(), b.b.copy()
    shrunk = False
    for i in np.flatnonzero(np.abs(b.tap - a.tap) > 1e-12):
        k = round((b.tap[i] - a.tap[i]) / ctl.t_step[i])
        if k == 0:  # it moved less than half a step (off the tap grid onto it): nothing to halve
            continue
        h = int(math.copysign(max(1, abs(k) // 2), k))
        if h != k:
            tap[i], shrunk = a.tap[i] + h * ctl.t_step[i], True
    for i in np.flatnonzero(np.abs(b.b - a.b) > 1e-12):
        if ctl.s_cont[i]:
            sh[i], shrunk = 0.5 * (a.b[i] + b.b[i]), True
            continue
        st = ctl.s_states[i]
        between = st[(st > min(a.b[i], b.b[i]) + 1e-9) & (st < max(a.b[i], b.b[i]) - 1e-9)]
        if len(between):
            sh[i], shrunk = float(between[(len(between) - 1) // 2] if b.b[i] > a.b[i] else
                                  between[len(between) // 2]), True
    return ControlState(tap, sh) if shrunk else None


def _need(v, vmin, vmax, tol) -> np.ndarray:
    """+1 where the voltage is below its band, −1 above, 0 inside (a dead bus, v = 0, counts as inside)."""
    return np.where(v <= 0, 0, np.where(v < vmin - tol, 1, np.where(v > vmax + tol, -1, 0))).astype(np.int64)


def _round(net: ACNetwork, ctl: Controls, state: ControlState, sol: Solved, taps: _Devices, shunts: _Devices):
    """One round: ((new taps, new shunt admittances) or None when nothing moves, how many continuous shunts needed to
    move and could not)."""
    vm, held, live = sol.vm, sol.held, sol.live
    taps.save()
    shunts.save()
    t_act = net.tap_on() & live[ctl.t_bus] & ~held[ctl.t_bus] & ~taps.hunting
    # a shunt on a bus a generator holds only moves that generator's Q: it is held too
    s_act = live[ctl.s_bus] & live[ctl.s_ctrl] & ~held[ctl.s_ctrl] & ~held[ctl.s_bus] & ~shunts.hunting
    t_need = _need(vm[ctl.t_bus], ctl.t_vmin, ctl.t_vmax, TOL) * t_act
    s_need = _need(vm[ctl.s_ctrl], ctl.s_vmin, ctl.s_vmax, np.where(ctl.s_cont, TOL_CONT, TOL)) * s_act
    if not t_need.any() and not s_need.any():
        return None, 0
    t_gap = np.where(t_need > 0, ctl.t_vmin - vm[ctl.t_bus], vm[ctl.t_bus] - ctl.t_vmax)
    s_gap = np.where(s_need > 0, ctl.s_vmin - vm[ctl.s_ctrl], vm[ctl.s_ctrl] - ctl.s_vmax)
    tap, b = state.tap.copy(), state.b.copy()
    # Continuous shunts act first, as regulators do; discrete devices wait for them so they step on a settled
    # operating point rather than a transient one.
    lo = np.array([x[0] for x in ctl.s_states]) if ctl.n_shunt else np.zeros(0)
    hi = np.array([x[-1] for x in ctl.s_states]) if ctl.n_shunt else np.zeros(0)
    free = ((s_need > 0) & (b < hi - 1e-9)) | ((s_need < 0) & (b > lo + 1e-9))
    ci = np.flatnonzero(ctl.s_cont & (s_need != 0) & free)
    stuck = 0
    if len(ci):
        out = _continuous(net, ctl, sol, b, ci, s_need, s_gap)
        if out is not None and np.abs(out - b).max() > 1e-9:
            for i in ci[np.abs(out[ci] - b[ci]) > 1e-9]:
                shunts.moves[i] += 1
            return (tap, out), 0
        stuck = len(ci)  # the discrete devices still get their round; the loop cannot settle with these outside
    ti, si = np.flatnonzero(t_need), np.flatnonzero(s_need & ~ctl.s_cont)
    t_sens, s_sens = sensitivities(net, sol, ctl, ti, si)
    step = ctl.t_step
    moved = False
    for i in ti:
        s = t_sens[i]
        reliable = bool(np.isfinite(s) and abs(s) * step[i] > 1e-9)
        d = int(t_need[i] * (np.sign(s) if reliable else ctl.t_sign[i]))  # direction in tap ratio
        n = int(ctl.t_n[i])
        pos = (tap[i] - ctl.t_min[i]) / step[i]
        # the nearest position beyond the present one in direction d, and the last one that way
        first = math.floor(pos + ON_GRID) + 1 if d > 0 else math.ceil(pos - ON_GRID) - 1
        first, last = (max(first, 0), n - 1) if d > 0 else (min(first, n - 1), 0)
        if (first - last) * d > 0:
            continue  # at its limit
        k = max(1, int(SAFETY * t_gap[i] / (abs(s) * step[i]))) if reliable else 1
        to = min(first + k - 1, last) if d > 0 else max(first - k + 1, last)
        if not taps.turn(i, d):
            continue
        tap[i] = ctl.t_min[i] + to * step[i]
        taps.moves[i] += abs(to - first) + 1
        moved = True
    for i in si:
        s = s_sens[i]
        reliable = bool(np.isfinite(s) and abs(s) > 1e-12)
        d = int(s_need[i] * (np.sign(s) if reliable else 1))  # direction in MVAr: more capacitive raises V
        states = ctl.s_states[i]
        cand = states[states > b[i] + 1e-9] if d > 0 else states[states < b[i] - 1e-9][::-1]
        if not len(cand):
            continue  # at its limit
        j = max(0, int(np.sum(abs(s) * np.abs(cand - b[i]) <= SAFETY * s_gap[i])) - 1) if reliable else 0
        if not shunts.turn(i, d):
            continue
        b[i] = float(cand[j])
        shunts.moves[i] += j + 1
        moved = True
    return ((tap, b) if moved else None), stuck


def jacobian(Y, V: np.ndarray, pv: np.ndarray, pq: np.ndarray):
    """The polar power-flow Jacobian ∂[P(pv ∪ pq), Q(pq)] / ∂[θ(pv ∪ pq), |V|(pq)] (MATPOWER's layout)."""
    Y = sp.csr_matrix(Y)
    I = Y @ V
    vm = np.abs(V)
    Vn = np.divide(V, vm, out=np.ones_like(V), where=vm > 0)  # a dead bus can carry V = 0 (PyPSA's engine)
    dV, dI, dVn = sp.diags(V), sp.diags(I), sp.diags(Vn)
    dS_dVm = dV @ np.conj(Y @ dVn) + np.conj(dI) @ dVn
    dS_dVa = 1j * dV @ np.conj(dI - Y @ dV)
    pvpq = np.r_[pv, pq]
    a, m = dS_dVa.tocsr(), dS_dVm.tocsr()
    return sp.bmat([[a[pvpq][:, pvpq].real, m[pvpq][:, pq].real],
                    [a[pq][:, pvpq].imag, m[pq][:, pq].imag]], format="csc")


class _Adjoint:
    """Linear sensitivities of controlled voltages at a solution: λ_c = J⁻ᵀ e_c for a set of controlled buses, then
    dV_c/du = −λ_cᵀ ∂F/∂u for any device u (∂F/∂u touches one or two buses)."""

    def __init__(self, net: ACNetwork, sol: Solved, buses, capped: bool = True):
        self.net, self.sol = net, sol
        pv, pq = np.asarray(sol.pv, dtype=np.int64), np.asarray(sol.pq, dtype=np.int64)
        nb, npvpq = len(sol.V), len(pv) + len(pq)
        self.ia, self.im = np.full(nb, -1), np.full(nb, -1)
        self.ia[np.r_[pv, pq]] = np.arange(npvpq)
        self.im[pq] = npvpq + np.arange(len(pq))
        buses = np.unique(np.asarray(buses, dtype=np.int64))
        buses = buses[self.im[buses] >= 0][:MAX_ADJOINT if capped else None]  # read at call time: tests lower it
        self.col: dict[int, int] = {}
        if not len(buses):
            return
        try:
            lu = spla.splu(jacobian(sol.Y, sol.V, pv, pq))
        except RuntimeError:
            return
        E = np.zeros((npvpq + len(pq), len(buses)))
        E[self.im[buses], np.arange(len(buses))] = 1.0
        self.lam = np.empty_like(E)
        for a in range(0, len(buses), 64):
            self.lam[:, a:a + 64] = lu.solve(np.ascontiguousarray(E[:, a:a + 64]), trans="T")
        self.col = {int(c): j for j, c in enumerate(buses)}

    def _rows(self, parts) -> tuple:
        """∂F as (rows, values) from [(bus, ∂S complex)]: the P row takes the real part, the Q row the imaginary."""
        rows, vals = [], []
        for bus, dS in parts:
            if self.ia[bus] >= 0:
                rows.append(self.ia[bus])
                vals.append(dS.real)
            if self.im[bus] >= 0:
                rows.append(self.im[bus])
                vals.append(dS.imag)
        return np.array(rows, dtype=np.int64), np.array(vals)

    def taps(self, ctl: Controls, ti) -> list:
        ti = np.asarray(ti, dtype=np.int64)
        if not len(ti):
            return []
        V = self.sol.V
        f, t, yff, yft, ytf, tap = self.net.tap_terms(self.sol, ti)
        # ∂S/∂tap at both ends: yff ∝ 1/tap², yft and ytf ∝ 1/tap
        dSf = V[f] * np.conj(-(2 * yff * V[f] + yft * V[t]) / tap)
        dSt = V[t] * np.conj(-ytf * V[f] / tap)
        return [self._rows(((f[n], dSf[n]), (t[n], dSt[n]))) for n in range(len(ti))]

    def shunts(self, ctl: Controls, si) -> list:
        # a shunt adds −j|V_b|²·b/base to its bus's computed injection: ∂S_b/∂b = −j|V_b|²/base
        V = self.sol.V
        return [self._rows(((int(ctl.s_bus[i]), -1j * abs(V[ctl.s_bus[i]]) ** 2 / self.net.base_mva),))
                for i in np.asarray(si, dtype=np.int64)]

    def dv(self, bus: int, dF: tuple) -> float:
        j = self.col.get(int(bus))
        if j is None:
            return float("nan")
        rows, vals = dF
        return -float(self.lam[rows, j] @ vals) if len(rows) else 0.0


def sensitivities(net: ACNetwork, sol: Solved, ctl: Controls, ti, si):
    """dV/du at the controlled bus of taps `ti` (u = tap ratio) and shunts `si` (u = MVAr at 1 p.u.), from the
    converged Jacobian by the adjoint: dV_c/du = −λ_cᵀ ∂F/∂u with Jᵀλ_c = e_c. NaN where not computed (more than
    `MAX_ADJOINT` controlled buses in a round, or a controlled bus whose voltage is held)."""
    t_s, s_s = np.full(ctl.n_ltc, np.nan), np.full(ctl.n_shunt, np.nan)
    ti, si = np.asarray(ti, dtype=np.int64), np.asarray(si, dtype=np.int64)
    adj = _Adjoint(net, sol, np.r_[ctl.t_bus[ti], ctl.s_ctrl[si]])
    if not adj.col:
        return t_s, s_s
    for i, dF in zip(ti, adj.taps(ctl, ti)):
        t_s[i] = adj.dv(ctl.t_bus[i], dF)
    for i, dF in zip(si, adj.shunts(ctl, si)):
        s_s[i] = adj.dv(ctl.s_ctrl[i], dF)
    return t_s, s_s


def _continuous(net: ACNetwork, ctl: Controls, sol: Solved, b: np.ndarray, ci, need, gap) -> np.ndarray | None:
    """One coupled Newton step for the continuous shunts `ci` (outside their bands and able to move): solve
    S Δb = ΔV with S[a, k] = dV at a's controlled bus per MVAr of k (least squares when two control one bus), aim
    just inside each band, clip to the limits. Every controlled bus gets its sensitivity (no `MAX_ADJOINT` cap: one
    factorization, the solves in blocks). None when the sensitivities are unusable."""
    adj = _Adjoint(net, sol, ctl.s_ctrl[ci], capped=False)
    dF = adj.shunts(ctl, ci)
    S = np.array([[adj.dv(ctl.s_ctrl[a], dF[k]) for k in range(len(ci))] for a in ci])
    if not np.isfinite(S).all() or not np.abs(np.diag(S)).max(initial=0) > 1e-12:
        return None
    aim = need[ci] * (gap[ci] + np.minimum(0.25 * (ctl.s_vmax[ci] - ctl.s_vmin[ci]), TOL_CONT / 2))
    db = np.linalg.lstsq(S, aim, rcond=None)[0]
    out = b.copy()
    for n, i in enumerate(ci):
        out[i] = float(np.clip(b[i] + db[n], ctl.s_states[i][0], ctl.s_states[i][-1]))
    return out


def _finish(net, ctl, init, state, sol, taps, shunts, settled, rounds, ms, message) -> ControlResult:
    ok = sol.converged
    vm, held, live = sol.vm, sol.held if ok else np.zeros(len(sol.V), dtype=bool), sol.live
    t_vm = np.where(live[ctl.t_bus] & ok, vm[ctl.t_bus], np.nan)
    s_vm = np.where(live[ctl.s_ctrl] & ok, vm[ctl.s_ctrl], np.nan)
    pos = (state.tap - ctl.t_min) / ctl.t_step
    t_out = ~(net.tap_on() & live[ctl.t_bus])  # out of service: the branch or a bus, never the solve
    s_out = ~(live[ctl.s_bus] & live[ctl.s_ctrl])
    t_need = _need(np.nan_to_num(t_vm), ctl.t_vmin, ctl.t_vmax, TOL)
    s_need = _need(np.nan_to_num(s_vm), ctl.s_vmin, ctl.s_vmax, np.where(ctl.s_cont, TOL_CONT, TOL))
    t_status = np.full(ctl.n_ltc, "ok", dtype=object)
    for i in range(ctl.n_ltc):
        if t_out[i]:
            t_status[i] = "out"
        elif not ok:
            t_status[i] = "unsolved"
        elif t_need[i]:
            up = (t_need[i] * ctl.t_sign[i] > 0) if taps.last[i] == 0 else taps.last[i] > 0
            at = pos[i] >= ctl.t_n[i] - 1 - ON_GRID if up else pos[i] <= ON_GRID
            t_status[i] = ("held" if held[ctl.t_bus[i]] else "hunting" if taps.hunting[i]
                           else "limit" if at else "outside")
    s_status = np.full(ctl.n_shunt, "ok", dtype=object)
    for i in range(ctl.n_shunt):
        if s_out[i]:
            s_status[i] = "out"
        elif not ok:
            s_status[i] = "unsolved"
        elif s_need[i]:
            lo, hi = ctl.s_states[i][0], ctl.s_states[i][-1]
            at = state.b[i] >= hi - 1e-9 if s_need[i] > 0 else state.b[i] <= lo + 1e-9
            s_status[i] = ("held" if held[ctl.s_ctrl[i]] or held[ctl.s_bus[i]] else "hunting" if shunts.hunting[i]
                           else "limit" if at else "outside")
    return ControlResult(ctl, init, state.copy(), settled, rounds, taps.moves.copy(), shunts.moves.copy(), t_status,
                         s_status, t_vm, s_vm, message, ms)
