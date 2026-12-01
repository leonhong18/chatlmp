"""Write a BA's hourly demand onto a case's buses, and read an area's net export back from a dispatch.

`apply_load` returns a new case; the input is never changed (a case may be shared by sessions). Areas are the
case's BUS_AREA numbers, or their labels in `case.area_names`.
"""
from __future__ import annotations

import math

import numpy as np

from chatlmp.model.case import BUS_AREA, GEN_STATUS, PD, PG, QD, Case


def apply_load(case: Case, weights, demand_mw: float, areas, power_factor: float = 0.95) -> tuple[Case, dict]:
    """A copy of `case` whose buses in `areas` carry PD = demand_mw x weight (so the areas' load is the demand) and
    QD = PD x tan(acos(power_factor)); every other bus keeps its PD and QD. The summary is also `meta["load"]`.
    Raises ValueError when the weights do not sum to 1 over the areas' buses or are non-zero outside them."""
    nums, mask = area_mask(case, areas)
    w = np.asarray(weights, dtype=float)
    if w.shape != (case.nb,):
        raise ValueError(f"weights need one value per bus ({case.nb}), got {w.shape}")
    if not np.all(np.isfinite(w)) or np.any(w < 0):
        raise ValueError("weights must be finite and non-negative")
    if np.any(w[~mask] != 0):
        raise ValueError(f"{int(np.count_nonzero(w[~mask]))} weights fall outside areas {nums}")
    if abs(w[mask].sum() - 1.0) > 1e-9:
        raise ValueError(f"weights sum to {w[mask].sum():.12g} over areas {nums}, not 1")
    if not math.isfinite(demand_mw) or demand_mw < 0:
        raise ValueError(f"demand must be a finite, non-negative MW figure, got {demand_mw}")
    if not 0 < power_factor <= 1:
        raise ValueError(f"power factor must lie in (0, 1], got {power_factor}")
    out = case.copy()
    replaced = float(out.bus[mask, PD].sum())
    pd_mw = float(demand_mw) * w[mask]
    out.bus[mask, PD] = pd_mw
    out.bus[mask, QD] = pd_mw * math.tan(math.acos(power_factor))
    summary = {
        "areas": nums,
        "demand_mw": float(demand_mw),
        "replaced_mw": replaced,
        "power_factor": float(power_factor),
        "buses_with_load": int(np.count_nonzero(pd_mw)),
    }
    out.meta["load"] = dict(summary)
    return out, summary


def area_net_export(case: Case, pg, areas) -> float:
    """MW the areas send out: in-service generation at their buses minus their PD (EIA-930's sign: positive is a
    net export). `pg` is one MW figure per generator row; None reads the case's own PG."""
    _, mask = area_mask(case, areas)
    p = case.gen[:, PG] if pg is None else np.asarray(pg, dtype=float)
    if p.shape != (case.ng,):
        raise ValueError(f"pg needs one value per generator ({case.ng}), got {p.shape}")
    on = (case.gen[:, GEN_STATUS] > 0) & mask[case.gen_bus]
    return float(p[on].sum() - case.bus[mask, PD].sum())


def area_mask(case: Case, areas) -> tuple[list[int], np.ndarray]:
    """The area numbers and the bus mask of `areas` (a number, a label in `case.area_names`, or several)."""
    items = [areas] if isinstance(areas, (int, np.integer, str)) else list(areas)
    labels = {v: int(k) for k, v in case.area_names.items()}
    nums = set()
    for a in items:
        if isinstance(a, str) and not a.strip().isdigit():
            if a not in labels:
                raise ValueError(f"no area {a!r} in {case.id}")
            nums.add(labels[a])
        else:
            nums.add(int(a))
    mask = np.isin(case.bus[:, BUS_AREA].astype(int), sorted(nums))
    if not mask.any():
        raise ValueError(f"no bus of {case.id} lies in areas {sorted(nums)}")
    return sorted(nums), mask
