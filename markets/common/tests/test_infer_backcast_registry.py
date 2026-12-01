"""Regression tests of inference, the back-cast and the node registry: each test failed before the fix its docstring
describes. Synthetic data only (hand-built arrays and frames, tests/fixtures/markets_world.py)."""
from __future__ import annotations

import datetime as dt
import json
import subprocess
import sys

import numpy as np
import pandas as pd
import pytest

import schemas as S
from conftest import SANDBOX, sandbox_env
from chatlmp_markets.backcast import E1Spec, check_e1
from chatlmp_markets.infer import shift

FX_ROOT = SANDBOX / "fx-engine-infer"


def probe(code: str, plugins: str = "chatlmp_markets.plugin,fx_mkt_full") -> dict:
    env = sandbox_env(CHATLMP_PLUGINS=plugins, FX_MARKETS_ROOT=str(FX_ROOT))
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, timeout=600,
                       stdin=subprocess.DEVNULL)
    assert p.returncode == 0, p.stderr[-3000:]
    return json.loads(p.stdout.strip().splitlines()[-1])


# ---- a shift factor no binding value identifies -----------------------------------------------------------------------
# Two constraints, two locations, twelve intervals. K0 binds alone in intervals 0-5 with
# mu0 = 5, 10, 15, 20, 25, 30; K1 binds alone in 6-11 with mu1 = 4, 8, 12, 16, 20, 24. True shift factors:
# A = (0.3, -0.2), B = (-0.5, 0.4); congestion c = -(SF . mu).
MU0 = np.linspace(5, 30, 6)
MU1 = np.linspace(4, 24, 6)
TRUE = np.array([[0.3, -0.2], [-0.5, 0.4]])


def _toy() -> tuple[np.ndarray, np.ndarray]:
    M = np.zeros((12, 2))
    M[:6, 0] = MU0
    M[6:, 1] = MU1
    return np.column_stack([-(M @ TRUE[i]) for i in range(2)]), M


def test_a_factor_with_no_binding_value_at_its_location_is_not_identified():
    """`regress` diagnosed identifiability on the whole shadow-price matrix but fitted each location on its own
    rows, so a location with no value where a constraint binds got the minimum-norm factor 0.0 for it, reported as a
    confident "no sensitivity", with every factor said to be identified.

    Hand-solved. B has no value in intervals 0-5, the only ones where K0 binds. A is fitted on all twelve: K0 alone
    at t=0 gives c_A = -0.3 * 5 = -1.5, so SF_A,K0 = 1.5 / 5 = 0.3; K1 alone at t=6 gives c_A = 0.2 * 4 = 0.8, so
    SF_A,K1 = -0.2. B is fitted on 6-11, where K0's mu is 0 in every row: any SF_B,K0 fits them equally, so it is not
    identified (NaN, named in `unidentified_at`); K1 at t=6 gives c_B = -0.4 * 4 = -1.6, so SF_B,K1 = 0.4. The
    matrix over all twelve intervals still pins both constraints (`identifiability.unidentified` is empty).
    Prediction at t=0 (mu0 = 5): A = -1.5, B = unknown (it needs SF_B,K0); at t=6 (mu1 = 4): A = 0.8, B = -1.6,
    since a factor whose constraint does not bind contributes nothing, known or not."""
    Y, M = _toy()
    Y[:6, 1] = np.nan
    f = shift.regress(Y, M, ("K0", "K1"), ("A", "B"), train=np.ones(12, bool))
    assert np.isnan(f.sf[1, 0]), f"B's K0 factor reads {f.sf[1, 0]} with no value of B where K0 binds"
    assert f.unidentified_at == (("B", "K0"),)
    assert f.identifiability.unidentified == ()
    assert f.sf[0] == pytest.approx([0.3, -0.2]) and f.sf[1, 1] == pytest.approx(0.4)
    pred = f.predict(M[[0, 6]])
    assert pred[0, 0] == pytest.approx(-1.5) and np.isnan(pred[0, 1])
    assert pred[1] == pytest.approx([0.8, -1.6])
    assert np.isnan(f.residual[:6, 1]).all() and f.residual[6:, 1] == pytest.approx(np.zeros(6), abs=1e-9)
    table = f.table().set_index(["location", "constraint"]).sf
    assert np.isnan(table["B", "K0"]) and table["B", "K1"] == pytest.approx(0.4)


def test_a_location_with_no_value_at_all_has_no_identified_factor():
    """A location with no training value at all kept 0.0 for every factor. Hand-solved: B is missing in all
    twelve intervals, so neither of its factors is identified; A's are (0.3, -0.2) as in the toy above."""
    Y, M = _toy()
    Y[:, 1] = np.nan
    f = shift.regress(Y, M, ("K0", "K1"), ("A", "B"), train=np.ones(12, bool))
    assert np.isnan(f.sf[1]).all()
    assert f.unidentified_at == (("B", "K0"), ("B", "K1"))
    assert f.sf[0] == pytest.approx([0.3, -0.2])


def _e1_frame(Y: np.ndarray, M: np.ndarray) -> tuple[pd.DataFrame, pd.DataFrame]:
    t0 = dt.datetime(2026, 1, 5, 6, tzinfo=dt.timezone.utc)
    ivs = [t0 + dt.timedelta(hours=t) for t in range(len(Y))]
    canon = pd.DataFrame([{"interval_end": ivs[t], "location": loc, "area": "A", "congestion": Y[t, i]}
                          for t in range(len(Y)) for i, loc in enumerate(("A", "B")) if np.isfinite(Y[t, i])])
    cons = pd.DataFrame([{"interval_end": ivs[t], "constraint": k, "shadow_price": M[t, j]}
                         for t in range(len(M)) for j, k in enumerate(("K0", "K1")) if M[t, j] > 0])
    return canon, cons


def test_e1_names_the_factor_and_counts_the_value_it_cannot_predict():
    """Through E1: the unidentified factor read 0.0, so a held-out value of that location where the constraint
    binds was scored against a prediction of 0 and failed as a bad residual, not as a factor nothing identified.

    Hand-solved, the toy above, every interval binding: E1 holds out every fourth binding interval from the fourth,
    t = 3, 7, 11. B is missing in the training intervals where K0 binds (0, 1, 2, 4, 5) but published at t=3, held out,
    where c_B = 0.5 * 20 = 10. B's K0 factor is not identified, so that value cannot be predicted: it is counted in
    `congestion["unpredicted"]`, named in a note, and not scored. The five other held-out values are predicted
    exactly (A at 3, 7, 11: -6, 1.6, 4.8; B at 7, 11: -3.2, -9.6), so the check passes on them."""
    Y, M = _toy()
    Y[[0, 1, 2, 4, 5], 1] = np.nan
    canon, cons = _e1_frame(Y, M)
    r = check_e1(S.pjm().market, E1Spec(losses=False), canon, cons)
    assert r.ok is True, r.reasons
    assert r.congestion["unpredicted"] == 1 and r.congestion["n"] == 5, r.congestion
    assert np.isnan(r.fit.sf[1, 0]) and r.fit.unidentified_at == (("B", "K0"),)
    said = [n for n in r.notes if "B/K0" in n]
    assert said and "not identified" in said[0] and "1 held-out" in said[0], r.notes


def test_e1_with_nothing_it_can_predict_is_too_little_to_test():
    """Through E1, the limit: A carries no congestion (its factors are 0), and B is missing everywhere except
    t=3, held out, where K0 binds. The only held-out value carrying congestion needs B's K0 factor, which nothing
    identifies, so nothing tests the shift factors out of sample: a reason saying so (too little to test is not a
    pass), never a residual of 10 against a prediction of 0."""
    Y, M = _toy()
    Y[:, 0] = 0.0
    Y[[t for t in range(12) if t != 3], 1] = np.nan
    canon, cons = _e1_frame(Y, M)
    r = check_e1(S.pjm().market, E1Spec(losses=False), canon, cons)
    assert r.ok is False
    assert any("not identified" in x and "B/K0" in x for x in r.reasons), r.reasons
    assert not any("residual" in x and "worst B" in x for x in r.reasons), r.reasons


def test_markets_sf_reports_an_unidentified_factor_as_null():
    """Through `markets.sf`: on fx_full's first day, N07's prices are left out of every interval where C0 binds
    (as a missing or clipped price would leave them). N07's C0 factor then has no value that identifies it: the op
    printed it as 0.0, a confident "no sensitivity"; it is null, and the constraint names N07 among the locations
    whose factor is not identified."""
    got = probe("""
import json
import markets_world as W
from chatlmp.agent.ops import run_op

base_prices, base_vintage = W.FullData.prices, W.FullData.vintage
def prices(self, day, source=None):
    df = base_prices(self, day, source)
    if df is None:
        return df
    cons = self.constraints(day)
    at_c0 = set(cons.loc[cons.constraint == "C0", "interval_end"])
    return df[~((df.location == "N07") & df.interval_end.isin(at_c0))]
W.FullData.prices = prices
W.FullData.vintage = lambda self, what, day=None: {**base_vintage(self, what, day), "variant": "N07 unpriced at C0"}
print(json.dumps(run_op("markets.sf", {"market": "fx_full", "day": "2026-01-05", "constraint": "C0"})))
""")
    c0 = next(x for x in got["constraints"] if x["constraint"] == "C0")
    n07 = next(x for x in c0["sf"] if x["location"] == "N07")
    assert n07["sf"] is None, n07
    assert c0["unidentified_at"] == ["N07"], c0
    assert any("N07/C0" in n and "not identified" in n for n in got["notes"]), got["notes"]


# ---- a fixed aggregate's weights on every day its members or rule change -----------------------------------------------
def _nodes(*ids: str):
    from chatlmp_markets.nodes.registry import Node

    return [Node(n, "pnode", dt.date(2025, 1, 1), source="s") for n in ids]


def test_a_fixed_hub_whose_member_ends_warns_on_the_next_day():
    """The sum check ran only on membership start days, so a fixed hub whose member ended kept the other's
    weight with no warning. Hand-solved: hub H is fixed from 2026-01-01 with A 0.5 and B 0.5; B ends 2026-03-31. On
    2026-04-01 only A is in force: its weights sum to 0.5, so sum(w * LMP) is half the hub's price."""
    from chatlmp_markets.nodes.registry import Aggregate, Membership, NodeRegistry

    reg = NodeRegistry("x", _nodes("A", "B"), [Aggregate("H", "hub", "fixed", dt.date(2026, 1, 1), source="s")],
                       [Membership("H", "A", dt.date(2026, 1, 1), None, 0.5, "s"),
                        Membership("H", "B", dt.date(2026, 1, 1), dt.date(2026, 3, 31), 0.5, "s")])
    assert reg.warnings == ["aggregate H on 2026-04-01: fixed weights sum to 0.5, not 1"]
    assert reg.weights("H", dt.date(2026, 4, 1)) == {"A": 0.5}


def test_an_aggregate_that_turns_fixed_refuses_its_unweighted_members():
    """The rule "fixed needs a weight" was checked on a membership's start day only, so a hub `equal` in 2025 and
    `fixed` from 2026-01-01 kept its unweighted 2025 members, and weights() priced them at 1/n under the fixed rule.
    They are refused, naming the day the rule turns fixed (as a member that joins a fixed hub unweighted already is)."""
    from chatlmp_markets.nodes.registry import Aggregate, Membership, NodeRegistry, RegistryError

    aggs = [Aggregate("G", "hub", "equal", dt.date(2025, 1, 1), dt.date(2025, 12, 31), source="s"),
            Aggregate("G", "hub", "fixed", dt.date(2026, 1, 1), source="s")]
    with pytest.raises(RegistryError) as e:
        NodeRegistry("x", _nodes("A", "B"), aggs, [Membership("G", "A", dt.date(2025, 1, 1), source="s"),
                                                   Membership("G", "B", dt.date(2025, 1, 1), source="s")])
    msg = "\n".join(e.value.errors)
    assert "membership G/A from 2025-01-01: aggregate G is `fixed` and needs a weight (fixed from 2026-01-01" in msg
    assert "membership G/B" in msg and len(e.value.errors) == 2
    # the control: weighted members carried across the rule change load, and sum to 1 on the day it turns fixed
    reg = NodeRegistry("x", _nodes("A", "B"), aggs, [Membership("G", "A", dt.date(2025, 1, 1), None, 0.6, "s"),
                                                     Membership("G", "B", dt.date(2025, 1, 1), None, 0.4, "s")])
    assert reg.warnings == [] and reg.weights("G", dt.date(2026, 6, 1)) == {"A": 0.6, "B": 0.4}


def test_markets_nodes_says_a_fixed_hub_does_not_sum_to_one():
    """Through `markets.nodes`: the registry's warning reached no op. fx_full's registry with hub H (fixed, A 0.5 and
    B 0.5 from 2026-01-01, B ending 2026-03-31) asked on 2026-04-01: the result says H's weights sum to 0.5."""
    got = probe("""
import json
import markets_world as W
from chatlmp.agent.ops import run_op

folder = W.root() / "fixed-hub-nodes"
folder.mkdir(parents=True, exist_ok=True)
(folder / "nodes.csv").write_text("id,kind,name,station,kv,area,owner,lon,lat,effective_from,effective_to,source\\n"
                                  "A,pnode,A,,,,,,,2025-01-01,,s\\nB,pnode,B,,,,,,,2025-01-01,,s\\n")
(folder / "aggregates.csv").write_text("id,kind,rule,title,effective_from,effective_to,source\\nH,hub,fixed,Hub,2026-01-01,,s\\n")
(folder / "memberships.csv").write_text("aggregate,node,weight,effective_from,effective_to,source\\n"
                                        "H,A,0.5,2026-01-01,,s\\nH,B,0.5,2026-01-01,2026-03-31,s\\n")
base_vintage = W.FullData.vintage
W.FullData.nodes_dir = lambda self: folder
W.FullData.vintage = lambda self, what, day=None: {**base_vintage(self, what, day), "variant": "a member ends"}
print(json.dumps(run_op("markets.nodes", {"market": "fx_full", "day": "2026-04-01"})))
""")
    assert any("aggregate H" in n and "sum to 0.5" in n for n in got.get("notes", [])), got


# ---- a commitment the solver stopped short of optimality --------------------------------------------------------------
# HiGHS stops a MIP with an incumbent on its time limit, which depends on machine load. Its solution limit stops it the
# same way, deterministically: one improving solution, then stop ("Solution limit reached"). The tests use that.
STOP_EARLY = """
import chatlmp.engine.opf as opf
_base = opf.highs_instance
def _stop_early(d):
    h = _base(d)
    h.setOptionValue("mip_max_improving_sols", 1)
    return h
opf.highs_instance = _stop_early
"""


def test_a_commitment_stopped_early_records_its_gap(monkeypatch):
    """A commitment MIP stopped before optimality (a time limit on a loaded machine) gave the solver's last
    incumbent with only its status: neither the commitment nor E2's rows said how far from optimal it might be, and the
    commitment's notes said nothing. The relative gap is recorded (`InferredCommitment.mip_gap`, the rows'
    `commitment_gap`) and the commitment says it stopped. Solved to optimality, the gap is within `mip_rel_gap`."""
    import chatlmp.engine.opf as opf
    import masked_world as W
    from chatlmp_markets.backcast.commitment import InferenceOptions
    from chatlmp_markets.backcast.e2 import E2Model

    def run():
        model = E2Model(W.MaskedSource(W.masked_case()))
        day = model.days()[0]
        rows = model.run_hours("inferred", day, model.hours(day)[:2])
        return rows, model._last["inferred"][1]

    rows, solved = run()
    assert solved.ok and 0.0 <= solved.mip_gap <= InferenceOptions().mip_rel_gap + 1e-12
    assert rows[0]["commitment_gap"] == pytest.approx(solved.mip_gap)
    base = opf.highs_instance

    def stop_early(d):
        h = base(d)
        h.setOptionValue("mip_max_improving_sols", 1)
        return h

    monkeypatch.setattr(opf, "highs_instance", stop_early)
    rows, stopped = run()
    assert not stopped.ok and stopped.solver_status == "Solution limit reached"
    assert stopped.mip_gap > InferenceOptions().mip_rel_gap and rows[0]["commitment_gap"] == pytest.approx(stopped.mip_gap)
    assert any("Solution limit reached" in n and "gap" in n for n in stopped.notes), stopped.notes


def test_markets_backcast_gives_the_gap_of_a_commitment_stopped_early():
    """A commitment stopped early, through `markets.backcast`: hours priced on it were a reason naming only the status,
    so a reader could not tell a 0.4 % gap from a 40 % one. The reason gives the largest gap."""
    got = probe(STOP_EARLY + """
import json
from chatlmp.agent.ops import run_op
print(json.dumps(run_op("markets.backcast", {"market": "fx_masked", "rung": "E2", "limit": 7})))
""", plugins="chatlmp_markets.plugin,fx_mkt_masked")
    said = [r for r in got["reasons"] if "did not solve to optimality" in r]
    assert said and "Solution limit reached" in said[0], got["reasons"]
    assert "relative MIP gap up to" in said[0], said


# ---- the constraint library counts an interval once, across calls -----------------------------------------------------
def test_a_reobserved_interval_counts_once_across_calls_and_a_reload(tmp_path):
    """`observe` said repeated rows count once per interval but de-duplicated within one call only, so a saved
    library loaded and fed a day it already held (a re-run) counted that day again. Hand-solved: A binds once with
    mu 10, B once with mu 30. Mass 10 + 30 = 40, B's share 30 / 40 = 0.75. Feeding A's day again, in the same library
    or after a save and load, leaves A at 1 binding and mass 10, and B's share at 0.75 (not 2, 20 and 30 / 50 = 0.6).
    A new interval still counts: A binding again at a later hour with mu 5 gives 2 bindings, mass 15."""
    from chatlmp_markets.infer import ConstraintLibrary

    t1 = dt.datetime(2026, 1, 1, 1, tzinfo=dt.timezone.utc)
    t2 = dt.datetime(2026, 1, 2, 1, tzinfo=dt.timezone.utc)
    day1 = pd.DataFrame([{"interval_end": t1, "constraint": "A", "shadow_price": 10.0, "limit": 100.0}])
    day2 = pd.DataFrame([{"interval_end": t2, "constraint": "B", "shadow_price": 30.0, "limit": 200.0}])
    lib = ConstraintLibrary("x")
    lib.observe(day1)
    lib.observe(day2)
    lib.observe(day1)  # the same day again, same library
    assert (lib["A"].bindings, lib["A"].mass) == (1, 10.0)
    lib.save(tmp_path / "lib.json")
    again = ConstraintLibrary.load(tmp_path / "lib.json", "x")
    again.observe(day1)  # a re-run after a reload
    assert (again["A"].bindings, again["A"].mass) == (1, 10.0)
    assert again.coverage(["B"])["mass_share"] == pytest.approx(0.75)
    again.observe(pd.DataFrame([{"interval_end": t2, "constraint": "A", "shadow_price": 5.0, "limit": 100.0}]))
    assert (again["A"].bindings, again["A"].mass) == (2, 15.0)


# ---- money printed at the precision of the tolerance -------------------------------------------------------------------
def test_an_identity_reason_prints_a_sub_cent_tolerance():
    """E0 printed money to four decimals, so CAISO's identity tolerance of $0.00002 read "beyond $0.0000".
    CAISO's schema with that tolerance and one row's LMP raised by $5: the reason gives the tolerance as $0.000020
    (two significant digits) and the residual at the same precision."""
    from dataclasses import replace

    from chatlmp_markets.backcast import check_e0, e0_spec

    c = S.caiso()
    frame = c.frame.copy()
    frame.loc[frame.index[1], "LMP"] += 5.0
    rep = check_e0(c.market, replace(e0_spec(c.market), tolerance=2e-5, rounding=1e-5), frame)
    said = next(r for r in rep.reasons if r.startswith("identity"))
    assert "beyond $0.000020 " in said and "residual +5.000000" in said, said


def test_markets_backcast_keeps_a_sub_cent_bar_and_its_value():
    """Through `markets.backcast`: its bars and scores were rounded to four decimals, so an identity bar of
    $0.00002 printed as `le: 0.0` beside a `value: 0.0`. fx_full with that bar on E0's identity, each row's total
    written as the exact sum of its components and one row's total then off by $0.00001: the identity's largest
    residual is $0.00001, so the bar reads 2e-05 and its value 1e-05 (and so does the identity score's max)."""
    got = probe("""
import json
from dataclasses import replace
import markets_world as W
from chatlmp_markets.model import Rung
from chatlmp.agent.ops import run_op

base = W.full_market()
e0 = {**dict(base.ladder[0].config), "bars": {"identity": {"stat": "max", "le": 2e-5, "min_n": 1}}}
market = replace(base, ladder=(Rung("E0", "decomposition residual", "within $0.00002", config=e0), *base.ladder[1:]))
W.full_market = lambda: market
base_prices, base_vintage = W.FullData.prices, W.FullData.vintage
def prices(self, day, source=None):
    df = base_prices(self, day, source)
    if df is not None:
        df = df.copy()
        df["total_lmp_da"] = df.system_energy_price_da + df.marginal_loss_price_da + df.congestion_price_da
        df.loc[df.index[0], "total_lmp_da"] += 1e-5
    return df
W.FullData.prices = prices
W.FullData.vintage = lambda self, what, day=None: {**base_vintage(self, what, day), "variant": "total off by 1e-5"}
print(json.dumps(run_op("markets.backcast", {"market": "fx_full", "rung": "E0", "start": "2026-01-05", "days": 1})))
""")
    bar = next(b for b in got["bars"] if b["metric"] == "identity")
    assert bar["le"] == pytest.approx(2e-5) and bar["value"] == pytest.approx(1e-5, abs=1e-8), bar
    top = next(s for s in got["scores"] if s["metric"] == "identity" and s["hour_class"] == "all")
    assert top["max"] == pytest.approx(1e-5, abs=1e-8), top
