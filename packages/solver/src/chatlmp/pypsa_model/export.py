"""A session as a PyPSA network: `cases export --to pypsa` (docs/pypsa.md, "Import and export").

`session_network(s)` is a copy of the session's Network (`Session.net`, its rating, impedance and limit edits already
in) with the working state written into the frames, so that solving the file is solving the session:

| working state | PyPSA |
|---|---|
| branch status | `Line.active`, `Transformer.active` |
| unit status, dispatch, voltage setpoint, Pmax (renewables, edits) | `Generator.active`, `p_set`, `gs_vset`, `p_max_pu`; each bus's `v_mag_pu_set` from its first in-service unit, as the builder sets it |
| load scaling (area, zone, bus) | every load's `p_set` and `q_set` times its bus's factor |
| transfer injections | a load `T<bus>` at −MW |
| the cost model | the network's own cost columns; the model they held moves to its `gs_cost_<model>` column, and `n.meta["gs"]["meta"]["costs"]` names the session's |
| added or removed elements | the case's row-indexed metadata lists (a `branch_`, `bus_` or `gen_` list, such as each branch's route) in the edited network's row order, as the session's view holds them (`edits.row_lists`) |

The base network is never changed (the copy's metadata is a deep copy). `io.save` then writes it as netCDF and
stamps it, and an unchanged file opens again as written (`importers/pypsa_net.py`).
"""
from __future__ import annotations

import copy
import json

import numpy as np

from .build import cost_model_column, gencost_columns
from .view import View


def session_network(s):
    """The session's Network with its working state written in (see the module docstring)."""
    n = s.net.copy()
    n.meta = copy.deepcopy(n.meta)
    v, st = s.view, s.state
    base = getattr(s, "base_view", None)
    if base is not None and v is not base:  # an edited network: the case's row-indexed lists in its own row order
        from . import meta as M
        from .edits import row_lists

        gm = (n.meta.get("gs") or {}).get("meta")
        for key, _ in row_lists(base) if gm is not None else ():
            if key in gm:
                gm[key] = M.encode(v.case.meta[key])
    for comp in ("Line", "Transformer"):
        sel = v.branch_comp == comp
        if sel.any():
            n.c[comp].static.loc[list(v.branch_names[sel]), "active"] = st.branch_on[sel]
    G = n.generators
    if len(G):
        names = list(v.gen_names)
        p_nom = G.loc[names, "p_nom"].to_numpy(float)
        G.loc[names, "active"] = st.gen_on
        G.loc[names, "p_set"] = st.pg
        G.loc[names, "gs_vset"] = st.vg
        G.loc[names, "p_max_pu"] = np.where(p_nom > 0, st.pmax / np.where(p_nom > 0, p_nom, 1.0),
                                            G.loc[names, "p_max_pu"].to_numpy(float))
        vset = n.buses["v_mag_pu_set"].to_numpy(float).copy()
        for g in np.flatnonzero(st.gen_on)[::-1]:  # the first in-service unit at a bus sets it (build.py)
            if st.vg[g] > 0:
                vset[v.gen_bus[g]] = st.vg[g]
        n.buses["v_mag_pu_set"] = vset
    f = s._load_factor(st)
    Ld = n.loads
    if len(Ld) and not np.all(f == 1.0):
        row = Ld["bus"].map({b: i for i, b in enumerate(v.bus_names)}).to_numpy()
        Ld["p_set"] = Ld["p_set"].to_numpy(float) * f[row]
        Ld["q_set"] = Ld["q_set"].to_numpy(float) * f[row]
    inj = {str(v.bus_names[int(b)]): float(mw) for b, mw in st.inj.items() if mw}
    if inj:
        taken = set(n.loads.index)
        names = []
        for b in inj:
            name, k = f"T{b}", 1
            while name in taken:
                k += 1
                name = f"T{b}~{k}"
            taken.add(name)
            names.append(name)
        n.add("Load", names, bus=list(inj), p_set=[-mw for mw in inj.values()], q_set=0.0)
    _cost_model(n, s.gencost(), st.cost_model)
    return n


def _cost_model(n, gencost, model: str) -> None:
    """The session's cost model in the network's own cost columns (`marginal_cost`, `gs_c2`, …), keeping the model
    they held in its own `gs_cost_<model>` column, so every cost model travels with the file."""
    gs = n.meta.get("gs")
    if gs is None or gencost is None:
        return
    models = dict(gs.get("cost_models") or {})
    if models.get(model) == "":
        return
    own = next((m for m, col in models.items() if col == ""), None)
    G = n.generators
    if own is not None:
        col = cost_model_column(own)
        G[col] = [json.dumps(np.asarray(r, float).tolist()) for r in View(n).case.gencost]
        models[own] = col
    cols = gencost_columns(np.asarray(gencost, float), len(G))
    for a, vals in cols.items():
        G[a] = vals
    models[model] = ""
    gs["cost_models"] = models
    gs["meta"] = {**(gs.get("meta") or {}), "costs": model}
