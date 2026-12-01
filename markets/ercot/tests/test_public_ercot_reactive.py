"""The synthetic reactive compensation rule (`reactive.py`), on an invented three-bus case."""
from __future__ import annotations

import numpy as np
import pytest


def _case(load_mw: float, x_pu: float):
    """INVENTED: a 345 kV slack bus feeding a 138 kV station and, over one line of reactance `x_pu`, a 138 kV load."""
    from chatlmp.model.case import Case

    bus = np.zeros((3, 13))
    bus[:, 0] = [1, 2, 3]
    bus[:, 1] = [3, 1, 1]
    bus[2, 2], bus[2, 3] = load_mw, 0.2 * load_mw
    bus[:, 7] = 1.0
    bus[:, 9] = [345.0, 138.0, 138.0]
    bus[:, 11], bus[:, 12] = 1.1, 0.9
    gen = np.zeros((1, 21))
    gen[0, [0, 1, 3, 4, 5, 6, 7, 8]] = [1, load_mw, 999.0, -999.0, 1.0, 1000.0, 1, 2000.0]
    branch = np.zeros((2, 13))
    branch[0, [0, 1, 3, 5, 8, 10]] = [1, 2, 0.01, 600.0, 1.0, 1]
    branch[1, [0, 1, 2, 3, 5, 10]] = [2, 3, x_pu / 10, x_pu, 300.0, 1]
    branch[:, 11], branch[:, 12] = -360, 360
    return Case(id="t", name="t", base_mva=100.0, bus=bus, gen=gen, branch=branch, bus_names=["A", "B", "C"],
                bus_lon=np.array([-97.0, -97.1, -97.2]), bus_lat=np.array([31.0, 31.0, 31.0]),
                branch_kind=np.array(["transformer", "line"], dtype=object), gen_fuel=["gas"])


def test_unity_power_factor_first_then_support_and_every_shunt_is_reported():
    from chatlmp_market_ercot import reactive as RX

    c = _case(60.0, 0.05)
    bs, pd_, qd, rep = RX.compensate(c, c.gen[:, 1].copy(), np.array([True, True, True]), log=lambda *a: None)
    assert rep["converged_at_full_load"] and rep["moved"] == []
    assert bs[2] >= 12.0 - 1e-9  # at least the load's 12 MVAr (unity power factor)
    assert bs[0] == bs[1] == 0.0  # no load there, voltage held
    assert np.array_equal(pd_, c.bus[:, 2]) and rep["total_mvar"] == pytest.approx(float(bs.sum()), abs=0.1)
    assert "synthetic" in rep["rule"]


def test_a_load_a_radial_cannot_carry_moves_to_the_nearest_station():
    from chatlmp_market_ercot import reactive as RX

    c = _case(150.0, 0.5)  # more load than one long line can carry at full load
    c.bus[2, 9] = 69.0  # a 69 kV load bus: its cap is small
    pd0 = c.bus[:, 2].copy()
    bs, pd_, qd, rep = RX.compensate(c, c.gen[:, 1].copy(), np.array([True, True, True]), log=lambda *a: None)
    assert [m["bus"] for m in rep["moved"]] == [2] and rep["moved"][0]["to"] == 1  # the nearest 138 kV station
    assert pd_.sum() == pytest.approx(pd0.sum()) and pd_[2] == 0.0 and bs[2] == 0.0
    assert rep["moved_mw"] == pytest.approx(150.0) and rep["converged_at_full_load"]
