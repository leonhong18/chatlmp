"""Transformer banks sized by the stated rule (`network.transformers`). A hand-built station only."""
from __future__ import annotations

import numpy as np
import pytest
from chatlmp.model.case import (BASE_KV, BR_R, BR_STATUS, BR_X, BUS_I, BUS_TYPE, GEN_BUS, GEN_STATUS, PMAX, RATE_A, RATE_B,
                                REF, Case)

from chatlmp_markets.network import transformers as TX


def station(gen_mw: float = 300.0, lines_69: int = 4) -> Case:
    """Buses 1-3: one station's 345, 138 and 69 kV levels; buses 4..: the far ends of its 69 kV lines; bus 99: the 138
    kV line's far end. Banks: one 345/138 (600 MVA), two 138/69 (100 MVA each, the core's rule for 3+ circuits)."""
    n69 = lines_69
    nb = 4 + n69
    bus = np.zeros((nb, 13))
    bus[:, BUS_I] = list(range(1, 4)) + list(range(4, 4 + n69)) + [99]
    bus[:, BUS_TYPE] = 1
    bus[0, BUS_TYPE] = REF
    bus[:, BASE_KV] = [345, 138, 69] + [69] * n69 + [138]
    rows = [[1, 2, 0.0005, 0.02, 600], [2, 3, 0.003, 0.12, 100], [2, 3, 0.003, 0.12, 100], [2, 99, 0.01, 0.05, 215]]
    rows += [[3, 4 + k, 0.02, 0.1, 108] for k in range(n69)]
    branch = np.zeros((len(rows), 13))
    for i, (a, b, r, x, rate) in enumerate(rows):
        branch[i, :2] = a, b
        branch[i, BR_R], branch[i, BR_X], branch[i, RATE_A], branch[i, RATE_B] = r, x, rate, rate
    branch[:, BR_STATUS] = 1
    gen = np.zeros((1, 21))
    gen[0, GEN_BUS], gen[0, PMAX], gen[0, GEN_STATUS] = 3, gen_mw, 1
    kind = np.array(["transformer"] * 3 + ["line"] * (1 + n69), dtype=object)
    return Case(id="st", name="st", base_mva=100.0, bus=bus, gen=gen, branch=branch, branch_kind=kind)


def test_a_bank_pair_grows_to_what_its_low_side_serves_up_to_the_cap():
    c = station()
    before = c.branch.copy()
    rep = TX.size(c)
    # 138/69: need 0.5 × 4 × 108 + 300 = 516 MVA over 100 MVA banks: 6, capped at 4, from the core's 2
    assert c.branch[1, RATE_A] == pytest.approx(200.0) and c.branch[2, RATE_A] == pytest.approx(200.0)
    assert c.branch[1, RATE_B] == pytest.approx(200.0)
    assert c.branch[1, BR_X] == pytest.approx(0.06) and c.branch[1, BR_R] == pytest.approx(0.0015)
    # 345/138: need 0.5 × 215 + the 300 MW below = 407.5 MVA, one 600 MVA bank is enough: unchanged
    assert np.array_equal(c.branch[0], before[0])
    assert np.array_equal(c.branch[3:], before[3:])  # lines are never touched
    assert rep["pairs"] == 2 and rep["raised"] == 1 and rep["banks_before"] == 3 and rep["banks_after"] == 5
    assert rep["by_pair"]["138/69"]["banks_after"] == 4 and c.meta["transformers"]["rule"] == TX.RULE


def test_the_core_count_is_never_lowered():
    c = station(gen_mw=0.0, lines_69=1)
    before = c.branch.copy()
    rep = TX.size(c)  # 138/69 needs 0.5 × 108 = 54 MVA: one bank would do, the core's two stay
    assert np.array_equal(c.branch, before) and rep["raised"] == 0


def test_a_bank_carries_the_generation_of_the_levels_below_it():
    c = station(gen_mw=1500.0, lines_69=1)
    TX.size(c)
    # 345/138: 0.5 × 215 + 1500 = 1607.5 MVA over 600 MVA banks: 3
    assert c.branch[0, RATE_A] == pytest.approx(1800.0) and c.branch[0, BR_X] == pytest.approx(0.02 / 3)
