"""A parameter value that is not a finite number is refused where it is read (`params/reader.py`,
`model/dated.py`): a missing or unreadable input is never used as if it were a number."""
from __future__ import annotations

import datetime as dt
import subprocess
import sys

import pytest

from conftest import sandbox_env

import markets_world as MW

HEADER = "key,value,unit,effective_from,effective_to,doc,version,section,url,confidence,note\n"


@pytest.mark.parametrize("value", ["1e999", "-1e999", '"[1, NaN]"', '"{""a"": Infinity}"', '"[1e999]"'])
def test_a_non_finite_parameter_value_is_refused_at_load(tmp_path, value):
    """Starts: a typo writes 1e999 (or JSON NaN) in a parameter table. Exposed by: `parse_value`
    turning it into inf or nan. Seen: an infinite penalty band resolves silently; `params validate` says nothing."""
    from chatlmp_markets.params import ParamError, load

    (tmp_path / "caps.csv").write_text(HEADER + f"penalty.band,{value},$/MWh,2020-01-01,,Doc,1,2,,high,\n")
    with pytest.raises(ParamError, match="finite"):
        load(tmp_path, market="fx")
    p = subprocess.run([sys.executable, "-m", "chatlmp_markets.params", "validate", str(tmp_path)], capture_output=True,
                       text=True, env=sandbox_env(), timeout=120, stdin=subprocess.DEVNULL)
    assert p.returncode == 1 and "finite" in p.stdout + p.stderr


def test_a_keyed_number_that_is_not_finite_is_refused_where_it_is_resolved():
    """The second half: `model.dated` read a keyed number by its type only, so a table built from records (not
    from a CSV) could resolve an infinite penalty band."""
    from chatlmp_markets.model import Citation, ModelError, Param
    from chatlmp_markets.model.dated import resolve
    from chatlmp_markets.params import ParamTable

    p = Param(market="fx_dated", key="penalty.vrl.price", value=float("inf"), effective_from=dt.date(2020, 1, 1),
              effective_to=None, cite=Citation("Doc", "1", "2", None), confidence="high", note="", unit="$/MWh")
    with pytest.raises(ModelError, match="finite"):
        resolve(MW.dated_market(), ParamTable("fx_dated", [p]), dt.date(2026, 1, 5))


def test_finite_numbers_and_text_still_load(tmp_path):
    from chatlmp_markets.params import load

    (tmp_path / "caps.csv").write_text(HEADER + "a,1e3,$/MWh,2020-01-01,,Doc,1,2,,high,\n"
                                                '"b","[1, 2.5]",,2020-01-01,,Doc,1,2,,high,\n'
                                                "c,NaN,,2020-01-01,,Doc,1,2,,high,\n")
    t = load(tmp_path, market="fx")
    d = dt.date(2021, 1, 1)
    assert t.value("a", d) == 1000.0 and tuple(t.value("b", d)) == (1, 2.5) and t.value("c", d) == "NaN"
