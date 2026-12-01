"""The AC transfer-limit search (`transfer.ac_transfer_limit`) when its solve budget runs out with the crossing still
bracketed wider than the tolerance: it must not report `converged` with a flow no solve produced."""
from types import SimpleNamespace as NS

import numpy as np

import chatlmp.engine.transfer as T


def _search(monkeypatch, step_at: float, max_solves: int = 14, diverge_at: float = float("inf"), creep: bool = False):
    """A one-branch stub whose AC flow jumps from 980 to 1080 MVA at `step_at` MW of transfer (as a PV-to-PQ switch
    can make it jump), against a 1000 MVA limit, and whose power flow stops solving from `diverge_at` MW. `creep`:
    the flow rises ever more slowly and stays 10 MVA under the limit (990 − 10·e^(−t/500))."""
    solved = []

    def fake_ac(case, topo, pg, vg, pd, qd, opts, V0):
        t = float(100.0 - pd[0])
        if t >= diverge_at:
            return NS(converged=False)
        flow = 990.0 - 10.0 * np.exp(-t / 500.0) if creep else 980.0 if t < step_at else 1080.0
        solved.append(flow)
        return NS(converged=True, V=np.ones(1), sf=np.array([flow]) + 0j, st=np.zeros(1) + 0j)

    monkeypatch.setattr(T, "ac_power_flow", fake_ac)
    monkeypatch.setattr(T, "topology", lambda *a, **k: NS())
    topo = NS(branch_on=np.ones(1, bool), gen_on=np.ones(1, bool))
    r = T.ac_transfer_limit(NS(), topo, np.ones(1), np.ones(1), np.array([100.0]), np.zeros(1), np.array([1.0]),
                            np.array([0]), np.ones(1), [], [], limit=1000.0, t_dc=100.0, slope=0.001,
                            max_solves=max_solves)
    return r, solved


def test_a_bracket_left_open_by_the_budget_is_not_converged(monkeypatch):
    r, solved = _search(monkeypatch, step_at=2900.0)
    assert r["solves"] == 14
    assert r["status"] == "not_located", r
    assert r["flow"] in solved  # a flow a solve produced, not the limit
    lo, hi = r["bracket"]
    assert lo == r["mw"] < 2900.0 <= hi and hi - lo > 1.0  # the crossing lies in the bracket, wider than tol_mw


def test_a_crossing_located_within_the_tolerance_is_still_converged(monkeypatch):
    r, _ = _search(monkeypatch, step_at=2900.0, max_solves=60)
    assert r["status"] == "converged" and abs(r["mw"] - 2900.0) <= 1.0


# The budget's other two exits, as they were: a diverged upper end still read `collapse` at the bracket's
# lower end however wide the bracket was, and a search that had found no upper end yet read `not_reached` without ever
# trying the ceiling (t_max).

def test_a_collapse_left_open_by_the_budget_is_not_located(monkeypatch):
    r, solved = _search(monkeypatch, step_at=float("inf"), diverge_at=2900.0, max_solves=5)
    assert r["status"] == "not_located", r
    lo, hi = r["bracket"]
    assert lo == r["mw"] < 2900.0 <= hi and hi - lo > 1.0 and r["flow"] in solved


def test_a_collapse_located_within_the_tolerance_is_still_collapse(monkeypatch):
    r, _ = _search(monkeypatch, step_at=float("inf"), diverge_at=2900.0, max_solves=60)
    assert r["status"] == "collapse" and 2899.0 <= r["mw"] < 2900.0 and "bracket" not in r


def test_a_search_that_never_went_past_the_limit_is_not_called_not_reached(monkeypatch):
    r, solved = _search(monkeypatch, step_at=float("inf"), max_solves=3, creep=True)
    assert r["status"] == "not_located", r
    assert r["bracket"][0] == r["mw"] > 0 and r["bracket"][1] is None and r["flow"] in solved


def test_not_reached_still_means_within_the_limit_at_the_ceiling(monkeypatch):
    for creep in (False, True):
        r, _ = _search(monkeypatch, step_at=float("inf"), max_solves=60, creep=creep)
        assert r["status"] == "not_reached" and r["mw"] is None and "bracket" not in r, (creep, r)


def test_the_tools_payload_keeps_the_bracket(monkeypatch):
    """The bracket chip reads the bracket from the Transfer and Hosting payloads, whose builders kept a fixed list of
    keys without it (and took the change against DC from the bracket's lower end)."""
    from chatlmp.tools.transfer import ac_view

    r, _ = _search(monkeypatch, step_at=2900.0)
    v = ac_view(r, 1000.0)
    assert v["status"] == "not_located" and v["bracket"] == [round(x, 1) for x in r["bracket"]]
    assert v["delta_pct"] is None
    r, _ = _search(monkeypatch, step_at=2900.0, max_solves=60)
    v = ac_view(r, 2000.0)
    assert "bracket" not in v and v["delta_pct"] == round(100.0 * (r["mw"] - 2000.0) / 2000.0, 2)
