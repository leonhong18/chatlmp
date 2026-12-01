"""Identical offers dispatch one way on every path (model/costs.py `offer_curves`).

Units whose offer curves are identical tie in the dispatch LP, and which of them an LP dispatches then follows the
solver's path: the engine, a warm start, the kept basis, the problem's assembly. The tie-break prices each later row
of a tied group `TIE_STEP` higher, so the optimum is unique and the same on both engines, warm or cold, OPF or the
SCOPF's base case: the earlier rows are dispatched first.
"""
import numpy as np
import pytest

from chatlmp.engine.network import topology
from chatlmp.engine.opf import solve_dc_opf
from chatlmp.engine.scopf import ScopfOptions, solve_scopf
from chatlmp.model.case import PD, PMAX, PMIN
from chatlmp.model.costs import TIE_STEP, offer_curves, tie_rank


def test_tie_rank_orders_identical_offers_by_row():
    slope = np.array([[1.0, 2.0], [0.5, 0.5], [1.0, 2.0], [1.0, 2.5], [1.0, 2.0], [0.5, 0.5]])
    assert tie_rank(slope).tolist() == [0, 0, 1, 0, 2, 1]
    w, s = offer_curves(np.full(3, 10.0), np.full(3, 0.01), np.zeros(3), np.full(3, 100.0), 4)
    assert np.allclose(w, 25.0) and np.allclose(s[1] - s[0], TIE_STEP) and np.allclose(s[2] - s[0], 2 * TIE_STEP)
    assert np.all(np.diff(s, axis=1) > 0)  # each unit's own curve stays convex


@pytest.fixture(scope="module")
def flat118(ieee118):
    """IEEE 118 with every unit offering $20/MWh flat from 0 to 300 MW: every unit ties with every other."""
    c = ieee118.copy()
    c.gencost = np.tile([2, 0, 0, 3, 0.0, 20.0, 0.0], (c.ng, 1))
    c.gen[:, PMAX] = 300.0
    c.gen[:, PMIN] = 0.0
    return c


def test_identical_offers_dispatch_one_way(flat118):
    """Without the tie-break the kernel and PyPSA dispatched this 300 MW apart, PyPSA's warm and cold re-solves
    150 MW apart, and the OPF and the SCOPF's base case 300 MW apart."""
    pytest.importorskip("pypsa")
    from chatlmp.pypsa_model.build import network_from_case
    from chatlmp.pypsa_model.solve import PypsaEngine
    from chatlmp.pypsa_model.view import View

    c = flat118
    topo = topology(c)
    k = solve_dc_opf(c, topo)
    assert np.all(np.diff(k.pg[topo.gen_on]) <= 1e-9)  # the earlier rows first: a merit order by row (no congestion)
    assert 0 < (k.pg > 1e-9).sum() < c.ng
    net = network_from_case(c)
    view = View(net)
    vc = view.case
    eng = PypsaEngine(net, view, topology(vc))
    pmax, pmin = vc.gen[:, PMAX], np.minimum(vc.gen[:, PMIN], vc.gen[:, PMAX])
    paths = {"pypsa": eng.opf(vc.bus[:, PD], vc.gencost, pmax, pmin).pg}
    for f in (1.02, 0.97, 1.0):  # re-solves of the kept LOPF, from the last basis and cold
        warm = eng.opf(vc.bus[:, PD] * f, vc.gencost, pmax, pmin, reuse=True, warm=True).pg
        cold = eng.opf(vc.bus[:, PD] * f, vc.gencost, pmax, pmin, reuse=True, warm=False).pg
        assert np.max(np.abs(warm - cold)) < 1e-6, f
    paths["pypsa warm"] = warm
    paths["scopf base"] = solve_scopf(c, topo, c.bus[:, PD], c.gencost, None, None,
                                      ScopfOptions(contingencies="none")).pg
    for name, pg in paths.items():
        assert np.max(np.abs(pg - k.pg)) < 1e-6, name
