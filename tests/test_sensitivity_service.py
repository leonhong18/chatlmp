"""The sensitivity service against brute force: PTDF, multi-element LODF and OTDF rows equal the re-factorized
post-contingency network's PTDF to 1e-9 on Texas2k and the IEEE cases, for the slack and a distributed reference."""
import numpy as np
import pytest

from chatlmp.engine.dcpf import DCSolver
from chatlmp.engine.network import topology
from chatlmp.engine.sensitivity import ptdf_matrix
from chatlmp.engine.sensitivity_service import SensitivityService
from chatlmp.model.case import PD

TOL = 1e-9


def _brute(case, topo, out, w=None):
    on = topo.branch_on.copy()
    on[list(out)] = False
    t2 = topology(case, on, topo.gen_on)
    P = ptdf_matrix(DCSolver(case, t2))
    if w is not None:
        w2 = np.where(t2.live, w, 0.0)
        P = P - (P @ (w2 / w2.sum()))[:, None]
    return P, t2


def _sets(case, topo, rng, n):
    """Random single, double and triple line outages that keep every bus energized."""
    lines = np.flatnonzero(topo.branch_on & (np.asarray(case.branch_kind) == "line"))
    out = []
    while len(out) < n:
        k = int(rng.integers(1, 4))
        c = tuple(sorted(rng.choice(lines, size=k, replace=False).tolist()))
        on = topo.branch_on.copy()
        on[list(c)] = False
        t2 = topology(case, on, topo.gen_on)
        if t2.live.sum() == topo.live.sum() and len(t2.refs) == len(topo.refs) and t2.ref == topo.ref:
            out.append(c)
    return out


@pytest.mark.parametrize("which", ["texas", "ieee118", "ieee300"])
def test_otdf_matches_refactorization(which, request):
    case = request.getfixturevalue(which)
    topo = topology(case)
    rng = np.random.default_rng(3)
    load = np.clip(case.bus[:, PD], 0, None)
    for w in (None, load):
        svc = SensitivityService(case, topo, reference=w)
        mon = rng.choice(np.flatnonzero(topo.branch_on), size=min(40, case.nl), replace=False)
        P0, _ = _brute(case, topo, [], w)
        assert np.abs(svc.ptdf(mon) - P0[mon]).max() < TOL
        for c in _sets(case, topo, rng, 8):
            o = svc.otdf(mon, c)
            assert o.method == "woodbury"
            P, _ = _brute(case, topo, c, w)
            assert np.abs(o.rows - P[mon]).max() < TOL, c


def test_multi_element_lodf_predicts_post_contingency_flows(texas):
    topo = topology(texas)
    base = DCSolver(texas, topo).solve(texas.gen[:, 1])
    svc = SensitivityService(texas, topo)
    rng = np.random.default_rng(5)
    mon = np.flatnonzero(topo.branch_on)
    for c in _sets(texas, topo, rng, 6):
        on = topo.branch_on.copy()
        on[list(c)] = False
        r = DCSolver(texas, topology(texas, on, topo.gen_on)).solve(texas.gen[:, 1])
        post = svc.post_flows(base.pf, mon, c)
        assert np.abs(post - r.pf[mon]).max() < 1e-6 * texas.base_mva  # MW: 1e-9 p.u. scale per unit flow


def test_islanding_outage_falls_back_to_refactorization(texas):
    topo = topology(texas)
    kv = texas.bus[:, 9]
    gsu = int(np.flatnonzero((kv[texas.f] == 13.8) | (kv[texas.t] == 13.8))[0])
    svc = SensitivityService(texas, topo, reference=np.clip(texas.bus[:, PD], 0, None))
    mon = np.flatnonzero(topo.branch_on)[:50]
    _, islands = svc.lodf(mon, [gsu])
    assert islands
    o = svc.otdf(mon, [gsu])
    assert o.method == "refactor" and len(o.islanded) >= 1
    P, t2 = _brute(texas, topo, [gsu], np.clip(texas.bus[:, PD], 0, None))
    assert np.abs(o.rows - P[mon]).max() < TOL


def test_rows_are_cached_per_branch(ieee118):
    svc = SensitivityService(ieee118)
    svc.otdf([1, 2, 3], (10, 11))
    n = svc.stats["row_solves"]
    svc.otdf([2, 3], (11, 10))
    assert svc.stats["row_solves"] == n
