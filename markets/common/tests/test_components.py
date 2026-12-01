"""The price-component schema and the E0 identity check."""
from __future__ import annotations

import csv
import io

import numpy as np
import pytest
from hypothesis import given, settings, strategies as st

from chatlmp_markets.model import Component, ModelError, PriceSchema, schema, sources
from samples import caiso_like, nyiso_like, spp_like

MISO_LIKE = (Component("energy", {"da": "MEC"}, {"da": 1}), Component("loss", {"da": "MLC"}, {"da": 1}),
             Component("congestion", {"da": "MCC"}, {"da": 1}))


def test_schema_reads_the_market_components_of_one_source():
    s = schema(nyiso_like().components, "da_lbmp", "LBMP ($/MWHr)")
    assert s.columns == ("LBMP ($/MWHr)", "energy", "Marginal Cost Losses ($/MWHr)",
                         "Marginal Cost Congestion ($/MWHr)")
    assert [c.sign_in("da_lbmp") for c in s.components] == [1, 1, -1]
    assert sources(caiso_like().components) == ("rt",)


def test_default_tolerance_is_the_rounding_of_every_published_value():
    s = schema(MISO_LIKE, "da", "LMP", rounding=0.01)
    assert s.tol == pytest.approx(4 * 0.005, abs=1e-8)
    assert schema(MISO_LIKE, "da", "LMP", tolerance=0.0).tol == 0.0


def test_csv_rows_with_a_header_like_a_published_file():
    text = "Node,LMP,MEC,MLC,MCC\nA,25.31,24.10,0.43,0.78\nB,19.02,24.10,-1.07,-4.01\nC,30.00,24.10,0.43,0.78\n"
    r = schema(MISO_LIKE, "da", "LMP").check(csv.DictReader(io.StringIO(text)))
    assert (r.rows, r.failures) == (3, 1) and r.worst[0][0] == 2 and r.worst[0][1] == pytest.approx(4.69)
    assert not r.ok


def test_missing_values_are_skipped_not_scored():
    rows = [{"LMP": "", "MEC": 1, "MLC": 0, "MCC": 0}, {"LMP": 1.0, "MEC": 1.0, "MLC": 0.0, "MCC": 0.0},
            {"LMP": 1.0, "MEC": 1.0, "MLC": 0.0}]
    r = schema(MISO_LIKE, "da", "LMP").check(rows)
    assert (r.rows, r.skipped, r.ok) == (1, 2, True)
    assert not schema(MISO_LIKE, "da", "LMP").check([]).ok  # nothing scored is not a pass


def test_columns_agree_with_rows():
    rng = np.random.default_rng(7)
    mec = np.round(rng.uniform(10, 60, 500), 2)
    mlc = np.round(rng.uniform(-3, 3, 500), 2)
    mcc = np.round(rng.uniform(-40, 40, 500), 2)
    lmp = np.round(mec + mlc + mcc, 2)
    lmp[17] += 0.25
    lmp[100] = np.nan
    cols = {"LMP": lmp, "MEC": mec, "MLC": mlc, "MCC": mcc}
    s = schema(MISO_LIKE, "da", "LMP")
    a = s.check_columns(cols)
    b = s.check([{k: v[i] for k, v in cols.items()} for i in range(500)])
    assert (a.rows, a.failures, a.skipped) == (b.rows, b.failures, b.skipped) == (499, 1, 1)
    assert a.worst[0][0] == b.worst[0][0] == 17


NEG = (Component("energy", {"da": "E"}, {"da": 1}), Component("loss", {"da": "L"}, {"da": 1}),
       Component("congestion", {"da": "C"}, {"da": -1}))  # NYISO's sign: LBMP = energy + losses − congestion


def test_columns_agree_with_rows_where_a_sign_is_negative():
    """check_columns (the path E0 uses) multiplies each column by its sign; the all-positive schema above
    cannot tell a dropped sign. Hand-solved, with congestion published with sign −1 (NYISO's convention):
    row 0: 26.00 = 30.00 + 1.00 − 5.00, residual 0; row 1: 27.00 against 30.00 + 1.00 − 5.00 = 26.00, residual +1.00;
    row 2: 34.00 = 30.00 + 1.00 − (−3.00), residual 0. A dropped sign gives residuals −10, −9 and +6."""
    cols = {"LBMP": np.array([26.0, 27.0, 34.0]), "E": np.array([30.0, 30.0, 30.0]), "L": np.array([1.0, 1.0, 1.0]),
            "C": np.array([5.0, 5.0, -3.0])}
    s = schema(NEG, "da", "LBMP")
    a = s.check_columns(cols)
    b = s.check([{k: v[i] for k, v in cols.items()} for i in range(3)])
    assert (a.rows, a.failures) == (b.rows, b.failures) == (3, 1)
    assert a.worst == b.worst and a.worst[0][0] == 1 and a.worst[0][1] == pytest.approx(1.0)
    assert a.max_abs == pytest.approx(1.0)


def test_a_row_derived_component_keeps_its_sign():
    """A `row:` derivation writes sign × the reference row's price into the component's column, so that the
    identity, which multiplies by the sign again, reads the reference price. Hand-solved with energy published with
    sign −1 from REFBUS: REFBUS 20.00 → column −20.00; G1's 22.00 = −(−20.00) + 1.00 − (−1.00)."""
    import pandas as pd

    from chatlmp_markets.model.components import derive_columns

    comps = (Component("energy", {"s": "REF"}, {"s": -1}, derived={"s": "row:REFBUS"}),
             Component("loss", {"s": "L"}, {"s": 1}), Component("congestion", {"s": "C"}, {"s": -1}))
    frame = pd.DataFrame({"interval_end": [1, 1], "location": ["REFBUS", "G1"], "LBMP": [20.0, 22.0],
                          "L": [0.0, 1.0], "C": [0.0, -1.0]})
    out = derive_columns(comps, "s", "LBMP", frame)
    assert list(out["REF"]) == [-20.0, -20.0]
    rep = schema(comps, "s", "LBMP").check_columns(out)
    assert (rep.rows, rep.failures, rep.max_abs) == (2, 0, 0.0)


@settings(max_examples=200, deadline=None)
@given(st.lists(st.tuples(*[st.decimals(-1000, 1000, places=2, allow_nan=False)] * 3), min_size=1, max_size=40))
def test_rounded_components_always_pass(rows):
    """Components rounded to cents and a total rounded from their exact sum never break the default tolerance."""
    out = [{"MEC": float(a), "MLC": float(b), "MCC": float(c), "LMP": round(float(a + b + c), 2)} for a, b, c in rows]
    assert schema(MISO_LIKE, "da", "LMP").check(out).ok


def test_schema_rules():
    with pytest.raises(ModelError, match="no components"):
        PriceSchema("da", "LMP", ())
    with pytest.raises(ModelError, match="no column in this source"):
        PriceSchema("rt", "LMP", MISO_LIKE)
    with pytest.raises(ModelError, match="two terms read one column"):
        PriceSchema("da", "MEC", MISO_LIKE)
    with pytest.raises(ModelError, match="rounding"):
        PriceSchema("da", "LMP", MISO_LIKE, rounding=0)


def test_spp_like_market_identity():
    s = schema(spp_like().components, "da_lmp", "LMP")
    assert s.check([{"LMP": 21.0, "MEC": 22.0, "MLC": -0.5, "MCC": -0.5}]).ok
