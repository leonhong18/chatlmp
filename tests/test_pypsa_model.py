"""The case model as a `pypsa.Network` (pypsa_model/): the builder's unit and naming table, the array view's round
trip on every built-in case, PyPSA's own admittance matrix against the kernel's, netCDF and the sidecar, the
fingerprint, and edit patches on the Network."""
import json

import numpy as np
import pytest

from chatlmp.cases import load_case
from chatlmp.testing.cases import have as _have
from chatlmp.engine.network import make_ybus, topology
from chatlmp.model.case import BR_B, BR_R, BR_X, RATE_A, Case
from chatlmp.pypsa_model import io
from chatlmp.pypsa_model.build import apply_patch, network_from_arrays, network_from_case
from chatlmp.pypsa_model.fingerprint import network_fingerprint
from chatlmp.pypsa_model.view import View

pytest.importorskip("pypsa")
BUILTIN = ("ieee118", "ieee300", "texas2k")


def tiny() -> Case:
    """Four buses: a 138 kV line, a rated 345/138 kV transformer with tap and shift, an unrated one with no tap, a
    shunt, a unit at a PQ bus, a fixed export (PMAX = PMIN < 0) and a polynomial and a piecewise cost."""
    bus = np.array([
        # id type  pd   qd  gs   bs  area vm    va   kv   zone vmax vmin
        [1, 3, 0.0, 0.0, 0.0, 0.0, 1, 1.02, 5.0, 345, 1, 1.1, 0.9],
        [2, 1, 90.0, 30.0, 2.0, 15.0, 1, 1.0, 0.0, 138, 1, 1.1, 0.9],
        [3, 2, 50.0, 10.0, 0.0, 0.0, 2, 1.0, 0.0, 138, 2, 1.1, 0.9],
        [4, 1, 20.0, 5.0, 0.0, 0.0, 2, 1.0, 0.0, 345, 2, 1.1, 0.9],
    ])
    gen = np.zeros((4, 21))
    gen[:, :10] = [
        # bus pg   qg   qmax qmin vg    mbase st pmax  pmin
        [1, 100, 0, 200, -100, 1.02, 100, 1, 300, 50],
        [3, 60, 0, 50, -30, 1.01, 100, 1, 120, 0],
        [2, 5, 3, 0, 0, 1.0, 100, 1, 10, 0],  # at a PQ bus: a fixed P/Q injection
        [4, -9, 0, 0, 0, 1.0, 100, 1, -9, -9],  # a fixed export
    ]
    branch = np.zeros((4, 13))
    branch[:, :13] = [
        # f t  r      x     b     rateA rateB rateC tap   shift st angmin angmax
        [2, 3, 0.01, 0.05, 0.04, 150, 160, 170, 0.0, 0.0, 1, -360, 360],
        [1, 2, 0.002, 0.08, 0.01, 400, 0, 0, 1.025, 3.0, 1, -360, 360],
        [4, 3, 0.003, 0.09, 0.0, 0, 0, 0, 0.0, 0.0, 1, -360, 360],
        [1, 4, 0.001, 0.01, 0.2, 500, 0, 0, 0.0, 0.0, 1, -360, 360],
    ]
    gencost = np.array([[2, 0, 0, 3, 0.01, 20.0, 100.0],
                        [2, 0, 0, 3, 0.02, 30.0, 0.0],
                        [1, 0, 0, 2, 0.0, 0.0, 10.0, 250.0],
                        [2, 0, 0, 3, 0.0, 0.0, 0.0]], dtype=object)
    width = max(len(r) for r in gencost)
    gc = np.zeros((4, width))
    for k, r in enumerate(gencost):
        gc[k, :len(r)] = r
    c = Case(id="tiny", name="Tiny", base_mva=100.0, bus=bus, gen=gen, branch=branch, gencost=gc,
             branch_kind=np.array(["line", "transformer", "transformer", "line"], dtype=object),
             gen_fuel=["gas", "coal", "solar", "dctie"],
             meta={"bus_tier": ["a", None, "b", "c"], "x_prior": np.array([0.05, 0.08, 0.09, 0.01]), "note": "x"})
    c.bus_lon, c.bus_lat = np.array([-97.0, -97.1, -97.2, -97.3]), np.array([30.0, 30.1, 30.2, 30.3])
    c.geo, c.bus_sub = True, np.array([10, 20, 20, 30])
    return c


def test_unit_and_naming_table():
    c = tiny()
    n = network_from_case(c)
    L, T, G = n.lines, n.transformers, n.generators
    assert list(n.buses.index) == ["1", "2", "3", "4"]
    assert list(L.index) == ["2-3-1", "1-4-1"] and list(T.index) == ["1-2-1", "4-3-1"]
    assert list(G.index) == ["1-1", "3-1", "2-1", "4-1"]
    assert list(n.loads.index) == ["L2", "L3", "L4"] and list(n.shunt_impedances.index) == ["S2"]
    # lines: ohm and siemens at bus0's nominal voltage
    zb = 138.0 ** 2 / 100.0
    assert L.at["2-3-1", "x"] == pytest.approx(0.05 * zb) and L.at["2-3-1", "r"] == pytest.approx(0.01 * zb)
    assert L.at["2-3-1", "b"] == pytest.approx(0.04 / zb) and L.at["2-3-1", "s_nom"] == 150
    assert n.buses.at["4", "v_nom"] == 345 and L.at["1-4-1", "x"] == pytest.approx(0.01 * 345.0 ** 2 / 100)
    # transformers: per unit on s_nom (an unrated one on the system base), from-side tap, shift in degrees
    assert T.at["1-2-1", "x"] == pytest.approx(0.08 * 400 / 100) and T.at["1-2-1", "b"] == pytest.approx(0.01 * 100 / 400)
    assert T.at["1-2-1", "tap_ratio"] == 1.025 and T.at["1-2-1", "phase_shift"] == 3.0 and T.at["1-2-1", "tap_side"] == 0
    assert (T["model"] == "pi").all()
    assert T.at["4-3-1", "s_nom"] == 100 and bool(T.at["4-3-1", "s_nom_extendable"]) and T.at["4-3-1", "tap_ratio"] == 1.0
    assert not L["s_nom_extendable"].any()
    # shunts in siemens at v_nom; loads per bus
    assert n.shunt_impedances.at["S2", "g"] == pytest.approx(2.0 / 138 ** 2)
    assert n.shunt_impedances.at["S2", "b"] == pytest.approx(15.0 / 138 ** 2)
    assert n.loads.at["L2", "p_set"] == 90 and n.loads.at["L2", "q_set"] == 30
    # units: controls from bus types, p_nom = |PMAX|, signed per-unit bounds, costs
    assert list(G["control"]) == ["Slack", "PV", "PQ", "PQ"]
    assert G.at["1-1", "p_nom"] == 300 and G.at["1-1", "p_min_pu"] == pytest.approx(50 / 300)
    assert G.at["4-1", "p_nom"] == 9 and G.at["4-1", "p_max_pu"] == -1 and G.at["4-1", "p_min_pu"] == -1
    assert G.at["1-1", "marginal_cost"] == 20 and G.at["1-1", "gs_c2"] == 0.01 and G.at["1-1", "gs_c0"] == 100
    assert json.loads(G.at["2-1", "gs_gencost"])[:4] == [1, 0, 0, 2] and G.at["1-1", "gs_gencost"] == ""
    assert G.at["2-1", "q_set"] == 3 and G.at["1-1", "gs_qmax"] == 200
    assert n.buses.at["1", "v_mag_pu_set"] == 1.02 and n.buses.at["3", "v_mag_pu_set"] == 1.01
    assert list(G["carrier"]) == ["gas", "coal", "solar", "dctie"]
    assert n.buses.at["2", "x"] == -97.1 and n.buses.at["2", "y"] == 30.1
    # per-element metadata as columns, the rest in n.meta["gs"]
    assert list(n.buses["gs_tier"]) == ["a", "", "b", "c"]
    assert n.meta["gs"]["meta"]["note"] == "x" and "x_prior" not in n.meta["gs"]["meta"]


def _same_case(a: Case, b: Case):
    for x, y in ((a.bus, b.bus), (a.branch, b.branch), (a.gen, b.gen), (a.gencost, b.gencost)):
        assert x.shape == y.shape
        assert np.allclose(x, y, rtol=4e-16, atol=0), np.max(np.abs(x - y))
    assert a.bus_names == b.bus_names and list(a.branch_kind) == list(b.branch_kind)
    assert a.branch_ckt == b.branch_ckt and a.gen_fuel == b.gen_fuel and a.geo == b.geo
    assert np.array_equal(a.bus_sub, b.bus_sub) and np.array_equal(a.bus_lon, b.bus_lon)
    assert a.area_names == b.area_names and a.zone_names == b.zone_names and a.sub_names == b.sub_names
    assert set(a.meta) == set(b.meta)
    for k, v in a.meta.items():
        w = b.meta[k]
        if k == "cost_models":
            assert set(v) == set(w) and all(np.array_equal(v[m], w[m]) for m in v)
        elif isinstance(v, np.ndarray):
            assert v.dtype == w.dtype and np.array_equal(v, w), k
        else:
            assert v == w, k


def test_view_round_trip_tiny():
    c = tiny()
    v = View(network_from_case(c))
    _same_case(c, v.case)
    assert v.case.meta["bus_tier"] == ["a", None, "b", "c"]


@pytest.mark.parametrize("cid", BUILTIN)
def test_view_round_trip_builtin(cid):
    """The view gives back the case the builder took, to the unit conversions' last bit (relative 4e-16)."""
    if not _have(cid):
        pytest.skip(f"{cid} not available")
    c = load_case(cid)
    _same_case(c, View(network_from_case(c)).case)


@pytest.mark.parametrize("cid", ("ieee300", "texas2k"))
def test_pypsa_admittance_equals_kernel(cid):
    """PyPSA's own Ybus (on its 1 MVA base) is the kernel's MATPOWER Ybus times base_mva: taps, shifts, charging and
    shunts are converted exactly."""
    if not _have(cid):
        pytest.skip(f"{cid} not available")
    c = load_case(cid)
    n = network_from_case(c)
    n.determine_network_topology()
    n.calculate_dependent_values()
    (sub,) = n.sub_networks.obj
    sub.find_bus_controls()
    sub.calculate_Y(skip_pre=True)
    v = View(n)
    order = [list(v.bus_names).index(b) for b in sub.buses_o]
    Y, _, _ = make_ybus(v.case, topology(v.case))
    ours = Y[order][:, order].toarray() * c.base_mva
    theirs = sub.Y.toarray()
    assert np.max(np.abs(ours - theirs)) <= 1e-9 * np.max(np.abs(ours))


def test_network_from_arrays_names_the_case():
    c = tiny()
    n = network_from_arrays(c.bus, c.gen, c.branch, c.gencost, {"note": "y"}, id="arr", name="Arrays")
    assert n.meta["gs"]["case"]["id"] == "arr" and n.name == "Arrays" and len(n.buses) == 4


def test_duplicate_branch_names_get_a_suffix():
    c = tiny()
    c.branch = np.vstack([c.branch, c.branch[0]])
    c.branch_kind = np.append(c.branch_kind, "line")
    c.branch_ckt = c.branch_ckt + ["1"]
    n = network_from_case(c)
    assert "2-3-1" in n.lines.index and "2-3-1/2" in n.lines.index
    assert View(n).case.nl == 5


def netcdf_round_trip(n, path) -> dict:
    """Save a Network and load it back: the same fingerprint and the same case. Returns what `io.save` reported (what
    went to the sidecar), for a case's own checks."""
    out = io.save(n, path)
    back = io.load(path)
    assert network_fingerprint(back) == network_fingerprint(n)
    _same_case(View(n).case, View(back).case)
    return out


def test_netcdf_and_sidecar_round_trip(tmp_path):
    netcdf_round_trip(network_from_case(tiny()), tmp_path / "tiny.nc")


def test_sidecar_must_belong(tmp_path):
    n = network_from_case(tiny())
    n.meta["gs"]["meta"]["big"] = list(range(30000))
    out = io.save(n, tmp_path / "a.nc")
    assert out["moved"] == ["big"]
    io.sidecar_path(tmp_path / "a.nc").write_bytes(b"not it")
    with pytest.raises(ValueError, match="does not belong"):
        io.load(tmp_path / "a.nc")


def test_fingerprint_follows_inputs_not_results():
    n = network_from_case(tiny())
    fp = network_fingerprint(n)
    assert network_fingerprint(n.copy()) == fp
    m = n.copy()
    m.lpf()  # results and PyPSA's derived columns do not change it
    assert network_fingerprint(m) == fp
    m.lines.at["2-3-1", "s_nom"] = 151
    assert network_fingerprint(m) != fp


def test_patch_on_the_network():
    """Edits to ratings and impedances land on the frames with the builder's conversions: a re-rated transformer
    keeps its physical impedance; the view matches the kernel's patched case."""
    from chatlmp.session import patched_case

    c = tiny()
    n = network_from_case(c)
    v = View(n)
    patch = {f"branch:1:{RATE_A}": 600.0, f"branch:2:{RATE_A}": 250.0, f"branch:0:{BR_X}": 0.06,
             f"branch:1:{BR_X}": 0.07, f"branch:3:{RATE_A}": 0.0}
    m = apply_patch(n, v, patch)
    assert m.transformers.at["1-2-1", "s_nom"] == 600 and m.transformers.at["1-2-1", "x"] == pytest.approx(0.07 * 6)
    assert m.transformers.at["4-3-1", "x"] == pytest.approx(0.09 * 2.5) and not m.transformers.at["4-3-1", "s_nom_extendable"]
    assert bool(m.lines.at["1-4-1", "s_nom_extendable"]) and n.transformers.at["1-2-1", "s_nom"] == 400
    want = patched_case(c, patch)
    got = View(m).case
    assert np.allclose(got.branch, want.branch, rtol=4e-16, atol=0)
    assert got.branch[3, RATE_A] == 0 and got.branch[0, BR_X] == pytest.approx(0.06)
    assert np.allclose(got.branch[:, [BR_R, BR_B]], c.branch[:, [BR_R, BR_B]], rtol=4e-16)


def test_proj_fork_guard_is_registered():
    """The model loader registers PROJ's own `proj_cleanup` as a pthread_atfork prepare handler once a Network is
    built (the fix for children that crashed after their parent built a Network: docs/pypsa.md). The crash itself is
    intermittent, so this proves only that the handler is registered and that spawning still works after a build."""
    import subprocess
    import sys

    from chatlmp import pypsa_model

    network_from_case(tiny())
    assert pypsa_model._FORK_GUARD == [True]
    status = pypsa_model.fork_guard_status()
    assert status["installed"] is True and status["available"] and status["libproj"]
    assert [subprocess.Popen([sys.executable, "-c", "pass"], start_new_session=True).wait() for _ in range(3)] == [0] * 3


def test_a_copy_that_keeps_a_providers_id_is_fingerprinted_by_its_own_arrays():
    """The registry's objects share the registered Network's fingerprint; an edited copy that kept the id does not,
    so it can never be served another case's cached run."""
    from chatlmp.agent.hashing import case_fingerprint
    from chatlmp.cases import load_view

    if not _have("ieee118"):
        pytest.skip("ieee118 not available")
    base = load_case("ieee118")
    assert case_fingerprint(base) == case_fingerprint(load_view("ieee118").case)
    copy = base.copy()
    copy.branch[0, RATE_A] = 123.0
    assert case_fingerprint(copy) != case_fingerprint(base)


def test_fingerprint_ignores_coordinates_and_the_source_path():
    """A schematic layout read back rounded from its cache, or the same files under another data directory, is the
    same case: a job's submitter and its runner must agree on the run hash."""
    n = network_from_case(tiny())
    fp = network_fingerprint(n)
    m = n.copy()
    m.buses["x"] = m.buses["x"].round(6) + 1e-9
    m.meta = {**m.meta, "gs": {**m.meta["gs"], "meta": {**m.meta["gs"]["meta"], "source": "/elsewhere/case.m"}}}
    assert network_fingerprint(m) == fp
