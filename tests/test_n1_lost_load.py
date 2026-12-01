"""N-1 outages that cut buses off (`engine/contingency.py`): each reports the load and the generation it cuts off as two
positive MW figures, as N-1-1 does (docs/n11.md), and the ranking follows N-1-1's rule: outages with violations by
severity, then the ones that cut off load (by that load), then generation, then the rest by loading. The N-1 rows
used to carry `lost_mw` as the net injection of the cut-off buses (negative for load) and rank such an outage by its
overloads only, so on a case without overloads it sank among the outages that change nothing.

IEEE 118 carries no branch ratings, so no outage overloads anything and the ranking is the islanding rule alone. Bus
117 (20 MW of load, no unit) hangs off bus 12 by one line; bus 10 (a 450 MW unit, no load) off bus 9."""
import numpy as np
import pytest

from chatlmp.engine.contingency import Outage, rank_key
from chatlmp.model.case import F_BUS, T_BUS
from chatlmp.session import Session


@pytest.fixture(scope="module")
def n1(ieee118):
    from chatlmp.tools.builtin import ctg_payload

    s = Session("ieee118")
    out = s.contingency(ac_top_k=0)
    return s, ctg_payload(s, out, len(out["outages"]))  # the rows the UI and the agent op show


def _branch(case, a: int, b: int) -> int:
    f, t = case.branch[:, F_BUS].astype(int), case.branch[:, T_BUS].astype(int)
    (k,) = np.flatnonzero(((f == a) & (t == b)) | ((f == b) & (t == a)))
    return int(k)


def test_load_and_generation_cut_off_are_two_positive_figures(n1):
    s, out = n1
    rows = {i["branch"]: i for i in out["items"]}
    load_out, gen_out = rows[_branch(s.case, 12, 117)], rows[_branch(s.case, 9, 10)]
    assert load_out["islanded"] == 1 and load_out["lost_mw"] == pytest.approx(20.0) and load_out["lost_gen_mw"] == 0
    assert gen_out["lost_mw"] == 0 and gen_out["lost_gen_mw"] == pytest.approx(float(s.state.pg[s.case.gen_bus == s.case.bus_index(10)].sum()))
    assert gen_out["lost_gen_mw"] > 400


def test_outages_that_cut_off_load_rank_above_those_that_change_nothing(n1):
    s, out = n1
    items = out["items"]
    lost = [i["lost_mw"] for i in items]
    k = sum(x > 0 for x in lost)
    assert k >= 1 and all(x > 0 for x in lost[:k])  # every load-cutting outage comes first
    assert lost[:k] == sorted(lost[:k], reverse=True)  # by the load cut off
    gen = [i["lost_gen_mw"] for i in items[k:]]
    m = sum(x > 0 for x in gen)
    assert m >= 1 and gen[:m] == sorted(gen[:m], reverse=True)  # then by generation
    assert not any(i["lost_mw"] or i["lost_gen_mw"] for i in items[k + m:])  # then the rest


def test_the_agent_n1_table_carries_both_figures(ieee118):
    from chatlmp.agent.ops import run_op

    res = run_op("n1", {"case": "ieee118", "ac_top_k": 0, "full": True, "limit": 3})
    cols = res["tables"]["outage"]
    assert "lost_mw" in cols and "lost_gen_mw" in cols
    assert min(cols["lost_mw"]) >= 0 and min(cols["lost_gen_mw"]) >= 0
    assert res["worst"][0]["lost_mw"] > 0


def test_an_outage_that_cuts_off_load_ranks_above_a_slightly_worse_overload():
    """IEEE 30's numbers: outage 25-26 cuts off bus 26 (3.5 MW of load) with severity 8.08 from overloads
    already there in the base case; a non-islanding outage has severity 8.29 and cuts off nothing. Ranked by overloads
    alone the islanding one came second (38th of 41); the load it cuts off counts in its severity now
    (8.08 + 3.5 = 11.58 > 8.29)."""
    island = Outage(25, True, [26], 3.5, 0.0, index=1)
    plain = Outage(12, False, index=0)
    island.dc_max_loading = plain.dc_max_loading = 105.0
    island.severity, plain.severity = 8.08 + 105.0e-3, 8.29 + 105.0e-3  # `_score`: excess + 1e-3 x max loading
    assert sorted([plain, island], key=rank_key) == [island, plain]
    island.ac, plain.ac = {"severity": 8.08}, {"severity": 8.29}  # the same once AC-solved
    assert sorted([plain, island], key=rank_key) == [island, plain]


def test_near_equal_severities_rank_by_outage_not_by_float_noise():
    """Pool and serial runs of one N-1 can differ in the last bits of a severity; the ranking must not."""
    a, b = Outage(3, False, index=7), Outage(5, False, index=2)
    a.severity, b.severity = 8.0 + 1e-12, 8.0
    a.dc_max_loading = b.dc_max_loading = 104.0
    assert sorted([a, b], key=rank_key) == sorted([b, a], key=rank_key) == [b, a]
