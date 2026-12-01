"""Regression tests for two reading faults in this package's ops and parsers: a penalty flag given as text and a
repeated binding row. Each failed on the code before its change. Synthetic data only."""
from __future__ import annotations

import json
import subprocess
import sys
from dataclasses import replace

import pandas as pd
import pytest

import schemas as S
from conftest import SANDBOX, sandbox_env


# ---- a posted penalty flag given as text ---------------------------------------------------------------------------
PLUGINS = "chatlmp_markets.plugin,fx_mkt_full"


def _probe(code: str) -> dict:
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=300,
                       env=sandbox_env(CHATLMP_PLUGINS=PLUGINS, FX_MARKETS_ROOT=str(SANDBOX / "fixture-markets")),
                       stdin=subprocess.DEVNULL)
    assert p.returncode == 0, p.stderr[-3000:]
    return json.loads(p.stdout.strip().splitlines()[-1])


@pytest.mark.parametrize("flag,want", [("N", 0), ("False", 0), ("0", 0), ("Y", "all")])
def test_a_text_penalty_flag_is_parsed_not_taken_as_true(flag, want):
    doc = _probe(rf"""
import json
import markets_world
from chatlmp.agent.ops import Ctx, get, validate
real = markets_world.FullData.constraints
def flagged(self, day):
    df = real(self, day)
    return None if df is None else df.assign(penalty_priced={flag!r})
markets_world.FullData.constraints = flagged
op = get("markets.constraints")
out = op.fn(validate(op, {{"market": "fx_full", "day": "2026-01-05"}}), Ctx())
print(json.dumps({{"flagged": out["penalty_priced_rows"], "rows": out["binding_rows"]}}))
""")
    expect = doc["rows"] if want == "all" else want
    assert doc["flagged"] == expect, f"the posted flag {flag!r} flagged {doc['flagged']} of {doc['rows']} rows"


# ---- a repeated binding row is refused, not summed -----------------------------------------------------------------
def test_a_second_run_of_one_constraint_and_hour_is_refused_not_summed():
    c = S.case("ieso")
    cons = c.constraints
    binding = cons[cons["shadow_price"] != 0]
    again = binding.iloc[:6]  # one constraint's hours posted a second time (IESO's RunNo 2)
    r = S.run_e1(replace(c, constraints=pd.concat([cons, again], ignore_index=True)))
    assert not r.ok
    text = " ".join(r.reasons)
    assert "repeat" in text and str(again.iloc[0]["constraint"]) in text, r.reasons
    assert S.run_e1(c).ok  # the same day without the repeat passes


def test_the_shared_shadow_matrix_refuses_a_repeated_row():
    from chatlmp_markets.infer.panel import shadows
    t = pd.Timestamp("2026-11-01 22:00", tz="UTC")
    rows = pd.DataFrame({"interval_end": [t, t], "constraint": ["C1", "C1"], "shadow_price": [-16.1, -16.1]})
    with pytest.raises(ValueError, match="C1"):
        shadows(rows, [t])
    assert shadows(rows.iloc[:1], [t]).values[0, 0] == pytest.approx(-16.1)
