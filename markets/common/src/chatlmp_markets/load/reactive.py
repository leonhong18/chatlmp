"""Synthetic reactive compensation for a market case built from public data: a labelled modelling assumption, not
real equipment.

Public data gives no shunts, switched capacitor banks or reactive devices, and without them the AC power flow of a case
built from OpenStreetMap often does not converge (`verify` reports that run too). Synthetic grids handle this the same
way: they add shunts by a stated rule. The rule here, all of it this package's own, is one for every market (the ERCOT
case's rule, shared):

1. **Power-factor correction.** Every load bus gets a switched shunt capacitor equal to its load's reactive demand
   (unity power factor at the bus), capped by voltage class (`CAP`).
2. **Voltage support along a load ramp.** The AC power flow is solved at `RAMP` shares of the hour's load and dispatch,
   each step from the last solution. At each converged step, every bus below `V_TARGET` with room under its cap gets
   one more step of capacitance (`STEP`), and the step is solved again, up to `ROUNDS` times.
3. **Load a radial cannot carry.** If a step does not converge, the load buses that stood below `V_TARGET` at the last
   converged step with their shunt already at its cap cannot be supported by the network OpenStreetMap shows there;
   their load moves to the nearest station bus at `MOVE_KV` or above, and the ramp starts again (`MAX_MOVES` times at
   most).

Every shunt is recorded per bus in the case's metadata as synthetic (`record`: `bus_shunt_synthetic_mvar`,
`bus_shunt_tier`), and every moved load with where it went (`report["moved"]`). A check that needs these shunts to
converge reports "AC converges with synthetic reactive compensation", never a plain pass (`verify.schema`).
"""
from __future__ import annotations

import numpy as np

V_TARGET = 0.95
STEP = {69.0: 5.0, 115.0: 10.0, 138.0: 10.0, 345.0: 25.0}  # MVAr per step, by kV class
CAP = {69.0: 30.0, 115.0: 60.0, 138.0: 100.0, 345.0: 300.0}  # MVAr per bus, by kV class
RAMP = tuple(np.round(np.arange(0.3, 1.0001, 0.1), 2))
ROUNDS, MAX_MOVES, MOVE_KV = 10, 5, 138.0
RULE = ("synthetic: unity power factor at every load bus, then capacitive steps where the AC voltage is below "
        f"{V_TARGET} along a load ramp ({RAMP[0]:g} to 1.0), capped per bus by kV class; when a step does not converge, "
        f"a load bus still below {V_TARGET} with its shunt at the cap moves to the nearest {MOVE_KV:g} kV station")


def _by_kv(table: dict, kv: np.ndarray, default: float) -> np.ndarray:
    return np.array([table.get(float(k), default) for k in kv])


def _solve(case, topo, pg, pd, qd, V0):
    from chatlmp.engine.acpf import ACOptions, ac_power_flow

    return ac_power_flow(case, topo, pg=pg, pd=pd, qd=qd, opts=ACOptions(flat_start=V0 is None), V0=V0)


def _ramp(case, topo, pg, pd, qd, bs, cap, step):
    """(converged at full load, the last converged voltages, the share it reached, rounds of support added)."""
    from chatlmp.model.case import BS

    V, reached, added = None, 0.0, 0
    for s in RAMP:
        for _ in range(ROUNDS + 1):
            case.bus[:, BS] = bs
            r = _solve(case, topo, pg * s, pd * s, qd * s, V)
            if not r.converged:
                return False, V, reached, added
            V = r.V
            need = (np.abs(V) < V_TARGET) & (bs < cap - 1e-9)
            if not need.any():
                break
            bs[need] = np.minimum(bs[need] + step[need], cap[need])
            added += int(need.sum())
        reached = float(s)
    return True, V, reached, added


def compensate(case, pg: np.ndarray, station: np.ndarray, log=print) -> tuple[np.ndarray, np.ndarray, np.ndarray, dict]:
    """Synthetic shunts (MVAr at 1 pu, per bus), the bus loads after any move (P, Q), and the report. `case` holds the
    dispatch's network (its BS column is set to the shunts); `pg` is the dispatch; `station` marks buses at a
    substation (`load.allocate.stations`)."""
    from chatlmp.engine.network import topology
    from chatlmp.model.case import BASE_KV, BS, PD, QD
    from scipy.spatial import cKDTree

    kv = case.bus[:, BASE_KV]
    cap, step = _by_kv(CAP, kv, 30.0), _by_kv(STEP, kv, 5.0)
    pd, qd = case.bus[:, PD].copy(), case.bus[:, QD].copy()
    bs = np.minimum(np.where(pd > 0, qd, 0.0), cap)
    topo = topology(case)
    x, y = np.asarray(case.bus_lon, float), np.asarray(case.bus_lat, float)
    moved: list[dict] = []
    ok, V, reached, added = _ramp(case, topo, pg, pd, qd, bs, cap, step)
    for _ in range(MAX_MOVES):
        if ok or V is None:
            break
        vm = np.abs(V)
        bad = np.flatnonzero((vm < V_TARGET) & (pd > 0) & (bs >= cap - 1e-9))
        if not len(bad):
            break
        target = np.flatnonzero(np.asarray(station, dtype=bool) & (kv >= MOVE_KV))
        target = target[~np.isin(target, bad)]
        if not len(target):
            break
        tree = cKDTree(np.c_[x[target] * np.cos(np.radians(y[target])), y[target]])
        for i in bad:
            _, j = tree.query([x[i] * np.cos(np.radians(y[i])), y[i]])
            to = int(target[j])
            moved.append({"bus": int(i), "name": case.bus_names[i], "kv": float(kv[i]), "mw": round(float(pd[i]), 1),
                          "to": to, "to_name": case.bus_names[to], "to_kv": float(kv[to]),
                          "vm_at_last_converged": round(float(vm[i]), 3)})
            pd[to] += pd[i]
            qd[to] += qd[i]
            pd[i] = qd[i] = 0.0
            bs[i] = 0.0
        log(f"  {len(bad)} load buses a radial cannot carry: their load moves to the nearest {MOVE_KV:g} kV station")
        ok, V, reached, added2 = _ramp(case, topo, pg, pd, qd, bs, cap, step)
        added += added2
    bs = np.round(bs, 1)  # one array, as stored (`record`): every count and total below reads it
    case.bus[:, BS] = bs
    rep = {"rule": RULE,
           "converged_at_full_load": bool(ok), "ramp_reached": reached, "steps_added": added,
           "buses_with_shunt": int((bs > 0).sum()), "total_mvar": round(float(bs.sum()), 1),
           "by_kv_mvar": {f"{k:g}": round(float(bs[kv == k].sum()), 1) for k in sorted(set(kv[bs > 0]))},
           "at_cap": int(((bs >= cap - 1e-9) & (bs > 0)).sum()), "step": STEP, "cap": CAP,
           "moved": moved, "moved_mw": round(float(sum(m["mw"] for m in moved)), 1)}
    return bs, pd, qd, rep


def record(case, bs: np.ndarray) -> None:
    """Mark the case's shunts as synthetic, per bus: `bus_shunt_synthetic_mvar` (MVAr at 1 pu) and `bus_shunt_tier`
    ("synthetic" where one was added), so no reader takes them for real equipment."""
    vals = np.round(np.asarray(bs, dtype=float), 1).tolist()
    case.meta["bus_shunt_synthetic_mvar"] = vals
    case.meta["bus_shunt_tier"] = ["synthetic" if v > 0 else "" for v in vals]


__all__ = ["compensate", "record", "V_TARGET", "CAP", "STEP", "RAMP", "RULE"]
