"""The one native builder: MATPOWER-layout arrays (a `Case`) → `pypsa.Network`.

Every case source feeds it: the built-in MATPOWER and PowerWorld cases, a plug-in's cases and every importer
(PSS/E, CGMES, MATPOWER, AUX), all of which produce a `Case`. It never goes through pandapower's bridge (it drops
R/X) or PyPSA's pypower and pandapower importers (taps, in-service status and 3-winding data are unsupported there).

Units and conventions (PyPSA 1.2's attribute table; `tests/test_pypsa_model.py` pins every row):

| MATPOWER (system base `base_mva`) | PyPSA |
|---|---|
| bus `BASE_KV` | `Bus.v_nom` kV (1.0 where the source gives none; `gs_kv_unknown` keeps that) |
| bus lon/lat | `Bus.x`, `Bus.y` |
| `VMIN`, `VMAX` | `Bus.v_mag_pu_min`, `v_mag_pu_max` |
| line `r`, `x` pu | `Line.r`, `x` ohm = pu × v_nom(bus0)² / base_mva |
| line `b` pu | `Line.b` siemens = pu × base_mva / v_nom(bus0)² |
| transformer `r`, `x`, `b` pu | `Transformer.r`, `x`, `b` per unit on `s_nom` (z × s_nom / base_mva, y × base_mva / s_nom), `model = "pi"` |
| `TAP` (0 means 1), `SHIFT` deg | `tap_ratio` on the from side (`tap_side = 0`), `phase_shift` deg |
| `RATE_A` MVA | `s_nom`; unrated (0) is `s_nom_extendable = True` at zero cost, i.e. unlimited; an unrated transformer's impedance base is `base_mva` |
| `BR_STATUS`, `GEN_STATUS` | `active` |
| bus `GS`, `BS` MW/MVAr at 1 pu | `ShuntImpedance` `S<bus>`: `g`, `b` siemens = MW / v_nom² |
| bus `PD`, `QD` | `Load` `L<bus>`: `p_set`, `q_set` |
| gen `PMAX`, `PMIN` | `p_nom = |PMAX|` (|PMIN| when PMAX is 0), `p_max_pu = PMAX / p_nom`, `p_min_pu = PMIN / p_nom` |
| gen `PG`, `QG` | `p_set`, `q_set` |
| gen `VG` | `gs_vset`; the bus's `v_mag_pu_set` is the first in-service unit's |
| bus type | generator `control`: `Slack` for the first in-service unit at the reference, `PV` at PV buses, else `PQ` |
| `QMAX`, `QMIN` | `gs_qmax`, `gs_qmin` (PyPSA generators have no reactive limits) |
| gencost (polynomial, n = 3) | `marginal_cost` = c1, `gs_c2`, `gs_c0`, `start_up_cost`, `shut_down_cost`; any other row is kept whole in `gs_gencost` (JSON) |
| fuel | `carrier` |

Names (element identity, also the agent's references): buses by external number (`"5001"`), branches
`<from>-<to>-<ckt>` in external numbers (a repeat gets `/2`, `/3`: a grid reconstructed from map data can have parallel
circuits that share a circuit id), units `<bus>-<machine id>` (the importer's id, else the unit's order at its bus), loads `L<bus>` and
shunts `S<bus>`. `gs_row` keeps each element's row in its MATPOWER table. Other project attributes are `gs_` columns;
the non-tabular metadata is `n.meta["gs"]` (see `meta.py`).
"""
from __future__ import annotations

import json
import re

import numpy as np

from ..model.case import (
    BASE_KV,
    BR_B,
    BR_R,
    BR_STATUS,
    BR_X,
    BRANCH_LINE,
    BS,
    BUS_AREA,
    BUS_I,
    BUS_TYPE,
    F_BUS,
    GEN_BUS,
    GEN_STATUS,
    GS,
    MBASE,
    PD,
    PG,
    PMAX,
    PMIN,
    PV,
    QD,
    QG,
    QMAX,
    QMIN,
    RATE_A,
    RATE_B,
    RATE_C,
    REF,
    SHIFT,
    T_BUS,
    TAP,
    VA,
    VG,
    VM,
    VMAX,
    VMIN,
    ZONE,
    Case,
)
from . import meta as M
from . import pypsa

FORMAT = 1
ANGMIN, ANGMAX = 11, 12

# MATPOWER result and OPF columns beyond the ones the builder maps, kept verbatim when a table has them
EXTRA = {
    "bus": {13: "lam_p", 14: "lam_q", 15: "mu_vmax", 16: "mu_vmin"},
    "gen": {10: "pc1", 11: "pc2", 12: "qc1min", 13: "qc1max", 14: "qc2min", 15: "qc2max", 16: "ramp_agc",
            17: "ramp_10", 18: "ramp_30", 19: "ramp_q", 20: "apf", 21: "mu_pmax", 22: "mu_pmin", 23: "mu_qmax",
            24: "mu_qmin"},
    "branch": {13: "pf", 14: "qf", 15: "pt", 16: "qt", 17: "mu_sf", 18: "mu_st", 19: "mu_angmin", 20: "mu_angmax"},
}


def network_from_arrays(bus, gen, branch, gencost=None, meta=None, **fields):
    """A Network from MATPOWER tables. `fields` are the other `Case` fields (id, name, base_mva, bus_names,
    bus_lon, bus_lat, geo, bus_sub, branch_kind, branch_ckt, gen_fuel, area_names, ...)."""
    fields.setdefault("id", "arrays")
    fields.setdefault("name", fields["id"])
    fields.setdefault("base_mva", 100.0)
    return network_from_case(Case(bus=bus, gen=gen, branch=branch, gencost=gencost, meta=dict(meta or {}), **fields))


def branch_names(case: Case) -> list[str]:
    fb, tb = case.branch[:, F_BUS].astype(np.int64), case.branch[:, T_BUS].astype(np.int64)
    base = [f"{f}-{t}-{(c.strip() or '1')}" for f, t, c in zip(fb.tolist(), tb.tolist(), case.branch_ckt)]
    return _unique(base)


def gen_names(case: Case) -> list[str]:
    ids = case.meta.get("gen_ids")
    gb = case.gen[:, GEN_BUS].astype(np.int64).tolist()
    if ids is not None and len(ids) == case.ng:
        base = [f"{b}-{str(i).strip() or '1'}" for b, i in zip(gb, ids)]
    else:
        seen: dict[int, int] = {}
        base = []
        for b in gb:
            seen[b] = seen.get(b, 0) + 1
            base.append(f"{b}-{seen[b]}")
    return _unique(base)


def bus_names(case: Case) -> list[str]:
    return [str(b) for b in case.bus[:, BUS_I].astype(np.int64).tolist()]


def _unique(names: list[str]) -> list[str]:
    seen: dict[str, int] = {}
    out = []
    for n in names:
        k = seen.get(n, 0) + 1
        seen[n] = k
        out.append(n if k == 1 else f"{n}/{k}")
    if len(set(out)) != len(out):  # a "/k" name that was also a real one: number every repeat from scratch
        seen, out = {}, []
        for n in names:
            seen[n] = seen.get(n, 0) + 1
            out.append(f"{n}/{seen[n]}")
    return out


def gencost_columns(gencost: np.ndarray | None, ng: int) -> dict:
    """marginal_cost, gs_c2, gs_c0, start_up_cost, shut_down_cost and gs_gencost (the whole row, JSON, where the row
    is not a polynomial of degree 2)."""
    out = {k: np.zeros(ng) for k in ("marginal_cost", "gs_c2", "gs_c0", "start_up_cost", "shut_down_cost")}
    out["gs_gencost"] = [""] * ng
    if gencost is None:
        return out
    from ..model.costs import quadratic_coeffs

    g = np.asarray(gencost, float)
    c2, c1 = quadratic_coeffs(g, ng)
    out["marginal_cost"], out["gs_c2"] = c1, c2
    out["start_up_cost"], out["shut_down_cost"] = g[:, 1].copy(), g[:, 2].copy()
    for k in range(ng):
        model, n = int(g[k, 0]), int(g[k, 3])
        if model == 2 and n == 3:
            out["gs_c0"][k] = g[k, 6]
        else:
            if model == 2 and n >= 1:
                out["gs_c0"][k] = g[k, 3 + n]
            out["gs_gencost"][k] = json.dumps(g[k, : 4 + (2 * n if model == 1 else n)].tolist())
    return out


def cost_model_column(model: str) -> str:
    return "gs_cost_" + re.sub(r"[^A-Za-z0-9_]", "_", str(model))


def network_from_case(case: Case):
    """The case as a `pypsa.Network` (one snapshot, `now`), with every field the view needs to give the case back."""
    n = pypsa().Network(name=case.name)
    base = float(case.base_mva)
    nb, nl, ng = case.nb, case.nl, case.ng
    bus, br, gn = case.bus, case.branch, case.gen
    bnames = bus_names(case)
    lnames = branch_names(case)
    gnames = gen_names(case)
    f, t, gb = case.f, case.t, case.gen_bus

    # ---- buses ----
    kv = bus[:, BASE_KV].astype(float)
    kv_unknown = ~(kv > 0)
    v_nom = np.where(kv_unknown, 1.0, kv)
    on = gn[:, GEN_STATUS] > 0
    vset = bus[:, VM].astype(float).copy()
    for g in np.flatnonzero(on)[::-1]:  # the first in-service unit at a bus sets its voltage (as the AC kernel)
        if gn[g, VG] > 0:
            vset[gb[g]] = gn[g, VG]
    btype = bus[:, BUS_TYPE].astype(int)
    lon = case.bus_lon if case.bus_lon is not None else np.zeros(nb)
    lat = case.bus_lat if case.bus_lat is not None else np.zeros(nb)
    n.add("Bus", bnames, v_nom=v_nom, x=np.asarray(lon, float), y=np.asarray(lat, float), carrier="AC",
          v_mag_pu_set=vset, v_mag_pu_min=bus[:, VMIN].astype(float), v_mag_pu_max=bus[:, VMAX].astype(float),
          control=np.where(btype == REF, "Slack", np.where(btype == PV, "PV", "PQ")))
    B = n.buses
    B["gs_row"] = np.arange(nb)
    B["gs_number"] = bus[:, BUS_I].astype(np.int64)
    B["gs_name"] = list(case.bus_names)
    B["gs_type"] = btype
    B["gs_area"] = bus[:, BUS_AREA].astype(np.int64)
    B["gs_zone"] = bus[:, ZONE].astype(np.int64)
    B["gs_sub"] = (case.bus_sub if case.bus_sub is not None else np.arange(nb)).astype(np.int64)
    B["gs_vm"] = bus[:, VM].astype(float)
    B["gs_va"] = bus[:, VA].astype(float)
    if kv_unknown.any():
        B["gs_kv_unknown"] = kv_unknown

    # ---- branches ----
    kinds = np.asarray(case.branch_kind, dtype=object)
    tap = br[:, TAP].astype(float)
    shift = br[:, SHIFT].astype(float)
    is_line = (kinds == BRANCH_LINE) & ((tap == 0) | (tap == 1)) & (shift == 0)
    rate = br[:, RATE_A].astype(float)
    unrated = ~(rate > 0)
    status = br[:, BR_STATUS] > 0
    L = np.flatnonzero(is_line)
    if len(L):
        zb = v_nom[f[L]] ** 2 / base  # ohm per pu, at bus0's nominal voltage (PyPSA's convention)
        n.add("Line", [lnames[k] for k in L], bus0=[bnames[i] for i in f[L]], bus1=[bnames[i] for i in t[L]],
              r=br[L, BR_R] * zb, x=br[L, BR_X] * zb, b=br[L, BR_B] / zb, s_nom=np.where(unrated[L], 0.0, rate[L]),
              s_nom_extendable=unrated[L], active=status[L], carrier="AC")
    X = np.flatnonzero(~is_line)
    if len(X):
        sb = np.where(unrated[X], base, rate[X])  # the transformer's own per-unit base
        k = sb / base
        n.add("Transformer", [lnames[j] for j in X], bus0=[bnames[i] for i in f[X]], bus1=[bnames[i] for i in t[X]],
              r=br[X, BR_R] * k, x=br[X, BR_X] * k, b=br[X, BR_B] / k, s_nom=sb, s_nom_extendable=unrated[X],
              tap_ratio=np.where(tap[X] == 0, 1.0, tap[X]), tap_side=0, phase_shift=shift[X], model="pi",
              active=status[X])
    for comp, rows in (("Line", L), ("Transformer", X)):
        if not len(rows):
            continue
        df = n.c[comp].static
        df["gs_row"] = rows
        df["gs_ckt"] = [case.branch_ckt[k] for k in rows]
        df["gs_rate_b"] = br[rows, RATE_B].astype(float)
        df["gs_rate_c"] = br[rows, RATE_C].astype(float)
        df["gs_angmin"] = br[rows, ANGMIN].astype(float)
        df["gs_angmax"] = br[rows, ANGMAX].astype(float)
        if comp == "Line":
            df["gs_tap_one"] = tap[rows] == 1  # MATPOWER's tap 1 on a line, electrically the same as its 0
        else:
            df["gs_tap_unset"] = tap[rows] == 0
            df["gs_line"] = kinds[rows] == BRANCH_LINE  # a line with a tap or shift is solved as a transformer

    # ---- generators ----
    pmax, pmin = gn[:, PMAX].astype(float), gn[:, PMIN].astype(float)
    p_nom = np.where(pmax != 0, np.abs(pmax), np.abs(pmin))
    safe = np.where(p_nom > 0, p_nom, 1.0)
    p_max_pu = np.where(p_nom > 0, pmax / safe, 1.0)
    p_min_pu = np.where(p_nom > 0, pmin / safe, 0.0)
    gtype = btype[gb]
    control = np.where((gtype == PV) | (gtype == REF), "PV", "PQ").astype(object)
    ref_rows = np.flatnonzero(btype == REF)
    for r in ref_rows:
        at = np.flatnonzero(on & (gb == r))
        if len(at):
            control[at[0]] = "Slack"
    costs = gencost_columns(case.gencost, ng)
    n.add("Generator", gnames, bus=[bnames[i] for i in gb], control=list(control), p_nom=p_nom, p_max_pu=p_max_pu,
          p_min_pu=p_min_pu, p_set=gn[:, PG].astype(float), q_set=gn[:, QG].astype(float),
          marginal_cost=costs["marginal_cost"], start_up_cost=costs["start_up_cost"],
          shut_down_cost=costs["shut_down_cost"], carrier=list(case.gen_fuel), active=on)
    G = n.generators
    G["gs_row"] = np.arange(ng)
    G["gs_vset"] = gn[:, VG].astype(float)
    G["gs_qmax"] = gn[:, QMAX].astype(float)
    G["gs_qmin"] = gn[:, QMIN].astype(float)
    G["gs_mbase"] = gn[:, MBASE].astype(float)
    G["gs_c2"] = costs["gs_c2"]
    G["gs_c0"] = costs["gs_c0"]
    G["gs_gencost"] = costs["gs_gencost"]

    # ---- loads and shunts, one per bus ----
    ld = np.flatnonzero((bus[:, PD] != 0) | (bus[:, QD] != 0))
    if len(ld):
        n.add("Load", [f"L{bnames[i]}" for i in ld], bus=[bnames[i] for i in ld], p_set=bus[ld, PD].astype(float),
              q_set=bus[ld, QD].astype(float))
    sh = np.flatnonzero((bus[:, GS] != 0) | (bus[:, BS] != 0))
    if len(sh):
        n.add("ShuntImpedance", [f"S{bnames[i]}" for i in sh], bus=[bnames[i] for i in sh],
              g=bus[sh, GS] / v_nom[sh] ** 2, b=bus[sh, BS] / v_nom[sh] ** 2)

    # ---- MATPOWER columns beyond the mapped ones ----
    widths = {"bus": bus.shape[1], "gen": gn.shape[1], "branch": br.shape[1]}
    for j, name in EXTRA["bus"].items():
        if j < widths["bus"]:
            B["gs_mp_" + name] = bus[:, j].astype(float)
    for j, name in EXTRA["gen"].items():
        if j < widths["gen"]:
            G["gs_mp_" + name] = gn[:, j].astype(float)
    for comp, rows in (("Line", L), ("Transformer", X)):
        for j, name in EXTRA["branch"].items():
            if j < widths["branch"] and len(rows):
                n.c[comp].static["gs_mp_" + name] = br[rows, j].astype(float)

    # ---- metadata ----
    columns: dict[str, dict[str, dict]] = {"Bus": {}, "Branch": {}, "Generator": {}}
    sizes = {"bus": nb, "branch": nl, "gen": ng}
    rest: dict = {}
    cost_models = case.meta.get("cost_models")
    cm_cols: dict[str, str | None] = {}
    for key, value in case.meta.items():
        if key == "cost_models":
            continue
        if key == "contingencies":
            rest[key] = M.encode_contingencies(value, lnames, gnames)
            continue
        if key == "monitor" and value is not None:
            rest[key] = M.encode_monitor(value, lnames, bnames)
            continue
        kind = M.element_kind(key, value, sizes)
        stored = None if kind is None else M.column_values(value)
        if stored is None:
            rest[key] = M.encode(value)
            continue
        arr, null = stored
        comp = {"bus": "Bus", "branch": "Branch", "gen": "Generator"}[kind]
        taken = set(n.c["Line"].static.columns) | set(n.c["Transformer"].static.columns) if kind == "branch" \
            else set((B if kind == "bus" else G).columns)
        col = M.column_name(kind, key, taken)
        columns[comp][col] = {"key": key, "nd": value.dtype.str if isinstance(value, np.ndarray) else None,
                              "null": null}
        if kind == "bus":
            B[col] = arr
        elif kind == "gen":
            G[col] = arr
        else:
            for c, rows in (("Line", L), ("Transformer", X)):
                if len(rows):
                    n.c[c].static[col] = [arr[k] for k in rows]
    if cost_models is not None:
        default = case.meta.get("costs")
        for model, table in cost_models.items():
            if table is None:
                cm_cols[model] = None
            elif model == default and case.gencost is not None and np.array_equal(table, case.gencost):
                cm_cols[model] = ""  # the network's own cost columns
            else:
                col = cost_model_column(model)
                G[col] = [json.dumps(np.asarray(row, float).tolist()) for row in np.asarray(table, float)]
                cm_cols[model] = col
    n.meta["gs"] = {
        "format": FORMAT,
        "case": {"id": case.id, "name": case.name, "base_mva": base, "geo": bool(case.geo)},
        "areas": {str(k): v for k, v in case.area_names.items()},
        "zones": {str(k): v for k, v in case.zone_names.items()},
        "subs": {str(k): v for k, v in case.sub_names.items()},
        "widths": widths,
        "gencost": None if case.gencost is None else {"width": int(np.asarray(case.gencost).shape[1])},
        "cost_models": None if cost_models is None else cm_cols,
        "columns": columns,
        "meta": rest,
    }
    return n



# ---- attribute changes with the builder's unit conversions ---------------------------------------------------
def base_mva(n) -> float:
    return float(((n.meta.get("gs") or {}).get("case") or {}).get("base_mva", 100.0))


def set_branch_rating(n, comp: str, name: str, mva: float) -> None:
    """RATE_A on a branch: `s_nom` (0 = unrated: `s_nom_extendable`). A transformer's impedances are per unit on its
    `s_nom`, so they are rescaled to keep the physical impedance; an unrated one keeps the system base."""
    df = n.c[comp].static
    rated = mva > 0
    if comp == "Transformer":
        old = float(df.at[name, "s_nom"])
        new = float(mva) if rated else base_mva(n)
        if old > 0 and new != old:
            k = new / old
            for a in ("r", "x"):
                df.at[name, a] = df.at[name, a] * k
            for a in ("b", "g"):
                df.at[name, a] = df.at[name, a] / k
        df.at[name, "s_nom"] = new
    else:
        df.at[name, "s_nom"] = float(mva) if rated else 0.0
    df.at[name, "s_nom_extendable"] = not rated


def set_branch_impedance(n, comp: str, name: str, r: float | None = None, x: float | None = None,
                         b: float | None = None) -> None:
    """Series r, x and charging b in per unit on the system base, converted as the builder converts them."""
    df = n.c[comp].static
    base = base_mva(n)
    if comp == "Line":
        zb = float(n.buses.at[df.at[name, "bus0"], "v_nom"]) ** 2 / base
    else:
        zb = float(df.at[name, "s_nom"]) / base
    if r is not None:
        df.at[name, "r"] = r * zb
    if x is not None:
        df.at[name, "x"] = x * zb
    if b is not None:
        df.at[name, "b"] = b / zb


def apply_patch(net, view, patch: dict):
    """A copy of `net` with a session's edit patch (`session.WorkingState.patch`: "branch:<row>:<col>" and
    "interface:<name>" -> value) applied to the frames and `n.meta["gs"]`. Ratings go first, so an impedance patch on
    a re-rated transformer is converted on its new base."""
    n = net.copy()
    order = sorted(patch.items(), key=lambda kv: (not kv[0].endswith(f":{RATE_A}"), kv[0]))
    itf: dict = {}
    for key, v in order:
        kind, _, rest = key.partition(":")
        if kind == "interface":
            itf[rest] = v
            continue
        row, col = (int(x) for x in rest.split(":"))
        comp, name = view.branch_comp[row], view.branch_names[row]
        if col == RATE_A:
            set_branch_rating(n, comp, name, float(v))
        elif col in (RATE_B, RATE_C):
            n.c[comp].static.at[name, "gs_rate_b" if col == RATE_B else "gs_rate_c"] = float(v)
        elif col in (BR_R, BR_X, BR_B):
            set_branch_impedance(n, comp, name, **{{BR_R: "r", BR_X: "x", BR_B: "b"}[col]: float(v)})
        else:
            raise ValueError(f"patch key {key!r}: column {col} has no network attribute")
    if itf:
        gs = n.meta["gs"]
        mon = (gs.get("meta") or {}).get("monitor")
        if mon is not None:  # shallow copies: the base network's metadata stays as it was
            mon = {**mon, "interfaces": [{**i, "rating": itf.get(i["name"], i.get("rating"))} for i in mon["interfaces"]]}
            n.meta = {**n.meta, "gs": {**gs, "meta": {**gs["meta"], "monitor": mon}}}
    return n
