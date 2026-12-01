"""The PTDF-form DC-OPF (an SF matrix instead of branches) reproduces the B-θ OPF on Texas2k."""
import numpy as np

from chatlmp.engine.dcpf import DCSolver
from chatlmp.engine.network import make_bdc, topology
from chatlmp.engine.opf import solve_dc_opf, solve_ptdf_opf
from chatlmp.engine.sensitivity import ptdf_matrix
from chatlmp.model.case import GS, PMIN, RATE_A
from chatlmp.model.costs import quadratic_coeffs
from chatlmp.session import Session


def test_ptdf_form_matches_b_theta(texas):
    s = Session("texas2k")
    s.apply({"op": "renewables", "fraction": 0.9})  # windy: West Texas exports congest
    c, topo = s.case, s.topo
    st = s.state
    pmin = np.minimum(c.gen[:, PMIN], st.pmax)
    ref = solve_dc_opf(c, topo, pd=s.pd, gencost=s.gencost(), pmax=st.pmax, pmin=pmin)
    assert (ref.mu > 0).sum() >= 2
    # Screen like SCED: monitor only branches near their limit in the B-θ solution.
    rate = c.branch[:, RATE_A]
    mon = np.flatnonzero((rate > 0) & topo.branch_on & (np.nan_to_num(ref.loading) > 80))
    P = ptdf_matrix(DCSolver(c, topo))[mon]
    m = make_bdc(c, topo)
    base = c.base_mva
    pd = s.pd + c.bus[:, GS] + base * m.Pbusinj
    offset = base * m.Pfinj[mon]
    gens = np.flatnonzero(topo.gen_on)
    c2, c1 = quadratic_coeffs(s.gencost(), c.ng)
    r = solve_ptdf_opf(P, rate[mon], pd, topo.gen_bus[gens], pmin[gens], st.pmax[gens], c1[gens], c2[gens], offset=offset)
    assert abs(r.lam - ref.lam) < 1e-3
    assert np.nanmax(np.abs(r.lmp - ref.lmp)) < 1e-3
    assert np.allclose(r.flow, ref.pf[mon], atol=1e-3)
    assert abs(r.objective - ref.objective) < 1e-3 * abs(ref.objective)
