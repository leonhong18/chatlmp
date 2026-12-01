"""Regression cases for places where two changes each held alone and failed together, or fixed one cause two ways:
the refusal of a repeated binding row and the `either_sign` marker of E1's sign test. Each test failed on the joined
code before the two were reconciled."""
from __future__ import annotations

import pandas as pd

import schemas as S
from chatlmp_markets.backcast import check_e1, e1_spec


def _canonical(c):
    """The case's binding-constraint table under check_e1's default column names."""
    return c.constraints.rename(columns={c.e1.get("key", "constraint"): "constraint",
                                         c.e1.get("shadow", "shadow_price"): "shadow_price"})


# ---- repeated rows x the either-sign marker: E1's sign test reads the rows E1 reads ----------------------------------
def test_a_repeated_row_beside_an_either_sign_row_is_a_reason_not_a_crash():
    """One change made `infer.shadows` refuse a table that repeats an interval and constraint, and `check_e1` drop the
    repeats with a reason. Another added the `either_sign` marker, whose sign test built its own shadow matrix from
    the table as given, repeats included. Together, a table with one marked row and one repeated unmarked pair
    raised ValueError out of E1 instead of failing it with the repeat's reason."""
    c = S.case("nyiso")  # a market that posts −μ (shadow_sign −1)
    spec = e1_spec(c.market)
    base = _canonical(c)
    odd = base.iloc[[0]].assign(constraint="ODD_MA", shadow_price=99.0)  # posts the other sign, marked below
    table = pd.concat([base, base.iloc[[1]], odd], ignore_index=True)    # base.iloc[1] twice: a repeated pair
    r = check_e1(c.market, spec, S.run_e0(c), table.assign(either_sign=table["constraint"] == "ODD_MA"))
    assert any("repeat in the table" in x for x in r.reasons), r.reasons
    assert not any("negative canonical" in x for x in r.reasons), r.reasons  # ODD_MA is marked; the repeat is +μ
    assert any("ODD_MA" in n and "either sign" in n for n in r.notes)


def test_an_unmarked_wrong_signed_repeat_still_fails_the_sign_test():
    """The sign test reads every unmarked row, a repeat included: a repeated pair whose second row posts the other
    sign is named both as a repeat and as a sign fault (the repeat is never summed into a smaller μ)."""
    c = S.case("nyiso")
    spec = e1_spec(c.market)
    base = _canonical(c)
    wrong = base.iloc[[1]].assign(shadow_price=-float(base.iloc[1]["shadow_price"]))  # same pair, other sign
    odd = base.iloc[[0]].assign(constraint="ODD_MA", shadow_price=99.0)
    table = pd.concat([base, wrong, odd], ignore_index=True)
    r = check_e1(c.market, spec, S.run_e0(c), table.assign(either_sign=table["constraint"] == "ODD_MA"))
    name = str(base.iloc[1]["constraint"])
    assert any("repeat in the table" in x for x in r.reasons), r.reasons
    reason = next(x for x in r.reasons if "negative canonical" in x)
    assert name in reason and "ODD_MA" not in reason


def test_a_repeat_at_an_interval_with_no_price_row_is_still_named_unpooled():
    """The repeat reason names every repeated pair of the table; the pooling of days (which leaves an earlier pooled
    day's repeats to that day) must not narrow it on an unpooled call. The repeat here is at an
    interval with no price row."""
    c = S.case("nyiso")
    base = _canonical(c)
    late = base.iloc[[0]].assign(interval_end=base["interval_end"].max() + pd.Timedelta(hours=5))
    r = check_e1(c.market, e1_spec(c.market), S.run_e0(c), pd.concat([base, late, late], ignore_index=True))
    assert any("repeat in the table" in x for x in r.reasons), r.reasons
