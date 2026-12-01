"""The control loop on whichever engine solves AC: Chat LMP's Newton solver (`engine/acpf.py`, called as it is)
or PyPSA's (`pypsa_model/solve.PypsaEngine.ac`, at the positions `PypsaEngine.set_positions` writes).

A solver is one callable, `pf(case, V0, q_start, ybus) -> ACResult`: solve `case` (the case with one control
position's tap ratios and bus shunts, `apply`) warm from `V0`, with the reactive-limit state `q_start` = (pinned
units, their Q) and the case's admittance matrices `ybus` for solvers that take them. `CaseNetwork` turns it into the
loop's `ACNetwork`, and `solve` runs the loop from a first solve the caller already has (the session's own, so a case
whose controlled voltages are in band gets that solve back unchanged).
"""
from __future__ import annotations

import copy
from collections.abc import Callable
from dataclasses import replace

import numpy as np

from ..engine.acpf import ACOptions, ACResult, ac_power_flow
from ..engine.network import Topology, branch_admittances, bus_types, make_ybus
from ..model.case import BS, TAP, Case
from .devices import ControlResult, Controls, ControlState
from .loop import Solved, run

PF = Callable[[Case, "np.ndarray | None", "tuple | None", "tuple | None"], ACResult]


def apply(case: Case, ctl: Controls, state: ControlState) -> Case:
    """A shallow copy of `case` with the taps and shunt admittances of `state` (bus numbers, names and metadata
    shared)."""
    work = copy.copy(case)
    work.branch = case.branch.copy()
    work.branch[ctl.t_branch, TAP] = state.tap
    work.bus = case.bus.copy()
    if ctl.n_shunt:
        np.add.at(work.bus[:, BS], ctl.s_bus, state.b - ctl.s_b0)
    return work


def positions(case: Case, ctl: Controls, state: ControlState) -> dict:
    """`state` as plain JSON, {"tap": {branch row: TAP}, "bs": {bus row: BS}}, for the devices that left the case's
    positions: what N-1 pool workers put back with `apply_positions` (`meta["patch"]["controls"]`)."""
    work = apply(case, ctl, state)
    tap = {str(int(k)): float(work.branch[k, TAP]) for k in np.unique(ctl.t_branch)
           if work.branch[k, TAP] != case.branch[k, TAP]}
    bs = {str(int(b)): float(work.bus[b, BS]) for b in np.unique(ctl.s_bus) if work.bus[b, BS] != case.bus[b, BS]}
    return {"tap": tap, "bs": bs}


def apply_positions(case: Case, pos: dict) -> Case:
    """A shallow copy of `case` at the positions `positions` gave (array and metadata copies)."""
    work = copy.copy(case)
    work.branch, work.bus, work.meta = case.branch.copy(), case.bus.copy(), dict(case.meta)
    for k, v in pos.get("tap", {}).items():
        work.branch[int(k), TAP] = v
    for b, v in pos.get("bs", {}).items():
        work.bus[int(b), BS] = v
    return work


def kernel_pf(topo: Topology, pg=None, vg=None, pd=None, qd=None, opts: ACOptions | None = None) -> PF:
    """`ac_power_flow` as a loop solver; re-solves start from the voltages they are given, never flat."""
    o = replace(opts or ACOptions(), flat_start=False)

    def pf(case: Case, V0, q_start, ybus) -> ACResult:
        return ac_power_flow(case, topo, pg=pg, vg=vg, pd=pd, qd=qd, opts=o, V0=V0, ybus=ybus, q_start=q_start)

    return pf


def pypsa_pf(engine, pg, vg, pd, qd, opts: ACOptions | None = None) -> PF:
    """`PypsaEngine.ac` as a loop solver: each solve writes its case's positions into the engine's network first
    (`PypsaEngine.set_positions`). PyPSA's PV→PQ loop finds the reactive limits again from the voltages it is given, so
    `q_start` is not used. Put the engine back with `engine.set_positions(None)` when the loop is done."""
    o = replace(opts or ACOptions(), flat_start=False)

    def pf(case: Case, V0, q_start, ybus) -> ACResult:
        engine.set_positions(case)
        return engine.ac(pg, vg, pd, qd, o, V0)

    return pf


class CaseNetwork:
    """`loop.ACNetwork` over a solver `pf` (see the module docstring): the first solve is `first` (or `pf` on the case
    as given); re-solves start from the previous voltages and reactive-limit state, and once more from the case's
    voltages if that diverges."""

    def __init__(self, case: Case, topo: Topology, ctl: Controls, pf: PF, first: ACResult | None = None):
        self.case, self.topo, self.ctl, self.pf, self.first = case, topo, ctl, pf, first
        self.base_mva = case.base_mva
        self.results: list[ACResult] = []

    def solve(self, state: ControlState, warm: Solved | None) -> Solved:
        if warm is None:
            work = self.case
            ys = make_ybus(work, self.topo)
            r = self.first if self.first is not None else self.pf(work, None, None, ys)
        else:
            work = apply(self.case, self.ctl, state)
            ys = make_ybus(work, self.topo)
            prev: ACResult = warm.raw[1]
            q = list(prev.q_limited)
            r = self.pf(work, prev.V, (q, prev.qg[q]) if q else None, ys)
            if not r.converged:  # a bad warm start never costs a solution: start again from the case voltages
                self.results.append(r)
                r = self.pf(work, None, None, ys)
        self.results.append(r)
        _ref, pv, pq = bus_types(work, self.topo)
        on = self.topo.gen_on & self.topo.live[self.topo.gen_bus]
        fixed = np.zeros(len(on), dtype=bool)
        fixed[np.asarray(r.q_limited, dtype=np.int64)] = True
        n_on = np.bincount(self.topo.gen_bus[on], minlength=work.nb)
        n_fixed = np.bincount(self.topo.gen_bus[on & fixed], minlength=work.nb)
        pinned = (n_on > 0) & (n_fixed == n_on)  # every unit at a limit: the bus is PQ
        return Solved(r.converged, r.V, ys[0], pv[~pinned[pv]], np.sort(np.r_[pq, pv[pinned[pv]]]),
                      self.topo.live.copy(), (work, r))

    def tap_on(self) -> np.ndarray:
        k = self.ctl.t_branch
        return self.topo.branch_on[k] & self.topo.live[self.topo.f[k]] & self.topo.live[self.topo.t[k]]

    def tap_terms(self, solved: Solved, i: np.ndarray) -> tuple:
        work: Case = solved.raw[0]
        k = self.ctl.t_branch[i]
        yff, yft, ytf, _ = branch_admittances(work, self.topo)
        tap = work.branch[k, TAP]
        return self.topo.f[k], self.topo.t[k], yff[k], yft[k], ytf[k], np.where(tap == 0, 1.0, tap)


def solve(case: Case, topo: Topology, ctl: Controls, pf: PF, first: ACResult | None = None
          ) -> tuple[ACResult, ControlResult, Case]:
    """The AC solve of `case` with `ctl` acting, on the solver `pf`, from the first solve `first`: the final solve, what
    the controls did, and the case at the final positions. The final solve's iterations and mismatch history run over
    the solves that led to it (up to the one kept); its timings are the time every solve took, diverged attempts
    included, plus `control_ms`."""
    net = CaseNetwork(case, topo, ctl, pf, first)
    sol, res = run(net, ctl, ctl.initial(case))
    work, r = sol.raw
    used = net.results[: next(i for i, x in enumerate(net.results) if x is r) + 1]
    out = replace(r, iterations=sum(x.iterations for x in used), history=[h for x in used for h in x.history],
                  timings={**{k: sum(x.timings.get(k, 0.0) for x in net.results) for k in r.timings},
                           "control_ms": res.ms})
    return out, res, work


def solve_kernel(case: Case, topo: Topology, ctl: Controls, pg=None, vg=None, pd=None, qd=None,
                 opts: ACOptions | None = None, V0=None, ybus=None, q_start=None
                 ) -> tuple[ACResult, ControlResult]:
    """`ac_power_flow(case, topo, …)` with `ctl` acting: the final solve and what the controls did."""
    first = ac_power_flow(case, topo, pg=pg, vg=vg, pd=pd, qd=qd, opts=opts, V0=V0, ybus=ybus, q_start=q_start)
    r, res, _ = solve(case, topo, ctl, kernel_pf(topo, pg, vg, pd, qd, opts), first)
    return r, res
