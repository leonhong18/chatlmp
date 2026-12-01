"""Power flow against independent references: PYPOWER (MATPOWER port), pandapower, and PowerWorld's
stored Texas2k solution."""
import warnings

import numpy as np
import pytest

from chatlmp.engine.acpf import ACOptions, ac_power_flow
from chatlmp.engine.dcpf import dc_power_flow
from chatlmp.engine.network import make_ybus, topology

warnings.filterwarnings("ignore")


def pandapower_net(case):
    from pandapower.converter.pypower.from_ppc import from_ppc

    ppc = {"version": "2", "baseMVA": case.base_mva, "bus": case.bus[:, :13].copy(), "gen": case.gen[:, :21].copy(),
           "branch": case.branch[:, :13].copy()}
    return from_ppc(ppc, f_hz=60, validate_conversion=False)


@pytest.mark.parametrize("name", ["ieee118", "texas2k", "ieee300"])
def test_ybus_matches_pandapower_makeybus(name, request):
    from pandapower.pypower import idx_brch, idx_bus
    from pandapower.pypower.makeYbus import makeYbus

    case = request.getfixturevalue({"ieee118": "ieee118", "texas2k": "texas", "ieee300": "ieee300"}[name])
    topo = topology(case)
    br = np.zeros((case.nl, idx_brch.branch_cols))
    br[:, :13] = case.branch[:, :13]
    br[:, 0], br[:, 1] = case.f, case.t
    bus = np.zeros((case.nb, idx_bus.bus_cols))
    bus[:, :13] = case.bus[:, :13]
    bus[:, 0] = np.arange(case.nb)
    Y_ref, _, _ = makeYbus(case.base_mva, bus, br)
    Y, _, _ = make_ybus(case, topo)
    assert abs(Y - Y_ref).max() < 1e-9


@pytest.mark.parametrize("name,fixture,losses", [("case118", "ieee118", 132.863), ("case300", "ieee300", 408.316)])
def test_ac_matches_pypower(name, fixture, losses, request):
    """MATPOWER's published runpf results (via PYPOWER): voltages to 1e-10, losses to the kW."""
    pypower = pytest.importorskip("pypower.api")
    case = request.getfixturevalue(fixture)
    ref, ok = pypower.runpf(getattr(pypower, name)(), pypower.ppoption(VERBOSE=0, OUT_ALL=0, PF_TOL=1e-10))
    assert ok
    r = ac_power_flow(case, topology(case), opts=ACOptions(enforce_q_limits=False, tol=1e-10))
    assert r.converged
    assert np.abs(ref["bus"][:, 7] - r.vm).max() < 1e-9
    assert np.abs(ref["bus"][:, 8] - r.va).max() < 1e-8
    assert abs(r.losses_mw - losses) < 1e-3


@pytest.mark.parametrize("fixture", ["ieee118", "texas"])
def test_ac_matches_pandapower(fixture, request):
    import pandapower as pp

    case = request.getfixturevalue(fixture)
    net = pandapower_net(case)
    pp.runpp(net, tolerance_mva=1e-9, trafo_model="pi", numba=False, calculate_voltage_angles=True)
    r = ac_power_flow(case, topology(case), opts=ACOptions(enforce_q_limits=False, tol=1e-10))
    assert np.abs(net.res_bus.vm_pu.values - r.vm).max() < 1e-8
    assert np.abs(net.res_bus.va_degree.values - r.va).max() < 1e-6


def test_texas_reproduces_powerworld_solution(texas):
    """The case file stores PowerWorld's solved state; Newton with reactive limits must land on it."""
    r = ac_power_flow(texas, topology(texas))
    assert r.converged
    assert np.abs(r.vm - texas.bus[:, 7]).max() < 5e-4
    assert np.abs(r.va - texas.bus[:, 8]).max() < 0.05
    assert np.abs(r.sf.real - texas.branch[:, 13]).max() < 0.5  # MW, PowerWorld's PF column
    assert abs(r.pg[0] - texas.gen[0, 1]) < 0.5  # slack generation


def test_flat_and_warm_start_agree(texas):
    topo = topology(texas)
    a = ac_power_flow(texas, topo)
    b = ac_power_flow(texas, topo, opts=ACOptions(flat_start=True))
    c = ac_power_flow(texas, topo, V0=a.V, q_start=(a.q_limited, a.qg[a.q_limited]))
    assert b.converged and c.converged
    assert np.abs(a.vm - b.vm).max() < 1e-8
    assert np.abs(a.vm - c.vm).max() < 1e-8


def test_fast_decoupled_matches_newton(ieee300):
    topo = topology(ieee300)
    nr = ac_power_flow(ieee300, topo, opts=ACOptions(method="nr"))
    fd = ac_power_flow(ieee300, topo, opts=ACOptions(method="fdxb"))
    assert fd.converged
    assert np.abs(nr.vm - fd.vm).max() < 1e-6


def test_a_solve_that_diverges_says_so_not_that_it_ran_out_of_iterations(ieee118):
    """A diverging solve stops early, when its mismatch blows up: it reported "did not converge in 30 iterations"
    beside `iterations: 7`. It says it diverged, after how many iterations, now; one that used every iteration still
    says so."""
    from chatlmp.model.case import PD, QD

    topo = topology(ieee118)
    blown = ac_power_flow(ieee118, topo, pd=ieee118.bus[:, PD] * 3, qd=ieee118.bus[:, QD] * 3,
                          opts=ACOptions(method="fdxb"))
    assert not blown.converged and blown.iterations < 30, (blown.iterations, blown.message)
    assert blown.message.startswith(f"diverged after {blown.iterations} iterations: the mismatch grew"), blown.message
    stuck = ac_power_flow(ieee118, topo, pd=ieee118.bus[:, PD] * 3, qd=ieee118.bus[:, QD] * 3, opts=ACOptions())
    assert not stuck.converged and stuck.message == "did not converge in 30 iterations", stuck.message


def test_dc_matches_pandapower(texas):
    import pandapower as pp

    net = pandapower_net(texas)
    pp.rundcpp(net)
    r = dc_power_flow(texas, topology(texas))
    # pandapower orders lines first, then transformers and impedances (Texas2k's transformers come out as impedances):
    # map each element back to its case row by its end buses (parallel circuits in file order), with its sign
    rows: dict = {}
    for k, (f, t) in enumerate(texas.branch[:, :2].astype(int)):
        rows.setdefault((f, t), []).append(k)
    ends = [(net.line, "from_bus", "to_bus", net.res_line.p_from_mw), (net.trafo, "hv_bus", "lv_bus", net.res_trafo.p_hv_mw),
            (net.impedance, "from_bus", "to_bus", net.res_impedance.p_from_mw)]
    pp_flow = np.full(texas.nl, np.nan)
    for tab, a, b, p in ends:
        for f, t, v in zip(tab[a].astype(int), tab[b].astype(int), p.values):
            if rows.get((f, t)):
                pp_flow[rows[(f, t)].pop(0)] = v
            else:
                pp_flow[rows[(t, f)].pop(0)] = -v
    assert not np.isnan(pp_flow).any() and not any(rows.values())  # every row matched exactly once
    assert np.abs(pp_flow - r.pf).max() < 1e-6  # signed, branch by branch
    assert abs(r.pg.sum() - texas.bus[:, 2].sum()) < 1e-6


def test_islanding_outage_leaves_dead_island(texas):
    """Opening a generator step-up isolates the generator bus; the slack picks up its output."""
    kv = texas.bus[:, 9]
    k = int(np.flatnonzero((kv[texas.f] == 13.8) | (kv[texas.t] == 13.8))[5])
    on = texas.branch[:, 10] > 0
    on[k] = False
    topo = topology(texas, on)
    assert (~topo.live).sum() == 1
    r = dc_power_flow(texas, topo)
    load = texas.bus[topo.live, 2].sum()
    assert abs(r.pg[topo.live[texas.gen_bus] & topo.gen_on].sum() - load) < 1e-6
    ac = ac_power_flow(texas, topo)
    assert ac.converged


def test_ordered_jacobian_matches_reference_newton(texas):
    """The interleaved, pre-ordered Jacobian is the same matrix as MATPOWER's block form, and Newton
    with it lands on the same solution after an outage (warm start, reactive limits on)."""
    from chatlmp.engine.acpf import _jacobian, _Pattern, bus_order, newton
    from chatlmp.engine.network import bus_injections, bus_types

    topo = topology(texas)
    base = ac_power_flow(texas, topo)
    Y, _, _ = make_ybus(texas, topo)
    ref, pv, pq = bus_types(texas, topo)
    pvpq = np.r_[pv, pq]
    pat = _Pattern(Y, bus_order(("test", texas.nb, texas.nl), Y))
    ia, im, n = pat.index(pvpq, pq)
    J = pat.jacobian(base.V, Y @ base.V, ia, im, n)
    perm = np.r_[ia[pvpq], im[pq]]
    J_ref = _jacobian(Y, base.V, pvpq, pq)
    assert abs(J[perm][:, perm] - J_ref).max() < 1e-9
    # Newton from a perturbed start, both ways
    on = topo.branch_on.copy()
    on[int(np.flatnonzero(texas.branch_kv() >= 345)[3])] = False
    t2 = topology(texas, on, topo.gen_on)
    Y2, _, _ = make_ybus(texas, t2)
    r2, pv2, pq2 = bus_types(texas, t2)
    S = bus_injections(texas, t2, texas.gen[:, 1], None, base.qg, None)
    V_a, ok_a, _, _ = newton(Y2, S, base.V, r2, pv2, pq2, 1e-10, 30, _Pattern(Y2, bus_order(("test", texas.nb, texas.nl), Y2)))
    V_b, ok_b, _, _ = newton(Y2, S, base.V, r2, pv2, pq2, 1e-10, 30)
    assert ok_a and ok_b
    assert np.abs(V_a - V_b).max() < 1e-9
