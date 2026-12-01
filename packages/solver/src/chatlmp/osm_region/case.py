"""A built network as a studio `Case`, and the numbers a region is judged by.

OpenStreetMap gives a network's shape, not its operating point. So the injections here are placeholders, and the case
says so in `meta["caveats"]`: each plant or stand-alone unit with a stated output is a generator at its nearest bus's
highest level, and load is a fraction of that capacity shared equally by the stations. A market package replaces both
with its own data; what a generic build is for is the topology and the typical parameters.
"""
from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path

import numpy as np
import pandas as pd
import shapely
from scipy.spatial import cKDTree

from ..model.case import (BASE_KV, BUS_AREA, BUS_I, BUS_TYPE, PD, QD, REF, Case, GEN_BUS, GEN_STATUS, MBASE, PG, PMAX, PMIN, PV,
                          QMAX, QMIN, VG, VM, VMAX, VMIN, ZONE, BR_B, BR_R, BR_STATUS, BR_X, F_BUS, RATE_A, RATE_B, RATE_C, T_BUS,
                          TAP, ANGMIN, ANGMAX)
from ..model.costs import studio_gencost
from .network import Net, geoms, to_lonlat
from .region import Extract, RegionConfig
from .source import output_mw

LOAD_FRACTION = 0.6  # placeholder load, as a share of placed capacity
GEN_REACH_M = 20000.0  # a unit farther than this from every bus is left out, and counted
PLANT_UNIT_M = 5000.0  # a unit this close to a listed plant is taken to be part of it
FUELS = {"nuclear": "nuclear", "coal": "coal", "gas": "gas", "oil": "oil", "hydro": "hydro", "wind": "wind", "solar": "solar",
         "biomass": "biomass", "biogas": "biomass", "geothermal": "geothermal", "battery": "storage"}
# What a case built from OpenStreetMap carries wherever it goes (docs/osm-region.md: the ODbL's attribution); every
# export writes it (`agent/commands/discovery.attribution`).
ATTRIBUTION = "Network data © OpenStreetMap contributors, ODbL 1.0 (https://www.openstreetmap.org/copyright)"
CAVEATS = ("Network reconstructed from OpenStreetMap: topology and typical parameters by voltage class, not an operating model.",
           "Generators are OSM plants and stand-alone units with a stated output at their nearest bus: placeholders.",
           "Load is a fixed share of placed capacity, spread equally over the stations: a placeholder, not a forecast.")


def _capacity(df: pd.DataFrame) -> np.ndarray:
    out = np.full(len(df), np.nan)
    for i, (mw, tag) in enumerate(zip(df["output_mw"], df["output"])):
        v = pd.to_numeric(mw, errors="coerce")
        out[i] = float(v) if pd.notna(v) else (output_mw(tag) if output_mw(tag) is not None else np.nan)
    return out


def _fuel(src) -> str:
    for tok in str(src or "").lower().replace(",", ";").split(";"):
        if tok.strip() in FUELS:
            return FUELS[tok.strip()]
    return "other"


def _unread(df: pd.DataFrame, mw: np.ndarray) -> int:
    """Rows whose output tag is there but reads as no number (`yes` states no number, and is not counted)."""
    return int(sum(1 for tag, v in zip(df["output"], mw)
                   if np.isnan(v) and isinstance(tag, str) and tag.strip() and tag.strip().lower() != "yes"))


def _units(ext: Extract) -> tuple[pd.DataFrame, dict]:
    """One row per generator to place: plants with a stated output, then stand-alone units away from every plant. The
    report counts output tags that do not read (`outputs_unread`): those plants and units are left out."""
    plants = ext.plants.assign(mw=_capacity(ext.plants), kind="plant")
    rep = {"plants": int(len(plants)), "plants_with_output": int(plants.mw.notna().sum()),
           "outputs_unread": _unread(plants, plants.mw.to_numpy(float))}
    plants = plants[plants.mw.fillna(0) > 0]
    frames = [plants]
    if ext.generators is not None and len(ext.generators):
        g = ext.generators.assign(mw=_capacity(ext.generators), kind="unit")
        rep["outputs_unread"] += _unread(g, g.mw.to_numpy(float))
        g = g[g.mw.fillna(0) > 0].reset_index(drop=True)
        if len(plants) and len(g):
            d, _ = cKDTree(shapely.get_coordinates(geoms(plants))).query(shapely.get_coordinates(geoms(g)))
            g = g[d > PLANT_UNIT_M].reset_index(drop=True)
        rep["standalone_units"] = int(len(g))
        frames.append(g)
    return pd.concat(frames, ignore_index=True), rep


def to_case(net: Net, cfg: RegionConfig, ext: Extract, case_id: str | None = None) -> Case:
    """The network as a Case, with placeholder injections (module docstring). `meta["report"]` holds the build report."""
    B, R = net.buses, net.branches
    nb = len(B)
    units, gen_rep = _units(ext)
    unit_xy = shapely.get_coordinates(geoms(units)) if len(units) else np.zeros((0, 2))
    node_tree = cKDTree(B[["x", "y"]].to_numpy(float))
    d, nearest = node_tree.query(unit_xy) if len(unit_xy) else (np.zeros(0), np.zeros(0, int))
    placed = d <= GEN_REACH_M
    top_level = B.groupby("node").kv.idxmax()
    gbus = np.array([top_level[B.node.iat[int(i)]] for i in nearest[placed]], dtype=int)
    gen_rep["unplaced_units"] = int((~placed).sum())
    units = units[placed].reset_index(drop=True)
    if not len(units):  # no stated output anywhere: one nominal unit, so the case solves
        gbus = np.array([int(B.kv.idxmax())])
        units = pd.DataFrame({"name": ["nominal unit"], "source": [None], "mw": [100.0]})
        gen_rep["nominal_unit"] = True
    ng = len(units)
    pmax = units.mw.to_numpy(float)
    load_total = LOAD_FRACTION * float(pmax.sum())
    # load at each station's lowest level (a junction is not somewhere load connects)
    low_level = B[B.kind != "junction"].groupby("node").kv.idxmin().to_numpy()
    pd_ = np.zeros(nb)
    pd_[low_level] = load_total / len(low_level)

    area_of = cfg.areas.assign(net.stations, cfg.crs) if cfg.areas is not None else {}
    names = sorted({a for a in area_of.values() if a})
    area_idx = {a: i + 1 for i, a in enumerate(names)}
    area = np.array([area_idx.get(area_of.get(n), len(names) + 1) for n in B.node])

    bus = np.zeros((nb, 13))
    bus[:, BUS_I] = np.arange(1, nb + 1)
    bus[:, BUS_TYPE] = 1
    bus[np.unique(gbus), BUS_TYPE] = PV
    slack = int(gbus[np.argmax(pmax)])
    bus[slack, BUS_TYPE] = REF
    bus[:, PD] = pd_
    bus[:, QD] = 0.2 * pd_
    bus[:, BUS_AREA] = bus[:, ZONE] = area
    bus[:, VM] = 1.0
    bus[:, BASE_KV] = B.kv.to_numpy()
    bus[:, VMAX], bus[:, VMIN] = 1.05, 0.95

    gen = np.zeros((ng, 21))
    gen[:, GEN_BUS] = gbus + 1
    gen[:, PG] = LOAD_FRACTION * pmax  # the slack picks up what is left of the balance
    gen[:, QMAX], gen[:, QMIN] = 0.5 * pmax, -0.5 * pmax
    gen[:, VG] = 1.0
    gen[:, MBASE] = np.maximum(pmax, 1.0)
    gen[:, GEN_STATUS] = 1.0
    gen[:, PMAX] = pmax
    gen[:, PMIN] = 0.0

    branch = np.zeros((len(R), 13))
    branch[:, F_BUS], branch[:, T_BUS] = R.f.to_numpy() + 1, R.t.to_numpy() + 1
    branch[:, BR_R], branch[:, BR_X], branch[:, BR_B] = R.r, R.x, R.b
    branch[:, RATE_A] = branch[:, RATE_B] = branch[:, RATE_C] = R.rate
    branch[:, TAP] = np.where(R.kind == "transformer", 1.0, 0.0)
    branch[:, BR_STATUS] = 1
    branch[:, ANGMIN], branch[:, ANGMAX] = -360, 360

    node_ids = {n: i for i, n in enumerate(dict.fromkeys(B.node))}
    stn = net.stations.set_index("key")
    subs = {node_ids[n]: (stn.at[n, "name"] or f"OSM {n[1:]}") if n in stn.index else n for n in node_ids}
    fuel = [_fuel(s) for s in units.source]
    report = {**net.report, "generators": gen_rep, "summary": summary(net), "load_total_mw": round(load_total, 1)}
    if cfg.areas is not None:
        report["ties"] = ties(net, area_of)
    case = Case(id=case_id or f"osm-{cfg.name}", name=cfg.name, base_mva=100.0, bus=bus, gen=gen, branch=branch,
                bus_names=B.name.tolist(), bus_lon=B.lon.to_numpy(float), bus_lat=B.lat.to_numpy(float), geo=True,
                bus_sub=np.array([node_ids[n] for n in B.node]), sub_names=subs,
                area_names={v: k for k, v in area_idx.items()}, branch_kind=R.kind.to_numpy(object),
                branch_ckt=R.circuit.astype(str).tolist(), gen_fuel=fuel,
                meta={"caveats": list(CAVEATS), "gen_name": [str(n or "unit") for n in units.get("name", [None] * ng)],
                      "report": report, "attribution": ATTRIBUTION, "terms": ATTRIBUTION})
    case.gencost = studio_gencost(case)
    return case


def summary(net: Net) -> dict:
    """Line kilometres (route and circuit) and substations by voltage class."""
    lines = net.branches[net.branches.kind == "line"]
    route: dict = defaultdict(float)
    seen = set()
    for r in lines.itertuples():  # a route counts once however many circuits share it
        k = (min(r.f, r.t), max(r.f, r.t), r.km, r.kv)
        if k not in seen:
            seen.add(k)
            route[r.kv] += r.km
    circuit_km = lines.groupby("kv").km.sum()
    station_rows = net.buses[net.buses.kind.isin(["station", "unmapped-station"])]
    return {"route_km_by_kv": {f"{k:g}": round(v, 1) for k, v in sorted(route.items(), reverse=True)},
            "circuit_km_by_kv": {f"{k:g}": round(float(v), 1) for k, v in circuit_km.sort_index(ascending=False).items()},
            "substations_by_kv": {f"{k:g}": int(v) for k, v in station_rows.groupby("kv").node.nunique().sort_index(ascending=False).items()},
            "buses": int(len(net.buses)), "lines": int(len(lines)),
            "transformers": int((net.branches.kind == "transformer").sum())}


def ties(net: Net, area_of: dict) -> dict:
    """The branches whose two ends sit in different areas: a count by voltage and each one's areas."""
    node = net.buses.node.to_numpy(object)
    rows = []
    for r in net.branches.itertuples():
        a, b = area_of.get(node[r.f]), area_of.get(node[r.t])
        if a is not None and b is not None and a != b:
            rows.append({"from": a, "to": b, "kv": float(r.kv), "kind": r.kind})
    return {"count": len(rows), "by_kv": pd.Series([r["kv"] for r in rows], dtype=float).value_counts().sort_index(ascending=False).astype(int).to_dict(),
            "branches": rows}


def dc_check(case: Case) -> dict:
    """A DC power flow on the case: balance, angles, loading."""
    from ..engine.dcpf import dc_power_flow
    from ..engine.network import topology

    topo = topology(case)
    r = dc_power_flow(case, topo)
    rate = case.branch[:, RATE_A]
    load = np.abs(r.pf) / np.maximum(rate, 1e-6) * 100
    return {"balance_mw": round(float(r.pbus.sum()), 6) if r.pbus is not None else None,
            "angle_min_deg": round(float(np.degrees(r.theta).min()), 2),
            "angle_max_deg": round(float(np.degrees(r.theta).max()), 2),
            "max_loading_pct": round(float(load.max()), 1), "overloads": int((load > 100).sum()),
            "islands": int(len(set(topo.island[topo.island >= 0].tolist()))) if hasattr(topo, "island") else None}


def write_case(case: Case, out: Path) -> None:
    """`case.npz` (the MATPOWER tables and the costs) and `case.json` (the rest) under `out`."""
    out.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(out / "case.npz", bus=case.bus, gen=case.gen, branch=case.branch, gencost=case.gencost)
    (out / "case.json").write_text(json.dumps({
        "id": case.id, "name": case.name, "base_mva": case.base_mva, "bus_names": case.bus_names,
        "bus_lon": case.bus_lon.tolist(), "bus_lat": case.bus_lat.tolist(), "bus_sub": case.bus_sub.tolist(),
        "sub_names": {str(k): v for k, v in case.sub_names.items()}, "area_names": {str(k): v for k, v in case.area_names.items()},
        "branch_kind": [str(k) for k in case.branch_kind], "branch_ckt": case.branch_ckt, "gen_fuel": case.gen_fuel,
        "meta": case.meta}, default=_json))


def _json(o):
    if isinstance(o, np.integer):
        return int(o)
    if isinstance(o, np.floating):
        return None if not np.isfinite(o) else float(o)
    if isinstance(o, np.ndarray):
        return o.tolist()
    return str(o)


__all__ = ["to_case", "summary", "ties", "dc_check", "write_case", "CAVEATS"]
