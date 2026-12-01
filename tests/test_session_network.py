"""`Session.net`: the session holds the case's `pypsa.Network`, its array view is `Session.case`, and an edit to
ratings, impedances or limits makes a new network version without touching the shared one."""
import numpy as np
import pytest

from chatlmp.agent.hashing import case_fingerprint
from chatlmp.cases import get_provider, load_case, load_network
from chatlmp.model.case import BR_X, RATE_A
from chatlmp.session import Session
from chatlmp.testing.cases import have, market_cases

pytest.importorskip("pypsa")


@pytest.fixture
def s():
    if not get_provider("texas2k").available()[0]:
        pytest.skip("texas2k not available")
    return Session("texas2k")


def test_session_holds_the_network(s):
    assert s.net is load_network("texas2k") and s.case is s.view.case
    assert s.case.nl == len(s.net.lines) + len(s.net.transformers) and s.case.nb == len(s.net.buses)
    assert np.allclose(s.case.branch, load_case("texas2k").branch, rtol=4e-16, atol=0)


def test_an_edit_makes_a_new_network_version(s):
    base = s.net
    x0 = float(base.lines.iloc[0]["x"])
    k = int(base.lines.iloc[0]["gs_row"])
    v0 = s.net_version
    s.apply({"op": "branch_impedance", "branch": k, "x_scale": 2.0})
    s.apply({"op": "branch_rating", "branch": k, "mva": 333})
    assert s.net_version == v0 + 2 and s.net is not base
    assert s.net.lines.iloc[0]["x"] == pytest.approx(2 * x0) and s.net.lines.iloc[0]["s_nom"] == 333
    assert base.lines.iloc[0]["x"] == x0  # the case's own network is shared and never edited
    assert s.case.branch[k, RATE_A] == 333 and s.case.branch[k, BR_X] == pytest.approx(2 * s.base_case.branch[k, BR_X])
    assert s.case.meta["patch"] == {"edits": s.network_edits()}  # what N-1 and hosting workers re-apply
    s.undo()
    s.undo()
    assert s.net is base and s.net_version == v0 + 4


def test_the_hand_off_and_the_agent_share_a_fingerprint(s):
    """The UI's session and the agent fingerprint the same Network, whichever case object asks."""
    assert case_fingerprint(s.base_case) == case_fingerprint(load_case("texas2k"))


@pytest.mark.parametrize("market", market_cases() or [pytest.param(None, marks=pytest.mark.skip(
    reason="no case with no network is registered (a plug-in's market case)"))])
def test_market_case_has_no_network(market):
    if not have(market):
        pytest.skip(f"{market} not available")
    m = Session(market)
    assert m.net is None and m.view is None and m.case is m.base_case
