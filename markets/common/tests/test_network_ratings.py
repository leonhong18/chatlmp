"""Line ratings from OpenStreetMap's `wires` bundle tag (`network.ratings`). Synthetic frames only."""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest
from chatlmp.model.case import RATE_A, RATE_B, RATE_C
from types import SimpleNamespace

from chatlmp_markets.network import ratings as RT

CLASSES = (69.0, 115.0, 138.0, 161.0, 230.0, 345.0, 500.0, 765.0)


def kv_class(volts: float):
    kv = volts / 1000.0
    best = min(CLASSES, key=lambda c: abs(kv - c) / c)
    return best if abs(kv - best) / best <= 0.12 else None


@pytest.mark.parametrize("tag,n", [("single", 1), ("Double", 2), ("triple", 3), ("quad", 4), ("4", 4), (" 2 ", 2),
                                   (None, None), (float("nan"), None), ("yes", None), ("12", None)])
def test_bundle_counts(tag, n):
    assert RT.bundle_count(tag) == n


def test_the_typical_bundles_are_the_cores_table():
    t = RT.typical_bundles()
    assert t[230.0] == 1 and t[345.0] == 2 and t[500.0] == 3 and t[765.0] == 4


def _frames():
    lines = pd.DataFrame({"osm_id": [1, 2, 3, 4, 5, 6],
                          "voltage": ["230000", "345000", "345000", "230000;115000", "500000", "138000"],
                          "wires": ["double", "quad", None, "double;single", "triple", "single"]})
    branches = pd.DataFrame({
        "kind": ["line", "line", "line", "line", "line", "transformer", "line", "line"],
        "kv": [230.0, 345.0, 345.0, 115.0, 500.0, 345.0, 138.0, 345.0],
        "ways": ["1", "2", "2;3", "4", "5", None, "6", "2"],
        "type": ["ACSR", "ACSR", "ACSR", "ACSR", "ACSR", "bank", "ACSR", "XLPE cable"],
        "km": [10.0, 20.0, 30.0, 5.0, 40.0, 0.0, 8.0, 3.0]})
    return branches, lines


def test_a_tagged_line_scales_by_its_bundle_and_an_untagged_way_leaves_the_class_rating():
    branches, lines = _frames()
    f, covered = RT.factors(branches, lines, kv_class)
    assert list(covered) == [True, True, False, True, True, False, True, False]
    assert f[0] == pytest.approx(2.0)  # 230 kV double against the class's single
    assert f[1] == pytest.approx(2.0)  # 345 kV quad against its double
    assert f[2] == 1.0  # one of its ways is untagged: the class rating stands
    assert f[3] == pytest.approx(1.0)  # the way's 115 kV part is tagged single
    assert f[4] == pytest.approx(1.0) and f[6] == pytest.approx(1.0)
    assert f[5] == 1.0 and f[7] == 1.0  # a transformer, and a cable, keep theirs


def test_apply_scales_the_case_and_records_the_method_and_coverage():
    branches, lines = _frames()
    rate = np.zeros((len(branches), 13))
    rate[:, RATE_A], rate[:, RATE_B], rate[:, RATE_C] = 100.0, 110.0, 0.0
    case = SimpleNamespace(branch=rate, meta={})
    rep = RT.apply(case, branches, lines, kv_class)
    assert case.branch[0, RATE_A] == 200.0 and case.branch[0, RATE_B] == 220.0 and case.branch[0, RATE_C] == 0.0
    assert case.branch[2, RATE_A] == 100.0
    assert rep["lines"] == 7 and rep["covered_lines"] == 5 and rep["changed_lines"] == 2
    assert rep["by_class"]["345"]["covered"] == 1 and rep["by_class"]["345"]["lines"] == 3
    assert case.meta["ratings"]["method"] == RT.METHOD
    with pytest.raises(ValueError, match="not the same rows"):
        RT.apply(SimpleNamespace(branch=rate[:3], meta={}), branches, lines, kv_class)
