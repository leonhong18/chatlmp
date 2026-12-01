"""The array view: the MATPOWER-layout `Case` every kernel takes, derived from a `pypsa.Network`.

The Network is the single source of truth; the view is the kernels' working set and is never edited directly. A
`View` is derived once per network version (0.9 ms of frame work on Texas2k, a few ms at 8,800 buses) and
gives back `build.network_from_case`'s input: `View(network_from_case(case)).case` equals `case` up to the unit
conversions' last bit (tests/test_pypsa_model.py). It also carries the element names in row order, which the PyPSA
solve path uses to write the working state into a solve copy and to read results back.

Rows follow the frames: buses and generators in frame order, branches by `gs_row` (lines and transformers merged;
elements without one, i.e. added after the build, follow in frame order, lines first).
"""
from __future__ import annotations

import json

import numpy as np
import pandas as pd

from ..model.case import (
    BASE_KV,
    BR_B,
    BR_R,
    BR_STATUS,
    BR_X,
    BRANCH_LINE,
    BRANCH_TRANSFORMER,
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
    PQ,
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
from .build import ANGMAX, ANGMIN, EXTRA


def _col(df: pd.DataFrame, name: str, default) -> np.ndarray:
    if name not in df.columns:
        return np.full(len(df), default)
    v = df[name]
    if default is None:
        return v.to_numpy()
    if v.dtype == object:
        return v.where(v.notna(), default).to_numpy()
    return v.fillna(default).to_numpy()


class View:
    """A Network's MATPOWER-layout arrays and element names (`case`, `bus_names`, `branch_names`, `branch_comp`,
    `gen_names`)."""

    def __init__(self, n):
        self.n = n
        gs = n.meta.get("gs") or {}
        info = gs.get("case") or {}
        base = float(info.get("base_mva", 100.0))
        widths = gs.get("widths") or {}
        B = n.buses
        nb = len(B)
        self.bus_names = B.index.to_numpy(dtype=object)
        bus_row = {name: i for i, name in enumerate(self.bus_names)}
        v_nom = B["v_nom"].to_numpy(dtype=float)
        number = _col(B, "gs_number", np.nan).astype(float)
        if np.isnan(number).any():  # buses added without a number: their name if numeric
            fill = [float(x) if str(x).lstrip("-").isdigit() else np.nan for x in self.bus_names]
            number = np.where(np.isnan(number), fill, number)
        G = n.generators
        gbus = G["bus"].map(bus_row).to_numpy()

        # ---- buses ----
        bus = np.zeros((nb, max(13, widths.get("bus", 13))))
        bus[:, BUS_I] = number
        btype = _col(B, "gs_type", np.nan).astype(float)
        if np.isnan(btype).any():  # derived from the units' controls where the build gave none
            ctl = np.full(nb, PQ, float)
            pv = gbus[(G["control"] == "PV").to_numpy() & G["active"].to_numpy()]
            ctl[pv] = PV
            ctl[gbus[(G["control"] == "Slack").to_numpy()]] = REF
            btype = np.where(np.isnan(btype), ctl, btype)
        bus[:, BUS_TYPE] = btype
        Ld = n.loads[n.loads["active"]]
        lrow = Ld["bus"].map(bus_row).to_numpy()
        bus[:, PD] = np.bincount(lrow, weights=Ld["p_set"].to_numpy(float), minlength=nb)
        bus[:, QD] = np.bincount(lrow, weights=Ld["q_set"].to_numpy(float), minlength=nb)
        Sh = n.shunt_impedances[n.shunt_impedances["active"]]
        srow = Sh["bus"].map(bus_row).to_numpy()
        v2 = v_nom[srow] ** 2
        bus[:, GS] = np.bincount(srow, weights=Sh["g"].to_numpy(float) * v2, minlength=nb)
        bus[:, BS] = np.bincount(srow, weights=Sh["b"].to_numpy(float) * v2, minlength=nb)
        bus[:, BUS_AREA] = _col(B, "gs_area", 1)
        bus[:, ZONE] = _col(B, "gs_zone", 1)
        bus[:, VM] = _col(B, "gs_vm", 1.0)
        bus[:, VA] = _col(B, "gs_va", 0.0)
        bus[:, BASE_KV] = np.where(_col(B, "gs_kv_unknown", False).astype(bool), 0.0, v_nom)
        bus[:, VMAX] = B["v_mag_pu_max"].to_numpy(float)
        bus[:, VMIN] = B["v_mag_pu_min"].to_numpy(float)
        for j, name in EXTRA["bus"].items():
            if j < bus.shape[1]:
                bus[:, j] = _col(B, "gs_mp_" + name, 0.0)

        # ---- branches: lines and transformers, in gs_row order ----
        parts = []
        for comp in ("Line", "Transformer"):
            df = n.c[comp].static
            if len(df):
                parts.append((comp, df))
        order_keys, comps, frames = [], [], []
        for comp, df in parts:
            row = _col(df, "gs_row", np.nan).astype(float)
            order_keys.append(row)
            comps.append(np.full(len(df), comp, dtype=object))
            frames.append(df)
        nl = sum(len(df) for df in frames)
        br = np.zeros((nl, max(13, widths.get("branch", 13))))
        names = np.empty(nl, dtype=object)
        comp_arr = np.empty(nl, dtype=object)
        kinds = np.empty(nl, dtype=object)
        ckts = np.empty(nl, dtype=object)
        if nl:
            keys = np.concatenate(order_keys)
            seq = np.arange(nl)
            order = np.lexsort((seq, np.where(np.isnan(keys), 0, keys), np.isnan(keys)))  # rowless ones last
            pos = np.empty(nl, dtype=np.int64)
            pos[order] = seq  # stacked position -> view row
            start = 0
            for comp, df in zip((c for c, _ in parts), frames):
                m = len(df)
                rows = pos[start:start + m]
                start += m
                b0 = df["bus0"].map(bus_row).to_numpy()
                b1 = df["bus1"].map(bus_row).to_numpy()
                br[rows, F_BUS] = number[b0]
                br[rows, T_BUS] = number[b1]
                r, x, b = (df[a].to_numpy(float) for a in ("r", "x", "b"))
                if comp == "Line":
                    zb = v_nom[b0] ** 2 / base
                    br[rows, BR_R], br[rows, BR_X], br[rows, BR_B] = r / zb, x / zb, b * zb
                    br[rows, TAP] = np.where(_col(df, "gs_tap_one", False).astype(bool), 1.0, 0.0)
                    br[rows, SHIFT] = 0.0
                    kinds[rows] = BRANCH_LINE
                else:
                    k = df["s_nom"].to_numpy(float) / base
                    br[rows, BR_R], br[rows, BR_X], br[rows, BR_B] = r / k, x / k, b * k
                    tap = df["tap_ratio"].to_numpy(float)
                    unset = _col(df, "gs_tap_unset", False).astype(bool)
                    br[rows, TAP] = np.where(unset & (tap == 1.0), 0.0, tap)
                    br[rows, SHIFT] = df["phase_shift"].to_numpy(float)
                    kinds[rows] = np.where(_col(df, "gs_line", False).astype(bool), BRANCH_LINE, BRANCH_TRANSFORMER)
                ext = df["s_nom_extendable"].to_numpy(bool)
                br[rows, RATE_A] = np.where(ext, 0.0, df["s_nom"].to_numpy(float))
                br[rows, RATE_B] = _col(df, "gs_rate_b", 0.0)
                br[rows, RATE_C] = _col(df, "gs_rate_c", 0.0)
                br[rows, BR_STATUS] = df["active"].to_numpy(bool).astype(float)
                br[rows, ANGMIN] = _col(df, "gs_angmin", -360.0)
                br[rows, ANGMAX] = _col(df, "gs_angmax", 360.0)
                for j, name in EXTRA["branch"].items():
                    if j < br.shape[1]:
                        br[rows, j] = _col(df, "gs_mp_" + name, 0.0)
                names[rows] = df.index.to_numpy(dtype=object)
                comp_arr[rows] = comp
                ckts[rows] = [str(x) for x in _col(df, "gs_ckt", "1")]
            self._branch_pos = pos  # stacked (lines then transformers) -> view row
        self.branch_names = names
        self.branch_comp = comp_arr
        branch_row = {name: i for i, name in enumerate(names)}

        # ---- generators ----
        ng = len(G)
        self.gen_names = G.index.to_numpy(dtype=object)
        gen_row = {name: i for i, name in enumerate(self.gen_names)}
        gen = np.zeros((ng, max(21, widths.get("gen", 21))))
        p_nom = G["p_nom"].to_numpy(float)
        gen[:, GEN_BUS] = number[gbus] if ng else 0.0
        gen[:, PG] = G["p_set"].to_numpy(float)
        gen[:, QG] = G["q_set"].to_numpy(float)
        gen[:, QMAX] = _col(G, "gs_qmax", 9999.0)
        gen[:, QMIN] = _col(G, "gs_qmin", -9999.0)
        vset_bus = B["v_mag_pu_set"].to_numpy(float)
        gen[:, VG] = np.where(np.isnan(_col(G, "gs_vset", np.nan).astype(float)), vset_bus[gbus] if ng else 1.0,
                              _col(G, "gs_vset", np.nan).astype(float))
        gen[:, MBASE] = _col(G, "gs_mbase", base)
        gen[:, GEN_STATUS] = G["active"].to_numpy(bool).astype(float)
        gen[:, PMAX] = G["p_max_pu"].to_numpy(float) * p_nom
        gen[:, PMIN] = G["p_min_pu"].to_numpy(float) * p_nom
        for j, name in EXTRA["gen"].items():
            if j < gen.shape[1]:
                gen[:, j] = _col(G, "gs_mp_" + name, 0.0)
        gencost = self._gencost(G, gs)
        self.gen_bus = gbus

        # ---- metadata ----
        meta: dict = {}
        for key, value in (gs.get("meta") or {}).items():
            if key in M.RUNTIME:  # a session's own state: pool workers would replay it on another network than this
                continue
            if isinstance(value, dict) and value.get("kind") == "contingencies":
                meta[key] = M.decode_contingencies(value, branch_row, gen_row)
            elif isinstance(value, dict) and value.get("kind") == "monitor":
                meta[key] = M.decode_monitor(value, branch_row, bus_row, bus[:, VMIN], bus[:, VMAX])
            else:
                meta[key] = M.decode(value)
        cols = gs.get("columns") or {}
        for col, spec in (cols.get("Bus") or {}).items():
            meta[spec["key"]] = M.from_column(_col(B, col, None).tolist(), spec)
        for col, spec in (cols.get("Generator") or {}).items():
            meta[spec["key"]] = M.from_column(_col(G, col, None).tolist(), spec)
        for col, spec in (cols.get("Branch") or {}).items():
            vals = np.empty(nl, dtype=object)
            start = 0
            for _, df in parts:
                m = len(df)
                vals[self._branch_pos[start:start + m]] = _col(df, col, None)
                start += m
            meta[spec["key"]] = M.from_column(vals.tolist(), spec)
        cm = gs.get("cost_models")
        if cm is not None:
            models = {}
            for model, col in cm.items():
                if col is None:
                    models[model] = None
                elif col == "":
                    models[model] = gencost
                else:
                    models[model] = _rows(_col(G, col, ""))
            meta["cost_models"] = models

        lon, lat = B["x"].to_numpy(float), B["y"].to_numpy(float)
        self.case = Case(
            id=info.get("id", n.name or "network"), name=info.get("name", n.name or "network"), base_mva=base,
            bus=bus, gen=gen, branch=br, gencost=gencost,
            bus_names=[str(x if x is not None else nm) for x, nm in zip(_col(B, "gs_name", None), self.bus_names)],
            bus_lon=lon, bus_lat=lat, geo=bool(info.get("geo", False)),
            bus_sub=_col(B, "gs_sub", -1).astype(np.int64),
            sub_names={int(k): v for k, v in (gs.get("subs") or {}).items()},
            area_names={int(k): v for k, v in (gs.get("areas") or {}).items()},
            zone_names={int(k): v for k, v in (gs.get("zones") or {}).items()},
            branch_kind=kinds, branch_ckt=ckts.tolist(), gen_fuel=[str(x) for x in G["carrier"].to_numpy(dtype=object)],
            meta=meta,
        )
        if (self.case.bus_sub < 0).any():  # buses without a substation are their own
            fresh = int(self.case.bus_sub.max(initial=0)) + 1 + np.arange(int((self.case.bus_sub < 0).sum()))
            self.case.bus_sub[self.case.bus_sub < 0] = fresh

    def _gencost(self, G: pd.DataFrame, gs: dict) -> np.ndarray | None:
        info = gs.get("gencost")
        if info is None and "gencost" in gs:
            return None
        ng = len(G)
        c1 = G["marginal_cost"].to_numpy(float)
        c2 = _col(G, "gs_c2", 0.0).astype(float)
        c0 = _col(G, "gs_c0", 0.0).astype(float)
        su = G["start_up_cost"].to_numpy(float)
        sd = G["shut_down_cost"].to_numpy(float)
        raw = _col(G, "gs_gencost", "")
        rows = [None] * ng
        width = max(7, int((info or {}).get("width", 7)))
        for k in range(ng):
            if raw[k]:
                from .build import gencost_columns

                r = np.asarray(json.loads(raw[k]), float)
                d = gencost_columns(r[None, :], 1)
                if d["marginal_cost"][0] == c1[k] and d["gs_c2"][0] == c2[k] and d["gs_c0"][0] == c0[k]:
                    rows[k] = r  # untouched since the build: the source's own row
                    width = max(width, len(r))
        out = np.zeros((ng, width))
        out[:, 0], out[:, 3] = 2, 3
        out[:, 1], out[:, 2] = su, sd
        out[:, 4], out[:, 5], out[:, 6] = c2, c1, c0
        for k, r in enumerate(rows):
            if r is not None:
                out[k] = 0.0
                out[k, : len(r)] = r
        return out

    # ---- helpers for the solve path ---------------------------------------------------------------------
    def topology(self, branch_on=None, gen_on=None):
        from ..engine.network import topology

        return topology(self.case, branch_on, gen_on)


def _rows(raw: np.ndarray) -> np.ndarray:
    rows = [np.asarray(json.loads(x), float) if x else np.zeros(0) for x in raw]
    width = max([len(r) for r in rows] + [0])
    out = np.zeros((len(rows), width))
    for k, r in enumerate(rows):
        out[k, : len(r)] = r
    return out
