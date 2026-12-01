"""Reactive limits in AC power flow (PV→PQ switching with back-off) on both engines: the kernel's `ac_power_flow` and
PyPSA's `pf` inside the same outer loop (`pypsa_model/solve.py`), against an outside reference and frozen goldens.

- pandapower with `enforce_q_lims=True` on IEEE 118: the same units end at a limit, voltages agree to 1e-9 pu.
  (pandapower does not converge on IEEE 300 with limits on; PYPOWER's ENFORCE_Q_LIMS fails on current NumPy.)
  pandapower never releases a pinned unit, so the back-off step (a unit at Qmax whose bus rises above its setpoint
  regulates again) has no outside reference here: the goldens and Texas2k against PowerWorld pin it.
- A limit set still changing when the rounds run out is reported as not converged (the voltages are the previous
  set's solution), never as "converged".
- Goldens (`tests/fixtures/qlimits/<case>.json`) of the voltages and the limited units for IEEE 118, IEEE 300 and
  Texas2k, frozen from the kernel: which units switch, and the solution they switch to, are pinned on every case, not
  only by Texas2k's distance from PowerWorld's stored solution (5e-4 pu). Each golden carries a digest of the case
  arrays, so a changed case file says so instead of reading as an engine change. Regenerate them only on purpose,
  with the cases in place: `uv run python tests/test_qlimits.py --write`.
"""
import hashlib
import json
import sys
import warnings
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

from chatlmp.engine.acpf import ACOptions, ac_power_flow

warnings.filterwarnings("ignore")
GOLDEN = Path(__file__).parent / "fixtures" / "qlimits"
CASES = {"ieee118": "ieee118", "ieee300": "ieee300", "texas2k": "texas"}
OPTS = ACOptions(tol=1e-10)  # limits on, Newton, from the case's own voltages
VM_TOL, VA_TOL = 1e-9, 1e-7  # pu, degrees: the engines agree to ~1e-14; a different limited set moves V by ≥ 1e-6


def digest(case) -> str:
    h = hashlib.sha256()
    for a in (case.bus[:, :13], case.gen[:, :21], case.branch[:, :13]):
        h.update(np.ascontiguousarray(a, dtype=np.float64).tobytes())
    return h.hexdigest()[:16]


def solve(case, engine: str, opts: ACOptions = OPTS):
    if engine == "kernel":
        from chatlmp.engine.network import topology

        return ac_power_flow(case, topology(case), opts=opts)
    from chatlmp.session import Session

    s = Session(case.id)
    st = s.state
    return s.pypsa_engine().ac(st.pg, st.vg, s.pd, s.qd, opts)


@pytest.fixture(scope="module", params=["kernel", "pypsa"])
def engine(request):
    if request.param == "pypsa":
        pytest.importorskip("pypsa")
    return request.param


def test_ieee118_matches_pandapower_with_limits_on(ieee118, engine):
    import pandapower as pp
    from test_powerflow import pandapower_net

    net = pandapower_net(ieee118)
    pp.runpp(net, tolerance_mva=1e-9, trafo_model="pi", numba=False, calculate_voltage_angles=True,
             enforce_q_lims=True)
    r = solve(ieee118, engine)
    assert r.converged
    assert np.abs(net.res_bus.vm_pu.values - r.vm).max() < 1e-9
    assert np.abs(net.res_bus.va_degree.values - r.va).max() < 1e-7
    g, q = net.gen, net.res_gen.q_mvar
    at_limit = (np.abs(q - g.max_q_mvar) < 1e-6) | (np.abs(q - g.min_q_mvar) < 1e-6)
    ours = {int(ieee118.gen[i, 0]) for i in r.q_limited}  # one unit per bus on IEEE 118: compare by bus number
    assert ours == set(g.bus[at_limit].astype(int)) and len(ours) == 6


@pytest.mark.parametrize("cid", list(CASES))
def test_limits_match_the_frozen_goldens(cid, engine, request):
    case = request.getfixturevalue(CASES[cid])
    gold = json.loads((GOLDEN / f"{cid}.json").read_text())
    assert gold["digest"] == digest(case), f"the {cid} case data changed since the golden was frozen: if that is " \
        "intended, regenerate it (`uv run python tests/test_qlimits.py --write`) and say why in the commit"
    r = solve(case, engine)
    assert r.converged
    assert r.q_limited == gold["q_limited"]
    assert np.abs(r.vm - np.array(gold["vm"])).max() < VM_TOL
    assert np.abs(r.va - np.array(gold["va"])).max() < VA_TOL


@pytest.mark.parametrize("rounds", [1, 2])
def test_a_limit_set_still_switching_at_the_round_cap_is_not_converged(texas, engine, rounds):
    """Texas2k pins 65 units over three rounds (solve, switch; solve, switch; solve, settled): capped earlier, the last
    round changed the set, and the voltages it returns do not solve the case with that set."""
    r = solve(texas, engine, replace(OPTS, max_rounds=rounds))
    assert not r.converged and r.message == f"reactive limits still switching after {rounds} rounds"
    assert solve(texas, engine, replace(OPTS, max_rounds=3)).converged


def test_stressed_texas2k_solves_at_97_percent_wind_and_not_at_98(texas, engine):
    """docs/data.md and docs/guide/concepts/power-flow.md: with limits on, Texas2k's AC solves with wind at 97% of
    nameplate and has no solution at 98% (voltage collapse in West Texas)."""
    from chatlmp.session import Session

    s = Session("texas2k")
    s.approx.ac_warm_start = False
    for frac, ok in ((0.97, True), (0.98, False)):
        s.apply({"op": "renewables", "fraction": frac})
        assert s.solve("ac", engine=engine)["ac"].converged is ok, frac
        s.undo()


def write() -> None:
    from chatlmp.cases import load_case

    GOLDEN.mkdir(parents=True, exist_ok=True)
    for cid in CASES:
        case = load_case(cid)
        r = solve(case, "kernel")
        assert r.converged, cid
        out = {"case": cid, "digest": digest(case), "options": "ACOptions(tol=1e-10): limits on, Newton, case voltages",
               "q_limited": r.q_limited, "vm": np.round(r.vm, 13).tolist(), "va": np.round(r.va, 11).tolist()}
        (GOLDEN / f"{cid}.json").write_text(json.dumps(out, separators=(",", ":")) + "\n")
        print(f"{cid}: {len(r.q_limited)} units at a limit, {r.iterations} iterations")


if __name__ == "__main__":
    if sys.argv[1:] != ["--write"]:
        sys.exit("usage: uv run python tests/test_qlimits.py --write   (freezes tests/fixtures/qlimits/ from the kernel)")
    write()
