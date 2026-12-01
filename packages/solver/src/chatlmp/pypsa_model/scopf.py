"""SCOPF on PyPSA's own LOPF: the constraint-generation loop of `engine/scopf.py` growing one linopy model.

`lopf_model(engine, network)` is the `model` argument of `engine.scopf.solve_scopf`. It builds the LP on the solve
copy of the session's network (`solve.PypsaEngine`), as PyPSA's users build theirs:

1. `n.optimize.create_model()`: PyPSA's LOPF, its nodal balance per bus and Kirchhoff cycles over the branch flow
   variables `Line-s` and `Transformer-s` (the sparse KVL of `topology.kirchhoff`, phase shifts included), with the
   copy prepared as the OPF's (`solve.Lopf`): out-of-service branches removed, `p_set` cleared, the shunt conductance
   in the loads. PyPSA's branch limits (`*-fix-s-*`) are removed: which elements are monitored, at which limit, is
   the SCOPF's, and every network row is generated.
2. Chat LMP's terms, added to that model as linopy variables and constraints before anything is solved:
   each unit's cost as `segments` pieces (`gs-segment`, `gs-segment-sum`); with reserves, the AS awards
   (`Generator-gs_reserve_<product>`, so PyPSA writes them to `generators_t`), the AS demand steps
   (`gs-reserve-<product>-demand`), the balance rows whose duals are the MCPCs (`gs-reserve-<product>-balance`) and
   the headroom rows (`gs-reserve-headroom-up`, `-down`); and the violation slacks at the Att. P penalty, one per
   monitored element for its base-case rows and one for its contingency rows (`gs-scopf-violation`). The objective
   is replaced by theirs.
3. `m.matrices` goes to HiGHS once. The loop then appends each iteration's violated (element, contingency) rows
   to HiGHS and re-solves from the last basis, with Devex pricing (`LopfScopf.solve`). A row is the scan's own arithmetic over the base-case flow variables
   (`PostFlows.terms`): s_e + LODF_e,k·s_k for a single outage, the multi-element LODF for a list, less a tripped
   unit's output times its shift factor. Because the rows read PyPSA's flow variables, not the units, every bus
   balance dual is that bus's LMP, congestion included.
4. `finish` writes the generated rows (`gs-scopf-flow`, with per-pair slacks `gs-scopf-pair-violation` when
   `slack="pair"`) into the linopy model, hands it the solution (`assign_result`), and lets PyPSA write the frames:
   `generators_t.p` and the AS awards, `lines_t.p0`/`transformers_t.p0`, `buses_t.marginal_price`. Base-case rows
   that bind go to `mu_upper`/`mu_lower` on their branch, as PyPSA's own limits would. What PyPSA has no slot for is
   in `gs_` frames on the network: `n.gs_scopf_pairs` (every row with a shadow price or a violation) and
   `n.gs_reserves` (requirement, cleared MW and MCPC per product).

The result network carries the model (`n.model`): solving its `m.matrices` again gives the same optimum
(tests/test_scopf_pypsa.py), so a PyPSA user can inspect or extend the LP the run certified.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from ..engine.opf import highs_instance
from ..engine.reserves import PRODUCTS, UP
from ..engine.scopf import ZERO, HighsLP, Inputs, Pair, PostFlows, Prepared, ScopfOptions, penalty_for
from ..model.case import GS
from .solve import NOW, PypsaEngine, _set_column, _unscaled, quiet

RESERVE_VAR = "Generator-gs_reserve_{}"  # PyPSA writes a "Generator-<attr>" variable to generators_t[<attr>]
DEVEX = 1  # HiGHS's simplex_dual_edge_weight_strategy for the warm re-solves (see `LopfScopf.solve`)


def lopf_model(eng: PypsaEngine, n):
    """The `model` of `engine.scopf.solve_scopf` that builds the LP from PyPSA's LOPF on `eng`'s solve copy. `n` is a
    copy of `eng.n` the run may change (taken by the caller, under its lock)."""

    def build(inp: Inputs, prepared: Prepared, opts: ScopfOptions) -> "LopfScopf":
        return LopfScopf(eng, n, inp, prepared, opts)

    return build


def optimisation_copy(eng: PypsaEngine, n, inp: Inputs) -> None:
    """Prepare `n`, a copy of `eng.n`, for PyPSA's LOPF with the SCOPF's inputs, as `solve.Lopf` prepares the OPF's:
    out-of-service branches removed (PyPSA 1.2's cycles would run through them), `p_set` cleared (it would fix the
    units), units neither extendable nor committable, every branch limit fixed at `s_nom` (the SCOPF removes them
    again), each in-service unit's bounds from `inp`, and the loads drawing `inp.pd` plus the shunt conductance at 1 pu
    (PyPSA's nodal balance leaves it out; the DC models count it as load)."""
    case, topo = eng.case, eng.topo
    n.set_snapshots([NOW])
    n.generators["p_set"] = np.nan
    # a dispatch, not capacity expansion or unit commitment (an imported PyPSA network can carry either), as `solve.Lopf`
    n.generators["p_nom_extendable"] = False
    n.generators["committable"] = False
    for comp in ("Line", "Transformer"):
        df = n.c[comp].static
        df["s_nom_extendable"] = False
        off = df.index[~df["active"].astype(bool)]
        if len(off):
            n.remove(comp, list(off))
    n._gs_sparse_kvl = True  # topology.kirchhoff writes the KVL rows, phase shifts included
    hi, lo = inp.hi, inp.lo
    p_nom = np.abs(np.where(hi != 0, hi, lo))
    safe = np.where(p_nom > 0, p_nom, 1.0)
    gpos = n.generators.index.get_indexer(list(eng.view.gen_names[inp.gens]))
    _set_column(n.generators, "p_nom", gpos, p_nom)
    _set_column(n.generators, "p_max_pu", gpos, np.where(p_nom > 0, hi / safe, 0.0))
    _set_column(n.generators, "p_min_pu", gpos, np.where(p_nom > 0, lo / safe, 0.0))
    draw = inp.pd + np.where(topo.live, case.bus[:, GS], 0.0)
    _set_column(n.loads, "p_set", n.loads.index.get_indexer(eng.load_names), draw[eng.load_bus] * eng.p_share)


class LopfScopf(HighsLP):
    """PyPSA's LOPF plus the SCOPF's terms, as one linopy model held in HiGHS (see the module docstring)."""

    engine = "pypsa"

    def __init__(self, eng: PypsaEngine, n, inp: Inputs, prepared: Prepared, opts: ScopfOptions):
        import xarray as xr

        case, view = eng.case, eng.view
        if not np.array_equal(inp.gens, np.flatnonzero(eng.on)):
            raise ValueError("the SCOPF's units are not the solve copy's in-service units")
        self.eng, self.inp, self.opts, self.mon = eng, inp, opts, prepared.mon
        gens = inp.gens
        names = list(view.gen_names[gens])
        self.n, self.K = len(gens), inp.slope.shape[1]
        K = self.K
        sns = pd.Index([NOW], name="snapshot")
        lo = inp.lo
        with quiet():
            optimisation_copy(eng, n, inp)
            m = n.optimize.create_model(include_objective_constant=False)  # the objective is replaced below
            for comp in ("Line", "Transformer"):
                for nm in (f"{comp}-fix-s-lower", f"{comp}-fix-s-upper"):
                    if nm in m.constraints:
                        m.remove_constraints(nm)

            p = m.variables["Generator-p"].sel(name=names)
            seg_coords = {"name": names, "segment": np.arange(K)}
            seg = m.add_variables(lower=0.0, upper=xr.DataArray(inp.width, coords=seg_coords), name="gs-segment")
            m.add_constraints(p - seg.sum("segment") == xr.DataArray(lo[None, :], coords={"snapshot": sns,
                                                                                         "name": names}),
                              name="gs-segment-sum")
            obj = (seg * xr.DataArray(inp.slope, coords=seg_coords)).sum()
            obj = self._reserves(m, obj, names, sns)
            obj = self._violation(m, obj)
            m.add_objective(obj, overwrite=True)
            M = m.matrices
            if not _unscaled(m, M):
                raise RuntimeError("the LOPF has scaled rows or columns; the SCOPF writes unscaled rows")
        self.m, self.network = m, n
        self.vlabels, self.clabels = M.vlabels, M.clabels
        col = np.full(m._xCounter, -1, dtype=np.int64)
        col[M.vlabels] = np.arange(len(M.vlabels))
        row = np.full(m._cCounter, -1, dtype=np.int64)
        row[M.clabels] = np.arange(len(M.clabels))

        self.p_cols = col[m.variables["Generator-p"].labels.sel(snapshot=NOW, name=names).to_numpy()]
        self.seg_cols = col[m.variables["gs-segment"].labels.sel(name=names).to_numpy()].ravel()  # unit-major
        self.gen_col = np.full(case.ng, -1, dtype=np.int64)
        self.gen_col[gens] = self.p_cols
        # each branch's flow variable, by the view's row (-1: none, the branch is out of service or dead)
        self.s_col = np.full(case.nl, -1, dtype=np.int64)
        for comp in ("Line", "Transformer"):
            rows = np.flatnonzero(view.branch_comp == comp)
            if not len(rows) or f"{comp}-s" not in m.variables:
                continue
            lab = m.variables[f"{comp}-s"].labels.sel(snapshot=NOW).to_pandas()
            got = lab.reindex(view.branch_names[rows]).to_numpy()
            ok = ~pd.isna(got)
            self.s_col[rows[ok]] = col[got[ok].astype(np.int64)]
        # each live bus's balance row (PyPSA splits the buses into a few constraints by their connection count)
        bus_pos = {b: i for i, b in enumerate(view.bus_names)}
        self.bal_row = np.full(case.nb, -1, dtype=np.int64)
        for nm in m.constraints:
            if nm.startswith("Bus") and nm.endswith("nodal_balance"):
                lab = m.constraints[nm].labels.sel(snapshot=NOW)
                keep = lab.to_numpy() >= 0
                buses = [bus_pos[b] for b in lab.coords["name"].to_numpy()[keep]]
                self.bal_row[buses] = row[lab.to_numpy()[keep]]
        self.slacks = {}
        if "gs-scopf-violation" in m.variables:
            v = m.variables["gs-scopf-violation"].labels
            for kind, base in (("base", True), ("contingency", False)):
                cols = col[v.sel(case=kind).to_numpy()]
                self.slacks.update({(e, base): int(cols[e]) for e in range(self.mon.n)})
        self.as_cols, self.as_rows, self.dem_cols = {}, {}, {}
        r = inp.reserves
        if r is not None:
            for qi, q in enumerate(PRODUCTS):
                gi = np.flatnonzero(r.cap[:, qi] > 1e-9)
                a, d, b = RESERVE_VAR.format(q), f"gs-reserve-{q}-demand", f"gs-reserve-{q}-balance"
                self.as_cols[q] = (gi, col[m.variables[a].labels.sel(snapshot=NOW).to_numpy()] if a in m.variables
                                   else np.array([], np.int64))
                self.dem_cols[q] = col[m.variables[d].labels.to_numpy()] if d in m.variables else np.array([], np.int64)
                self.as_rows[q] = int(row[int(m.constraints[b].labels.values)]) if b in m.constraints else -1
        self.ncol0, self.nrow0 = len(M.vlabels), len(M.clabels)
        self.ncol, self.nrow = self.ncol0, self.nrow0
        self.h = highs_instance({"A": M.A.tocsc(), "cost": M.c, "lb": M.lb, "ub": M.ub,
                                 "rl": np.where(M.sense != "<", M.b, -np.inf),
                                 "ru": np.where(M.sense != ">", M.b, np.inf)})
        self.flow_rows: list[int] = []
        self.pair_slacks: list[tuple] = []  # (slack group, penalty) of each column `slack` added (slack="pair")
        self._solved = False

    # ---- building ---------------------------------------------------------------------------------------------
    def _reserves(self, m, obj, names: list, sns: pd.Index):
        """AS awards, demand steps, balance and headroom rows (engine/reserves.py's model, as `engine.scopf.LP`
        writes it)."""
        import xarray as xr

        r = self.inp.reserves
        if r is None:
            return obj
        p_lab = m.variables["Generator-p"].labels.sel(snapshot=NOW, name=names).to_numpy()
        award_lab = {}
        for qi, q in enumerate(PRODUCTS):
            gi = np.flatnonzero(r.cap[:, qi] > 1e-9)
            terms = []
            if len(gi):
                coords = {"snapshot": sns, "name": [names[i] for i in gi]}
                a = m.add_variables(lower=0.0, upper=xr.DataArray(r.cap[gi, qi][None, :], coords=coords),
                                    name=RESERVE_VAR.format(q))
                obj = obj + (a * xr.DataArray(r.offer[gi, qi][None, :], coords=coords)).sum()
                award_lab[q] = dict(zip(gi.tolist(), a.labels.sel(snapshot=NOW).to_numpy().tolist()))
                terms.append(a.sum())
            steps = r.curves.get(q, [])
            if steps:
                sc = {"step": np.arange(len(steps))}
                dm = m.add_variables(lower=0.0, upper=xr.DataArray([s[0] for s in steps], coords=sc),
                                     name=f"gs-reserve-{q}-demand")
                obj = obj - (dm * xr.DataArray([s[1] for s in steps], coords=sc)).sum()
                terms.append(-dm.sum())
            if terms:
                lhs = terms[0] if len(terms) == 1 else terms[0] + terms[1]
                m.add_constraints(lhs == 0.0, name=f"gs-reserve-{q}-balance")
        # headroom: p + Σ up-AS ≤ Pmax and p − RegDown ≥ Pmin per unit that carries them
        up_units, up_vars = [], []
        for i in range(len(names)):
            ups = [award_lab[q][i] for q in UP if q in award_lab and i in award_lab[q]]
            if ups:
                up_units.append(i)
                up_vars.append(np.r_[p_lab[i], ups])
        if up_units:
            _add_rows(m, "gs-reserve-headroom-up", "name", [names[i] for i in up_units], up_vars,
                      [np.ones(len(v)) for v in up_vars], "<=", self.inp.hi[up_units])
        dn = sorted(award_lab.get("REGDN", {}))
        if dn:
            _add_rows(m, "gs-reserve-headroom-down", "name", [names[i] for i in dn],
                      [np.r_[p_lab[i], award_lab["REGDN"][i]] for i in dn], [np.array([1.0, -1.0])] * len(dn),
                      ">=", self.inp.lo[dn])
        return obj

    def _violation(self, m, obj):
        """One violation slack per monitored element for its base-case rows and one for its contingency rows, at the
        penalty of its kV (or the uniform one). With `slack="pair"` every row gets its own as it is generated."""
        import xarray as xr

        if self.opts.slack != "element" or not self.mon.n:
            return obj
        kv, at = np.unique(self.mon.kv, return_inverse=True)  # penalties by kV band: once per voltage
        pen = np.array([[penalty_for(base, float(v), self.opts.penalty) for v in kv] for base in (True, False)])[:, at]
        coords = [pd.Index(["base", "contingency"], name="case"), pd.Index(np.arange(self.mon.n), name="element")]
        v = m.add_variables(lower=0.0, coords=coords, name="gs-scopf-violation")
        return obj + (v * xr.DataArray(pen, coords=coords)).sum()

    # ---- the loop's protocol --------------------------------------------------------------------------------
    def solve(self):
        """The first solve is HiGHS's default (presolve, dual steepest edge). Each later one warm-starts from the last
        basis, where HiGHS skips presolve and, with steepest edge, first recomputes every basic row's exact weight:
        one backward solve per row of PyPSA's full LOPF (its Kirchhoff cycles make those dense), which cost 3-5 s per
        re-solve on an 8,800-bus case for a handful of new rows. Devex pricing starts from unit weights instead:
        the same optimum, 0.15 s for five added rows there (12 ms against 153 ms on Texas2k)."""
        if self._solved:
            self.h.setOptionValue("simplex_dual_edge_weight_strategy", DEVEX)
        self._solved = True
        return super().solve()

    def slack(self, key, penalty: float) -> int:
        c = self.slacks.get(key)
        if c is None:  # slack="pair": a HiGHS column now, a linopy variable in `finish`
            c = super().slack(key, penalty)
            self.pair_slacks.append((key, penalty))
        return c

    def expressions(self, pf: PostFlows, rows: list, x, flows, pd_: np.ndarray) -> list[tuple]:
        """Rows over the base-case flow variables (and a tripped unit's output): `PostFlows.terms`."""
        out = []
        for br, bc, units, uc, const in pf.terms([(e, c) for e, c, _ in rows], pd_):
            cb = self.s_col[br]
            ok = cb >= 0  # a branch without a flow variable is out of service: its base flow is 0
            cols = np.r_[cb[ok], self.gen_col[units]].astype(np.int64)
            out.append((None, cols, np.r_[bc[ok], uc], float(const)))
        return out

    def prices(self, y: np.ndarray, pairs: list[Pair], inp: Inputs):
        """Each live bus's balance dual is its LMP; λ of an island is the LMP at its reference."""
        nb = self.eng.case.nb
        lmp = np.full(nb, np.nan)
        has = self.bal_row >= 0
        lmp[has] = y[self.bal_row[has]]
        isl_of = np.full(nb, -1)
        lam_i = np.zeros(len(inp.islands))
        refs = self.eng.topo.refs
        for i, (_, mask, _) in enumerate(inp.islands):
            isl_of[mask] = i
            ref = refs[mask[refs]]
            lam_i[i] = lmp[ref[0]] if len(ref) else np.nanmean(lmp[mask])
        lmp[isl_of < 0] = np.nan
        return lmp, lam_i, isl_of

    # ---- the result ---------------------------------------------------------------------------------------
    def finish(self, res: dict, x: np.ndarray, y: np.ndarray) -> dict:
        """The generated rows into the linopy model, the solution into it and into the network's frames."""
        import xarray as xr
        from linopy.constants import Result, Solution, Status

        m, n, mon = self.m, self.network, self.mon
        ctgs = res["ctgs"]
        pairs: list[Pair] = res["pairs"]
        with quiet():
            label_of = np.full(self.ncol, -1, dtype=np.int64)
            label_of[:self.ncol0] = self.vlabels
            obj = m.objective.expression
            if self.pair_slacks:
                keys = [f"{mon.names[k[0]]} | {ctgs.name(k[1])}" for k, _ in self.pair_slacks]
                coords = [pd.Index(np.arange(len(keys)), name="pair_slack")]
                ps = m.add_variables(lower=0.0, coords=coords, name="gs-scopf-pair-violation")
                m.add_objective(obj + (ps * xr.DataArray([p for _, p in self.pair_slacks], coords=coords)).sum(),
                                overwrite=True)
                cols = np.array([self.slacks[k] for k, _ in self.pair_slacks])
                label_of[cols] = ps.labels.to_numpy()
            row_label = np.full(self.nrow, -1, dtype=np.int64)
            row_label[:self.nrow0] = self.clabels
            if pairs:
                names = [f"{mon.names[p.element]} | {ctgs.name(p.ctg)} | {'+' if p.direction > 0 else '-'}"
                         for p in pairs]
                vars_, coefs, rhs = [], [], []
                for p in pairs:
                    keep = np.abs(p.coef) > ZERO  # as `HighsLP.add_flow_rows` wrote it
                    sl = self.slacks[(p.element, p.ctg < 0) if self.opts.slack == "element" else (p.element, p.ctg)]
                    vars_.append(np.r_[label_of[p.cols[keep]], label_of[sl]])
                    coefs.append(np.r_[p.direction * p.coef[keep], -1.0])
                    rhs.append(p.limit - p.direction * p.k)
                con = _add_rows(m, "gs-scopf-flow", "pair", np.arange(len(pairs)), vars_, coefs, "<=",
                                np.array(rhs))
                con.attrs["pairs"] = names  # (element | contingency | direction) of each row, in order
                row_label[[p.row for p in pairs]] = con.labels.to_numpy()
            if (label_of < 0).any() or (row_label < 0).any():
                raise RuntimeError("a HiGHS column or row of the SCOPF has no place in its linopy model")
            primal = np.full(m._xCounter, np.nan)
            primal[label_of] = x
            dual = np.full(m._cCounter, np.nan)
            dual[row_label] = y
            n._model = m
            m.assign_result(Result(Status.process("ok", "optimal"),
                                   Solution(primal, dual, res["objective"] - self.inp.const)))
            for comp, attrs in OPF_FRAMES.items():  # empty result frames: PyPSA then writes them without merging
                for a in attrs:
                    n.c[comp].dynamic[a] = pd.DataFrame(index=n.snapshots)
            n.optimize.assign_solution()
            n.optimize.assign_duals()
            self._frames(n, res, pairs, ctgs)
        return {"network": n}

    def _frames(self, n, res: dict, pairs: list[Pair], ctgs) -> None:
        """Base-case shadow prices on their branches (PyPSA's `mu_upper` ≤ 0 ≤ `mu_lower`), and the `gs_` frames."""
        view, mon = self.eng.view, self.mon
        mu = {}
        for p in pairs:
            k = int(mon.branch[p.element])
            if p.ctg < 0 and p.mu and k >= 0:
                mu[k] = mu.get(k, 0.0) + p.mu
        for comp in ("Line", "Transformer"):
            up = pd.DataFrame(0.0, index=n.snapshots, columns=n.c[comp].static.index)
            lo = up.copy()
            for k, v in mu.items():
                if view.branch_comp[k] == comp:
                    (up if v > 0 else lo).loc[NOW, view.branch_names[k]] = -abs(v) if v > 0 else abs(v)
            n.c[comp].dynamic["mu_upper"], n.c[comp].dynamic["mu_lower"] = up, lo
        rows = []
        for p in pairs:
            if p.mu == 0.0 and p.violation <= 1e-6:
                continue
            rows.append({"element": mon.names[p.element], "branch": view.branch_names[mon.branch[p.element]]
                         if mon.branch[p.element] >= 0 else None, "contingency": ctgs.name(p.ctg),
                         "contingency_id": p.ctg, "direction": p.direction, "shadow_price": abs(p.mu),
                         "flow": p.flow, "limit": p.limit, "violation": p.violation, "penalty": p.penalty,
                         "iteration": p.added})
        n.gs_scopf_pairs = pd.DataFrame(rows, columns=["element", "branch", "contingency", "contingency_id",
                                                       "direction", "shadow_price", "flow", "limit", "violation",
                                                       "penalty", "iteration"])
        rv = res.get("reserves")
        n.gs_reserves = None if rv is None else pd.DataFrame(
            {"requirement_mw": rv["requirement"], "cleared_mw": rv["cleared"], "mcpc": rv["mcpc"]}).loc[list(PRODUCTS)]


OPF_FRAMES = {"Generator": ("p",), "Line": ("p0", "p1"), "Transformer": ("p0", "p1"), "Bus": ("marginal_price",)}


def _add_rows(m, name: str, dim: str, coords, labels: list, coefs: list, sign: str, rhs: np.ndarray):
    """Constraint `name` with one row per entry: Σ coefs[i]·(the variables labelled labels[i]) `sign` rhs[i]."""
    import xarray as xr
    from linopy import LinearExpression

    width = max((len(v) for v in labels), default=0)
    vars_ = np.full((len(labels), width), -1, dtype=np.int64)
    co = np.zeros((len(labels), width))
    for i, (v, c) in enumerate(zip(labels, coefs)):
        vars_[i, :len(v)] = v
        co[i, :len(c)] = c
    crd = {dim: coords}
    lhs = LinearExpression(xr.Dataset({"coeffs": ((dim, "_term"), co), "vars": ((dim, "_term"), vars_)}, coords=crd),
                           m)
    return m.add_constraints(lhs, sign, xr.DataArray(np.asarray(rhs, float), coords=crd), name=name)


__all__ = ["lopf_model", "LopfScopf", "optimisation_copy"]
