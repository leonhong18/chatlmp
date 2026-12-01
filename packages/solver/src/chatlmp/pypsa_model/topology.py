"""PyPSA 1.2's topology and Kirchhoff-cycle steps, sparse: the same sub-networks and the same constraint rows, without
its dense matrices.

PyPSA's `Network.determine_network_topology` builds a dense bus × bus adjacency frame (8,807² entries on an
8,807-bus case) and runs `find_cycles` on every sub-network, which fills a `dok_matrix` one entry at a time (1.7 s of
every solve copy on Texas2k, though `lpf` and `pf` never read the cycles). The LOPF's
`define_kirchhoff_voltage_constraints` then calls `n.cycle_matrix()`, which runs the topology again and densifies the
cycle matrix (15,164 × 6,358 floats on that case, several copies of it): most of the 7 GB a process held after
one PyPSA OPF there. This module does the same steps sparsely:

- `determine_topology(n)`: PyPSA's sub-networks (the same partition and numbering: scipy's connected components on the
  same graph, then `SubNetwork` objects and `find_bus_controls` as PyPSA makes them), from a sparse adjacency and
  without cycles.
- `cycle_basis(n)`: `n.cycle_matrix()`'s cycles as a sparse matrix: networkx's `cycle_basis` on the graph PyPSA's
  `SubNetwork.graph` builds (same node and edge order), then the 2-edge cycles of parallel branches, column for column.
- `kirchhoff(n, sns)`: `define_kirchhoff_voltage_constraints` from those cycles: the same rows (Σ x·s·1e5 = 0 over
  each cycle, x the branch's `x_pu_eff`), in the same order and under the same name, with the phase shifts on the
  right-hand side (PyPSA 1.2's LOPF leaves them out; with a shift φ the DC flow is s = (θ0 − θ1 − φ)/x, so
  Σ C·x·s = −Σ C·φ around a cycle, scaled by the same 1e5). `pypsa_model.pypsa()` routes the LOPF's KVL step here for
  the solve copies that ask for it (`n._gs_sparse_kvl`), and to PyPSA's own function for every other network.

`tests/test_pypsa_speed.py` holds these to PyPSA's own functions: the same sub-networks and bus controls, and LP
matrices equal entry for entry.
"""
from __future__ import annotations

import numpy as np
import pandas as pd
import scipy.sparse as sp
from scipy.sparse import csgraph

PASSIVE = ("Line", "Transformer")  # PyPSA's passive branch components in its component order


def _branches(n, active_only: bool):
    """[(component, static frame)] of the passive branches (active ones when `active_only`)."""
    out = []
    for c in PASSIVE:
        df = n.c[c].static
        if active_only:
            df = df[df["active"].to_numpy(bool)]
        out.append((c, df))
    return out


def determine_topology(n) -> None:
    """`n.determine_network_topology()` (PyPSA 1.2, no investment periods, no scenarios) without its dense adjacency and
    without `find_cycles`; see the module docstring."""
    from pypsa.networks import SubNetwork

    buses = n.c.buses.static.index
    pos = pd.Series(np.arange(len(buses)), index=buses)
    rows, cols = [], []
    for _c, df in _branches(n, active_only=True):  # get_active_assets(None) is the `active` column
        rows.append(pos.reindex(df["bus0"]).to_numpy())
        cols.append(pos.reindex(df["bus1"]).to_numpy())
    r = np.concatenate(rows) if rows else np.zeros(0, int)
    k = np.concatenate(cols) if cols else np.zeros(0, int)
    adj = sp.coo_matrix((np.ones(len(r)), (r, k)), shape=(len(buses), len(buses))).tocsr()
    n_components, labels = csgraph.connected_components(adj, directed=False)
    sub_network_map = pd.Series(labels, buses, name="sub_network").astype(str)

    subs = n.c.sub_networks
    if not subs.static.empty:
        subs.static.drop(subs.static.index, inplace=True)
        for dynamic in subs.dynamic.values():
            dynamic.drop(dynamic.columns, inplace=True)
    carrier = n.c.buses.static["carrier"].to_numpy()
    first = np.full(n_components, -1)
    first[labels[::-1]] = np.arange(len(labels))[::-1]  # each component's first bus, as PyPSA reads its carrier
    names = [str(i) for i in range(n_components)]
    if names:
        n.add("SubNetwork", names, carrier=carrier[first])
    subs.static["obj"] = [SubNetwork(n, name) for name in subs.static.index]
    n.c.buses.static = n.c.buses.static.drop(columns="sub_network").join(sub_network_map, "name")[
        n.c.buses.static.columns]
    for c in PASSIVE:
        st = n.c[c].static
        st["sub_network"] = st["bus0"].map(sub_network_map)
    for sub in subs.static.obj:
        sub.find_bus_controls()


def cycle_basis(n) -> tuple[sp.csc_matrix, list[tuple[str, pd.Index]]]:
    """`n.cycle_matrix(apply_weights=False)` as a sparse matrix: (C, [(component, names)]) with C's rows the branches of
    each component in frame order, one component after the other, and its columns PyPSA's cycles in PyPSA's order.

    Assumes a network whose branches are all active (the optimisation copy): PyPSA's cycles would also run through
    inactive branches (docs/pypsa.md)."""
    import networkx as nx
    from pypsa.network.graph import OrderedGraph

    parts = _branches(n, active_only=False)
    offset, start = {}, 0
    for c, df in parts:
        offset[c] = start
        start += len(df)
    nbr = start
    buses = n.c.buses.static.index
    pos = pd.Series(np.arange(len(buses)), index=buses)
    b0 = {c: pos.reindex(df["bus0"]).to_numpy() for c, df in parts}
    b1 = {c: pos.reindex(df["bus1"]).to_numpy() for c, df in parts}
    xpu = {c: df["x_pu"].to_numpy(float) for c, df in parts}
    # sub-networks as `cycle_matrix` sees them: connected components over every branch, isolated buses skipped
    r = np.concatenate([b0[c] for c, _ in parts])
    k = np.concatenate([b1[c] for c, _ in parts])
    adj = sp.coo_matrix((np.ones(len(r)), (r, k)), shape=(len(buses), len(buses))).tocsr()
    ncomp, labels = csgraph.connected_components(adj, directed=False)
    bus_names = buses.to_numpy(dtype=object)
    rows, cols, vals = [], [], []
    j = 0
    for comp in range(ncomp):
        members = np.flatnonzero(labels == comp)
        if len(members) == 1:
            continue
        # SubNetwork.graph(weight="x_pu", inf_weight=False): the sub-network's buses, then its branches component by
        # component in the iteration order of PyPSA's `passive_branch_components` set (so PyPSA's own cycle basis
        # depends on the process's string hashing, PYTHONHASHSEED; this follows it), each in frame order, keyed
        # (component, name), branches of infinite reactance left out
        g = OrderedGraph()
        g.add_nodes_from(bus_names[members])
        bus0_of: dict = {}
        for c in n.passive_branch_components:
            df = n.c[c].static
            sel = np.flatnonzero(labels[b0[c]] == comp)
            sel = sel[~np.isinf(xpu[c][sel])]
            names = df.index.to_numpy(dtype=object)[sel]
            u, v = bus_names[b0[c][sel]], bus_names[b1[c][sel]]
            g.add_edges_from(zip(u, v, [(c, nm) for nm in names], [{"weight": w} for w in xpu[c][sel]]))
            for row, uu in zip(offset[c] + sel, u):
                bus0_of[row] = uu
        graph = nx.Graph(g)
        cycles = nx.cycle_basis(graph)

        def row_of(key):
            return offset[key[0]] + n.c[key[0]].static.index.get_loc(key[1])

        for cyc in cycles:
            for i in range(len(cyc)):
                a, b = cyc[i], cyc[(i + 1) % len(cyc)]
                key = next(iter(g[a][b].keys()))
                row = row_of(key)
                rows.append(row)
                cols.append(j)
                vals.append(1.0 if bus0_of[row] == a else -1.0)
            j += 1
        for a, b in graph.edges():
            keys = list(g[a][b].keys())
            if len(keys) > 1:
                f = row_of(keys[0])
                for key in keys[1:]:
                    row = row_of(key)
                    rows += [f, row]
                    cols += [j, j]
                    vals += [1.0, -1.0 if bus0_of[row] == bus0_of[f] else 1.0]
                    j += 1
    C = sp.coo_matrix((vals, (rows, cols)), shape=(nbr, j)).tocsc()
    C.sum_duplicates()
    return C, [(c, df.index) for c, df in parts]


def kirchhoff(n, sns: pd.Index) -> None:
    """`define_kirchhoff_voltage_constraints(n, sns)` from the sparse cycle basis, plus the phase shifts on the
    right-hand side (see the module docstring). Single-period, no investment periods."""
    import xarray as xr
    from linopy import LinearExpression

    m = n.model
    n.calculate_dependent_values()
    C, parts = cycle_basis(n)
    if C.shape[1] == 0:
        return
    weights, labels, phi = [], [], []
    for c, names in parts:
        df = n.c[c].static
        weights.append(df["x_pu_eff"].to_numpy(float))
        out = np.full((len(sns), len(names)), -1, dtype=np.int64)
        if len(names):  # a component without rows has no flow variable
            var = m.variables[f"{c}-s"].labels.sel(snapshot=sns).transpose("snapshot", "name")
            idx = pd.Index(var.coords["name"].values).get_indexer(names)
            has = idx >= 0
            out[:, has] = var.to_numpy()[:, idx[has]]
        labels.append(out)
        phi.append(np.deg2rad(df["phase_shift"].to_numpy(float)) if c == "Transformer" else np.zeros(len(df)))
    w = np.concatenate(weights)
    lab = np.concatenate(labels, axis=1)
    Cw = sp.csc_matrix(C.multiply(w[:, None]))  # PyPSA's cycles_df.multiply(weights): sign × x_pu_eff
    Cw.sort_indices()
    ncyc = C.shape[1]
    counts = np.diff(Cw.indptr)
    width = int(counts.max(initial=0))
    coeffs = np.zeros((len(sns), ncyc, width))
    vars_ = np.full((len(sns), ncyc, width), -1, dtype=lab.dtype)
    term = np.arange(Cw.nnz) - np.repeat(Cw.indptr[:-1], counts)
    col = np.repeat(np.arange(ncyc), counts)
    coeffs[:, col, term] = Cw.data * 1e5
    vars_[:, col, term] = lab[:, Cw.indices]
    vars_[coeffs == 0] = -1
    rhs = np.zeros(ncyc)
    ph = np.concatenate(phi)
    if (ph != 0).any():
        rhs = -(C.T @ ph) * 1e5
    coords = {"snapshot": sns, "cycle": np.arange(ncyc)}
    lhs = LinearExpression(xr.Dataset({"coeffs": (("snapshot", "cycle", "_term"), coeffs),
                                       "vars": (("snapshot", "cycle", "_term"), vars_)}, coords=coords), m)
    rhs_da = xr.DataArray(np.broadcast_to(rhs, (len(sns), ncyc)).copy(), coords=coords)
    m.add_constraints(lhs == rhs_da, name="Kirchhoff-Voltage-Law")


__all__ = ["determine_topology", "cycle_basis", "kirchhoff"]
