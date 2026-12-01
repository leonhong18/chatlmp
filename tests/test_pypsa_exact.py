"""The migration's exactness suite (docs/pypsa.md): PyPSA's solvers against the kernels on the same Network.

Each session holds the case's `pypsa.Network`; `engine="pypsa"` solves it with `lpf`, `pf` (inside the PV→PQ outer
loop) or `optimize` (soft branch limits), `engine="kernel"` runs the NumPy/SciPy/HiGHS engine on the Network's array
view. Every built-in case and one uploaded PSS/E RAW (MATPOWER's public `t_psse_case3.raw`: off-nominal taps, phase
shifters, 3-winding transformers, shunts and a dead island), at these tolerances:

| solve | compared | tolerance |
|---|---|---|
| `dc` ↔ `lpf` | branch MW, bus angles | 1e-6 MW, 1e-6° |
| `ac` ↔ `pf`, reactive limits off and on | |V|, θ; the units held at a limit | 1e-8 pu and 1e-8 rad; identical |
| `opf` ↔ `optimize` | LMPs at buses with load or generation, dispatch per bus, objective, binding and violated sets | 1e-6 $/MWh, 1e-3 MW, 1e-9 relative; identical |

Dispatch is compared per bus, not per unit: units at one bus with the same marginal cost there are a degenerate tie,
and the two solvers may split it differently at the same objective. A plug-in's cases run the same checks in its own
suite, through `check_dc`, `check_ac` and `check_opf`.
"""
import json
import shutil
from types import SimpleNamespace

import numpy as np
import pytest

from chatlmp.cases import adopt, forget, get_provider, load_case
from chatlmp.config import CASES_DIR
from chatlmp.engine.network import topology
from chatlmp.engine.opf import solve_dc_opf
from chatlmp.model.case import BR_B, BR_STATUS, BR_X, GEN_STATUS, GS, PD, PMAX, QD, RATE_A, SHIFT, TAP, VA
from chatlmp.session import Session

pytest.importorskip("pypsa")
RAW = CASES_DIR / "psse-tests" / "matpower" / "t_psse_case3.raw"
RAW_ID = "upload-pypsaexact"
RATED_ID = "ieee118-rated"
SHIFT_ID = "ieee118-shifted"
TINY_ID = "tiny-pypsaexact"
GRID = ("ieee118", "ieee300", "texas2k", RAW_ID, TINY_ID, SHIFT_ID)
_SESSIONS: dict = {}


def _register(case_id: str, case) -> None:
    adopt(SimpleNamespace(id=case_id, title=case.name, description="exactness suite",
                          available=lambda: (True, ""), load=lambda: case), case)


@pytest.fixture(scope="module", autouse=True)
def extra_cases(tmp_path_factory):
    """The uploaded RAW (through the upload importer, in a temp dir) and IEEE 118 rated at 2.5× its unconstrained
    OPF flows (the SCOPF suite's `rated118`), registered in this process only."""
    from test_pypsa_model import tiny

    t = tiny()
    t.id = TINY_ID
    _register(TINY_ID, t)  # in git: a meshed loop through a 3° shifter on a tapped transformer, a shunt with G, …
    made = [TINY_ID]
    if RAW.is_file():
        from chatlmp.importers.build import build_case

        work = tmp_path_factory.mktemp("raw")
        shutil.copy(RAW, work / RAW.name)
        case, _ = build_case(RAW_ID, "t_psse_case3", [work / RAW.name], work / "work")
        _register(RAW_ID, case)
        made.append(RAW_ID)
    if get_provider("ieee118").available()[0]:
        c = load_case("ieee118").copy()
        c.id = RATED_ID
        c.branch[:, RATE_A] = 9999.0
        f0 = solve_dc_opf(c, topology(c)).pf
        c.branch[:, RATE_A] = np.round(np.maximum(np.abs(f0) * 2.5, 100.0), 0)
        _register(RATED_ID, c)
        made.append(RATED_ID)
        # no built-in case has a phase shifter: three on meshed branches, an off-nominal tap and a shunt conductance
        sh = c.copy()
        sh.id = SHIFT_ID
        sh.branch[[40, 96, 31], SHIFT] = (5.0, -3.0, 10.0)
        sh.branch[133, TAP] = 1.05
        sh.bus[11, GS] = 12.0
        _register(SHIFT_ID, sh)
        made.append(SHIFT_ID)
    yield
    for cid in made:
        forget(cid)
    _SESSIONS.clear()


def session(cid: str, *edits) -> Session:
    key = (cid, json.dumps(edits, sort_keys=True))
    if key not in _SESSIONS:
        try:
            ok = get_provider(cid).available()[0]
        except KeyError:
            ok = False
        if not ok:
            pytest.skip(f"{cid} not available")
        s = Session(cid)
        s.approx.ac_warm_start = False  # both engines start from the case voltages
        for e in edits:
            s.apply(e)
        _SESSIONS[key] = s
    return _SESSIONS[key]


def both(s: Session, mode: str, **kw):
    if mode == "opf":
        return s.opf(engine="kernel"), s.opf(engine="pypsa")
    k = s.solve(mode, engine="kernel", **kw)[mode]
    p = s.solve(mode, engine="pypsa", **kw)[mode]
    assert k.engine == "kernel" and p.engine == "pypsa"
    return k, p


def check_dc(cid: str) -> None:
    s = session(cid)
    k, p = both(s, "dc")
    live = s.topo.live
    assert np.max(np.abs(k.pf - p.pf)) <= 1e-6
    assert np.rad2deg(np.max(np.abs(k.theta[live] - p.theta[live]))) <= 1e-6
    assert np.max(np.abs(k.pg - p.pg)) <= 1e-6


@pytest.mark.parametrize("cid", GRID)
def test_dc(cid):
    check_dc(cid)


def check_ac(cid: str, limits: bool):
    """The AC row on one case; the PyPSA result, for a case's own checks."""
    s = session(cid)
    k, p = both(s, "ac", enforce_q_limits=limits)
    assert k.converged and p.converged
    live = s.topo.live
    assert np.max(np.abs(k.vm[live] - p.vm[live])) <= 1e-8
    assert np.deg2rad(np.max(np.abs(k.va[live] - p.va[live]))) <= 1e-8
    assert k.q_limited == p.q_limited
    return p


@pytest.mark.parametrize("limits", [False, True], ids=["limits-off", "limits-on"])
@pytest.mark.parametrize("cid", GRID)
def test_ac(cid, limits):
    p = check_ac(cid, limits)
    if limits and cid == "texas2k":
        assert len(p.q_limited) > 0  # the outer loop really switched units


def _gen_or_load(s: Session) -> np.ndarray:
    m = np.zeros(s.case.nb, bool)
    m[s.topo.gen_bus[s.topo.gen_on]] = True
    return s.topo.live & (m | (s.pd != 0))


def check_opf(cid: str, edits: tuple = ()):
    """The OPF row on one case, with these edits; the PyPSA result, for a case's own checks."""
    s = session(cid, *edits)
    k, p = both(s, "opf")
    m = _gen_or_load(s)
    assert np.max(np.abs(k.lmp[m] - p.lmp[m])) <= 1e-6
    # per bus: units at one bus at the same marginal cost are a tie the solvers may split differently
    gb = s.topo.gen_bus
    assert np.max(np.abs(np.bincount(gb, k.pg - p.pg, minlength=s.case.nb))) <= 1e-3
    assert abs(k.objective - p.objective) <= 1e-9 * max(1.0, abs(k.objective))
    assert np.array_equal(k.mu > 0, p.mu > 0)
    # the shadow prices, signed, not only the set; to the two LPs' precision (1e-8 of a price of hundreds of $/MWh)
    assert np.all(np.abs(k.mu * k.mu_dir - p.mu * p.mu_dir) <= 1e-6 + 1e-8 * np.abs(k.mu))
    assert np.array_equal(k.violation > 1e-6, p.violation > 1e-6)  # any slack PyPSA's hard s_nom needs, the same
    return p


@pytest.mark.parametrize("cid,edits", [
    (RATED_ID, ()), ("ieee300", ()), ("texas2k", ()),
    ("texas2k", ({"op": "renewables", "fraction": 0.8},)), (RAW_ID, ()),
    (TINY_ID, ()), (SHIFT_ID, ()), ("ieee118", ()),
], ids=["ieee118-rated", "ieee300", "texas2k", "texas2k-windy-80", "raw-upload", "tiny", "ieee118-shifted",
        "ieee118-unrated"])
def test_opf(cid, edits):
    p = check_opf(cid, edits)
    if edits:
        assert (p.mu > 0).any()  # congestion: the soft limits really bind


def _isolating_branches(case) -> list[int]:
    """The branches of a loaded bus without generation and with two branches: opening both leaves a dead island."""
    topo = topology(case)
    has_gen = np.zeros(case.nb, bool)
    has_gen[topo.gen_bus] = True
    for b in range(case.nb):
        ks = np.flatnonzero((topo.f == b) | (topo.t == b))
        if len(ks) == 2 and not has_gen[b] and case.bus[b, PD] > 0:
            return [int(k) for k in ks]
    raise AssertionError("no loaded bus with two branches")


def test_edited_state_with_a_dead_island():
    """Outages, a trip, a redispatch and load scaling: the working state reaches the PyPSA solve copy, and the dead
    island is dropped from it (a bus has no `active` in PyPSA 1.2) while the kernels exclude it."""
    base = session("texas2k")
    k1, k2 = _isolating_branches(base.case)
    on = np.flatnonzero(base.case.gen[:, GEN_STATUS] > 0)
    s = session("texas2k", {"op": "branch_status", "branch": k1, "on": False},
                {"op": "branch_status", "branch": k2, "on": False},
                {"op": "gen_status", "gen": int(on[3]), "on": False},
                {"op": "load_scale", "area": int(base.case.bus[0, 6]), "factor": 1.04},
                {"op": "gen_p", "gen": int(on[5]), "mw": 10.0})
    assert (~s.topo.live).sum() >= 1
    for mode, kw in (("dc", {}), ("ac", {"enforce_q_limits": True})):
        k, p = both(s, mode, **kw)
        live = s.topo.live
        if mode == "dc":
            assert np.max(np.abs(k.pf - p.pf)) <= 1e-6
        else:
            assert np.max(np.abs(k.vm[live] - p.vm[live])) <= 1e-8 and k.q_limited == p.q_limited
            assert (p.vm[~live] == 0).all()
            # every branch and unit, the dead island's included: nothing flows there, off units give no Q
            idle = ~(live[s.case.f] & live[s.case.t])
            assert idle.any() and (k.sf[idle] == 0).all() and (p.sf[idle] == 0).all()
            assert np.max(np.abs(k.sf - p.sf)) <= 1e-5 and np.max(np.abs(k.st - p.st)) <= 1e-5
            off = ~(s.topo.gen_on & live[s.case.gen_bus])
            assert off.any() and (k.qg[off] == 0).all() and np.max(np.abs(k.qg - p.qg)) <= 1e-5
    k, p = both(s, "opf")
    m = _gen_or_load(s)
    assert np.max(np.abs(k.lmp[m] - p.lmp[m])) <= 1e-6 and np.isnan(p.lmp[~s.topo.live]).all()


def test_outage_that_splits_two_live_islands():
    """One outage leaves two islands that both have generation and load: each gets its own reference in the
    kernels and its own sub-network and `Slack` unit in PyPSA, and the engines still agree."""
    c = session("ieee300").case
    split = next(k for k in range(c.nl)
                 if len((t := topology(c, np.arange(c.nl) != k)).refs) > 1 and t.live.all())
    s = session("ieee300", {"op": "branch_status", "branch": int(split), "on": False})
    assert len(s.topo.refs) == 2 and s.topo.live.all()
    k, p = both(s, "dc")
    assert np.max(np.abs(k.pf - p.pf)) <= 1e-6 and np.rad2deg(np.max(np.abs(k.theta - p.theta))) <= 1e-6
    for limits in (False, True):
        k, p = both(s, "ac", enforce_q_limits=limits)
        assert np.max(np.abs(k.vm - p.vm)) <= 1e-8 and k.q_limited == p.q_limited
    k, p = both(s, "opf")
    assert np.nanmax(np.abs(k.lmp - p.lmp)) <= 1e-6 and np.max(np.abs(k.pg - p.pg)) <= 1e-3


def test_kernel_and_pypsa_write_the_same_frames():
    """Results land where PyPSA users expect them, whichever engine solved."""
    from chatlmp.pypsa_model.solve import results_to_frames

    s = session("ieee300")
    eng = s.pypsa_engine()
    for mode in ("dc", "ac", "opf"):
        k, p = both(s, mode)
        a, b = results_to_frames(eng, mode, k), results_to_frames(eng, mode, p)
        cols = {"dc": ("p0",), "ac": ("p0", "q0", "p1", "q1"), "opf": ("p0", "mu_upper", "mu_lower")}[mode]
        for comp in ("Line", "Transformer"):
            for c in cols:
                d = a.c[comp].dynamic[c].to_numpy() - b.c[comp].dynamic[c].to_numpy()
                assert np.max(np.abs(d)) <= 1e-6, (mode, comp, c)
        assert np.max(np.abs(a.buses_t.v_ang.to_numpy() - b.buses_t.v_ang.to_numpy())) <= 1e-8
        if mode == "opf":
            assert np.nanmax(np.abs(a.buses_t.marginal_price.to_numpy() - b.buses_t.marginal_price.to_numpy())) <= 1e-6
    # the PyPSA engine's own solve copy carries its result in the same frames
    p = s.solve("ac", engine="pypsa")["ac"]
    own = s.last_network.lines_t.p0.loc["now", eng.br_names["Line"]].to_numpy()
    assert np.max(np.abs(own - p.sf.real[eng.br_rows["Line"]])) <= 1e-9


def test_opf_flows_carry_the_phase_shifts():
    """PyPSA 1.2's LOPF writes no phase shift and leaves shunt conductance out of the nodal balance; the solve copy
    adds both (pypsa_model/solve.py). At its optimum the flows equal a DC power flow of that dispatch."""
    from chatlmp.engine.dcpf import DCSolver

    s = session(SHIFT_ID)
    assert (s.case.branch[:, SHIFT] != 0).sum() == 3 and s.case.bus[11, GS] == 12.0
    p = s.opf(engine="pypsa")
    dc = DCSolver(s.case, s.topo).solve(p.pg, s.pd).pf
    assert np.max(np.abs(p.pf - dc)) <= 1e-6


def test_unrated_branches_are_unmonitored():
    """IEEE 118 has no ratings: neither engine limits a branch (PyPSA's `s_nom = 0` would be zero capacity; the
    builder makes it extendable), so nothing binds and every price is λ."""
    s = session("ieee118")
    assert (s.case.branch[:, RATE_A] <= 0).all()
    for r in both(s, "opf"):
        m = _gen_or_load(s)
        assert not (r.mu > 0).any() and not (r.violation > 1e-9).any()
        assert np.ptp(r.lmp[m]) <= 1e-9


def test_pypsa_branch_duals_map_to_the_kernels():
    """PyPSA writes a branch's duals as `mu_upper` ≤ 0 ≤ `mu_lower` (its docs say both are non-negative), and only
    when asked for every dual; the kernel's signed shadow price is μ·dir = −(mu_upper + mu_lower), on the solve copy
    PyPSA itself solved."""
    s = session("texas2k", {"op": "renewables", "fraction": 0.8})
    k, p = both(s, "opf")
    eng = s.pypsa_engine()
    n = eng.n_opf  # the optimisation copy PyPSA solved, its duals in the frames
    assert (k.mu > 0).sum() >= 3
    bound = 0
    for comp in ("Line", "Transformer"):
        rows = eng.br_rows[comp]
        # only limited branches have a row; the others' duals are 0
        up, lo = (n.c[comp].dynamic[a].reindex(columns=eng.br_names[comp], fill_value=0.0).loc["now"].to_numpy(float)
                  for a in ("mu_upper", "mu_lower"))
        bound += int(np.count_nonzero(up + lo))
        assert (up <= 1e-9).all() and (lo >= -1e-9).all()
        assert np.max(np.abs(-(up + lo) - k.mu[rows] * k.mu_dir[rows])) <= 1e-6, comp
    assert bound == (k.mu > 0).sum()


def test_each_live_island_has_its_largest_unit_as_slack():
    """An outage that leaves a second live island: its reference, in the kernels and as PyPSA's `Slack` unit, is the
    bus of its largest in-service unit (the case slack stays the main island's)."""
    c = session("ieee300").case
    split = next(k for k in range(c.nl)
                 if len((t := topology(c, np.arange(c.nl) != k)).refs) > 1 and t.live.all())
    s = session("ieee300", {"op": "branch_status", "branch": int(split), "on": False})
    topo = s.topo
    other = int(topo.refs[1])
    isl = topo.island == topo.island[other]
    units = np.flatnonzero(topo.gen_on & isl[topo.gen_bus])
    assert other == int(topo.gen_bus[units[np.argmax(s.case.gen[units, PMAX])]]) and topo.refs[0] == s.case.ref_bus
    eng = s.pypsa_engine()
    slack = eng.n.generators.index[eng.n.generators["control"] == "Slack"]
    assert sorted(eng.n.generators.loc[slack, "bus"]) == sorted(eng.view.bus_names[topo.refs])


def test_a_generation_only_island_is_dead():
    """Opening a unit's only branch leaves it with no load: dead in both engines (PyPSA would have no load to place),
    which both solve without it."""
    base = session("ieee118")
    c, topo = base.case, base.topo
    deg = np.bincount(np.r_[c.f[topo.branch_on], c.t[topo.branch_on]], minlength=c.nb)
    bus = next(int(b) for b in topo.gen_bus[topo.gen_on] if deg[b] == 1 and c.bus[b, PD] == 0 and c.bus[b, QD] == 0)
    k = int(np.flatnonzero(topo.branch_on & ((c.f == bus) | (c.t == bus)))[0])
    s = session("ieee118", {"op": "branch_status", "branch": k, "on": False})
    assert not s.topo.live[bus] and s.topo.live.sum() == c.nb - 1
    kd, pd_ = both(s, "dc")
    assert np.max(np.abs(kd.pf - pd_.pf)) <= 1e-6
    ka, pa = both(s, "ac")
    assert ka.vm[bus] == 0 and pa.vm[bus] == 0 and np.max(np.abs(ka.vm - pa.vm)) <= 1e-8


def test_angles_keep_the_case_reference():
    """IEEE 118's slack sits at 30°: the engines report angles in degrees (AC) and radians (DC) with the reference
    at the case's own angle, not at 0."""
    s = session("ieee118")
    ref = s.case.ref_bus
    assert s.case.bus[ref, VA] == 30.0
    for r in both(s, "ac"):
        assert r.va[ref] == pytest.approx(30.0, abs=1e-9)
    for r in both(s, "dc"):
        assert r.theta[ref] == pytest.approx(np.deg2rad(30.0), abs=1e-12)


@pytest.mark.cases("ieee118")
def test_transformers_are_built_as_pi_models():
    """PyPSA's transformer default is the T model, which re-forms a branch with shunt admittance as two half
    impedances around it. With charging on IEEE 118's eleven transformers the pi model the builder sets matches the
    kernel to 1e-8 pu, and the T model would not."""
    c = load_case("ieee118").copy()
    c.id = "ieee118-charged"
    tx = np.flatnonzero(c.branch[:, TAP] != 0)
    c.branch[tx, BR_B] = 0.08
    _register(c.id, c)
    try:
        s = session(c.id)
        k, p = both(s, "ac")
        assert np.max(np.abs(k.vm - p.vm)) <= 1e-8
        eng = s.pypsa_engine()
        assert (eng.n.transformers["model"] == "pi").all()
        pi, t = eng.n.copy(), eng.n.copy()
        t.transformers["model"] = "t"
        for n in (pi, t):
            n.pf()
        gap = np.max(np.abs(pi.buses_t.v_mag_pu.to_numpy() - t.buses_t.v_mag_pu.to_numpy()))
        assert gap > 1e-6
    finally:
        forget(c.id)


def test_an_unrated_transformer_keeps_its_impedance():
    """PyPSA puts a transformer's impedance per unit of its `s_nom`; an unrated one built on its rating would get
    x = 0 and an infinite susceptance. IEEE 118's transformers are unrated: built on the system base, their per-unit
    reactance on 1 MVA is the case's divided by it."""
    s = session("ieee118")
    n = s.pypsa_engine().n.copy()
    n.calculate_dependent_values()
    tx = np.flatnonzero(s.case.branch[:, TAP] != 0)
    names = [s.pypsa_engine().view.branch_names[k] for k in tx]
    x_pu = n.transformers.loc[names, "x_pu"].to_numpy(float)
    assert np.isfinite(x_pu).all() and (x_pu > 0).all()
    assert np.allclose(x_pu * s.case.base_mva, s.case.branch[tx, BR_X], rtol=1e-12)


def test_two_units_at_one_bus_share_its_reactive_power_by_range():
    """No built-in case has two units on one bus. IEEE 118's unit at bus 12 split in two, with Q ranges of 1 : 3:
    both regulate the bus, each at the same fraction of its range (MATPOWER's pfsoln split), on both engines; the
    bus's total is the single unit's."""
    from chatlmp.model.case import PG, QMAX, QMIN

    base = session("ieee118")
    c = load_case("ieee118").copy()
    c.id = "ieee118-pair"
    g = int(np.flatnonzero(c.gen_bus == 11)[0])
    assert g not in base.solve("ac", engine="kernel", enforce_q_limits=True)["ac"].q_limited
    row = c.gen[g].copy()
    q0, q1 = row[QMIN], row[QMAX]
    c.gen[g, [PG, QMIN, QMAX]] = (row[PG] / 2, q0 / 4, q1 / 4)
    row[[PG, QMIN, QMAX]] = (row[PG] / 2, 3 * q0 / 4, 3 * q1 / 4)
    c.gen = np.vstack([c.gen, row])
    c.gencost = np.vstack([c.gencost, c.gencost[g]])
    c.gen_fuel = [*c.gen_fuel, c.gen_fuel[g]]
    c.meta = dict(c.meta)
    c.meta["cost_models"] = {k: None if v is None else np.vstack([v, v[g]])
                             for k, v in (c.meta.get("cost_models") or {}).items()}
    _register(c.id, c)
    try:
        s = session(c.id)
        pair = [g, c.ng - 1]
        whole = base.solve("ac", engine="kernel", enforce_q_limits=True)["ac"].qg[g]
        for r in both(s, "ac", enforce_q_limits=True):
            assert not set(pair) & set(r.q_limited)
            frac = (r.qg[pair] - c.gen[pair, QMIN]) / (c.gen[pair, QMAX] - c.gen[pair, QMIN])
            assert frac[0] == pytest.approx(frac[1], abs=1e-12)
            assert r.qg[pair].sum() == pytest.approx(whole, abs=1e-6)
    finally:
        forget(c.id)
