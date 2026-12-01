"""Lab row `ac_controls`: AC with the voltage controls acting (PSS/E tap changers and switched shunts,
docs/voltage-controls.md) on the kernel and on PyPSA (kind `model`).

The controls run around whichever engine solves a session's AC, so they are on by default only when both engines
settle every device at the same position and agree on every live bus voltage to `TOL` p.u. The case is PSS/E's own
sample (savnw: MATPOWER's public `t_psse_case3.raw`, `scripts/fetch_test_models.py psse`), imported in memory, never
as an upload. Times are medians of whole controlled solves (the first solve and every re-solve); the details say what
the controls change: the largest voltage move against the solve with every device held at the file's position, and
how close each comes to the voltages PSS/E solved (the RAW file's own VM).
"""
from __future__ import annotations

import numpy as np

from ..config import CASES_DIR
from ..model.case import VM
from .experiments import result, timed

SAMPLE = CASES_DIR / "psse-tests" / "matpower" / "t_psse_case3.raw"
CASE_ID = "lab-psse-sample"
TITLE = "Voltage controls in AC (tap changers, switched shunts): kernel vs PyPSA"
METRIC = "max |ΔV| p.u., kernel vs PyPSA, controls acting"
TOL = 1e-6


class _Sample:
    id, title, description = CASE_ID, "PSS/E sample (savnw)", "MATPOWER's t_psse_case3.raw, in memory for the lab"

    def available(self) -> tuple[bool, str]:
        return SAMPLE.is_file(), str(SAMPLE)

    def load(self):
        from ..importers.psse import read_raw

        return read_raw(SAMPLE, CASE_ID)[0]


def ac_controls(repeat: int = 3) -> dict:
    if not SAMPLE.is_file():  # the setting keeps its built-in default (on)
        return result("ac_controls", TITLE, "model", "psse-sample", None, METRIC, None, None,
                      f"Not measured: {SAMPLE} is missing (uv run python -I scripts/fetch_test_models.py psse).",
                      adopted=True, why="not measured here; the controls stay on as built")
    from .. import cases
    from ..session import Session

    p = _Sample()
    cases.adopt(p, p.load())
    try:
        s = Session(CASE_ID)
        s.approx.ac_warm_start = False
        live = s.topo.live
        t_held, held = timed(lambda: s.solve("ac", engine="kernel", controls=False), repeat)
        t_k, k = timed(lambda: s.solve("ac", engine="kernel", controls=True), repeat)
        t_p, py = timed(lambda: s.solve("ac", engine="pypsa", controls=True), repeat, warmup=0)
        ck, cp = k["controls"], py["controls"]
        err = float(np.max(np.abs(k["ac"].V - py["ac"].V)[live]))
        same = bool(np.array_equal(ck.state.tap, cp.state.tap) and np.allclose(ck.state.b, cp.state.b, atol=1e-6))
        ok = same and err <= TOL and ck.settled and cp.settled
        stars = {int(b) for b in s.case.meta.get("psse", {}).get("star_buses", {})}  # three-winding star points
        buses = live & ~np.isin(s.case.bus_ids, list(stars))
        stored = s.case.bus[:, VM]
        dev = {name: np.abs(r["ac"].vm - stored)[buses] for name, r in (("held", held), ("controls", k))}
        moved = float(np.max(np.abs(k["ac"].V - held["ac"].V)[live]))
        sm = ck.summary()
        why = (f"both engines settle every device alike and agree to {err:.0e} p.u.: the controls are on"
               if ok else f"the engines differ (positions alike: {same}, |ΔV| {err:.2g} p.u.): the controls stay off")
        return result(
            "ac_controls", TITLE, "model", "psse-sample", err, METRIC, t_p, t_k,
            f"On PSS/E's sample case the controls settle in {sm['rounds']} rounds ({sm['ltc_moves']} tap steps, "
            f"{sm['shunt_moves']} shunt switchings) on both engines, identical to {err:.0e} p.u. They move bus "
            f"voltages by up to {moved:.3f} p.u. against holding every device at the file's position, and bring "
            f"the median |V − PSS/E's solution| from {np.median(dev['held']):.3f} to "
            f"{np.median(dev['controls']):.3f} p.u. A controlled solve costs {t_k:.0f} ms on the kernel "
            f"({t_held:.0f} ms held) and {t_p:.0f} ms through PyPSA.",
            {"positions_equal": same, "rounds": sm["rounds"], "ltc_moves": sm["ltc_moves"],
             "shunt_moves": sm["shunt_moves"], "status": sm["status"], "max_move_pu": moved, "held_ms": t_held,
             "median_dev_held_pu": float(np.median(dev["held"])),
             "median_dev_controls_pu": float(np.median(dev["controls"])),
             "max_dev_held_pu": float(dev["held"].max()), "max_dev_controls_pu": float(dev["controls"].max())},
            adopted=ok, why=why)
    finally:
        cases.forget(CASE_ID)
