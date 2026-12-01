"""Editable study sessions: a working state over an immutable case, with undo/redo and cached solvers.

The case model is a `pypsa.Network` (`Session.net`, docs/pypsa.md): the case's own Network until an edit changes it,
then the session's copy, which network ops (`add_*`, `remove`, `set`, ratings, impedances, interface limits) change
in place through PyPSA's component API (`pypsa_model/edits.py`, docs/flexibility.md). `Session.case` is its array view
(`pypsa_model/view.py`), the MATPOWER-layout arrays every kernel takes, rebuilt when the Network changes
(`net_version`). A market case (a plug-in's) has no Network and keeps its arrays.

The working state is the operating point over the network's elements (branch and generator status, dispatch,
setpoints, load scaling, injections, scenario knobs). It is small, so every edit keeps the state before and after;
the Network is never copied per edit: each network op records the steps that undo it. Undo applies those steps and
restores the state; redo applies the op again. When an op adds or removes elements the state follows them by name.
The edit log (`edit_ops`) is the record: replayed on the case it gives this exact session. Solvers are cached by
switching state (`Topology.key`): toggling a branch back reuses the earlier LU factorization.

`dc`, `ac`, `opf` and `scopf` each run on the engine the approximation settings name for it (`approx.engine_<op>`,
the kernel by default; docs/pypsa.md "The end state"): `kernel` runs the NumPy/SciPy/HiGHS engine on the view, `pypsa`
solves a copy of `net` carrying the working state with PyPSA (`pypsa_model/solve.py`, `pypsa_model/scopf.py`). Every
other analysis (sensitivities, N-1, transfer, hosting) runs on the view's arrays.

An AC solve of a case with voltage controls (`case.meta["controls"]`: PSS/E tap changers and switched shunts) runs the
control loop around whichever engine solves it (`chatlmp.controls`, `approx.ac_controls`); every solve starts from
the file's positions, and N-1 holds the base solve's (docs/voltage-controls.md).
"""
from __future__ import annotations

import copy
import secrets
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field, replace

import numpy as np

from .base.identity import Ids
from .approx import ApproxSettings, default_settings
from .cases import load_case, load_view
from .controls import ControlResult, Controls, apply_positions, kernel_pf, positions, pypsa_pf
from .controls import solve as solve_controls
from .engine.acpf import ACOptions, ACResult, ac_power_flow, ref_q_excess
from .engine.contingency import ContingencyOptions, N1Job, estimate_ms_per_outage
from .engine.dcpf import DCResult, DCSolver
from .engine.network import Topology, make_ybus, topology
from .engine.opf import PWL_SEGMENTS, DCOPFModel, OPFResult, solve_dc_opf
from .engine.scopf import ScopfOptions, ScopfResult, solve_scopf
from .engine.sensitivity import Group, check_transfer, lodf, make_group, transfer_ptdf
from .model.case import (
    BR_STATUS,
    BUS_AREA,
    F_BUS,
    GEN_STATUS,
    PD,
    PG,
    PMAX,
    PMIN,
    QD,
    RATE_A,
    T_BUS,
    VG,
    VMAX,
    VMIN,
    ZONE,
    Case,
)
from .pypsa_model import vocab

HISTORY_LIMIT = 200
ENGINE_CACHE = 4  # PyPSA solve copies a session keeps on a case under isolate.ISOLATE_BUSES buses (one above)


@dataclass
class WorkingState:
    branch_on: np.ndarray
    gen_on: np.ndarray
    pg: np.ndarray
    vg: np.ndarray
    pmax: np.ndarray
    area_scale: dict = field(default_factory=dict)
    renewables: float | None = None  # wind/solar availability as a fraction of nameplate (None = case)
    cost_model: str = "studio"
    zone_scale: dict = field(default_factory=dict)  # zone number (str) -> load factor
    bus_scale: dict = field(default_factory=dict)  # bus row (str) -> load factor
    inj: dict = field(default_factory=dict)  # bus row (str) -> MW injected by `transfer` edits (as negative load)
    # the session's own cost models (a loaded cost file): model -> {unit name: gencost row}; each table is never changed
    cost_tables: dict = field(default_factory=dict)

    def copy(self) -> "WorkingState":
        return WorkingState(self.branch_on.copy(), self.gen_on.copy(), self.pg.copy(), self.vg.copy(),
                            self.pmax.copy(), dict(self.area_scale), self.renewables, self.cost_model,
                            dict(self.zone_scale), dict(self.bus_scale), dict(self.inj), dict(self.cost_tables))


@dataclass
class Edit:
    op: dict
    label: str
    before: WorkingState
    after: WorkingState
    t: float = field(default_factory=time.time)
    change: object = None  # pypsa_model.edits.Change: what the op did to the Network (None: the operating point only)
    net_before: object = None  # a reset: the session's Network it put aside (None: it was the case's own)
    islanded: dict | None = None  # loaded buses this edit cut off from generation: {"buses", "load_mw"}
    restored: tuple | None = None  # a reset: (added, removed), the case's elements back and the added ones gone
    target: dict | None = None  # the element the op acts on: {"kind", "key"} (edit_list.py)
    values: dict | None = None  # attribute -> [before, after, the case's value] (edit_list.py)

    def structure(self, undone: bool = False) -> dict:
        """{"added", "removed", "islanded"}: what the edit added and removed (swapped when it was undone)."""
        ch = self.change
        added, removed = (ch.added, ch.removed) if ch is not None else self.restored or ({}, {})
        if undone:
            added, removed = removed, added
        return {"added": added, "removed": removed, "islanded": None if undone else self.islanded}


def new_id() -> str:
    """An unguessable session id (128 random bits): a session's id is what lets a client drive it (docs/security.md)."""
    return "s-" + secrets.token_urlsafe(16)


class Session:
    def __init__(self, case_id: str):
        self.id = new_id()
        loaded = load_case(case_id)
        if loaded.meta.get("kind") == "market":
            self.base_view = None
            self.base_net = None
            self.base_case: Case = loaded
        else:
            self.base_view = load_view(case_id)  # shared by every session on the case: never edited
            self.base_net = self.base_view.n
            self.base_case = self.base_view.case
        self._net = None  # the session's own Network once an edit changes it (None: the case's, shared)
        self._edited: tuple | None = None  # (net_version, view of _net)
        self.net_version = 0  # bumps whenever `net` changes (any network op, its undo or redo)
        self._log: list[dict] = []  # the oldest edits, once the undo history has let them go (see `edit_ops`)
        self._rewriting = False  # inside `rewrite`: the history is trimmed when it is done
        self._engines: OrderedDict = OrderedDict()  # (net_version, topology key) -> pypsa_model.solve.PypsaEngine
        self.last_network = None  # the PyPSA solve network of the last pypsa-engine solve (results in its frames)
        self._controls: tuple | None = None  # (net_version, the case's voltage controls or None)
        self._table_cost: tuple | None = None  # (net_version, a session cost table, its gencost over the view's units)
        c = self.base_case
        self.state = WorkingState(
            branch_on=c.branch[:, BR_STATUS] > 0,
            gen_on=c.gen[:, GEN_STATUS] > 0,
            pg=c.gen[:, PG].copy(),
            vg=c.gen[:, VG].copy(),
            pmax=c.gen[:, PMAX].copy(),
            cost_model=c.meta.get("costs", "case"),
        )
        self.initial = self.state.copy()
        self.history: list[Edit] = []
        self.future: list[Edit] = []
        self.version = 0
        self.mode = "dc"
        self.approx: ApproxSettings = default_settings()
        self.lock = threading.RLock()
        self._solvers: OrderedDict[int, DCSolver] = OrderedDict()
        self._opf_models: OrderedDict[int, DCOPFModel] = OrderedDict()  # the kernel's OPF LP per switching state
        self._topo: Topology | None = None
        self.last_dc: DCResult | None = None
        self.last_ac: ACResult | None = None
        self.last_ac_version = -1  # the state `last_ac` solved (it stays a warm start after an edit, not a result)
        self.last_opf: OPFResult | None = None
        self.last_scopf: ScopfResult | None = None
        self.scopf_job: ScopfJob | None = None
        self.last_ctg: dict | None = None
        self.ctg_job: N1Job | None = None
        self.tasks: dict[str, TaskJob] = {}  # background transfer and hosting runs, by tool
        self._n1_est: tuple | None = None
        self.subscribers: list = []
        # A case of another kind than "grid" is set up by the plug-in that registered that kind (`Plugin.session_kinds`):
        # a PTDF-form market case has no power flow; its "solution" is a published market interval (`self.market`)
        self.market = None
        kind = c.meta.get("kind", "grid")
        if kind != "grid":
            from . import plugins

            setup = plugins.merged("session_kinds", "session kind")[0].get(kind)
            if setup is not None:
                setup(self)

    # ---- derived inputs ------------------------------------------------------------------------------
    def _network(self) -> tuple:
        """(net, view) as edited: the case's own, or the session's Network and its view (cached per version). Under
        the lock, so a reader never builds the view from a network an edit is changing, nor keeps it under the next
        version."""
        with self.lock:
            if self._net is None:
                return self.base_net, self.base_view
            if self._edited is None or self._edited[0] != self.net_version:
                from .pypsa_model.edits import edited_view

                view = edited_view(self._net, self.base_view)
                # what pool workers replay on their own copy of the case (engine/parallel.py `_patched`)
                view.case.meta["patch"] = {"edits": self.network_edits()}
                self._edited = (self.net_version, view)
            return self._net, self._edited[1]

    def _own_net(self):
        """The session's Network, copied from the case's on the first edit that changes it."""
        if self._net is None:
            self._net = self.base_net.copy()
        return self._net

    @property
    def net(self):
        """The session's `pypsa.Network`: the case's Network with the network edits applied (None for a market
        case). Treat it as read-only; edits go through `apply`."""
        return None if self.base_net is None else self._network()[0]

    @property
    def view(self):
        """The array view of `net` (`pypsa_model.view.View`; None for a market case)."""
        return None if self.base_net is None else self._network()[1]

    @property
    def case(self) -> Case:
        """The case as edited: the arrays of `net` (a market case: its own arrays)."""
        if self.base_net is None:
            return self.base_case
        return self._network()[1].case

    @property
    def pd(self) -> np.ndarray:
        return self._pd_for(self.state)

    @property
    def qd(self) -> np.ndarray:
        return self._load_factor(self.state) * self.case.bus[:, QD]

    @property
    def topo(self) -> Topology:
        if self._topo is None:
            self._topo = topology(self.case, self.state.branch_on, self.state.gen_on)
        return self._topo

    def solver(self) -> DCSolver:
        topo = self.topo
        if not self.approx.dc_factor_reuse:
            return DCSolver(self.case, topo)
        key = topo.key
        if key in self._solvers:
            self._solvers.move_to_end(key)
            return self._solvers[key]
        s = DCSolver(self.case, topo)
        self._solvers[key] = s
        if len(self._solvers) > 8:
            self._solvers.popitem(last=False)
        return s

    def gencost(self) -> np.ndarray:
        """The cost curves (MATPOWER gencost rows, one per unit of the view) of the working state's cost model: a table
        of the session's own (a loaded cost file, by unit name), else one of the case's. A model in neither is an error,
        never a silent fall back to another model's prices."""
        with self.lock:
            st = self.state
            table = st.cost_tables.get(st.cost_model)
            if table is not None:
                return self._gencost_of(table)
            models = self.case.meta.get("cost_models") or {}
            if st.cost_model in models:
                g = models[st.cost_model]
                return g if g is not None else self.case.gencost
            if not models or st.cost_model == self.initial.cost_model:  # the case's own costs
                return self.case.gencost
            raise ValueError(f"cost model {st.cost_model!r} is neither the case's ({', '.join(models)}) nor one this "
                             "session loaded")

    def cost_models(self) -> list[str]:
        """The cost models the session can switch to: the case's, then those it loaded itself."""
        own = list((self.case.meta.get("cost_models") or {}))
        return own + [m for m in self.state.cost_tables if m not in own]

    def _gencost_of(self, table: dict) -> np.ndarray:
        """A session cost table over the view's units, by name; a unit it does not name (one added since) keeps the
        network's own cost columns."""
        hit = self._table_cost
        if hit is not None and hit[0] == self.net_version and hit[1] is table:
            return hit[2]
        c = self.case
        own = c.gencost if c.gencost is not None else None
        if own is None:
            from .model.costs import default_gencost

            own = default_gencost(c)
        rows = [table.get(str(x)) for x in self.view.gen_names]
        width = max([len(r) for r in rows if r is not None] + [np.asarray(own).shape[1]])
        out = np.zeros((c.ng, width))
        for g, r in enumerate(rows):
            src = np.asarray(r if r is not None else own[g], float)
            out[g, :len(src)] = src
        self._table_cost = (self.net_version, table, out)
        return out

    # ---- edits ---------------------------------------------------------------------------------------
    def apply(self, op: dict) -> Edit:
        if self.market is not None:
            raise ValueError("a market case has no physical network to edit")
        from . import edit_list

        with self.lock:
            pre = edit_list.capture(self, op)
            e = self._do(op, self.state.copy())
            edit_list.finish(self, e, pre)
            self.history.append(e)
            if not self._rewriting:
                self._trim()
            self.future.clear()
            if self._edited is not None:  # the view was built while the op applied, before it joined the log
                self._edited[1].case.meta["patch"] = {"edits": self.network_edits()}
            return e

    def _do(self, op: dict, before: WorkingState) -> Edit:
        """Apply one op: its network part (`pypsa_model.edits`), then its operating-point part. Either both apply or
        neither does."""
        from .pypsa_model import edits

        kind = op.get("op")
        watch = _may_island(op)
        dead0 = self._dead_load() if watch else None
        if kind == "reset":
            restored = (self.elements_removed(), self.elements_added())
            old = self._net
            self._net = None
            if old is not None:
                self._net_changed("structure")
            after = self.initial.copy()
            try:
                islanded = self._islanded(dead0, after)
            except Exception:
                self._net = old
                if old is not None:
                    self._net_changed("structure")
                raise
            self._set_state(after)
            return Edit(op, "Reset to case", before, after, net_before=old, islanded=islanded, restored=restored)
        change = None
        st = before.copy()
        old_view = self.view
        fresh = self._net is None
        if edits.touches_network(op):
            try:
                change = edits.apply(self._own_net(), op, self.base_net)
            except Exception:  # nothing changed: a copy made for this op goes again
                if fresh:
                    self._net = None
                raise
            if change.changed:
                self._net_changed(change.kind)
        elif kind == "set":  # operating-point attributes only: resolved and checked on the network, left as it is
            change = edits.apply(self.net, op, self.base_net)
        try:  # anything that fails once the network changed takes the change back: the op applies whole or not at all
            if change is not None and change.structural:
                st = _remap(st, old_view, self.view)
            label = self._apply_op(st, op, change)
            islanded = self._islanded(dead0, st) if watch else None
        except Exception:
            if change is not None and change.changed:
                edits.revert(self._net, change)
                if fresh:
                    self._net = None
                self._net_changed(change.kind)
            raise
        self._set_state(st)  # last: the state, its version and the results move only for an op that applied
        return Edit(op, label, before, st, change=change, islanded=islanded)

    def _trim(self) -> None:
        """Undo reaches back HISTORY_LIMIT edits; the log keeps every op older than that."""
        if len(self.history) > HISTORY_LIMIT:
            self._log.extend(x.op for x in self.history[:-HISTORY_LIMIT])
            del self.history[:-HISTORY_LIMIT]

    def rewrite(self, ops: list[dict]) -> tuple[list[Edit], list[Edit]]:
        """Make `ops` the undo history's edits, in order (the edit list's remove and put back); older edits only the log
        keeps stay ahead of them. The edits from the first one that differs are undone, exactly, and the rest of `ops`
        applied as new edits, so the redo history goes, as after any edit; `ops` equal to the history change nothing.
        All or nothing: should an op fail, the session is put back as it was (its redo history too, its results, both
        versions and its running jobs: every undo and redo is exact, so the network is the one it was) and the error
        raised. Returns (the edits taken off, the edits applied)."""
        with self.lock:
            cur = [e.op for e in self.history]
            k = 0
            while k < min(len(cur), len(ops)) and cur[k] == ops[k]:
                k += 1
            if k == len(cur) == len(ops):
                return [], []
            n_undo = len(cur) - k
            kept_results = (self.version, self.net_version, self.last_opf, self.last_ctg, self.last_scopf, self.last_ac,
                            self.last_ac_version, self.last_network)
            # the history is trimmed once it stands, so a failure can undo every new edit; jobs are cancelled then too
            self._rewriting = True
            new: list[Edit] = []
            off: list[Edit] = []
            kept = None
            try:
                for _ in range(n_undo):  # counted one by one: a failure redoes exactly those undone
                    off.append(self.undo())
                kept, self.future = self.future, []  # the redo history, then the edits just undone (last: the first)
                for op in ops[k:]:
                    new.append(self.apply(op))
            except Exception:
                for _ in new:
                    self.undo()
                if kept is not None:
                    self.future = kept
                for _ in off:
                    self.redo()
                (self.version, self.net_version, self.last_opf, self.last_ctg, self.last_scopf, self.last_ac,
                 self.last_ac_version, self.last_network) = kept_results
                self._edited = self._controls = self._table_cost = None  # built under the versions just given back
                self._engines.clear()
                raise
            finally:
                self._rewriting = False
            self._trim()
            self.cancel_jobs()  # their snapshots no longer match the network
            return off, new

    def undo(self) -> Edit | None:
        with self.lock:
            if not self.history:
                return None
            e = self.history.pop()
            self.future.append(e)
            if e.op.get("op") == "reset":
                if e.net_before is not None:
                    self._net = e.net_before
                    self._net_changed("structure")
            elif e.change is not None and e.change.changed:
                from .pypsa_model import edits

                edits.revert(self._net, e.change)
                if not self.network_edits():  # every network edit undone: share the case's Network again
                    self._net = None
                self._net_changed(e.change.kind)
            self._set_state(e.before.copy())
            return e

    def redo(self) -> Edit | None:
        with self.lock:
            if not self.future:
                return None
            e = self.future.pop()
            self.history.append(e)
            if e.op.get("op") == "reset":
                e.net_before, self._net = self._net, None
                if e.net_before is not None:
                    self._net_changed("structure")
            elif e.change is not None and e.change.changed:
                from .pypsa_model import edits

                e.change = edits.apply(self._own_net(), e.op, self.base_net)  # the same op on the same network
                self._net_changed(e.change.kind)
            self._set_state(e.after.copy())
            return e

    def _net_changed(self, kind: str) -> None:
        """The Network changed: a new version, so a new view; solvers and PyPSA solve copies hold the old one."""
        self.net_version += 1
        self._edited = None
        self._solvers.clear()
        self._opf_models.clear()
        self._engines.clear()
        self.last_network = None  # a solve copy of the old network: at most one copy lives
        self._topo = None
        self._n1_est = None
        if kind in ("structure", "impedance"):
            self.last_ac = None  # a warm start from another network's voltages

    def _dead_load(self, st: WorkingState | None = None) -> dict:
        """Loaded buses outside every live island, by bus name: their load in MW (under `st`, else the working
        state)."""
        if self.base_net is None:
            return {}
        if st is None or st is self.state:
            live, pd = self.topo.live, self.pd
        else:
            live, pd = topology(self.case, st.branch_on, st.gen_on).live, self._pd_for(st)
        names = self.view.bus_names
        return {str(names[i]): float(pd[i]) for i in np.flatnonzero(~live & (np.abs(pd) > 1e-9))}

    def _islanded(self, before: dict | None, st: WorkingState | None = None) -> dict | None:
        """The loaded buses an edit cut off (dead under `st`, else now, and not before): {"buses": [names],
        "load_mw"}, or None."""
        if before is None:
            return None
        now = self._dead_load(st)
        new = sorted(set(now) - set(before))
        if not new:
            return None
        return {"buses": new, "load_mw": round(sum(now[b] for b in new), 1)}

    def _set_state(self, st: WorkingState) -> None:
        shape = st.branch_on.shape != self.state.branch_on.shape or st.gen_on.shape != self.state.gen_on.shape
        topo_changed = shape or (not np.array_equal(st.branch_on, self.state.branch_on)
                                 or not np.array_equal(st.gen_on, self.state.gen_on))
        self.state = st
        if topo_changed:
            self._topo = None
        self.version += 1
        self.last_opf = None
        self.last_ctg = None
        self.last_scopf = None
        if not self._rewriting:  # a rewrite cancels them once it stands (a refused one keeps them)
            self.cancel_jobs()  # their snapshots no longer match the network

    def cancel_jobs(self) -> list[str]:
        """Stop every background job still running (N-1, SCOPF, transfer and hosting studies); the kinds stopped."""
        stopped = []
        if self.ctg_job is not None and self.ctg_job.state in ("pending", "screening", "running"):
            self.ctg_job.cancel()
            stopped.append("contingency")
        if self.scopf_job is not None and self.scopf_job.state == "running":
            self.scopf_job.cancel()
            stopped.append("scopf")
        for kind, job in self.tasks.items():
            if job.state == "running":
                job.cancel()
                stopped.append(kind)
        return stopped

    def branch_index(self, ref) -> int:
        """The row in `case` of a branch reference (a case row, a name or from-to[-ckt]; pypsa_model/refs.py)."""
        if self.base_net is None:
            return _branch_row(self.case, ref)
        from .pypsa_model import refs

        return self._row("branch", refs.resolve(self.net, "branch", ref)[1])

    def gen_index(self, ref) -> int:
        """The row in `case` of a unit reference (its case row or its name)."""
        if self.base_net is None:
            g = int(ref)
            if not 0 <= g < self.case.ng:
                raise IndexError(f"generator {g} out of range (0..{self.case.ng - 1})")
            return g
        from .pypsa_model import refs

        return self._row("gen", refs.resolve(self.net, "gen", ref)[1])

    def _row(self, kind: str, name: str) -> int:
        v = self.view
        key = ("_rows", kind)
        rows = getattr(v, "_rows_cache", None)
        if rows is None:
            rows = v._rows_cache = {}
        if key not in rows:
            names = v.branch_names if kind == "branch" else v.gen_names if kind == "gen" else v.bus_names
            rows[key] = {str(x): i for i, x in enumerate(names)}
        return rows[key][name]

    def _apply_op(self, st: WorkingState, op: dict, change=None) -> str:
        """The operating-point part of an op (the network part, if any, is `change`); returns the edit's label."""
        c = self.case
        kind = op.get("op")
        if kind == "set":
            for el, by_name in change.state.items():
                for name, vals in by_name.items():
                    if el == "branch":
                        st.branch_on[self._row("branch", name)] = bool(vals["on"])
                        continue
                    g = self._row("gen", name)
                    if "pmax" in vals:
                        st.pmax[g] = float(vals["pmax"])
                    if "on" in vals:
                        st.gen_on[g] = bool(vals["on"])
                    if "p" in vals:
                        st.pg[g] = float(vals["p"])
                    if "v" in vals:
                        st.vg[g] = float(np.clip(vals["v"], 0.85, 1.15))
            given = {vocab.canonical("gen", k) for k in op} if op.get("gen") is not None else set()
            if given & {"p", "pmax", "pmin"}:  # the dispatch stays within the unit's limits, new ones included
                g = self.gen_index(op["gen"])
                want = float(st.pg[g])
                st.pg[g] = float(np.clip(want, min(c.gen[g, PMIN], 0), st.pmax[g]))  # the working Pmax, as gen_p
                if st.pg[g] != want:
                    return change.label + (f" (clipped to {st.pg[g]:g} MW)" if "p" in given
                                           else f"; dispatch {want:g} → {st.pg[g]:g} MW")
            return change.label
        if change is not None:  # a network op with no operating-point part
            return change.label
        if kind == "branch_status":
            k = self.branch_index(op["branch"])
            on = bool(op["on"]) if "on" in op else not st.branch_on[k]
            st.branch_on[k] = on
            return f"{'Close' if on else 'Open'} {c.branch_label(k)}"
        if kind == "gen_p":
            g = self.gen_index(op["gen"])
            # within the working Pmax, which is the case's unless an edit set it (a renewables what-if curtails wind
            # and solar below it): the case's Pmax must not lift a curtailed unit back over what the scenario allows
            want = float(op["mw"])
            st.pg[g] = float(np.clip(want, min(c.gen[g, PMIN], 0), st.pmax[g]))
            clipped = f" (clipped to {st.pg[g]:g} MW)" if st.pg[g] != want else ""
            return f"Gen {c.bus_names[c.gen_bus[g]]} → {st.pg[g]:.0f} MW{clipped}"
        if kind == "gen_v":
            g = self.gen_index(op["gen"])
            st.vg[g] = float(np.clip(op["pu"], 0.85, 1.15))
            return f"Gen {c.bus_names[c.gen_bus[g]]} V → {st.vg[g]:.3f} pu"
        if kind == "gen_status":
            g = self.gen_index(op["gen"])
            st.gen_on[g] = bool(op["on"]) if "on" in op else not st.gen_on[g]
            return f"{'Start' if st.gen_on[g] else 'Trip'} gen at {c.bus_names[c.gen_bus[g]]}"
        if kind == "load_scale":
            factor = float(np.clip(op["factor"], 0.0, 3.0))
            old_pd = self._pd_for(st)
            if op.get("zone") is not None:
                zone = int(op["zone"])
                if not np.any(c.bus[:, ZONE] == zone):
                    raise KeyError(f"no zone {zone} in this case")
                st.zone_scale[str(zone)] = factor
                name = c.zone_names.get(zone, f"Zone {zone}")
            elif op.get("bus") is not None:
                i = c.bus_index(int(op["bus"]))
                st.bus_scale[str(i)] = factor
                name = c.bus_names[i]
            elif op.get("area") is None:  # no place given: every load in the case, area by area
                for area in np.unique(c.bus[:, BUS_AREA]).astype(int):
                    st.area_scale[str(area)] = factor
                name = "everywhere"
            else:
                area = int(op["area"])
                if not np.any(c.bus[:, BUS_AREA] == area):
                    raise KeyError(f"no area {area} in this case")
                st.area_scale[str(area)] = factor
                name = c.area_names.get(area, f"Area {area}")
            delta = float(self._pd_for(st).sum() - old_pd.sum())
            self._redispatch(st, delta)
            return f"Load {name} × {factor:.2f}"
        if kind == "transfer":
            from .engine.sensitivity import make_group

            mw = float(op["mw"])
            src = make_group(c, st.gen_on, op["source"]["kind"], op["source"]["id"], op.get("basis", "gen"))
            snk = make_group(c, st.gen_on, op["sink"]["kind"], op["sink"]["id"], op.get("basis", "gen"))
            for grp, sign in ((src, 1.0), (snk, -1.0)):
                for b, w in zip(grp.buses, grp.weights):
                    st.inj[str(int(b))] = st.inj.get(str(int(b)), 0.0) + sign * mw * float(w)
            return f"Transfer {src.label} → {snk.label} {mw:.0f} MW"
        if kind == "renewables":
            frac = float(np.clip(op["fraction"], 0.0, 1.0))
            nameplate = c.meta.get("pmax_nameplate")
            if nameplate is None:
                raise ValueError("this case has no renewable nameplate data")
            ren = np.array([f in ("wind", "solar") for f in c.gen_fuel])
            ren_on = ren & st.gen_on
            old = st.pg[ren_on].sum()
            st.pmax[ren] = nameplate[ren] * frac
            st.pg[ren] = st.pmax[ren]
            st.renewables = frac
            self._redispatch(st, -(st.pg[ren_on].sum() - old), exclude=ren)
            return f"Wind at {frac * 100:.0f}% of nameplate"
        if kind == "cost_model":
            model = op["model"]
            if op.get("costs") is not None:  # a table of the session's own, by unit name (a loaded cost file)
                st.cost_tables = {**st.cost_tables, model: _cost_table(op["costs"], self.view.gen_names)}
            elif model not in st.cost_tables and model not in c.meta.get("cost_models", {}):
                raise ValueError(f"unknown cost model {model!r}: the case has {', '.join(self.cost_models())}"
                                 + ("" if model != "uploaded" else "; a loaded cost table travels in the edit "
                                    "(costs=, or file= on the command line)"))
            st.cost_model = model
            return f"Costs: {model}"
        if kind == "restore_branches":
            # every branch back to its status in the network (the case's, or the one it was added with)
            case_on = c.branch[:, BR_STATUS] > 0
            n = int(np.sum(st.branch_on != case_on))
            st.branch_on = case_on.copy()
            return f"Restore {n} branch{'es' if n != 1 else ''}"
        raise ValueError(f"unknown edit op {kind!r}")

    def _load_factor(self, st: WorkingState) -> np.ndarray:
        c = self.case
        f = np.ones(c.nb)
        for a, x in st.area_scale.items():
            f[c.bus[:, BUS_AREA] == int(a)] *= x
        for z, x in st.zone_scale.items():
            f[c.bus[:, ZONE] == int(z)] *= x
        for b, x in st.bus_scale.items():
            f[int(b)] *= x
        return f

    def _pd_for(self, st: WorkingState) -> np.ndarray:
        pd = self._load_factor(st) * self.case.bus[:, PD]
        for b, mw in st.inj.items():
            pd[int(b)] -= mw
        return pd

    def _redispatch(self, st: WorkingState, delta: float, exclude: np.ndarray | None = None) -> None:
        """Spread a load change over online dispatchable units by headroom (AGC-style participation)."""
        c = self.case
        ok = st.gen_on.copy()
        if exclude is not None:
            ok &= ~exclude
        for _ in range(4):
            if abs(delta) < 1e-6:
                break
            room = (st.pmax - st.pg) if delta > 0 else (st.pg - np.minimum(c.gen[:, PMIN], st.pmax))
            room = np.where(ok, np.clip(room, 0, None), 0)
            if room.sum() <= 1e-9:
                break
            step = np.minimum(room, abs(delta) * room / room.sum())
            st.pg += np.sign(delta) * step
            delta -= np.sign(delta) * step.sum()

    # ---- analyses ------------------------------------------------------------------------------------
    def solve(self, mode: str | None = None, **opts) -> dict:
        """A DC or AC power flow on the working state; `engine="pypsa"|"kernel"` overrides the session setting."""
        with self.lock:
            if self.market is not None:
                return {"mode": "market", "interval": self.interval}
            mode = mode or self.mode
            if mode not in ("dc", "ac"):  # never kept as the session's mode: its later re-solves would run DC unasked
                raise ValueError(f"unknown solve mode {mode!r}: use dc or ac")
            if mode == "ac" and self.case.meta.get("dc_only"):
                raise ValueError("this case is DC-only")
            out = self._solve_ac(**opts) if mode == "ac" else self._solve_dc(opts.get("engine"))
            self.mode = mode
            return out

    def engine(self, op: str, engine: str | None = None) -> str:
        """The engine `op` ("dc", "ac", "opf" or "scopf") runs on: the one asked for, else the session's setting for
        it (`approx.engine_<op>`, the kernel by default)."""
        e = engine or self.approx.engine(op)
        if e not in ("pypsa", "kernel"):
            raise ValueError(f"unknown engine {e!r}: use pypsa or kernel")
        return e

    def pypsa_engine(self):
        """PyPSA's solve copy of `net` for the current switching state (cached per network version and topology,
        as the kernels cache an LU; `pypsa_model/solve.py`)."""
        from .pypsa_model.isolate import ISOLATE_BUSES
        from .pypsa_model.solve import PypsaEngine

        topo = self.topo
        key = (self.net_version, topo.key)
        if key in self._engines:
            self._engines.move_to_end(key)
            return self._engines[key]
        net, view = self._network()
        # a few solve copies on small cases (an outage click and its undo reuse them), one on large ones, whose copy
        # holds hundreds of MB; the last solve's network goes with its copy (docs/pypsa.md)
        keep = ENGINE_CACHE if self.case.nb < ISOLATE_BUSES else 1
        while len(self._engines) >= keep:
            _, old = self._engines.popitem(last=False)
            if any(self.last_network is x for x in (old.n, old.n_opf)):
                self.last_network = None
        eng = PypsaEngine(net, view, topo)
        self._engines[key] = eng
        return eng

    def _solve_dc(self, engine: str | None = None) -> dict:
        t0 = time.perf_counter()
        if self.engine("dc", engine) == "pypsa":
            eng = self.pypsa_engine()
            r = eng.dc(self.state.pg, self.pd)
            self.last_dc, self.last_network = r, eng.n
            dt = (time.perf_counter() - t0) * 1e3
            r.timings["total_ms"] = dt
            return {"mode": "dc", "dc": r, "ms": dt, "factor_ms": 0.0, "engine": "pypsa"}
        solver = self.solver()
        cached = solver.factor_ms
        r = solver.solve(self.state.pg, self.pd)
        self.last_dc = r
        dt = (time.perf_counter() - t0) * 1e3
        r.timings["total_ms"] = dt
        return {"mode": "dc", "dc": r, "ms": dt, "factor_ms": cached, "engine": "kernel"}

    def voltage_controls(self) -> Controls | None:
        """The case's voltage controls (`case.meta["controls"]`; docs/voltage-controls.md), None when it has none. The
        metadata keys tap changers by branch row, so after a structural edit each follows its branch by element name;
        a device whose branch or bus was removed drops out."""
        meta = self.base_case.meta.get("controls") if self.base_net is not None else None
        if not meta:
            return None
        if self._controls is None or self._controls[0] != self.net_version:
            case, view = self.case, self.view
            if view is not self.base_view:
                old = self.base_view.branch_names
                row = {str(x): i for i, x in enumerate(view.branch_names)}
                ltc = []
                for d in meta.get("ltc", []):
                    k = int(d.get("branch", -1))
                    if 0 <= k < len(old) and str(old[k]) in row:
                        ltc.append({**d, "branch": row[str(old[k])]})
                case = copy.copy(case)
                case.meta = {**case.meta, "controls": {**meta, "ltc": ltc}}
            ctl = Controls.from_case(case)
            self._controls = (self.net_version, ctl if ctl is not None and (ctl.n_ltc or ctl.n_shunt) else None)
        return self._controls[1]

    def held_case(self, res: ControlResult) -> Case:
        """The case at a controlled solve's final positions: what N-1 solves its outages on, so the controls hold the
        base solve's positions. `meta["patch"]["controls"]` carries them to pool workers (engine/parallel.py)."""
        c = self.case
        pos = positions(c, res.controls, res.state)
        work = apply_positions(c, pos)
        work.meta["patch"] = {**(c.meta.get("patch") or {}), "controls": pos}
        return work

    def _solve_ac(self, method: str | None = None, flat: bool = False, enforce_q_limits: bool = True,
                  engine: str | None = None, controls: bool | None = None) -> dict:
        if self.case.meta.get("dc_only"):
            raise ValueError("this case is DC-only")
        opts = ACOptions(method=method or self.approx.ac_method, enforce_q_limits=enforce_q_limits, flat_start=flat)
        V0 = None
        if self.approx.ac_warm_start and self.last_ac is not None and self.last_ac.converged and not flat:
            V0 = self.last_ac.V
        # PyPSA has no fast-decoupled method: a fast-decoupled solve is a kernel shortcut and runs on the kernel (the
        # session's engine setting gives way to it; an explicit request for both is refused, never silently swapped)
        if engine == "pypsa" and opts.method != "nr":
            raise ValueError("PyPSA has no fast-decoupled method: use --method nr with --engine pypsa, or the kernel "
                             "for fdxb")
        eng = self.engine("ac", engine) if opts.method == "nr" else "kernel"
        t0 = time.perf_counter()
        if eng == "pypsa":
            pe = self.pypsa_engine()

            def solve(o, v0):
                return pe.ac(self.state.pg, self.state.vg, self.pd, self.qd, o, v0)
        else:
            def solve(o, v0):
                return ac_power_flow(self.case, self.topo, pg=self.state.pg, vg=self.state.vg, pd=self.pd, qd=self.qd,
                                     opts=o, V0=v0)
        r = solve(opts, V0)
        if not r.converged and V0 is not None:  # a bad warm start never costs a solution
            r = solve(replace(opts, flat_start=False), None)
        ctl = self.voltage_controls() if (self.approx.ac_controls if controls is None else controls) else None
        cres = None
        if ctl is not None:  # the controls act around the same engine, starting from this solve
            st, pd, qd = self.state, self.pd, self.qd
            if eng == "pypsa":
                pf = pypsa_pf(pe, st.pg, st.vg, pd, qd, opts)
            else:
                pf = kernel_pf(self.topo, st.pg, st.vg, pd, qd, opts)
            try:
                r, cres, _ = solve_controls(self.case, self.topo, ctl, pf, r)
            finally:
                if eng == "pypsa":
                    pe.set_positions(None)  # the cached solve copy goes back to the file's positions
        if eng == "pypsa" and r.converged and opts.enforce_q_limits:  # the kernel's result carries it already
            r.ref_q = ref_q_excess(self.case, self.topo, r.qg)
        if r.converged:
            self.last_ac, self.last_ac_version = r, self.version
        if eng == "pypsa":
            self.last_network = pe.n
        dt = (time.perf_counter() - t0) * 1e3
        return {"mode": "ac", "ac": r, "ms": dt, "warm": V0 is not None, "engine": eng, "controls": cres}

    def ptdf(self, source: dict, sink: dict, basis: str = "gen") -> dict:
        with self.lock:
            t0 = time.perf_counter()
            s = self.solver()
            src: Group = make_group(self.case, self.state.gen_on, source["kind"], source["id"], basis)
            snk: Group = make_group(self.case, self.state.gen_on, sink["kind"], sink["id"], basis)
            check_transfer(self.case, self.topo, src, snk)
            v = transfer_ptdf(s, src, snk)
            if self.approx.ptdf_threshold > 0:
                v = np.where(np.abs(v) < self.approx.ptdf_threshold, 0.0, v)
            return {"ptdf": v, "source": src, "sink": snk, "ms": (time.perf_counter() - t0) * 1e3}

    def lodf(self, branch: int) -> dict:
        with self.lock:
            t0 = time.perf_counter()
            col, radial = lodf(self.solver(), branch)
            return {"lodf": col, "radial": radial, "ms": (time.perf_counter() - t0) * 1e3}

    def contingency_sets(self) -> dict:
        """What the Contingency tool can run: N-1, and an imported list and monitored set when the case has them."""
        c = self.case
        ctgs, mon = c.meta.get("contingencies"), c.meta.get("monitor")
        return {"n1": int(self.topo.branch_on.sum()),
                "imported": None if not ctgs else {"count": len(ctgs), "source": c.meta.get("contingency_source")},
                "monitor": None if mon is None else {
                    "branches": int(mon.branches.sum()), "buses": int(mon.buses.sum()),
                    "interfaces": len(mon.interfaces), "source": c.meta.get("monitor_source")}}

    def _n1_job(self, ac_top_k: int | None, source: str = "n1", monitored: bool = True) -> N1Job:
        """Build an N-1 job (or one over the case's imported contingency list) on a snapshot of the working
        state (DC screen included). `monitored` applies the case's imported monitored set when it has one.
        Call with the lock held."""
        solver = self.solver()
        dc = solver.solve(self.state.pg, self.pd)
        base_ac = held = None
        case = self.case
        k = self.approx.n1_ac_top_k if ac_top_k is None else ac_top_k
        if k > 0 and not self.case.meta.get("dc_only"):
            res = self._solve_ac(engine="kernel")  # N-1 runs on the kernels (its outage solves warm-start from V)
            base_ac = res["ac"] if res["ac"].converged else None
            held = res["controls"] if base_ac is not None else None
            if held is not None and held.moved:
                case = self.held_case(res["controls"])  # outages hold the base solve's tap and shunt positions
                solver = DCSolver(case, self.topo)
                dc = solver.solve(self.state.pg, self.pd)
        base_flow = base_ac.sf.real if base_ac is not None else dc.pf
        ctgs = None
        if source == "imported":
            ctgs = self.case.meta.get("contingencies")
            if not ctgs:
                raise ValueError("this case has no imported contingency list")
        elif source != "n1":
            raise ValueError(f"unknown contingency source {source!r}")
        mon = self.case.meta.get("monitor") if monitored else None
        opts = ContingencyOptions(ac_top_k=k, monitor=mon)
        job = N1Job(case, self.topo, solver, base_flow, dc.pbus, base_ac, self.state.pg, self.state.vg,
                    self.pd, self.qd, opts, contingencies=ctgs, dc_base=dc.pf)
        job.source, job.monitored = source, mon is not None
        job.base = "ac" if base_ac is not None else "dc"
        job.controls = held  # the base solve's voltage controls, whose positions every outage holds (None: no controls)
        job.version = self.version
        job.ids = Ids.of(self)  # its rows are named from this network, even once an edit makes it stale
        if self._n1_est is not None and self._n1_est[1] is not None:
            from .engine import parallel as par

            job.ms_estimate = self._n1_est[1] / par.workers() * 1.15
        return job

    def contingency(self, ac_top_k: int | None = None, progress=None, source: str = "n1",
                    monitored: bool = True) -> dict:
        """Blocking N-1 sweep (the API's background job is `start_contingency`)."""
        with self.lock:
            job = self._n1_job(ac_top_k, source, monitored)
            out = job.run(progress=progress).result()
            out["base"] = job.base
            self.last_ctg = out
            return out

    def start_contingency(self, ac_top_k: int | None = None, progress=None, source: str = "n1",
                          monitored: bool = True) -> N1Job:
        """Start an N-1 sweep in the background and return it at once (DC screen done, AC queued).

        The job works on a snapshot, so the session stays usable; an edit makes it stale (`job.version`)."""
        with self.lock:
            if self.ctg_job is not None:
                self.ctg_job.cancel()
            if (ac_top_k is None or ac_top_k > 0) and not self.case.meta.get("dc_only"):
                self.n1_estimate()  # a few timed solves (cached per state): the ETA's prior
            job = self._n1_job(ac_top_k, source, monitored)
            self.ctg_job = job

        def work():
            try:
                job.run(progress=progress)
            except Exception as e:  # surfaced through the job's state
                job.error = str(e)

        threading.Thread(target=work, name=f"n1-{self.id}", daemon=True).start()
        return job

    def n1_estimate(self) -> dict:
        """Time a few warm-started outage solves; scale by outage count and the worker pool."""
        from .engine import parallel as par

        with self.lock:
            n = int(self.topo.branch_on.sum())
            if self.case.meta.get("dc_only"):
                return {"outages": n, "workers": 0, "ms_per_outage": None, "full_s": None, "ac": False}
            key = (self.version, n)
            if self._n1_est is None or self._n1_est[0] != key:
                res = self._solve_ac(engine="kernel")
                ms = None
                if res["ac"].converged:
                    held = res["controls"] is not None and res["controls"].moved
                    ms = estimate_ms_per_outage(self.held_case(res["controls"]) if held else self.case, self.topo,
                                                res["ac"], self.state.pg, self.state.vg, self.pd, self.qd)
                self._n1_est = (key, ms)
            ms = self._n1_est[1]
        nw = par.workers() if n > 40 else 1
        # 1.15: chunk scheduling and result transfer, measured on Texas2k and an 8,800-bus case
        full = None if ms is None else ms * n / nw / 1e3 * 1.15
        return {"outages": n, "workers": nw, "ms_per_outage": None if ms is None else round(ms, 1),
                "full_s": None if full is None else round(full, 1), "ac": ms is not None}

    def opf(self, backend: str | None = None, engine: str | None = None, segments: int = PWL_SEGMENTS) -> OPFResult:
        """DC-OPF on the working state. `backend` ("highs" | "linopy") names a kernel backend, so asking for one
        runs the kernel; otherwise `engine` or the session setting decides. `segments`: pieces per unit's offer curve
        (a quadratic cost's resolution, `model.costs.offer_curves`), the same on every engine."""
        with self.lock:
            st = self.state
            pmin = np.where(st.gen_on, np.minimum(self.case.gen[:, PMIN], st.pmax), 0)
            if backend is None and self.engine("opf", engine) == "pypsa":
                from .pypsa_model import isolate

                if isolate.isolate(self.case.nb):  # a large case: in a short-lived process, so the memory comes back
                    r, self.last_network = isolate.opf(self.net, st.branch_on, st.gen_on, self.pd, self.gencost(),
                                                       st.pmax, pmin, segments)
                else:
                    eng = self.pypsa_engine()
                    r = eng.opf(self.pd, self.gencost(), st.pmax, pmin, segments=segments,
                                reuse=self.approx.pypsa_opf_reuse, warm=self.approx.pypsa_warm_start)
                    self.last_network = eng.n_opf
            elif (backend or self.approx.opf_backend) == "highs" and self.approx.opf_lp_reuse:
                r = self.opf_model(segments).solve(self.pd, self.gencost(), st.pmax, pmin)
            else:
                r = solve_dc_opf(self.case, self.topo, pd=self.pd, gencost=self.gencost(), pmax=st.pmax, pmin=pmin,
                                 backend=backend or self.approx.opf_backend, segments=segments)
            self.last_opf = r
            return r

    def opf_model(self, segments: int = PWL_SEGMENTS) -> DCOPFModel:
        """The kernel's OPF LP for the current switching state and pieces per offer curve, kept and re-solved with each
        solve's numbers (exact: `engine.opf.DCOPFModel`); two are kept, like an outage click and its undo."""
        key = (self.topo.key, segments)
        if key in self._opf_models:
            self._opf_models.move_to_end(key)
            return self._opf_models[key]
        while len(self._opf_models) >= 2:
            self._opf_models.popitem(last=False)
        m = self._opf_models[key] = DCOPFModel(self.case, self.topo, segments)
        return m

    def _scopf_snapshot(self, engine: str | None = None) -> tuple:
        """What a SCOPF run reads from the working state (call with the lock held): its arguments, the kernel's DC
        solver and the session version, and for the PyPSA engine the model builder over a copy of the solve network
        (taken here, so a solve running beside the job never shares its frames)."""
        st = self.state
        pmin = np.where(st.gen_on, np.minimum(self.case.gen[:, PMIN], st.pmax), 0)
        model = None
        if self.engine("scopf", engine) == "pypsa":
            from .pypsa_model.scopf import lopf_model

            eng = self.pypsa_engine()
            model = lopf_model(eng, eng.n.copy())
        return ((self.case, self.topo, self.pd, self.gencost(), st.pmax.copy(), pmin), self.solver(), self.version,
                model)

    def _keep_scopf(self, r: ScopfResult) -> None:
        """The run as the session's last (call with the lock held, when its version is current)."""
        self.last_scopf = r
        if r.network is not None:  # PyPSA's: its network, results in the frames, is the last PyPSA solve's
            self.last_network = r.network

    def scopf(self, opts: ScopfOptions | None = None, progress=None, cancel=None,
              engine: str | None = None) -> ScopfResult:
        """Security-constrained dispatch, blocking, on a snapshot of the working state (`engine/scopf.py`; on PyPSA's
        LOPF with `engine` "pypsa", `pypsa_model/scopf.py`)."""
        with self.lock:
            args, solver, version, model = self._scopf_snapshot(engine)
        r = solve_scopf(*args, opts or ScopfOptions(), solver=solver, progress=progress, cancel=cancel, model=model)
        r.version = version
        with self.lock:
            if version == self.version:
                self._keep_scopf(r)
        return r

    def start_scopf(self, opts: ScopfOptions | None = None, progress=None, engine: str | None = None,
                    on_iteration=None) -> "ScopfJob":
        """Start a SCOPF in the background; an edit cancels it. Each iteration goes to the job and then to
        `on_iteration`, which is in place before the thread starts; `progress(job)` runs when it ends."""
        with self.lock:
            if self.scopf_job is not None:
                self.scopf_job.cancel()
            args, solver, version, model = self._scopf_snapshot(engine)
            job = ScopfJob(opts or ScopfOptions(), version, on_iteration)
            job.case, job.ids, job.cost_model = self.case, Ids.of(self), self.state.cost_model  # stays its own
            self.scopf_job = job

        def work():
            try:
                r = solve_scopf(*args, job.options, solver=solver, progress=job.on_iteration, cancel=job.cancelled,
                                model=model)
                r.version = version
                job.finish(r)
                with self.lock:
                    if version == self.version and r.status != "Cancelled":
                        self._keep_scopf(r)
            except Exception as e:  # surfaced through the job
                job.fail(str(e))
            if progress:
                progress(job)

        threading.Thread(target=work, name=f"scopf-{self.id}", daemon=True).start()
        return job

    def transfer_inputs(self) -> tuple:
        """What a transfer or hosting study reads from the working state (a snapshot, so a job can run unlocked):
        (case, topology, solver, pg, pd, vg, qd)."""
        with self.lock:
            st = self.state
            return self.case, self.topo, self.solver(), st.pg.copy(), self.pd.copy(), st.vg.copy(), self.qd.copy()

    def start_task(self, kind: str, work, progress=None) -> "TaskJob":
        """Run `work(job)` in the background as this session's `kind` job (a new one cancels the previous; an edit
        cancels it too). `work` returns the result and reports through `job.progress` and `job.cancelled`."""
        with self.lock:
            old = self.tasks.get(kind)
            if old is not None:
                old.cancel()
            job = TaskJob(kind, self.version)
            self.tasks[kind] = job

        def run():
            try:
                job.finish(work(job))
            except Exception as e:  # surfaced through the job
                job.fail(str(e))
            if progress:
                progress(job)

        threading.Thread(target=run, name=f"{kind}-{self.id}", daemon=True).start()
        return job

    # ---- bookkeeping ---------------------------------------------------------------------------------
    def edit_ops(self) -> list[dict]:
        """The applied edits in order, which replayed on the case give this exact session (the undo history keeps
        the last HISTORY_LIMIT of them; the log keeps them all)."""
        return [dict(op) for op in self._log] + [dict(e.op) for e in self.history]

    def network_edits(self) -> list[dict]:
        """The ops of the log that change the Network, since the last reset: replayed on the case's Network they give
        `net` (pool workers do exactly that)."""
        from .pypsa_model import edits

        out: list[dict] = []
        for op in self.edit_ops():
            if op.get("op") == "reset":
                out = []
            elif edits.touches_network(op):
                out.append(op)
        return out

    def history_view(self) -> dict:
        """The undo history, every edit it holds in order (`edit_list.entry`: label, op, target, values, plain label),
        the next 30 redos, and how many older edits only the log keeps (`logged`)."""
        from .edit_list import entry

        return {
            "undo": [entry(self, e) for e in self.history],
            "redo": [{"label": e.label, "op": e.op} for e in reversed(self.future[-30:])],
            "logged": len(self._log),
            "version": self.version,
            "network_version": self.net_version,
        }

    def export_network(self):
        """A copy of `net` with the operating point written into it (status, dispatch, setpoints, Pmax, scaled loads,
        transfer injections as loads `T<bus>`, the cost model), so a solve of the file is a solve of the session
        (`pypsa_model/export.session_network`, what `cases export --to pypsa` writes)."""
        from .pypsa_model.export import session_network

        return session_network(self)

    def elements_added(self) -> dict:
        """Element names in `net` that the case's Network does not have, by kind (the payload's `user` flags)."""
        if self._net is None:
            return {}
        out = {}
        for kind, comps in (("bus", ("Bus",)), ("branch", ("Line", "Transformer")), ("gen", ("Generator",)),
                            ("load", ("Load",))):
            names = []
            for c in comps:
                names += [x for x in self._net.c[c].static.index if x not in self.base_net.c[c].static.index]
            if names:
                out[kind] = names
        return out

    def elements_removed(self) -> dict:
        """Element names of the case's Network that `net` no longer has, by kind."""
        if self._net is None:
            return {}
        out = {}
        for kind, comps in (("bus", ("Bus",)), ("branch", ("Line", "Transformer")), ("gen", ("Generator",)),
                            ("load", ("Load",))):
            names = []
            for c in comps:
                names += [x for x in self.base_net.c[c].static.index if x not in self._net.c[c].static.index]
            if names:
                out[kind] = names
        return out


def _branch_row(case: Case, ref) -> int:
    """A branch by row index or by "from-to[-ckt]" in external bus numbers."""
    if isinstance(ref, (int, np.integer)) or (isinstance(ref, str) and ref.strip().isdigit()):
        k = int(ref)
        if not 0 <= k < case.nl:
            raise IndexError(f"branch {k} out of range (0..{case.nl - 1})")
        return k
    parts = str(ref).strip().split("-")
    if len(parts) not in (2, 3) or not all(p.strip() for p in parts):
        raise ValueError(f"branch {ref!r}: use a row index or from-to[-ckt] in bus numbers")
    f, t = int(parts[0]), int(parts[1])
    ckt = parts[2].strip() if len(parts) == 3 else None
    fb, tb = case.branch[:, F_BUS].astype(int), case.branch[:, T_BUS].astype(int)
    hit = np.flatnonzero(((fb == f) & (tb == t)) | ((fb == t) & (tb == f)))
    if ckt is not None:
        hit = np.array([k for k in hit if case.branch_ckt[k].strip() == ckt], dtype=int)
    if len(hit) == 0:
        raise KeyError(f"no branch {ref!r}")
    if len(hit) > 1:
        raise ValueError(f"branch {ref!r} matches {len(hit)} circuits ({', '.join(case.branch_ckt[k] for k in hit)}): "
                         "add the circuit id, e.g. {f}-{t}-1".format(f=f, t=t))
    return int(hit[0])


def _may_island(op: dict) -> bool:
    """Whether an op can cut loaded buses off from generation (so the session reports what it islanded)."""
    kind = op.get("op")
    return kind in ("remove", "add_bus", "add_branch", "add_load", "branch_status", "gen_status", "restore_branches",
                    "reset") or (kind == "set" and ("on" in op or "active" in op))


def _cost_table(costs: dict, gen_names) -> dict:
    """A cost table of the session's own, checked: unit name -> a MATPOWER gencost row (model 1, piecewise linear, or 2,
    polynomial, with its points or coefficients), finite. Names no unit has are kept (a later edit may add the unit,
    or an earlier one in a rewritten list), but a table that names none of the network's units is refused."""
    import math

    out = {}
    for name, row in costs.items():
        r = [float(x) for x in row]
        if len(r) < 4 or not all(map(math.isfinite, r)) or r[0] not in (1, 2) or r[3] != int(r[3]) or r[3] < 0:
            raise ValueError(f"cost table: unit {name!r}: a gencost row is [model (1 or 2), startup, shutdown, n, …] "
                             f"with finite numbers, not {row!r}")
        need = 4 + int(r[3]) * (2 if int(r[0]) == 1 else 1)
        if len(r) < need:
            raise ValueError(f"cost table: unit {name!r}: n = {int(r[3])} needs {need} numbers, not {len(r)}")
        out[str(name)] = tuple(r[:need])
    if not set(out) & {str(x) for x in gen_names}:
        raise ValueError("cost table: it names none of this network's units (keys are unit names, `gens` key)")
    return out


def _remap(st: WorkingState, old, new) -> WorkingState:
    """The working state carried from one view to another by element name: elements that stay keep their status,
    dispatch and setpoints; new ones start from the network's values; row-keyed load factors and injections follow
    their bus."""
    nc = new.case

    def carry(old_names, new_names, values, default):
        pos = {str(x): i for i, x in enumerate(old_names)}
        idx = np.array([pos.get(str(x), -1) for x in new_names], dtype=int)
        out = np.array(default, copy=True)
        hit = idx >= 0
        out[hit] = values[idx[hit]]
        return out

    st.branch_on = carry(old.branch_names, new.branch_names, st.branch_on, nc.branch[:, BR_STATUS] > 0)
    st.gen_on = carry(old.gen_names, new.gen_names, st.gen_on, nc.gen[:, GEN_STATUS] > 0)
    st.pg = carry(old.gen_names, new.gen_names, st.pg, nc.gen[:, PG])
    st.vg = carry(old.gen_names, new.gen_names, st.vg, nc.gen[:, VG])
    st.pmax = carry(old.gen_names, new.gen_names, st.pmax, nc.gen[:, PMAX])
    rows = {str(x): i for i, x in enumerate(new.bus_names)}

    def by_bus(d: dict) -> dict:
        out = {}
        for b, val in d.items():
            r = rows.get(str(old.bus_names[int(b)]))
            if r is not None:
                out[str(r)] = val
        return out

    st.bus_scale, st.inj = by_bus(st.bus_scale), by_bus(st.inj)
    return st


def patched_case(case: Case, patch: dict) -> Case:
    """A copy of `case` with a row patch applied ("branch:<row>:<col>" and "interface:<name>" -> value): the kernels'
    reading of the earlier rating and impedance edits, kept as the oracle `build.apply_patch` is pinned to
    (tests/test_pypsa_model.py). Sessions edit their Network instead (`pypsa_model/edits.py`)."""
    branch = case.branch.copy()
    mon = case.meta.get("monitor")
    itf = {}
    for key, v in patch.items():
        kind, _, rest = key.partition(":")
        if kind == "branch":
            row, col = (int(x) for x in rest.split(":"))
            branch[row, col] = v
        elif kind == "interface":
            itf[rest] = v
    meta = dict(case.meta)
    if itf and mon is not None:
        meta["monitor"] = replace(mon, interfaces=[{**i, "rating": itf.get(i["name"], i.get("rating"))}
                                                   for i in mon.interfaces])
    return replace(case, branch=branch, meta=meta)


class ScopfJob:
    """A background SCOPF: state, the iterations so far, then the result (or the error)."""

    def __init__(self, options: ScopfOptions, version: int, listener=None):
        self.options, self.version = options, version
        self._listener = listener
        self.state = "running"  # running | done | error | cancelled
        self.iterations: list[dict] = []
        self.result: ScopfResult | None = None
        self.error: str | None = None
        self.started = time.time()
        self.finished: float | None = None
        self._cancel = threading.Event()

    def on_iteration(self, rec: dict) -> None:
        self.iterations.append(rec)
        if self._listener is not None:
            self._listener(rec)

    def cancel(self) -> None:
        self._cancel.set()

    def cancelled(self) -> bool:
        return self._cancel.is_set()

    def finish(self, r: ScopfResult) -> None:
        self.result = r
        self.state = "cancelled" if r.status == "Cancelled" else "done"
        self.finished = time.time()

    def fail(self, msg: str) -> None:
        self.error, self.state, self.finished = msg, "error", time.time()

    def view(self) -> dict:
        return {"state": self.state, "iterations": self.iterations, "error": self.error, "version": self.version,
                "elapsed_s": round((self.finished or time.time()) - self.started, 2),
                "options": self.options.model_dump()}


class TaskJob:
    """A background study (transfer capability, hosting): progress, cancel, then the result or the error."""

    def __init__(self, kind: str, version: int):
        self.kind, self.version = kind, version
        self.state = "running"  # running | done | error | cancelled
        self.done = self.total = 0
        self.phase = ""
        self.result = None
        self.error: str | None = None
        self.started = time.time()
        self.finished: float | None = None
        self._cancel = threading.Event()

    def progress(self, done: int, total: int, phase: str = "") -> None:
        self.done, self.total = int(done), int(total)
        if phase:
            self.phase = phase

    def cancel(self) -> None:
        self._cancel.set()

    def cancelled(self) -> bool:
        return self._cancel.is_set()

    def finish(self, result) -> None:
        self.result = result
        self.state = "cancelled" if self.cancelled() else "done"
        self.finished = time.time()

    def fail(self, msg: str) -> None:
        self.error, self.state, self.finished = msg, "error", time.time()

    def view(self) -> dict:
        return {"kind": self.kind, "state": self.state, "done": self.done, "total": self.total, "phase": self.phase,
                "error": self.error, "version": self.version,
                "elapsed_s": round((self.finished or time.time()) - self.started, 2)}


def violation_counts(case: Case, loading: np.ndarray, vm: np.ndarray | None, live: np.ndarray) -> dict:
    """Branch overloads and buses outside their voltage band: violations only (how many branches have a rating to
    overload is the summary's `rated_branches`, beside them)."""
    over = int(np.sum(np.nan_to_num(loading) > 100.0 + 1e-9) if loading is not None else 0)
    volt = 0
    if vm is not None:
        volt = int(np.sum(live & ((vm < case.bus[:, VMIN] - 1e-6) | (vm > case.bus[:, VMAX] + 1e-6))))
    return {"overloads": over, "voltage": volt}


def rated_branches(case: Case) -> int:
    """How many branches carry a rating (RATE_A > 0): the rest are unmonitored, with no loading to violate."""
    return int(np.sum(case.branch[:, RATE_A] > 0))


class SessionStore:
    """The open sessions, least recently used first. Local-first and single-user, it keeps `MAX_SESSIONS`: creating
    one past that closes the least recently used (`close`)."""

    MAX_SESSIONS = 12

    def __init__(self) -> None:
        self.sessions: OrderedDict[str, Session] = OrderedDict()
        self.lock = threading.Lock()
        self.on_close = None  # called with each session the store closes (the API tells its sockets)

    def create(self, case_id: str) -> Session:
        s = Session(case_id)
        with self.lock:
            self.sessions[s.id] = s
            gone = [self.sessions.popitem(last=False)[1] for _ in range(len(self.sessions) - self.MAX_SESSIONS)]
        for old in gone:
            self._closed(old)
        return s

    def get(self, sid: str) -> Session:
        with self.lock:
            if sid not in self.sessions:
                raise KeyError(sid)
            self.sessions.move_to_end(sid)  # used: the last to go
            return self.sessions[sid]

    def touch(self, sid: str) -> None:
        """Mark a session used without looking it up again (a WebSocket's messages: it holds the session itself)."""
        with self.lock:
            if sid in self.sessions:
                self.sessions.move_to_end(sid)

    def close(self, sid: str) -> Session | None:
        """Close one session: it leaves the store, its background jobs stop and its sockets are told."""
        with self.lock:
            s = self.sessions.pop(sid, None)
        if s is not None:
            self._closed(s)
        return s

    def _closed(self, s: Session) -> None:
        s.cancel_jobs()
        if self.on_close is not None:
            self.on_close(s)


__all__ = ["Session", "SessionStore", "WorkingState", "Edit", "ScopfJob", "violation_counts", "make_ybus"]
