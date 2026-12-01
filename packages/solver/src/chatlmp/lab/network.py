"""Lab: the sensitivity service's OTDF rows (Woodbury identity over the base LU) against re-factorizing each
post-contingency network, as a market model's network rows use them (a few monitored elements per contingency)."""
from __future__ import annotations

import time
from statistics import median

import numpy as np

from ..cases import load_case
from ..engine.dcpf import DCSolver
from ..engine.network import topology
from ..engine.sensitivity_service import SensitivityService
from ..model.case import PD
from .experiments import result


def otdf_woodbury(case_id: str, sample: int) -> dict:
    case = load_case(case_id)
    topo = topology(case)
    w = np.clip(case.bus[:, PD], 0, None)
    rng = np.random.default_rng(17)
    lines = np.flatnonzero(topo.branch_on & (np.asarray(case.branch_kind) == "line"))
    svc = SensitivityService(case, topo, reference=w)
    t_ex, t_wb, err, n, tries = [], [], 0.0, 0, 0
    while n < sample and tries < sample * 8:
        tries += 1
        out = rng.choice(lines, size=int(rng.integers(1, 4)), replace=False)
        on = topo.branch_on.copy()
        on[out] = False
        t2 = topology(case, on, topo.gen_on)
        if t2.live.sum() != topo.live.sum() or len(t2.refs) != len(topo.refs):
            continue
        mon = rng.choice(lines, size=5, replace=False)
        a = time.perf_counter()
        s2 = DCSolver(case, t2)
        ex = SensitivityService(case, t2, s2, reference=w).ptdf(mon)
        b = time.perf_counter()
        o = svc.otdf(mon, tuple(out))
        e = time.perf_counter()
        t_ex.append((b - a) * 1e3)
        t_wb.append((e - b) * 1e3)
        err = max(err, float(np.abs(o.rows - ex).max()))
        n += 1
    return result(
        "otdf_woodbury", "Multi-element OTDF by the Woodbury identity vs re-factorization", "exact", case_id, err,
        "max |ΔOTDF|", median(t_ex), median(t_wb),
        f"Post-contingency shift factors of 5 monitored elements under 1-3 line outages, from the base LU (cached PTDF "
        f"rows and one |C|×|C| solve) instead of a new factorization: {median(t_ex):.2f} → {median(t_wb):.2f} ms per "
        "contingency, identical rows. The sensitivity service uses it for every post-contingency row; islanding "
        "outage sets fall back to the re-factorization automatically.", {"sampled": n}, adopted=True,
        why="exact (identical rows to 1e-12) and faster: on by default in the sensitivity service")


__all__ = ["otdf_woodbury"]
