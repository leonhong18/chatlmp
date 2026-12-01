"""SCOPF at its iteration cap (engine/scopf.py): the LP is solved once more with the rows the last iteration added, and
what is reported (the largest violation outside the LP, the certificate, the objective) is that returned dispatch's,
never the scan of the LP before it. The yardstick is the uncapped run: its next iteration solves the same LP."""
import numpy as np
import pytest

from chatlmp.engine.network import topology
from chatlmp.engine.opf import solve_dc_opf
from chatlmp.engine.scopf import ScopfOptions, solve_scopf
from chatlmp.model.case import PD, RATE_A


@pytest.fixture(scope="module")
def rated118(ieee118):
    c = ieee118.copy()
    c.branch[:, RATE_A] = 9999.0
    f0 = solve_dc_opf(c, topology(c)).pf
    c.branch[:, RATE_A] = np.round(np.maximum(np.abs(f0) * 2.5, 100.0), 0)
    return c


def _run(case, gencost=None, pmin=None, engine="kernel", **kw):
    if engine == "pypsa":  # the same loop growing PyPSA's LOPF
        from test_scopf_pypsa import pypsa_scopf

        return pypsa_scopf(case, ScopfOptions(**kw), gencost=gencost, pmin=pmin)[1]
    return solve_scopf(case, topology(case), case.bus[:, PD], case.gencost if gencost is None else gencost, None, pmin,
                       ScopfOptions(**kw))


def _capped_matches_next_iteration(case, cap: int, engine="kernel", **kw):
    full = _run(case, engine=engine, **kw)
    assert full.certified and len(full.iterations) > cap, "the case must need more than `cap` iterations"
    nxt = full.iterations[cap]  # iteration cap + 1 of the uncapped run: the LP the capped run solves last
    capped = _run(case, engine=engine, max_iterations=cap, **kw)
    assert capped.max_violation == pytest.approx(nxt["max_violation_mw"], abs=1e-3)
    assert capped.certified == (nxt["violations"] == 0)
    assert capped.status == ("Optimal" if capped.certified else "Iteration limit")
    final = capped.iterations[-1]  # the final solve is in the log, after the capped iterations
    assert final.get("final") and final["iteration"] == cap + 1 and final["added"] == 0
    assert final["violations"] == nxt["violations"]
    assert final["objective"] == pytest.approx(nxt["objective"], rel=1e-9)
    return capped, nxt


@pytest.mark.parametrize("engine", ["kernel", "pypsa"])
def test_capped_run_reports_the_dispatch_it_returns(rated118, engine):
    """Every cap below the uncapped run's iteration count, on both engines (they share the loop). Capped at one, the
    report used to give 232.5 MW for a dispatch whose largest violation outside the LP is 15.6 MW; at two, 15.6 for
    4.8."""
    if engine == "pypsa":
        pytest.importorskip("pypsa")
    for cap in range(1, len(_run(rated118, engine=engine).iterations)):
        _capped_matches_next_iteration(rated118, cap, engine=engine)


def test_texas2k_capped_at_one(texas):
    """Capped at one iteration, the report used to give the first LP's 893.6 MW for a dispatch whose largest violation
    outside the LP is 261.9 MW."""
    _capped_matches_next_iteration(texas, 1, gencost=texas.meta["cost_models"]["studio"])
