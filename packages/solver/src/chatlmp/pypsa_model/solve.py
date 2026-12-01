"""`dc`, `ac` and `opf` through PyPSA's own solvers, on a solve copy of the session's network.

`PypsaEngine(net, view, topo)` prepares one solve copy per network version and switching state, the way the
kernels cache an LU per topology: dead islands removed (a bus has no `active` in PyPSA 1.2, and an island without
generation or load would make `optimize` infeasible and `pf` meaningless; the summaries report `dead_buses`),
in-service flags set, every generator's `control` taken from the kernel's bus types (`engine.network.bus_types`:
one `Slack` per live island at the kernel's reference, `PV` at regulating buses, `PQ` elsewhere), a load at every
live bus. PyPSA's sub-networks (`topology.determine_topology`: PyPSA's `determine_network_topology` without its dense
adjacency and the cycles `lpf` and `pf` never read) and `calculate_dependent_values` run once on that copy; the bus
order and the B and Y matrices are recomputed (by PyPSA's sub-network methods) whenever the controls change; each
solve then writes the injections and calls PyPSA with `skip_pre`, which recomputes nothing that could differ.

- `dc`: `n.lpf`.
- `ac`: `n.pf` inside the PV→PQ outer loop (PyPSA generators have no reactive limits; `gs_qmin`/`gs_qmax` carry
  them): violators switch to `control = "PQ"` at their limit and buses held at a limit whose voltage crosses the
  setpoint are released, step for step as `engine.acpf.ac_power_flow` does in-loop, so the switched set is the
  kernel's. PyPSA's Newton has no line search; a solve the kernel's damped Newton converges can diverge here.
- `opf`: `n.optimize.create_model()` (PyPSA's LOPF: nodal balance and Kirchhoff cycle constraints, the cycles built
  sparsely by `topology.kirchhoff`, row for row PyPSA's own), then the kernel's formulation choices as linopy terms:
  each unit's cost as `PWL_SEGMENTS` segments between Pmin and Pmax (an LP, never HiGHS's QP path; `engine/opf.py`),
  and branch limits made soft with violation slacks at `VIOLATION_PENALTY` on rated branches only (PyPSA's `s_nom` is
  hard, and a reconstructed grid's base case can have overloads). The model is built once per solve copy and re-solved in
  place (`Lopf`): HiGHS holds its matrices, a solve writes only what changed (the units' bounds and segment costs, the
  loads) and re-runs it (from the last basis with `warm`, which the lab keeps off: docs/pypsa.md). PyPSA's
  `assign_solution` and `assign_duals` write `generators_t.p`, `lines_t.p0`, `buses_t.marginal_price` and
  `mu_upper`/`mu_lower`. PyPSA's `post_processing` is skipped: it inverts a dense B per sub-network for the angles
  (minutes at 8,807 buses); `lpf` on the dispatch gives them instead.

Angles: PyPSA puts each slack at 0; results here carry the kernels' convention, the case angle at each island's
reference, so the two engines' numbers compare directly, and `results_to_frames` writes a kernel result into the
same frames PyPSA fills.
"""
from __future__ import annotations

import time
from contextlib import contextmanager

import numpy as np
import pandas as pd

from ..engine.acpf import ACOptions, ACResult, _gen_q, _mismatch, _to_pq
from ..engine.dcpf import DCResult
from ..engine.network import Topology, bus_injections, bus_types, make_ybus
from ..engine.opf import (PWL_SEGMENTS, VIOLATION_PENALTY, OPFError, OPFResult, highs_instance, offer_terms,
                          run_highs)
from ..model.case import BS, GS, QG, QMAX, QMIN, RATE_A, TAP, VA, VG, VM, Case
from ..model.costs import offer_cost, offer_curves, quadratic_coeffs
from . import pypsa
from .topology import determine_topology
from .view import View

NOW = "now"


@contextmanager
def quiet():
    """Warnings from PyPSA and its stack stay off stderr (agent contract: no warnings on a JSON path). The filters are
    library-scoped and installed once, by `pypsa_model.pypsa()`: `warnings.catch_warnings` here would mutate the
    process's filters per solve, which is not thread-safe under the API's threadpool. The one warning these solves
    raised (`include_objective_constant`) is answered at its source in `opf`."""
    yield


class PypsaEngine:
    """PyPSA solves for one network version and switching state (see the module docstring)."""

    def __init__(self, net, view: View, topo: Topology):
        t0 = time.perf_counter()
        pypsa()
        self.view, self.topo, self.case = view, topo, view.case
        case = self.case
        live = topo.live
        gbus = topo.gen_bus
        names = view.bus_names
        self.live_buses = np.flatnonzero(live)
        self.live_names = list(names[live])
        br_dead = ~(live[topo.f] & live[topo.t])
        gen_dead = ~live[gbus]
        self.br_rows = {c: np.flatnonzero((view.branch_comp == c) & ~br_dead) for c in ("Line", "Transformer")}
        self.br_names = {c: list(view.branch_names[r]) for c, r in self.br_rows.items()}
        self.gen_rows = np.flatnonzero(~gen_dead)
        self.gen_live_names = list(view.gen_names[self.gen_rows])
        self.on = topo.gen_on & live[gbus]
        with quiet():
            n = net.copy()
            n.set_snapshots([NOW])
            dead_bus = set(names[~live])
            for comp in ("Line", "Transformer"):
                rows = np.flatnonzero((view.branch_comp == comp) & br_dead)
                if len(rows):
                    n.remove(comp, list(view.branch_names[rows]))
            if gen_dead.any():
                n.remove("Generator", list(view.gen_names[gen_dead]))
            for comp in ("Load", "ShuntImpedance"):
                df = n.c[comp].static
                gone = df.index[df["bus"].isin(dead_bus)]
                if len(gone):
                    n.remove(comp, list(gone))
            if dead_bus:
                n.remove("Bus", sorted(dead_bus))
            for comp, rows in self.br_rows.items():
                if len(rows):
                    n.c[comp].static.loc[self.br_names[comp], "active"] = topo.branch_on[rows]
            n.generators.loc[self.gen_live_names, "active"] = self.on[self.gen_rows]
            # a load at every live bus: the working state's per-bus loads land on them (see `_set_loads`)
            have = set(n.loads.loc[n.loads["active"], "bus"])
            missing = [b for b in self.live_names if b not in have]
            if missing:
                taken, new = set(n.loads.index), []
                for b in missing:
                    nm, k = f"L{b}", 1
                    while nm in taken:
                        k += 1
                        nm = f"L{b}~{k}"
                    taken.add(nm)
                    new.append(nm)
                n.add("Load", new, bus=missing, p_set=0.0, q_set=0.0)
            L = n.loads[n.loads["active"]]
            bus_row = {b: i for i, b in enumerate(names)}
            self.load_names = list(L.index)
            self.load_bus = L["bus"].map(bus_row).to_numpy()
            self.load_pos = n.loads.index.get_indexer(self.load_names)
            self.gen_pos = n.generators.index.get_indexer(self.gen_live_names)
            self.p_share = _shares(self.load_bus, L["p_set"].to_numpy(float), case.nb)
            self.q_share = _shares(self.load_bus, L["q_set"].to_numpy(float), case.nb)
            self.n = n
            self.ref, self.pv, self.pq = bus_types(case, topo)
            # the slack unit of each live island: the first in-service unit at the kernel's reference
            self.slack_gen = np.array([np.flatnonzero(self.on & (gbus == r))[0] for r in self.ref], dtype=int)
            ref_of = np.full(int(topo.island.max(initial=-1)) + 1, -1)
            ref_of[topo.island[self.ref]] = self.ref
            self.va_ref = np.zeros(case.nb)  # rad: the case angle at each live bus's island reference
            self.va_ref[live] = np.deg2rad(case.bus[ref_of[topo.island[live]], VA])
            self._order = self._B = self._Y = None
            self._control_shunts: dict[int, str] = {}  # bus row -> its voltage-control ShuntImpedance (set_positions)
            self._set_controls(self.pv, np.zeros(case.ng, bool), case.gen[:, VG])
            determine_topology(n)
            n.calculate_dependent_values()
            _allocate_pf(n)
            self.subs = list(n.sub_networks.obj)
            self.subs_with_branches = [s for s in self.subs if len(s.branches_i(active_only=True))]
        self.lopf: Lopf | None = None
        self.prepare_ms = (time.perf_counter() - t0) * 1e3

    @property
    def n_opf(self):
        """The optimisation copy with the last OPF's results in its frames (None before the first OPF)."""
        return None if self.lopf is None else self.lopf.n

    # ---- writing the working state ------------------------------------------------------------------------
    def _set_loads(self, n, pd_: np.ndarray, qd: np.ndarray | None) -> None:
        _set_column(n.loads, "p_set", self.load_pos, pd_[self.load_bus] * self.p_share)
        _set_column(n.loads, "q_set", self.load_pos, 0.0 if qd is None else qd[self.load_bus] * self.q_share)

    def _set_gens(self, pg: np.ndarray, qg: np.ndarray | None = None) -> None:
        g = self.n.generators
        _set_column(g, "p_set", self.gen_pos, np.where(self.on, pg, 0.0)[self.gen_rows])
        if qg is not None:
            _set_column(g, "q_set", self.gen_pos, np.where(self.on, qg, 0.0)[self.gen_rows])

    def _set_controls(self, pv: np.ndarray, q_fixed: np.ndarray, vg: np.ndarray):
        """Generator controls from the bus sets and the pinned units; bus setpoints from the first in-service unit
        at each bus. Returns the controls' key (the bus order PyPSA derives from them)."""
        case, gbus = self.case, self.topo.gen_bus
        is_reg = np.zeros(case.nb, bool)
        is_reg[pv] = True
        is_reg[self.ref] = True
        ctl = np.full(case.ng, "PQ", dtype=object)
        ctl[self.on & is_reg[gbus] & ~q_fixed] = "PV"
        ctl[self.slack_gen] = "Slack"
        _set_column(self.n.generators, "control", self.gen_pos, ctl[self.gen_rows])
        gen_v = case.bus[:, VM].copy()
        for g in np.flatnonzero(self.on)[::-1]:  # the first in-service unit at a bus sets it (engine/acpf)
            if vg[g] > 0:
                gen_v[gbus[g]] = vg[g]
        self.n.buses.loc[self.live_names, "v_mag_pu_set"] = gen_v[self.live_buses]
        return tuple(ctl[self.gen_rows].tolist())

    def _order_for(self, key) -> None:
        if key != self._order:
            for s in self.subs:
                s.find_bus_controls()
            self._order = key

    def set_positions(self, case: Case | None) -> None:
        """Solve at `case`'s tap ratios (TAP) and bus shunts (BS) from here on: a position of the voltage controls
        (`chatlmp.controls`); None goes back to the network's own. A transformer's `tap_ratio` takes TAP, and a live
        bus's BS above or below the network's goes on a ShuntImpedance of its own (`gs_control <bus>`, added at b = 0
        the first time), so the network's shunts stay as built. `ac` reads its admittances from `case` too, and the B
        and Y matrices are rebuilt on the next solve."""
        base = self.view.case
        case = base if case is None else case
        if case is self.case:
            return
        n = self.n
        rows = self.br_rows["Transformer"]
        moved = rows[case.branch[rows, TAP] != self.case.branch[rows, TAP]]
        if len(moved):
            names = list(self.view.branch_names[moved])
            tap = case.branch[moved, TAP]
            n.transformers.loc[names, "tap_ratio"] = np.where(tap == 0, 1.0, tap)
        delta = case.bus[:, BS] - base.bus[:, BS]
        live = self.live_buses
        want = live[(delta[live] != 0) | np.isin(live, list(self._control_shunts))]
        new = [b for b in want if b not in self._control_shunts]
        if new:
            for b in new:
                self._control_shunts[b] = f"gs_control {self.view.bus_names[b]}"
            n.add("ShuntImpedance", [self._control_shunts[b] for b in new], bus=list(self.view.bus_names[new]),
                  g=0.0, b=0.0)
        if len(want):
            names = [self._control_shunts[b] for b in want]
            v2 = n.buses.loc[list(self.view.bus_names[want]), "v_nom"].to_numpy(float) ** 2
            sh = n.shunt_impedances
            sh.loc[names, "b"] = delta[want] / v2
            sh.loc[names, "b_pu"] = delta[want]  # PyPSA's per unit is on 1 MVA: b_pu is MVAr at 1 pu
            sh.loc[names, "g_pu"] = 0.0
        self.case = case
        self._B = self._Y = None

    # ---- reading results ------------------------------------------------------------------------------------
    def _branch_series(self, n, attr: str) -> np.ndarray:
        out = np.zeros(self.case.nl)
        for comp, rows in self.br_rows.items():
            if len(rows):
                out[rows] = n.c[comp].dynamic[attr].loc[NOW, self.br_names[comp]].to_numpy(float)
        out[~self.topo.branch_on] = 0.0
        return out

    def _angles(self) -> np.ndarray:
        th = np.zeros(self.case.nb)
        live = self.live_buses
        th[live] = self.n.buses_t.v_ang.loc[NOW, self.live_names].to_numpy(float) + self.va_ref[live]
        return th

    def _voltage(self) -> np.ndarray:
        live = self.live_buses
        V = np.zeros(self.case.nb, complex)
        vm = self.n.buses_t.v_mag_pu.loc[NOW, self.live_names].to_numpy(float)
        V[live] = vm * np.exp(1j * (self.n.buses_t.v_ang.loc[NOW, self.live_names].to_numpy(float)
                                    + self.va_ref[live]))
        return V

    def _gen_p(self, n) -> np.ndarray:
        pg = np.zeros(self.case.ng)
        pg[self.gen_rows] = n.generators_t.p.loc[NOW, self.gen_live_names].to_numpy(float)
        return np.where(self.on, pg, 0.0)

    # ---- dc -----------------------------------------------------------------------------------------------
    def dc(self, pg: np.ndarray, pd_: np.ndarray) -> DCResult:
        t0 = time.perf_counter()
        case, topo = self.case, self.topo
        with quiet():
            self._set_gens(pg)
            self._set_loads(self.n, pd_, None)
            key = self._set_controls(self.pv, np.zeros(case.ng, bool), case.gen[:, VG])
            self._order_for(key)
            if self._B != key:
                for s in self.subs_with_branches:
                    s.calculate_B_H(skip_pre=True)
                self._B = key
            self.n.lpf(skip_pre=True)
        theta = self._angles()
        pf = self._branch_series(self.n, "p0")
        pg_out = self._gen_p(self.n)
        on = self.on
        pbus = np.bincount(topo.gen_bus[on], weights=pg_out[on], minlength=case.nb) - pd_
        pbus[~topo.live] = 0.0
        dt = (time.perf_counter() - t0) * 1e3
        return DCResult(theta, pf, pg_out, pbus, _loading(case, np.abs(pf)),
                        {"prepare_ms": self.prepare_ms, "solve_ms": dt}, engine="pypsa")

    # ---- ac -----------------------------------------------------------------------------------------------
    def ac(self, pg: np.ndarray, vg: np.ndarray, pd_: np.ndarray, qd: np.ndarray, opts: ACOptions | None = None,
           V0: np.ndarray | None = None) -> ACResult:
        opts = opts or ACOptions()
        t0 = time.perf_counter()
        case, topo, n = self.case, self.topo, self.n
        base = case.base_mva
        Ybus, _, _ = make_ybus(case, topo)  # for the reactive split and the mismatch report, not the solve
        on, gbus = self.on, topo.gen_bus
        ref, pv, pq = self.ref.copy(), self.pv.copy(), self.pq.copy()
        qg = case.gen[:, QG].copy()
        q_fixed = np.zeros(case.ng, bool)
        released = np.zeros(case.nb, int)
        live = self.live_buses
        if V0 is None or opts.flat_start:
            vm0 = np.ones(case.nb) if opts.flat_start else case.bus[:, VM].copy()
            va0 = np.zeros(case.nb) if opts.flat_start else np.deg2rad(case.bus[:, VA])
            vm0[vm0 <= 0] = 1.0
        else:
            vm0, va0 = np.abs(V0), np.angle(V0)
        history: list = []
        total_it, converged, message = 0, False, ""
        t_build = time.perf_counter()
        with quiet():
            self._set_loads(n, pd_, qd)
            n.buses_t.v_mag_pu.loc[NOW, self.live_names] = vm0[live]
            n.buses_t.v_ang.loc[NOW, self.live_names] = va0[live] - self.va_ref[live]
            for _round in range(opts.max_rounds):
                key = self._set_controls(pv, q_fixed, vg)
                self._set_gens(pg, qg)
                self._order_for(key)
                if self._Y != key:
                    for s in self.subs_with_branches:
                        s.calculate_Y(skip_pre=True)
                    self._Y = key
                res = n.pf(skip_pre=True, x_tol=opts.tol * base, use_seed=True)
                it = int(np.nansum(np.asarray(res["n_iter"], dtype=float)))
                ok = bool(np.asarray(res["converged"], dtype=bool).all())
                total_it += it
                V = self._voltage()
                Sbus = bus_injections(case, topo, np.where(on, pg, 0), pd_, np.where(on, qg, 0), qd)
                mis = _mismatch(Ybus, V, Sbus)
                pvpq = np.r_[pv, pq]
                F = np.r_[mis[pvpq].real, mis[pq].imag]
                k = int(np.argmax(np.abs(F))) if len(F) else -1
                worst = -1 if k < 0 else (int(pvpq[k]) if k < len(pvpq) else int(pq[k - len(pvpq)]))
                history.append({"p": float(np.max(np.abs(mis[pvpq].real), initial=0)) * base,
                                "q": float(np.max(np.abs(mis[pq].imag), initial=0)) * base, "bus": worst})
                if not ok:
                    converged, message = False, "did not converge (PyPSA Newton-Raphson)"
                    break
                converged = True
                if not opts.enforce_q_limits:
                    break
                # the reactive-limit step of engine/acpf.ac_power_flow, on PyPSA's solution
                qg = _gen_q(case, topo, Ybus, V, qd, qg, on, q_fixed)
                qmax, qmin = case.gen[:, QMAX], case.gen[:, QMIN]
                is_pv = np.zeros(case.nb, bool)
                is_pv[pv] = True
                viol_hi = on & ~q_fixed & is_pv[gbus] & (qg > qmax + 1e-6)
                viol_lo = on & ~q_fixed & is_pv[gbus] & (qg < qmin - 1e-6)
                release = np.zeros(case.nb, bool)
                vm_now = np.abs(V)
                for b in np.unique(gbus[on & q_fixed]):
                    gens_b = np.flatnonzero(on & (gbus == b))
                    if not q_fixed[gens_b].all() or b in ref or released[b] >= 2:
                        continue
                    vset = vg[gens_b[0]]
                    at_max = np.all(np.abs(qg[gens_b] - qmax[gens_b]) <= 1e-6)
                    at_min = np.all(np.abs(qg[gens_b] - qmin[gens_b]) <= 1e-6)
                    if (at_max and not at_min and vm_now[b] > vset + 1e-5) or \
                            (at_min and not at_max and vm_now[b] < vset - 1e-5):
                        release[b] = True
                if not viol_hi.any() and not viol_lo.any() and not release.any():
                    break
                rel = np.flatnonzero(release)
                if len(rel):
                    q_fixed[on & release[gbus]] = False
                    released[rel] += 1
                    pq = pq[~release[pq]]
                    pv = np.sort(np.r_[pv, rel])
                qg[viol_hi] = qmax[viol_hi]
                qg[viol_lo] = qmin[viol_lo]
                newly = viol_hi | viol_lo
                q_fixed |= newly
                pv, pq = _to_pq(np.unique(gbus[newly]), pv, pq, on, q_fixed, gbus, case.nb)
                if len(pv) == 0:
                    message = "all generators at reactive limits"
            else:  # the last round changed the limit set (engine/acpf.ac_power_flow)
                converged = False
                message = f"reactive limits still switching after {opts.max_rounds} rounds"
        t_solve = time.perf_counter()
        V = self._voltage()
        pg_out = self._gen_p(n)
        qg_out = _gen_q(case, topo, Ybus, V, qd, qg, on, q_fixed)
        with quiet():
            n.generators_t.q.loc[NOW, self.gen_live_names] = qg_out[self.gen_rows]  # the kernel's reactive split
        sf = self._branch_series(n, "p0") + 1j * self._branch_series(n, "q0")
        st = self._branch_series(n, "p1") + 1j * self._branch_series(n, "q1")
        vm, va = np.abs(V), np.rad2deg(np.angle(V))
        dead = ~topo.live
        vm[dead], va[dead] = 0.0, 0.0
        t_end = time.perf_counter()
        return ACResult(converged=bool(converged), vm=vm, va=va, pg=pg_out, qg=qg_out, sf=sf, st=st,
                        loading=_loading(case, np.maximum(np.abs(sf), np.abs(st))), iterations=total_it,
                        history=history, q_limited=[int(g) for g in np.flatnonzero(q_fixed)],
                        timings={"prepare_ms": self.prepare_ms, "build_ms": (t_build - t0) * 1e3,
                                 "solve_ms": (t_solve - t_build) * 1e3, "post_ms": (t_end - t_solve) * 1e3,
                                 "total_ms": (t_end - t0) * 1e3},
                        message=message or ("converged" if converged else "diverged"), V=V, engine="pypsa")

    # ---- opf ----------------------------------------------------------------------------------------------
    def opf(self, pd_: np.ndarray, gencost: np.ndarray, pmax: np.ndarray, pmin: np.ndarray,
            segments: int = PWL_SEGMENTS, reuse: bool = True, warm: bool = False) -> OPFResult:
        """PyPSA's LOPF on this solve copy. `reuse` re-solves the model built by the last OPF with the new numbers
        (exact: the same LP, `Lopf`), else builds it afresh; `warm` starts HiGHS from the last solve's basis."""
        t0 = time.perf_counter()
        x = _opf_numbers(self, pd_, gencost, pmax, pmin, segments)
        pieces = x["slope"].shape[1]  # `segments`, or a piecewise-linear cost's own count (`offer_curves`)
        built = False
        if not reuse or self.lopf is None or not self.lopf.reusable or self.lopf.segments != pieces:
            self.lopf = None  # one model at a time
            self.lopf = Lopf(self, x, pieces)
            built = True
        t_build = time.perf_counter()
        r = self.lopf.solve(x, warm=warm and not built)
        t_solve = time.perf_counter()
        if r is None:
            topo = self.topo
            load = float(pd_[topo.live].sum())
            cap = float(np.sum(pmax[self.lopf.gens]))
            raise OPFError(f"OPF {self.lopf.status}: no feasible dispatch (load {load:,.0f} MW vs available capacity "
                           f"{cap:,.0f} MW in live islands; branch limits are soft, so the energy balance is "
                           "infeasible)")
        pg, pf, lmp, mu, mu_dir, viol, obj_val = r
        dcr = self.dc(pg, pd_)  # the dispatch's angles (PyPSA's post_processing would invert a dense B)
        n = self.lopf.n
        with quiet():
            n.buses_t.v_ang = self.n.buses_t.v_ang.reindex(columns=n.buses.index, fill_value=0.0)
        topo = self.topo
        lam = float(lmp[topo.ref]) if np.isfinite(lmp[topo.ref]) else float(np.nanmean(lmp))
        t_end = time.perf_counter()
        return OPFResult("Optimal", obj_val, pg, dcr.theta, pf, lmp, mu, mu_dir, viol, lam,
                         _loading(self.case, np.abs(pf)),
                         {"prepare_ms": self.prepare_ms, "build_ms": (t_build - t0) * 1e3 if built else 0.0,
                          "solve_ms": (t_solve - t_build) * 1e3, "post_ms": (t_end - t_solve) * 1e3,
                          "total_ms": (t_end - t0) * 1e3, "reused": not built, "warm": bool(warm and not built),
                          "simplex_iterations": self.lopf.iterations}, "pypsa", engine="pypsa", segments=segments,
                         no_load=x["no_load"], curved=x["curved"])


def _opf_numbers(eng: PypsaEngine, pd_, gencost, pmax, pmin, segments: int) -> dict:
    """What an OPF reads from the working state, as the LOPF's numbers: per in-service unit (in `gens` order) its
    bounds (`lo`, `hi`, PyPSA's `p_nom`, `p_min_pu`, `p_max_pu`), segment widths and slopes, and per load its p_set
    (shunt conductance included: PyPSA's LOPF leaves it out of the nodal balance, the DC models count it as load at
    1 pu)."""
    case, topo = eng.case, eng.topo
    gens = np.flatnonzero(eng.on)
    c2, c1 = quadratic_coeffs(gencost, case.ng)
    lo = np.minimum(pmin[gens], pmax[gens])
    hi = pmax[gens]
    rows = np.asarray(gencost)[gens]
    width, slope = offer_curves(c1[gens], c2[gens], lo, hi, segments, rows)  # (units, pieces) each
    p_nom = np.abs(np.where(hi != 0, hi, lo))
    safe = np.where(p_nom > 0, p_nom, 1.0)
    load = pd_ + np.where(topo.live, case.bus[:, GS], 0.0)
    return {"gens": gens, "names": list(eng.view.gen_names[gens]), "lo": lo, "hi": hi, "width": width,
            "slope": slope, "p_nom": p_nom, "p_max_pu": np.where(p_nom > 0, hi / safe, 0.0),
            "p_min_pu": np.where(p_nom > 0, lo / safe, 0.0),
            "const": float(np.sum(offer_cost(c1[gens], c2[gens], lo, rows))), "load_p": load[eng.load_bus] * eng.p_share,
            **offer_terms(c2[gens], rows)}


class Lopf:
    """PyPSA's LOPF for one solve copy (one network version and switching state), built once and re-solved in place.

    Its structure (variables, rows, coefficients) depends only on the network and the switching state; an OPF on the
    same copy changes numbers only: the in-service units' bounds (rows `Generator-fix-p-lower`/`upper`), their segment
    widths and slopes (the `gs-segment` columns' upper bounds and costs) and Pmin (`gs-segment-sum`), and the loads
    (the right-hand side of the nodal balance, Σ p_set of the bus's loads, as PyPSA writes it). The first solve builds
    the model and takes its matrices once (`m.matrices`) into a HiGHS instance it keeps; a later solve writes those
    numbers into the frames and into HiGHS and re-runs it, from the last basis when `warm`. The updated LP equals a
    fresh build entry for entry (`lp()`; tests/test_pypsa_speed.py)."""

    def __init__(self, eng: PypsaEngine, x: dict, segments: int):
        import xarray as xr

        self.eng, self.segments = eng, segments
        self.gens, self.names = x["gens"], x["names"]
        case, topo, view = eng.case, eng.topo, eng.view
        rate = case.branch[:, RATE_A]
        mon = topo.branch_on & (rate > 0) & topo.live[topo.f]
        with quiet():
            n = eng.n.copy()  # the optimisation's own copy: its frames hold the dispatch, not a power flow
            n.set_snapshots([NOW])
            n.generators["p_set"] = np.nan  # PyPSA 1.2 fixes a unit whose p_set is set; the LP dispatches all
            # a dispatch, not capacity expansion or unit commitment (an imported PyPSA network can carry either): each
            # unit between Pmin and Pmax, as the kernel's OPF and as branches' s_nom_extendable below
            n.generators["p_nom_extendable"] = False
            n.generators["committable"] = False
            for comp in ("Line", "Transformer"):
                df = n.c[comp].static
                df["s_nom_extendable"] = False  # unrated branches get no limit row below
                # PyPSA 1.2's Kirchhoff cycles still run through out-of-service branches, with their flow left out of
                # the row: a meshed network with an open branch is over-constrained. They leave the copy.
                off = df.index[~df["active"].astype(bool)]
                if len(off):
                    n.remove(comp, list(off))
            n._gs_sparse_kvl = True  # topology.kirchhoff builds the KVL rows (pypsa_model._route_kirchhoff)
            self.n = n
            self.gpos = n.generators.index.get_indexer(self.names)
            self.lpos = n.loads.index.get_indexer(eng.load_names)
            self._frames(x)
            m = n.optimize.create_model(include_objective_constant=False)  # the objective is replaced below
            sns = pd.Index([NOW], name="snapshot")
            seg_coords = {"name": self.names, "segment": np.arange(segments)}
            seg = m.add_variables(lower=0.0, upper=xr.DataArray(x["width"], coords=seg_coords), name="gs-segment")
            p = m.variables["Generator-p"].sel(name=self.names)
            m.add_constraints(p - seg.sum("segment") == xr.DataArray(x["lo"][None, :],
                                                                     coords={"snapshot": sns, "name": self.names}),
                              name="gs-segment-sum")
            obj = (seg * xr.DataArray(x["slope"], coords=seg_coords)).sum()
            self.slacks = []
            for comp in ("Line", "Transformer"):
                for nm in (f"{comp}-fix-s-lower", f"{comp}-fix-s-upper"):
                    if nm in m.constraints:
                        m.remove_constraints(nm)
                rows = eng.br_rows[comp]
                rows = rows[mon[rows]]
                if not len(rows):
                    continue
                bn = list(view.branch_names[rows])
                s_ = m.variables[f"{comp}-s"].sel(name=bn)
                F = xr.DataArray(rate[rows][None, :], coords={"snapshot": sns, "name": bn})
                idx = [sns, pd.Index(bn, name="name")]
                up = m.add_variables(lower=0.0, coords=idx, name=f"gs-{comp}-over")
                dn = m.add_variables(lower=0.0, coords=idx, name=f"gs-{comp}-under")
                # named as PyPSA names its own limits, so assign_duals writes mu_upper and mu_lower
                m.add_constraints(s_ - up <= F, name=f"{comp}-fix-s-upper")
                m.add_constraints(s_ + dn >= -F, name=f"{comp}-fix-s-lower")
                obj = obj + VIOLATION_PENALTY * (up.sum() + dn.sum())
                self.slacks.append((comp, rows))
            m.add_objective(obj, overwrite=True)
            M = m.matrices
            if not _unscaled(m, M):
                raise RuntimeError("the LOPF has scaled rows or columns; Lopf writes unscaled numbers")
        self.m = m
        col = np.full(m._xCounter, -1, dtype=np.int64)
        col[M.vlabels] = np.arange(len(M.vlabels))
        row = np.full(m._cCounter, -1, dtype=np.int64)
        row[M.clabels] = np.arange(len(M.clabels))
        self.vlabels, self.clabels = M.vlabels, M.clabels

        def rows_of(name, names=None):
            lab = m.constraints[name].labels.sel(snapshot=NOW)
            return row[(lab if names is None else lab.sel(name=names)).to_numpy()]

        # where a solve's numbers go (`update`); a model without one of these rows is rebuilt for every solve instead
        try:
            self.r_lower = rows_of("Generator-fix-p-lower", self.names)
            self.r_upper = rows_of("Generator-fix-p-upper", self.names)
            self.r_segsum = rows_of("gs-segment-sum", self.names)
            self.c_seg = col[m.variables["gs-segment"].labels.sel(name=self.names).to_numpy()]  # (units, segments)
            # the nodal balance: PyPSA splits the buses by connection count into a few constraints
            bal_rows, bal_bus = [], []
            for nm in m.constraints:
                if nm.startswith("Bus") and nm.endswith("nodal_balance"):
                    lab = m.constraints[nm].labels.sel(snapshot=NOW)
                    keep = lab.to_numpy() >= 0
                    bal_rows.append(row[lab.to_numpy()[keep]])
                    bal_bus.append(lab.coords["name"].to_numpy()[keep])
            self.r_bal = np.concatenate(bal_rows)
            bus_pos = pd.Index(n.buses.index).get_indexer(np.concatenate(bal_bus))
            load_bus = pd.Index(n.buses.index).get_indexer(n.loads["bus"].iloc[self.lpos])
            self.bal_of_load = pd.Index(bus_pos).get_indexer(load_bus)  # each live load's balance row (-1: none)
            self.reusable = bool((self.r_lower >= 0).all() and (self.r_upper >= 0).all() and (self.r_segsum >= 0).all())
        except (KeyError, ValueError):
            self.reusable = False
        self.c_slack = {comp: (col[m.variables[f"gs-{comp}-over"].labels.to_numpy().ravel()],
                               col[m.variables[f"gs-{comp}-under"].labels.to_numpy().ravel()],
                               rows_of(f"{comp}-fix-s-upper"), rows_of(f"{comp}-fix-s-lower"))
                        for comp, _ in self.slacks}
        self.A = M.A.tocsc()
        self.c, self.lb, self.ub = M.c.copy(), M.lb.copy(), M.ub.copy()
        self.rl = np.where(M.sense != "<", M.b, -np.inf)
        self.ru = np.where(M.sense != ">", M.b, np.inf)
        self.h = highs_instance({"A": self.A, "cost": self.c, "lb": self.lb, "ub": self.ub, "rl": self.rl,
                                 "ru": self.ru})
        self.status, self.iterations = "", 0

    def _frames(self, x: dict) -> None:
        """The working state's numbers in the optimisation copy's frames (what a fresh build would read)."""
        g, n = self.n.generators, self.n
        _set_column(g, "p_nom", self.gpos, x["p_nom"])
        _set_column(g, "p_max_pu", self.gpos, x["p_max_pu"])
        _set_column(g, "p_min_pu", self.gpos, x["p_min_pu"])
        _set_column(n.loads, "p_set", self.lpos, x["load_p"])

    def lp(self) -> dict:
        """The LP HiGHS holds, as `m.matrices` gives a fresh build's: A (CSC), c, lb, ub, row bounds."""
        return {"A": self.A, "c": self.c, "lb": self.lb, "ub": self.ub, "rl": self.rl, "ru": self.ru}

    def update(self, x: dict) -> None:
        """Write the numbers of `x` (`_opf_numbers`) into the frames, the LP and HiGHS."""
        with quiet():
            self._frames(x)
        p_nom = x["p_nom"]
        # PyPSA's bounds rows read p_nom × p_min_pu and p_nom × p_max_pu
        self.rl[self.r_lower] = p_nom * x["p_min_pu"]
        self.ru[self.r_upper] = p_nom * x["p_max_pu"]
        self.rl[self.r_segsum] = self.ru[self.r_segsum] = x["lo"]
        bal = np.zeros(len(self.r_bal))
        has = self.bal_of_load >= 0
        np.add.at(bal, self.bal_of_load[has], x["load_p"][has])
        self.rl[self.r_bal] = self.ru[self.r_bal] = bal
        cols = self.c_seg.ravel()
        self.ub[cols] = x["width"].ravel()
        self.c[cols] = x["slope"].ravel()
        rows = np.concatenate([self.r_lower, self.r_upper, self.r_segsum, self.r_bal])
        h = self.h
        h.changeColsCost(len(cols), cols.astype(np.int32), self.c[cols])
        h.changeColsBounds(len(cols), cols.astype(np.int32), self.lb[cols], self.ub[cols])
        h.changeRowsBounds(len(rows), rows.astype(np.int32), self.rl[rows], self.ru[rows])

    def solve(self, x: dict, warm: bool = False):
        """Solve with the numbers of `x`: (pg, pf, lmp, mu, mu_dir, violation, objective), or None when HiGHS finds no
        optimum (`status` says why)."""
        from linopy.constants import Result, Solution, Status

        eng, m, n = self.eng, self.m, self.n
        case, topo = eng.case, eng.topo
        if self.reusable:
            self.update(x)
        if not warm:
            self.h.clearSolver()
        xs, y, status, obj = run_highs(self.h)
        self.iterations = int(self.h.getInfo().simplex_iteration_count)
        self.status = status.lower()
        if status != "Optimal":
            return None
        primal = np.full(m._xCounter, np.nan)
        primal[self.vlabels] = xs
        dual = np.full(m._cCounter, np.nan)
        dual[self.clabels] = y
        with quiet():
            for comp, attrs in OPF_FRAMES.items():  # empty result frames: PyPSA then writes them without merging
                for a in attrs:
                    n.c[comp].dynamic[a] = pd.DataFrame(index=n.snapshots)
            n._model = m
            m.assign_result(Result(Status.process("ok", "optimal"), Solution(primal, dual, obj)))
            n.optimize.assign_solution()
            n.optimize.assign_duals()
            # PyPSA 1.2 writes a branch's limit duals only when asked for every constraint's (13% of a re-solve):
            # the two limit rows' duals go in directly, as it would write them (mu_upper ≤ 0 ≤ mu_lower)
            for comp, rows in self.slacks:
                _, _, r_up, r_dn = self.c_slack[comp]
                names = list(eng.view.branch_names[rows])
                n.c[comp].dynamic["mu_upper"] = pd.DataFrame(y[r_up][None, :], index=n.snapshots, columns=names)
                n.c[comp].dynamic["mu_lower"] = pd.DataFrame(y[r_dn][None, :], index=n.snapshots, columns=names)
            del n.model  # the model stays with this Lopf; the network handed out carries results, not a stale model
        nb, nl = case.nb, case.nl
        pg = np.zeros(case.ng)
        pg[self.gens] = n.generators_t.p.loc[NOW, self.names].to_numpy(float)
        pf = np.zeros(nl)
        for comp, rows in eng.br_rows.items():
            rows = rows[topo.branch_on[rows]]
            if len(rows):
                pf[rows] = n.c[comp].dynamic.p0.loc[NOW, list(eng.view.branch_names[rows])].to_numpy(float)
        mu, mu_dir, viol = np.zeros(nl), np.zeros(nl, dtype=int), np.zeros(nl)
        for comp, rows in self.slacks:
            c_up, c_dn, r_up, r_dn = self.c_slack[comp]
            du, dl = y[r_up], y[r_dn]
            mu[rows] = np.abs(du) + np.abs(dl)
            mu_dir[rows] = np.where(np.abs(du) >= np.abs(dl), 1, -1)
            viol[rows] = xs[c_up] + xs[c_dn]
        mu_dir[mu < 1e-7] = 0
        mu[mu < 1e-7] = 0.0
        lmp = np.full(nb, np.nan)
        lmp[eng.live_buses] = n.buses_t.marginal_price.loc[NOW, eng.live_names].to_numpy(float)
        return pg, pf, lmp, mu, mu_dir, viol, obj + x["const"]


def _unscaled(m, M) -> bool:
    """Whether linopy hands the solver the model's own units (no row or column scaling), the units `Lopf` writes. Row
    scaling is read with linopy's own helper where it has one (0.10), else from each constraint's `scaling`."""
    try:
        from linopy.matrices import _row_scaling
    except ImportError:  # another linopy: its public per-constraint scaling, if any
        def _row_scaling(c):
            return np.asarray(getattr(c, "scaling", 1.0), dtype=float)
    cols = np.asarray(getattr(M, "var_scaling", 1.0), dtype=float)
    return bool(np.all(cols == 1.0)) and all(bool(np.all(_row_scaling(m.constraints[c]) == 1.0))
                                             for c in m.constraints)


def _set_column(df: pd.DataFrame, col: str, pos: np.ndarray, values) -> None:
    """`df[col]` with the rows at positions `pos` set to `values`: one column assignment, not a label lookup per
    row (`.loc` with thousands of names costs tens of ms per call at 8,800 buses)."""
    cur = df[col].to_numpy(copy=True)
    if cur.dtype == object or np.asarray(values).dtype == object:
        cur = cur.astype(object)
    cur[pos] = values
    df[col] = cur


OPF_FRAMES = {"Generator": ("p",), "Line": ("p0", "p1", "mu_upper", "mu_lower"),
              "Transformer": ("p0", "p1", "mu_upper", "mu_lower"), "Bus": ("marginal_price",)}


def _allocate_pf(n) -> None:
    """PyPSA's own output allocation for `pf` (a superset of `lpf`'s), done once so every solve can `skip_pre`."""
    from pypsa.network.power_flow import _allocate_pf_outputs

    _allocate_pf_outputs(n, linear=False)


def _shares(bus: np.ndarray, base: np.ndarray, nb: int) -> np.ndarray:
    """Each load's share of its bus (by its own value; equal shares where the bus total is 0)."""
    tot = np.bincount(bus, weights=base, minlength=nb)
    cnt = np.bincount(bus, minlength=nb).astype(float)
    nz = tot[bus] != 0
    return np.where(nz, base / np.where(nz, tot[bus], 1.0), 1.0 / np.maximum(cnt[bus], 1))


def _loading(case: Case, s_abs: np.ndarray) -> np.ndarray:
    rate = case.branch[:, RATE_A]
    with np.errstate(divide="ignore", invalid="ignore"):
        return np.where(rate > 0, s_abs / rate * 100.0, np.nan)


# ---- kernel results into the same frames -------------------------------------------------------------------
FRAMES = {"Bus": ("v_mag_pu", "v_ang", "marginal_price"), "Generator": ("p", "q"),
          "Line": ("p0", "q0", "p1", "q1", "mu_upper", "mu_lower"),
          "Transformer": ("p0", "q0", "p1", "q1", "mu_upper", "mu_lower")}


def results_to_frames(engine: PypsaEngine, kind: str, r):
    """A copy of the engine's solve network with a result (kernel or PyPSA: DCResult, ACResult or OPFResult on the
    same view and topology) in the frames PyPSA fills: `buses_t.v_mag_pu`/`v_ang`, `generators_t.p`/`q`,
    `lines_t`/`transformers_t` `p0`, `q0`, `p1`, `q1`, and for an OPF `buses_t.marginal_price` and
    `mu_upper`/`mu_lower` (PyPSA's signs: `mu_upper` ≤ 0). Angles carry the kernels' reference convention."""
    with quiet():
        n = engine.n.copy()
        n.set_snapshots([NOW])
        for comp, attrs in FRAMES.items():
            for a in attrs:
                n.c[comp].dynamic[a] = pd.DataFrame(0.0, index=n.snapshots, columns=n.c[comp].static.index)
        live = engine.live_buses
        gn, gr = engine.gen_live_names, engine.gen_rows
        n.generators_t.p.loc[NOW, gn] = r.pg[gr]
        if kind == "ac":
            n.buses_t.v_mag_pu.loc[NOW, engine.live_names] = r.vm[live]
            n.buses_t.v_ang.loc[NOW, engine.live_names] = np.deg2rad(r.va[live])
            n.generators_t.q.loc[NOW, gn] = r.qg[gr]
            flows = {"p0": r.sf.real, "q0": r.sf.imag, "p1": r.st.real, "q1": r.st.imag}
        else:
            n.buses_t.v_mag_pu.loc[NOW, engine.live_names] = 1.0
            n.buses_t.v_ang.loc[NOW, engine.live_names] = r.theta[live]
            flows = {"p0": r.pf, "p1": -r.pf}
        if kind == "opf":
            n.buses_t.marginal_price.loc[NOW, engine.live_names] = r.lmp[live]
            flows["mu_upper"] = np.where(r.mu_dir > 0, -r.mu, 0.0)
            flows["mu_lower"] = np.where(r.mu_dir < 0, r.mu, 0.0)
        for comp, rows in engine.br_rows.items():
            if len(rows):
                for a, v in flows.items():
                    n.c[comp].dynamic[a].loc[NOW, engine.br_names[comp]] = v[rows]
    return n
