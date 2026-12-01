"""Putting a placed EIA fleet into a case: the market's own generators replaced by its operable units.

Every generator inside the market's areas goes (an OpenStreetMap slice's generators are mapped sites, not units), and
each placed unit comes in as one row. A variable fuel's capability in an hour is not its nameplate: given what the
balancing authority produced from that fuel (EIA-930), every unit of it is scaled by output over the footprint's
nameplate. Costs are rebuilt for every generator with the core's fuel-based table, so one rule prices the whole
case, and bus types follow the new units, the reference moving only when its bus lost every generator.
"""
from __future__ import annotations

import copy

import numpy as np
import pandas as pd
import scipy.sparse as sp
from scipy.sparse.csgraph import connected_components

from chatlmp.model.case import (BR_STATUS, BUS_AREA, BUS_I, BUS_TYPE, GEN_BUS, GEN_STATUS, MBASE, NONE, PMAX, PMIN,
                                PQ, PV, QMAX, QMIN, REF, VG, Case)
from chatlmp.model.costs import studio_gencost

VARIABLE = ("wind", "solar", "hydro", "storage")
COSTS = "fuel-based (chatlmp.model.costs.studio_gencost)"
# EIA-860 statuses of operable units out of service: added, never dispatched. SB (standby or backup: "available for
# service but not normally used") stays in service and is dispatched only when its cost is reached.
OUT_OF_SERVICE = ("OS", "OA")


def apply_fleet(case: Case, placed: pd.DataFrame, areas, output_mw: dict | None = None,
                q_ratio=(0.5, -0.3)) -> tuple[Case, dict]:
    """A new case (the input is not changed) with every generator at a bus in `areas` removed and each placed unit
    (bus >= 0, a case row) added as one generator at PG 0: in service, except EIA-860's out-of-service units
    (`OUT_OF_SERVICE`), which are added out of service.

    PMAX is the summer capacity when given, else nameplate. A variable fuel (VARIABLE) with an `output_mw` figure gets
    nameplate × clip(output / footprint nameplate of that fuel, 0, 1), the footprint being every row of `placed` of
    that fuel, placed or not; without one, nameplate. QMAX, QMIN = q_ratio × the unit's rating (summer capacity, else
    nameplate; a variable unit's nameplate), never × the hour's PMAX: an inverter or a machine keeps its reactive
    range when its source is idle, so a solar unit at night still holds voltage. Returns (case, summary); the summary
    is also `case.meta["fleet"]`."""
    c = case.copy()
    area_ids = [float(a) for a in ([areas] if np.isscalar(areas) else areas)]
    in_area = np.isin(c.bus[:, BUS_AREA], area_ids)
    drop = in_area[c.gen_bus] if c.ng else np.zeros(0, dtype=bool)

    units = placed[placed["bus"].to_numpy() >= 0]
    rows = units["bus"].to_numpy(dtype=np.int64)
    if len(rows) and rows.max() >= c.nb:
        raise ValueError(f"placed unit at row {int(rows.max())}: {c.id} has {c.nb} buses")
    fuel = units["fuel"].astype(str).to_numpy()
    name = _mw(units["nameplate_mw"])
    summer = _mw(units["summer_mw"]) if "summer_mw" in units else np.zeros(len(units))
    pmax = np.where(summer > 0, summer, name)

    rating = pmax.copy()  # the unit's capability: its reactive range follows this, not the hour's output
    scaling = {}
    all_mw = _mw(placed["nameplate_mw"])
    all_fuel = placed["fuel"].astype(str).to_numpy()
    for f in VARIABLE:
        sel = fuel == f
        pmax[sel] = name[sel]
        rating[sel] = name[sel]
        out = None if output_mw is None else output_mw.get(f)
        total = float(all_mw[all_fuel == f].sum())
        if out is None or not np.isfinite(float(out)) or total <= 0:
            continue
        scaling[f] = float(np.clip(float(out) / total, 0.0, 1.0))
        pmax[sel] = name[sel] * scaling[f]

    new = np.zeros((len(units), c.gen.shape[1]))
    new[:, GEN_BUS] = c.bus[rows, BUS_I]
    new[:, PMAX] = pmax
    new[:, PMIN] = 0.0
    new[:, QMAX] = q_ratio[0] * rating
    new[:, QMIN] = q_ratio[1] * rating
    new[:, VG] = 1.0
    new[:, MBASE] = np.maximum(rating, 1.0)
    # EIA-860's OS and OA units are out of service (OA expected back within the year): placed, counted by G1, never
    # dispatched
    off = units["status"].astype(str).str.upper().isin(OUT_OF_SERVICE).to_numpy() if "status" in units else \
        np.zeros(len(units), dtype=bool)
    new[:, GEN_STATUS] = np.where(off, 0.0, 1.0)

    summary = {
        "removed_gens": int(drop.sum()),
        "removed_pmax_mw": float(c.gen[drop, PMAX].sum()),
        "added_gens": int(len(units)),
        "added_pmax_mw": float(pmax.sum()),
        "added_out_of_service": int(off.sum()),
        "added_out_of_service_mw": float(pmax[off].sum()),
        "variable_scaling": scaling,
        "q_ratio": [float(q_ratio[0]), float(q_ratio[1])],
        "costs": COSTS,
    }
    keep = ~drop
    c.gen = np.vstack([c.gen[keep], new])
    c.gen_fuel = [f for f, k in zip(c.gen_fuel, keep) if k] + list(fuel)
    ids = c.meta.get("gen_ids")
    if ids is not None and len(ids) == len(keep):  # machine ids, which cost files match on (model/costs.py)
        added = units["generator_id"].astype(str).tolist() if "generator_id" in units else [""] * len(units)
        c.meta["gen_ids"] = [i for i, k in zip(ids, keep) if k] + added
    c.gencost = studio_gencost(c).reshape(-1, 7)  # (0, 7) for a case left with no generator
    _retype(c)
    c.meta["fleet"] = copy.deepcopy(summary)
    return c, summary


def _mw(s: pd.Series) -> np.ndarray:
    v = pd.to_numeric(s, errors="coerce").to_numpy(dtype=float)
    return np.where(np.isfinite(v), v, 0.0)


def _retype(c: Case) -> None:
    """PV where a generator is in service, PQ elsewhere (isolated buses stay isolated). Each reference stays where it
    is while its bus keeps a generator; otherwise it moves to the bus with the most in-service PMAX in its island (the
    lowest row on a tie), or stays put when its island has no generator left."""
    t = c.bus[:, BUS_TYPE]
    refs = np.flatnonzero(t == REF)
    on = c.gen[:, GEN_STATUS] > 0
    gb = c.gen_bus
    has_gen = np.zeros(c.nb, dtype=bool)
    has_gen[gb[on]] = True
    mw = np.bincount(gb[on], weights=c.gen[on, PMAX], minlength=c.nb)
    live = t != NONE
    t[live] = np.where(has_gen[live], PV, PQ)
    if not len(refs):
        return
    br = np.flatnonzero(c.branch[:, BR_STATUS] > 0)
    adj = sp.coo_matrix((np.ones(len(br)), (c.f[br], c.t[br])), shape=(c.nb, c.nb))
    _, island = connected_components(adj, directed=False)
    for r in refs:
        if has_gen[r]:
            t[r] = REF
            continue
        pool = np.flatnonzero((island == island[r]) & has_gen)
        t[pool[np.argmax(mw[pool])] if len(pool) else r] = REF
