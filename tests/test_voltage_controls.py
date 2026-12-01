"""Voltage controls (chatlmp.controls): tap changers and switched shunts from PSS/E RAW, the outer control loop,
and both engines a session solves AC on (Chat LMP's Newton solver and PyPSA's), through the session, N-1 and the
`ac` command.

References: pandapower's DiscreteTapControl and DiscreteShuntController on a network built directly in pandapower
(one step per control iteration), finite differences for the adjoint sensitivities, and PSS/E's own solved state
of its sample case (MATPOWER's t_psse_case3.raw, public test data from scripts/fetch_test_models.py).
"""
import json
import logging
import math
import warnings
from pathlib import Path

import numpy as np
import pytest

from chatlmp import cases
from chatlmp.config import CASES_DIR
from chatlmp.controls import CaseNetwork, Controls, kernel_pf, loop, shunt_states, solve_kernel
from chatlmp.engine.acpf import ACOptions, ac_power_flow
from chatlmp.engine.network import topology
from chatlmp.importers.psse import read_raw
from chatlmp.model.case import BS, TAP
from chatlmp.session import Session

warnings.filterwarnings("ignore")
FIX = Path(__file__).parent / "fixtures" / "psse"
SAMPLE = CASES_DIR / "psse-tests" / "matpower" / "t_psse_case3.raw"  # PSS/E's sample case (savnw), v30


@pytest.fixture(scope="module")
def fx():
    case, rep = read_raw(FIX / "v33_controls.raw", "fx")
    return case, rep


@pytest.fixture(scope="module")
def sample():
    if not SAMPLE.is_file():
        pytest.skip(f"{SAMPLE} not available (uv run python -I scripts/fetch_test_models.py psse)")
    return read_raw(SAMPLE, "psse-sample")


def _with(case, **changes):
    """A copy of `case` whose controls metadata is changed by `changes`: {"ltc" | "shunts": {index: {field: v}}}."""
    c = case.copy()
    for kind, rows in changes.items():
        for i, fields in rows.items():
            c.meta["controls"][kind][i].update(fields)
    return c


def _solve(case, **kw):
    ctl = Controls.from_case(case)
    return solve_kernel(case, topology(case), ctl, **kw), ctl


class _InMemory:
    """A case registered in memory (`cases.adopt`, as the lab does): sessions open it without an upload."""

    def __init__(self, case_id: str, path: Path):
        self.id, self.title, self.description, self.path = case_id, case_id, "", path

    def available(self):
        return True, ""

    def load(self):
        return read_raw(self.path, self.id)[0]


@pytest.fixture(scope="module")
def fx_id():
    p = _InMemory("fx-controls", FIX / "v33_controls.raw")
    cases.adopt(p, p.load())
    yield p.id
    cases.forget(p.id)


# ---- reading -------------------------------------------------------------------------------------------------
def test_shunt_states_follow_adjm():
    # ADJM 0: blocks switch on in input order, so 2×10 then 1×25 gives the running sums only
    assert shunt_states([(2, 10.0), (1, 25.0)]) == [0.0, 10.0, 20.0, 45.0]
    # ADJM 1: any total of the blocks
    assert shunt_states([(2, 10.0), (1, 25.0)], adjm=1) == [0.0, 10.0, 20.0, 25.0, 35.0, 45.0]
    # reactors count down from zero, capacitors up
    assert shunt_states([(2, -5.0), (1, 30.0)]) == [-10.0, -5.0, 0.0, 30.0]
    assert shunt_states([(0, 5.0)]) == [0.0]


def test_fixture_controls_are_read(fx):
    case, rep = fx
    ctl = case.meta["controls"]
    assert ctl["source"] == "psse-raw"
    t1, t2 = ctl["ltc"]
    # T1 2-3 holds its LV bus; T2 4-5 holds bus 6 beyond its LV bus (CONT > 0: the other side, so raising lowers)
    assert (t1["bus"], t1["vmin"], t1["vmax"], t1["steps"], t1["sign"]) == (3, 0.99, 1.01, 17, -1)
    assert (t2["bus"], t2["vmin"], t2["vmax"], t2["sign"]) == (6, 0.99, 1.02, -1)
    assert t1["tap_min"] == pytest.approx(0.9) and t1["tap_max"] == pytest.approx(1.1)
    assert case.branch[t1["branch"], TAP] == 1.0 and case.branch_kind[t1["branch"]] == "transformer"
    (sh,) = ctl["shunts"]
    assert (sh["bus"], sh["controlled"], sh["vmin"], sh["vmax"], sh["mode"]) == (4, 4, 0.98, 1.02, "discrete")
    assert sh["states"] == [0.0, 5.0, 10.0, 15.0, 20.0, 25.0, 30.0]
    assert any("negative COD" in n for n in rep.notes)  # T3 carries COD -1: data kept off
    assert not rep.warnings


@pytest.mark.parametrize("name,bus,band,states,b0", [
    ("v29_two_winding.raw", 3, (0.95, 1.05), [0.0, 10.0, 20.0], 15.0),  # (N, B) pairs after BINIT
    ("v31_fixed_shunt.raw", 2, (0.95, 1.05), [0.0, 7.0], 7.0),  # the second shunt (STAT 0) is skipped
    ("v35_node_breaker.raw", 5, (0.95, 1.05), [0.0, 4.0, 8.0], 8.0),  # (S, N, B) triplets, SWREG and NREG
])
def test_switched_shunt_layouts(name, bus, band, states, b0):
    case, _ = read_raw(FIX / name)
    shunts = case.meta["controls"]["shunts"]
    assert len(shunts) == 1
    s = shunts[0]
    assert (s["bus"], (s["vmin"], s["vmax"]), s["states"], s["b_init"], s["mode"]) == (bus, band, states, b0, "discrete")


RATES = ", ".join(f"{200 + k}.0" for k in range(1, 13))
W_COLS = ("WINDV1, NOMV1, ANG1, " + ", ".join(f"RATE1-{k}" for k in range(1, 13)) + ", COD1, CONT1, {}RMA1, RMI1, VMA1, "
          "VMI1, NTP1, TAB1, CR1, CX1, CNXA1{}")
S_COLS = ("I, MODSW, ADJM, ST, VSWHI, VSWLO, SWREG, {}RMPCT, 'RMIDNT', BINIT, "
          + ", ".join(f"N{k}, B{k}" for k in range(1, 9)) + "{}")


@pytest.mark.parametrize("nod", ["after CONT", "last", "no header"])
def test_v34_layouts_with_and_without_nod(nod):
    """PSS/E 35 writes a winding's NOD after CONT and 34.8 writes it last (wecc240.raw); 34.8 also writes a switched
    shunt's NREG after its blocks. The file's own "@!" headers say which, and the control fields must not shift."""
    text = (FIX / "v34_ratings.raw").read_text()
    if nod == "last":
        wline = f"1.05000, 0.000, 0.000, {RATES}, 1, 3, 1.08000, 0.92000, 1.02000, 0.98000, 17, 0, 0.0, 0.0, 0.0, 0"
        whdr, shdr = W_COLS.format("", ", NOD1"), S_COLS.format("", ", NREG")
        sline = "    3, 1, 0, 1, 1.03000, 0.97000, 3, 100.0, '            ', 10.00, 4, 10.00, 7"
    else:
        wline = f"1.05000, 0.000, 0.000, {RATES}, 1, 3, 0, 1.08000, 0.92000, 1.02000, 0.98000, 17, 0, 0.0, 0.0, 0.0"
        whdr, shdr = W_COLS.format("NOD1, ", ""), S_COLS.format("NREG, ", "")
        sline = "    3, 1, 0, 1, 1.03000, 0.97000, 3, 7, 100.0, '            ', 10.00, 4, 10.00"
    old = next(ln for ln in text.splitlines() if ln.startswith("1.05000"))
    text = text.replace(old, wline if nod == "no header" else f"@!{whdr}\n{wline}")
    text = text.replace("BEGIN SWITCHED SHUNT DATA\n", "BEGIN SWITCHED SHUNT DATA\n"
                        + ("" if nod == "no header" else f"@!{shdr}\n") + sline + "\n")
    case, rep = read_raw(text.encode(), "v34")
    (t,) = case.meta["controls"]["ltc"]
    assert (t["bus"], t["vmin"], t["vmax"], t["tap_min"], t["tap_max"], t["steps"]) == (3, 0.98, 1.02, 0.92, 1.08, 17)
    (s,) = case.meta["controls"]["shunts"]
    assert (s["controlled"], s["vmin"], s["vmax"], s["b_init"], s["states"]) == (3, 0.97, 1.03, 10.0, [0, 10, 20, 30, 40])
    (kept,) = [x for x in case.meta["psse"]["shunts"] if x["kind"] == "switched"]
    assert (kept["swrem"], kept["nreg"], kept["rmpct"], kept["blocks"]) == (3, 7, 100.0, [[4, 10.0]])


def test_sample_case_controls_and_unmodelled_modes(sample):
    case, rep = sample
    ctl = case.meta["controls"]
    by_name = {d["name"]: d for d in ctl["ltc"]}
    assert set(by_name) == {"101-151 #T1", "102-151 #T2", "152-153 #T3", "204-205 #T8", "3002-3001-3011 #1"}
    assert by_name["152-153 #T3"]["bus"] == 154 and by_name["152-153 #T3"]["sign"] == -1  # remote, CONT > 0
    assert by_name["3002-3001-3011 #1"]["sign"] == 1  # CONT1 = -3002: winding 1's own side
    assert by_name["3002-3001-3011 #1"]["tap_max"] == pytest.approx(1.1002)
    modes = {s["bus"]: s["mode"] for s in ctl["shunts"]}
    assert modes == {152: "discrete", 154: "discrete", 3021: "continuous", 3022: "continuous", 93002: "discrete"}
    keys = {w["key"] for w in rep.warnings}
    assert {"cod-2", "cod-3", "cod-4", "swshunt-4"} <= keys
    assert any("negative COD" in n for n in rep.notes)


# ---- the loop ------------------------------------------------------------------------------------------------
def test_fixture_settles_in_band(fx):
    case, _ = fx
    (r, res), ctl = _solve(case)
    assert r.converged and res.settled
    assert list(res.t_status) == ["ok", "ok"] and list(res.s_status) == ["ok"]
    assert res.ltc_moves == 5 and res.shunt_moves == 4 and res.rounds <= 4
    vm = r.vm[case.bus_idx_array([3, 6, 4])]
    assert 0.99 <= vm[0] <= 1.01 and 0.99 <= vm[1] <= 1.02 and 0.98 <= vm[2] <= 1.02
    # every position is a tap or block position
    k = (res.state.tap - ctl.t_min) / ctl.t_step
    assert np.allclose(k, np.round(k)) and res.state.b[0] in ctl.s_states[0]
    assert r.iterations > ac_power_flow(case, topology(case)).iterations and "control_ms" in r.timings


def _pandapower(case, ctl):
    """The case built directly in pandapower: lines, transformers with a ±8 × 1.25% tap changer on the HV side,
    loads, the slack as an ext_grid, and each switched shunt as a stepped shunt."""
    import pandapower as pp

    net = pp.create_empty_network(sn_mva=case.base_mva, f_hz=60)
    kv = case.bus[:, 9]
    for i in range(case.nb):
        pp.create_bus(net, vn_kv=kv[i], index=i)
    pp.create_ext_grid(net, case.ref_bus, vm_pu=case.gen[0, 5])
    for i in np.flatnonzero((case.bus[:, 2] != 0) | (case.bus[:, 3] != 0)):
        pp.create_load(net, int(i), p_mw=case.bus[i, 2], q_mvar=case.bus[i, 3])
    trafo = {}
    for k in range(case.nl):
        f, t = int(case.f[k]), int(case.t[k])
        r, x, b = case.branch[k, 2:5]
        on = bool(case.branch[k, 10])
        if case.branch_kind[k] == "line":
            zb = kv[f] ** 2 / case.base_mva
            pp.create_line_from_parameters(net, f, t, 1.0, r * zb, x * zb, b / zb / (2 * math.pi * 60) * 1e9, 10.0,
                                           in_service=on)
        else:
            tap = case.branch[k, TAP] or 1.0
            trafo[k] = pp.create_transformer_from_parameters(
                net, f, t, sn_mva=case.base_mva, vn_hv_kv=kv[f], vn_lv_kv=kv[t], vkr_percent=r * 100,
                vk_percent=math.hypot(r, x) * 100, pfe_kw=0, i0_percent=0, tap_side="hv", tap_neutral=0, tap_min=-8,
                tap_max=8, tap_step_percent=1.25, tap_pos=round((tap - 1) / 0.0125), tap_changer_type="Ratio",
                in_service=on)
    shunt = {}
    for i in range(ctl.n_shunt):
        st = ctl.s_states[i]
        q = st[1] - st[0]
        shunt[i] = pp.create_shunt(net, int(ctl.s_bus[i]), q_mvar=-q, p_mw=0, step=int(round(ctl.s_b0[i] / q)),
                                   max_step=len(st) - 1)
    return net, trafo, shunt


def test_matches_pandapower_discrete_controllers(fx):
    """pandapower moves one step per control iteration; the loop's sensitivity jumps stop at the same positions."""
    import pandapower as pp
    from pandapower.control import DiscreteShuntController, DiscreteTapControl

    class RemoteTap(DiscreteTapControl):
        """DiscreteTapControl reading a bus beyond the transformer (PSS/E's remote CONT)."""

        def __init__(self, net, element_index, bus, **kw):
            self.remote = bus
            super().__init__(net, element_index, **kw)

        def _update_trafobus(self, net):
            self.trafobus = self.remote

    case, _ = fx
    (r, res), ctl = _solve(case)
    net, trafo, shunt = _pandapower(case, ctl)
    for i in range(ctl.n_ltc):
        k = int(ctl.t_branch[i])
        kw = {"vm_lower_pu": ctl.t_vmin[i], "vm_upper_pu": ctl.t_vmax[i], "side": "lv"}
        if ctl.t_bus[i] == case.t[k]:
            DiscreteTapControl(net, trafo[k], **kw)
        else:
            RemoteTap(net, trafo[k], int(ctl.t_bus[i]), **kw)
    for i in range(ctl.n_shunt):
        DiscreteShuntController(net, shunt[i], vm_set_pu=(ctl.s_vmin[i] + ctl.s_vmax[i]) / 2,
                                tol=(ctl.s_vmax[i] - ctl.s_vmin[i]) / 2, bus_index=int(ctl.s_ctrl[i]))
    logging.disable(logging.WARNING)
    try:
        pp.runpp(net, run_control=True, tolerance_mva=1e-9, trafo_model="pi", numba=False,
                 calculate_voltage_angles=True)
    finally:
        logging.disable(logging.NOTSET)
    pos = [round((t - 1) / 0.0125) for t in res.state.tap]
    assert net.trafo.tap_pos.loc[[trafo[int(k)] for k in ctl.t_branch]].tolist() == pos == [-2, -3]
    assert net.shunt.step.tolist() == [round(b / 5) for b in res.state.b] == [4]
    controlled = np.r_[ctl.t_bus, ctl.s_ctrl]
    assert np.abs(net.res_bus.vm_pu.values[controlled] - r.vm[controlled]).max() < 1e-4
    assert np.abs(net.res_bus.vm_pu.values - r.vm).max() < 1e-8


def test_sensitivities_match_finite_differences(fx):
    case, _ = fx
    ctl = Controls.from_case(case)
    topo = topology(case)
    net = CaseNetwork(case, topo, ctl, kernel_pf(topo, opts=ACOptions(tol=1e-12)))
    init = ctl.initial(case)
    sol = net.solve(init, None)
    ts, ss = loop.sensitivities(net, sol, ctl, np.arange(ctl.n_ltc), np.arange(ctl.n_shunt))
    for i in range(ctl.n_ltc):
        h = 1e-5
        st = init.copy()
        st.tap[i] += h
        up = net.solve(st, sol).vm[ctl.t_bus[i]]
        st.tap[i] -= 2 * h
        dn = net.solve(st, sol).vm[ctl.t_bus[i]]
        assert ts[i] == pytest.approx((up - dn) / (2 * h), rel=1e-5)
        assert ts[i] < 0  # the controlled buses are beyond the tap: raising it lowers them
    st = init.copy()
    st.b[0] += 0.01
    up = net.solve(st, sol).vm[ctl.s_ctrl[0]]
    st.b[0] -= 0.02
    dn = net.solve(st, sol).vm[ctl.s_ctrl[0]]
    assert ss[0] == pytest.approx((up - dn) / 0.02, rel=1e-5) and ss[0] > 0


def test_in_band_returns_the_plain_solve_unchanged(fx):
    case, _ = fx
    wide = _with(case, ltc={0: {"vmin": 0.9, "vmax": 1.1}, 1: {"vmin": 0.9, "vmax": 1.1}},
                 shunts={0: {"vmin": 0.9, "vmax": 1.1}})
    (r, res), _ = _solve(wide)
    plain = ac_power_flow(wide, topology(wide))
    assert res.settled and res.rounds == 0 and not res.moved and res.message.startswith("every controlled")
    for a in ("vm", "va", "pg", "qg", "sf", "st"):
        assert np.array_equal(getattr(r, a), getattr(plain, a))
    assert r.iterations == plain.iterations


def test_statuses_held_limit_hunting_out(fx):
    case, _ = fx
    # held: T1 told to control the slack bus, which the source holds
    (r, res), _ = _solve(_with(case, ltc={0: {"bus": 1, "vmin": 1.03, "vmax": 1.05}}))
    assert res.t_status[0] == "held" and res.t_moves[0] == 0
    # limit: T1's range stops one step short of the band
    (r, res), ctl = _solve(_with(case, ltc={0: {"tap_min": 0.9875, "tap_max": 1.1, "steps": 10}}))
    assert res.t_status[0] == "limit" and res.state.tap[0] == pytest.approx(0.9875) and res.settled
    assert r.vm[case.bus_index(3)] < 0.99
    # hunting: a band narrower than one step's effect (a step moves bus 3 by about 0.012 p.u.)
    (r, res), _ = _solve(_with(case, ltc={0: {"vmin": 0.9950, "vmax": 0.9952}}))
    assert res.t_status[0] == "hunting" and res.settled and res.rounds < loop.MAX_ROUNDS
    # out: T1 out of service
    c = case.copy()
    c.branch[int(case.meta["controls"]["ltc"][0]["branch"]), 10] = 0
    (r, res), _ = _solve(c)
    assert res.t_status[0] == "out" and res.t_moves[0] == 0 and r.converged


def test_load_growth_moves_the_taps_further(fx):
    case, _ = fx
    heavy = case.copy()
    heavy.bus[:, 2:4] *= 1.3
    (r, res), ctl = _solve(heavy)
    (r0, res0), _ = _solve(case)
    assert res.settled and set(res.t_status) == {"ok"}
    assert np.all(res.state.tap <= res0.state.tap) and res.ltc_moves > res0.ltc_moves


def test_psse_sample_case_settles_near_psse_solution(sample):
    """PSS/E's sample case with its controls acting: the continuous shunts on the DC converter buses hold 1.0 p.u.
    (their converters' reactive draw is not modelled, which the shunts make up for), every device ends inside its
    band or at a limit, and the solution lands far closer to PSS/E's own solved voltages than with the controls
    held at the file's positions."""
    case, _ = sample
    topo = topology(case)
    (r, res), ctl = _solve(case)
    fixed = ac_power_flow(case, topo)
    assert r.converged and res.settled and res.shunt_moves > 0
    assert set(res.t_status) | set(res.s_status) <= {"ok", "limit"}
    for b in (3021, 3022):
        assert abs(r.vm[case.bus_index(b)] - 1.0) < loop.TOL_CONT
    real = topo.live & (case.bus_ids < 100000)  # leave out the 3-winding star buses
    err = np.abs(r.vm - case.bus[:, 7])[real]
    err0 = np.abs(fixed.vm - case.bus[:, 7])[real]
    assert np.median(err) < 0.01 < np.median(err0) and err.max() < err0.max() / 3


# ---- sessions, N-1 and the ac command: the controls on whichever engine solves -------------------------------------
@pytest.mark.parametrize("engine", ["kernel", "pypsa"])
def test_session_ac_runs_the_controls_on_its_engine(fx_id, engine):
    """A session's AC solve runs the loop around the engine asked for: PyPSA's settles every device where the kernel
    does, with the same voltages; --no-controls and the session setting `ac_controls` hold them at the file's."""
    s = Session(fx_id)
    s.approx.ac_warm_start = False
    (r, res), _ = _solve(s.case)
    out = s.solve("ac", engine=engine)
    c = out["controls"]
    assert out["engine"] == out["ac"].engine == engine and c.settled and c.rounds == res.rounds
    assert (c.ltc_moves, c.shunt_moves) == (res.ltc_moves, res.shunt_moves) == (5, 4)
    assert np.array_equal(c.state.tap, res.state.tap) and np.allclose(c.state.b, res.state.b)
    assert np.abs(out["ac"].V - r.V)[s.topo.live].max() < 1e-8
    assert out["ac"].timings["control_ms"] > 0 and out["ac"].iterations > res.rounds
    held = s.solve("ac", engine=engine, controls=False)
    assert held["controls"] is None
    assert np.abs(held["ac"].V - ac_power_flow(s.case, s.topo).V)[s.topo.live].max() < 1e-8
    s.approx.ac_controls = False
    assert s.solve("ac", engine=engine)["controls"] is None


def test_pypsa_solve_copy_goes_back_to_the_file_positions(fx_id):
    """The PyPSA engine's cached solve copy carries a control position only during the loop: the next solve without
    controls is the plain one, digit for digit (the shunt PyPSA gained for bus 4's capacitor bank is back at 0)."""
    s = Session(fx_id)
    s.approx.ac_warm_start = False
    plain = s.solve("ac", engine="pypsa", controls=False)["ac"]
    s.solve("ac", engine="pypsa")
    pe = s.pypsa_engine()
    rows = pe.br_rows["Transformer"]
    tap = s.case.branch[rows, TAP]
    assert pe.case is s.case
    ratio = pe.n.transformers.loc[list(s.view.branch_names[rows]), "tap_ratio"]
    assert np.array_equal(ratio, np.where(tap == 0, 1, tap))
    assert pe.n.shunt_impedances.loc[list(pe._control_shunts.values()), "b_pu"].tolist() == [0.0]
    again = s.solve("ac", engine="pypsa", controls=False)["ac"]
    assert np.array_equal(again.V, plain.V)


def test_controls_follow_their_branch_through_structural_edits(fx_id):
    """Removing a branch shifts the rows after it: the tap changers stay on their own transformers (by name)."""
    s = Session(fx_id)
    before = s.voltage_controls()
    names = [str(s.view.branch_names[k]) for k in before.t_branch]
    s.apply({"op": "remove", "branch": 2})  # the 1-4 line, ahead of both tap changers' rows
    after = s.voltage_controls()
    assert [str(s.view.branch_names[k]) for k in after.t_branch] == names
    assert list(after.t_branch) == [k - 1 for k in before.t_branch] and after.n_shunt == 1
    assert list(after.t_bus) == list(before.t_bus)  # buses 3 and 6: bus rows do not move when a branch goes
    out = s.solve("ac")  # without the line bus 4 sags to 0.88 p.u., so T2 runs out of range
    assert out["ac"].converged and out["controls"].settled and set(out["controls"].t_status) <= {"ok", "limit"}


def test_case_without_controls_is_untouched(ieee118):
    s = Session("ieee118")
    out = s.solve("ac")
    assert s.voltage_controls() is None and out["controls"] is None
    assert np.array_equal(out["ac"].V, ac_power_flow(s.case, s.topo, pg=s.state.pg, vg=s.state.vg, pd=s.pd, qd=s.qd).V)


def test_n1_holds_the_base_positions(fx_id):
    """N-1 solves its outages at the base solve's tap and shunt positions (PowerWorld's and PSS/E's default for
    contingency screening), and the job's patch rebuilds that case in a pool worker."""
    from chatlmp.engine import parallel

    s = Session(fx_id)
    base = s.solve("ac", engine="kernel")["controls"]
    job = s._n1_job(None)
    ctl, st = base.controls, base.state
    assert np.array_equal(job.case.branch[ctl.t_branch, TAP], st.tap)
    assert job.case.bus[ctl.s_bus[0], BS] == st.b[0] != s.case.bus[ctl.s_bus[0], BS]
    assert job.case.meta["patch"]["controls"]["tap"] and job.case.meta["patch"]["controls"]["bs"]
    worker = parallel._patched(cases.load_case(fx_id), job.case.meta["patch"])  # what a pool worker solves
    assert np.array_equal(worker.branch, job.case.branch) and np.array_equal(worker.bus, job.case.bus)
    assert np.abs(job.base_ac.V - s.last_ac.V).max() < 1e-12
    held = ac_power_flow(job.case, s.topo)  # the held case solves to the controlled base without moving anything
    assert np.abs(held.V - s.last_ac.V)[s.topo.live].max() < 1e-8
    out = s.contingency()
    assert out["base"] == "ac" and len(out["outages"]) > 0
    # an edited session: the worker replays the network edits, then sets the positions
    s.apply({"op": "branch_rating", "branch": 0, "mva": 250})
    s.solve("ac", engine="kernel")
    job = s._n1_job(None)
    assert job.case.meta["patch"]["edits"] and job.case.meta["patch"]["controls"]["tap"]
    worker = parallel._patched(cases.load_case(fx_id), job.case.meta["patch"])
    assert np.array_equal(worker.branch, job.case.branch) and np.array_equal(worker.bus, job.case.bus)


def test_ac_command_reports_the_controls(fx_id, capsys):
    from chatlmp.agent.cli import main

    assert main(["ac", "--case", fx_id, "--full", "--no-cache"]) == 0
    out = json.loads(capsys.readouterr().out)
    for _ in range(2):  # stored, then served from the cache (the ltc and shunt tables go through the frame's npz)
        assert main(["ac", "--case", fx_id, "--full"]) == 0
        cached = json.loads(capsys.readouterr().out)
        assert cached["controls"] == out["controls"] and cached["tables"]["ltc"] == out["tables"]["ltc"]
    assert cached["provenance"]["cached"]
    c = out["controls"]
    assert c["converged"] and (c["ltc"], c["shunts"], c["ltc_moves"], c["shunt_moves"]) == (2, 1, 5, 4)
    ltc, sh = out["tables"]["ltc"], out["tables"]["shunt"]
    assert ltc["name"] == ["2-3 #T1", "4-5 #T2"] and ltc["status"] == ["ok", "ok"] and ltc["bus"] == [3, 6]
    assert sh["b0"] == [0.0] and sh["b"] == [20.0] and sh["steps"] == [4]
    assert main(["ac", "--case", fx_id, "--no-controls", "--no-cache"]) == 0
    assert "controls" not in json.loads(capsys.readouterr().out)
    assert main(["n1", "--case", fx_id, "--no-cache"]) == 0  # the N-1 artefact says the positions were held
    n1 = json.loads(capsys.readouterr().out)
    assert n1["controls"] == {"held_at_base": True, "ltc_moves": 5, "shunt_moves": 4, "converged": True}


def test_api_ac_result_carries_the_controls(fx_id):
    from fastapi.testclient import TestClient
    from chatlmp.api.app import app

    with TestClient(app, base_url="http://127.0.0.1") as client:
        sid = client.post("/api/sessions", json={"case": fx_id, "mode": "ac"}).json()["network"]["session"]
        r = client.post(f"/api/sessions/{sid}/solve", json={"mode": "ac"}).json()
        assert r["controls"]["converged"] and (r["controls"]["ltc_moves"], r["controls"]["shunt_moves"]) == (5, 4)
        put = client.put(f"/api/sessions/{sid}/approximations", json={"ac_controls": False}).json()
        assert put["settings"]["ac_controls"] is False
        assert any(a["id"] == "ac_controls" and not a["active"] for a in put["catalogue"])
        assert "controls" not in client.post(f"/api/sessions/{sid}/solve", json={"mode": "ac"}).json()
        dc = client.post(f"/api/sessions/{sid}/solve", json={"mode": "dc"}).json()
        assert "controls" not in dc


# ---- more control cases -----------------------------------------------------------------------------------------
def test_continuous_shunts_act_beyond_the_adjoint_cap(sample, monkeypatch):
    """More controlled buses than `MAX_ADJOINT` in a round: the continuous shunts still take their coupled step
    (the cap bounds the discrete devices' jumps, never whether a continuous one acts)."""
    case, _ = sample
    (r, res), _ = _solve(case)
    monkeypatch.setattr(loop, "MAX_ADJOINT", 1)
    (r1, res1), ctl = _solve(case)
    assert res1.settled and "outside" not in set(res1.s_status) | set(res1.t_status)
    cont = np.flatnonzero(ctl.s_cont)
    assert np.allclose(res1.state.b[cont], res.state.b[cont], atol=0.5)
    for b in (3021, 3022):
        assert abs(r1.vm[case.bus_index(b)] - 1.0) < loop.TOL_CONT


def test_a_continuous_shunt_that_cannot_move_is_not_settled(sample, monkeypatch):
    """When a continuous shunt outside its band gets no usable step, the loop must not report settled."""
    case, _ = sample
    monkeypatch.setattr(loop, "_continuous", lambda *a, **k: None)
    (r, res), ctl = _solve(case)
    assert not res.settled and not res.summary()["converged"]
    assert "outside" in set(res.s_status[ctl.s_cont]) and "could not move" in res.message


def test_halfway_never_moves_further_than_the_round(fx):
    """A tap whose round moved it less than half a step (from off the tap grid to the next position) has nothing to
    halve: the backtrack leaves it where the round put it, never a step further."""
    case, _ = fx
    ctl = Controls.from_case(case)
    a = ctl.initial(case)
    a.tap[0] = ctl.t_min[0] + 8.8 * ctl.t_step[0]
    b = a.copy()
    b.tap[0] = ctl.t_min[0] + 9.0 * ctl.t_step[0]
    assert loop._halfway(ctl, a, b) is None
    b.tap[0] = ctl.t_min[0] + 12.0 * ctl.t_step[0]  # a longer move halves toward a
    half = loop._halfway(ctl, a, b)
    assert half is not None and a.tap[0] < half.tap[0] < b.tap[0]


def test_a_diverged_first_solve_reports_unsolved_not_out(fx):
    """At 12x load the first solve diverges: in-service devices are `unsolved` (no voltages to judge them by), and
    only a device whose branch is out of service is `out`."""
    case, _ = fx
    heavy = case.copy()
    heavy.bus[:, 2:4] *= 12
    (r, res), _ = _solve(heavy)
    assert not r.converged and not res.settled
    assert list(res.t_status) == ["unsolved", "unsolved"] and list(res.s_status) == ["unsolved"]
    assert res.summary()["status"]["unsolved"] == 3 and res.summary()["status"]["out"] == 0
    heavy.branch[int(case.meta["controls"]["ltc"][0]["branch"]), 10] = 0
    (r, res), _ = _solve(heavy)
    assert not r.converged and list(res.t_status) == ["out", "unsolved"]
