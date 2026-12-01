"""How a result says pass or fail: every check here could not fail, or said pass when nothing was checked, before the
change its docstring describes. A check that enforced nothing now reports `ok: null` ("not checked"), never
`ok: true`; a check with evidence passes or fails on it. Synthetic data only (tests/fixtures/verdict_world.py,
schemas.py, masked_world.py, network_world.py)."""
from __future__ import annotations

import json
import subprocess
import sys
from dataclasses import replace

import numpy as np
import pandas as pd
import pytest

import schemas as S
from conftest import SANDBOX, sandbox_env
from chatlmp_markets.backcast import Bar, E1Spec, check_e0, check_e1, e0_spec, from_rows, score
from chatlmp_markets.infer import shift

PLUGINS = ("chatlmp_markets.plugin,fx_mkt_full,fx_mkt_vquiet,fx_mkt_vcut,fx_mkt_vflaky,fx_mkt_vnobar,fx_mkt_gapped,"
           "fx_mkt_masked")
FX_ROOT = SANDBOX / "fx-verdict"
D1, D2 = "2026-01-05", "2026-01-06"


def _env() -> dict:
    return sandbox_env(CHATLMP_PLUGINS=PLUGINS, FX_MARKETS_ROOT=str(FX_ROOT))


def cli(*args: str) -> dict:
    p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", *args], capture_output=True, text=True, env=_env(),
                       timeout=600, stdin=subprocess.DEVNULL)
    assert p.returncode == 0, f"{args}: exit {p.returncode}\n{p.stdout[-2000:]}\n{p.stderr[-2000:]}"
    return json.loads(p.stdout.strip().splitlines()[-1])


def probe(code: str) -> dict:
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=_env(), timeout=600,
                       stdin=subprocess.DEVNULL)
    assert p.returncode == 0, p.stderr[-3000:]
    return json.loads(p.stdout.strip().splitlines()[-1])


def _all(doc: dict, metric: str) -> dict | None:
    return next((s for s in doc.get("scores", []) if s["metric"] == metric and s["hour_class"] == "all"), None)


def _frame(metric_errors: dict[str, list[float]], rung: str = "E2") -> pd.DataFrame:
    return pd.concat([pd.DataFrame({"rung": rung, "metric": m, "hour_class": "normal", "error": e})
                      for m, e in metric_errors.items()], ignore_index=True)


# ---- the scoreboard: no bar, an ungated metric, the bias bar, an empty board ---------------------------------------
def test_a_scoreboard_with_no_bar_is_not_checked():
    """`Scoreboard.ok` was `all([])`, so errors of a million passed with no bar at all."""
    sb = score(_frame({"lambda:A": [1e6] * 30}), "toy", [])
    assert sb.ok is None
    assert sb.to_json()["ok"] is None and sb.reasons == []
    assert "not checked" in sb.to_markdown()


def test_a_metric_no_bar_covers_is_named():
    """A rung with a bar on one metric passed every other metric unread; the board now names them."""
    sb = score(_frame({"lambda:A": [0.1] * 30, "loss_heldout": [5.4] * 30}, rung="E1"), "toy",
               [Bar("E1", "lambda:*", "median", 1.0)])
    assert sb.ok is True
    assert sb.ungated == ["E1 loss_heldout"]
    assert sb.to_json()["ungated"] == ["E1 loss_heldout"]


def test_a_bias_bar_bounds_the_size_of_the_bias():
    """The bias is the signed mean and was tested as v <= le, so a $50 underprediction passed a $0.50 bar."""
    bar = [Bar("E2", "lambda:A", "bias", 0.5)]
    assert score(_frame({"lambda:A": [-50.0] * 30}), "toy", bar).ok is False
    assert score(_frame({"lambda:A": [50.0] * 30}), "toy", bar).ok is False
    assert score(_frame({"lambda:A": [-0.2] * 30}), "toy", bar).ok is True


def test_an_empty_scoreboard_answers_its_statistics():
    """A board over nothing scored raised AttributeError on `stat`, and read ok."""
    sb = score(pd.DataFrame(columns=["rung", "metric", "hour_class", "error"]), "toy", [])
    assert sb.stat("E2", "lambda:A") is None
    assert sb.ok is None


# ---- markets.backcast: what its `ok` says --------------------------------------------------------------------------
@pytest.fixture(scope="module")
def docs() -> dict:
    """Every op result these tests read, each from its own CLI process, the way an agent runs them."""
    runs = {
        "nobar_e2": ("markets", "backcast", "--market", "fx_vnobar", "--rung", "E2", "--start", D1, "--days", "1"),
        "nobar_e2_d2": ("markets", "backcast", "--market", "fx_vnobar", "--rung", "E2", "--start", D2, "--days", "1"),
        "full_e2_early": ("markets", "backcast", "--market", "fx_full", "--rung", "E2", "--start", "2025-12-01",
                          "--days", "36"),
        "quiet_e1": ("markets", "backcast", "--market", "fx_vquiet", "--rung", "E1", "--start", D1, "--days", "1"),
        "offhold_e1": ("markets", "backcast", "--market", "fx_vquiet", "--rung", "E1", "--start", D2, "--days", "1"),
        "quiet_e1_2d": ("markets", "backcast", "--market", "fx_vquiet", "--rung", "E1", "--start", D1, "--days", "2"),
        "quiet_sf": ("markets", "sf", "--market", "fx_vquiet", "--day", D1, "--limit", "1"),
        "full_e1": ("markets", "backcast", "--market", "fx_full", "--rung", "E1", "--days", "2"),
        "gapped_e1": ("markets", "backcast", "--market", "fx_gapped", "--rung", "E1", "--days", "1"),
        "cut_e0": ("markets", "backcast", "--market", "fx_vcut", "--rung", "E0", "--start", D1, "--days", "1"),
        "flaky_e0": ("markets", "backcast", "--market", "fx_vflaky", "--rung", "E0", "--days", "2"),
    }
    return {k: cli(*v) for k, v in runs.items()}


def test_a_rung_no_bar_gates_reads_not_checked(docs):
    """E2 with no bar answered `ok: true` at an error of 100 in every hour, with
    reasons, notes and bars all empty; an agent reading the leading fields reported a pass."""
    doc = docs["nobar_e2"]
    assert _all(doc, "price")["median"] == pytest.approx(100.0)
    assert doc["ok"] is None and doc["reasons"] == [] and doc["bars"] == []
    assert doc["checked"] == []
    assert "E2 price" in doc["ungated"]
    assert doc["notes"][0].startswith("not checked")
    assert list(doc).index("ok") < list(doc).index("checked") < list(doc).index("scores")


def test_a_passing_rung_says_what_it_checked(docs):
    """`ok: true` with `bars: []` could not tell a passed check from none; E1 now names the checks it enforced."""
    doc = docs["full_e1"]
    assert doc["ok"] is True, doc["reasons"]
    assert doc["bars"] == [] and "E1 congestion" in doc["checked"]
    assert not any(x.startswith("E1 congestion_heldout") for x in doc["ungated"]), doc["ungated"]


def test_an_hour_priced_on_a_time_limited_commitment_is_a_reason(docs):
    """Hours whose commitment stopped at its time limit were scored as ordinary hours, with no reason."""
    doc = docs["nobar_e2_d2"]
    assert doc["ok"] is False
    assert any("commitment" in r and "Time limit reached" in r for r in doc["reasons"]), doc["reasons"]


def test_an_e2_window_that_moved_says_so(docs):
    """E2 given --start before the first day scored a later day with no note; E0 and E1 said it. The window no
    longer moves at all (`--start D --days N` is N calendar days from D), so the day asked is listed as without data and
    nothing later is scored in its place; the note still says what the window found. A window holding no day with data
    at all is `not_found`, so this window runs 36 calendar days, from 2025-12-01 to D1, the hour model's first day: it
    scores D1 only and lists the 35 before."""
    doc = docs["full_e2_early"]
    assert doc["days"] == [D1], doc
    without = [d["day"] for d in doc["days_without_data"]]
    assert len(without) == 35 and without[0] == "2025-12-01" and without[-1] == "2026-01-04", without
    assert all("before the first day" in d["reason"] for d in doc["days_without_data"])
    assert doc["ok"] is False
    assert any(n.startswith("from 2025-12-01") for n in doc["notes"]), doc["notes"]


def test_days_not_scored_are_a_reason(docs):
    """A day whose provider failed went to days_without_data and never into reasons, so `ok` stayed true over
    the one day scored."""
    doc = docs["flaky_e0"]
    assert doc["days"] == [D1] and [d["day"] for d in doc["days_without_data"]] == [D2]
    assert doc["ok"] is False
    assert any("1 of 2 days" in r for r in doc["reasons"]), doc["reasons"]


def test_a_cancelled_backcast_is_not_ok_and_says_partial_first():
    """A cancelled job set `partial` but kept `ok: true`, and `partial` was not among the fields read first."""
    got = probe("""
import json
from chatlmp.agent.ops import Ctx, get, validate
from chatlmp_markets.commands.common import READ_FIRST
op = get("markets.backcast")
calls = []
def cancelled():
    calls.append(1)
    return len(calls) > 1
out = op.fn(validate(op, {"market": "fx_full", "rung": "E0", "days": 2}), Ctx(cancelled=cancelled))
print(json.dumps({"ok": out["ok"], "partial": out.get("partial"), "reasons": out["reasons"], "first": list(READ_FIRST),
                  "order": list(out)}))
""")
    assert got["partial"] is True and got["ok"] is False
    assert any("cancelled" in r for r in got["reasons"])
    assert "partial" in got["first"]
    assert got["order"].index("partial") < got["order"].index("scores")


def test_a_day_cut_to_one_row_fails_e0(docs):
    """A price file cut to its first row passed E0 (`ok: true` over one location-interval)."""
    doc = docs["cut_e0"]
    assert doc["ok"] is False
    assert any("coverage" in r for r in doc["reasons"]), doc["reasons"]


def test_coverage_against_the_days_intervals():
    """E0 reports the intervals a day has against those it should have, and fails when most are missing."""
    c = S.pjm()
    spec = e0_spec(c.market)
    ivs = sorted(c.frame.interval_end.unique())[:24]
    day = c.frame[c.frame.interval_end.isin(ivs)]
    whole = check_e0(c.market, spec, day, aggregates=c.aggregates, day=ivs[0].date())
    assert whole.ok, whole.reasons
    assert whole.coverage["intervals"] == 24 and whole.coverage["expected_intervals"] == 24
    cut = check_e0(c.market, spec, day[day.interval_end.isin(ivs[:6])], aggregates=c.aggregates, day=ivs[0].date())
    assert not cut.ok and any("coverage" in r and "6 of 24" in r for r in cut.reasons), cut.reasons
    # a file thinned evenly cannot set its own yardstick: a gap longer than an hour is read as a thinned hourly file
    for kept, n in ((ivs[::4], 6), ([ivs[0], ivs[-1]], 2)):
        thin = check_e0(c.market, spec, day[day.interval_end.isin(kept)], aggregates=c.aggregates, day=ivs[0].date())
        assert not thin.ok and any(f"{n} of 24 intervals of 60 minutes" in r for r in thin.reasons), thin.reasons
    half = check_e0(c.market, spec, day[day.interval_end.isin(ivs[::2])], aggregates=c.aggregates, day=ivs[0].date())
    assert half.ok and any("12 of 24 intervals" in n for n in half.notes), half.notes


# ---- E1: what its congestion check tests ---------------------------------------------------------------------------
def test_e1_on_a_day_nothing_binds_is_not_checked(docs):
    """With no constraint binding, the held-out congestion was zero against zero and E1 passed on every
    location; `markets sf` said so in a note and `markets backcast` said nothing."""
    doc = docs["quiet_e1"]
    assert doc["ok"] is None, (doc["reasons"], doc["notes"])
    assert any("not checked" in n and "no constraint binds" in n for n in doc["notes"]), doc["notes"]
    assert _all(doc, "congestion_heldout") is None
    sf = docs["quiet_sf"]
    assert sf["ok"] is None and sf["congestion"]["scope"] == "none"


def test_e1_holds_out_binding_hours(docs):
    """The fixed hold-out (every fourth hour) held out only hours where nothing bound, so the residual was zero
    whatever the fit; on a day whose congestion no shift factor explains E1 passed with median $0."""
    doc = docs["offhold_e1"]
    assert doc["ok"] is False, doc["notes"]
    assert any("congestion" in r and "held-out" in r for r in doc["reasons"]), doc["reasons"]
    assert _all(doc, "congestion_heldout")["median"] > 1.0


def test_the_hold_out_is_drawn_among_binding_intervals():
    """The held-out intervals of a day are every fourth binding interval (and every fourth of the others)."""
    import verdict_world as V

    c = V.quiet_case()
    day = c.frame[c.frame.interval_end.isin(c.world.intervals[24:])]
    cons = c.constraints[c.constraints.interval_end.isin(c.world.intervals[24:])]
    e0 = check_e0(c.market, e0_spec(c.market), day)
    r = check_e1(c.market, E1Spec(), e0, cons)
    held = ~r.fit.train
    binding = np.isin(np.asarray(sorted(day.interval_end.unique()), dtype=object), cons.interval_end.unique())
    assert binding.sum() == 12 and held[binding].sum() == 3  # every fourth of the twelve binding hours
    assert held[~binding].sum() == 3                          # and of the twelve others
    assert r.congestion["heldout_intervals"] == 3 and r.ok is False


def test_e1_scores_the_congested_observations():
    """Held-out rows with no congestion and no predicted congestion are exactly zero and diluted the median, so
    a fit wrong at the few congested locations passed both bars."""
    w = S.world(seed=31, n=200, k=1, T=48)
    w.sf[:] = 0.0
    w.sf[1, 0] = 0.4                            # one location of 200 sees the constraint
    w.mu[:, 0] = np.where(np.arange(48) % 2 == 1, np.round(np.linspace(20, 80, 48), 2), 0.0)
    w.ell[:] = 0.0
    cong = w.congestion()
    held = np.flatnonzero(w.mu[:, 0] > 0)[3::4]
    cong[held, 1] *= -1.0                       # the network moved in the held-out hours: the fitted factor is wrong
    E = w.energy()
    s = "da_hrl_lmps"
    m = S.pjm().market
    cols = {"system_energy_price_da": E, "marginal_loss_price_da": 0.0 * E, "congestion_price_da": cong,
            "total_lmp_da": E + cong}
    frame = S._frame(w, cols)
    e0 = check_e0(m, e0_spec(m), frame)
    r = check_e1(m, E1Spec(losses=False), e0, S._constraints(w))
    assert r.congestion["max"] > 30.0
    assert not r.ok and any("congestion" in x and "median" in x for x in r.reasons), r.reasons
    assert r.congestion["n"] < 50 and r.congestion["trivial"] > 1000


def test_a_window_says_on_how_many_days_e1_tested_anything(docs):
    """At window level: a window whose E1 tested its congestion on some days only says how many, first."""
    doc = docs["quiet_e1_2d"]
    assert doc["days"] == [D1, D2] and doc["ok"] is False  # the second day is tested, and fails
    assert doc["notes"][0].startswith("E1's congestion check had something to test on 1 of the 2 days"), doc["notes"]


def test_a_bar_that_passed_is_not_called_absent():
    """When E1 tested nothing but a bar on another metric passed, the result is still not checked, and
    it names the bar rather than saying no bar applies."""
    got = probe("""
import json
from chatlmp.agent.ops import run_op
from chatlmp_markets.backcast import Bar
from chatlmp_markets.commands import markets as M
M._bars = lambda m, rung, source: [Bar("E1", "loss_*", "p99", 1.0)]
print(json.dumps(run_op("markets.backcast", {"market": "fx_vquiet", "rung": "E1", "start": "2026-01-05", "days": 1})))
""")
    assert got["ok"] is None and [b["ok"] for b in got["bars"]] == [True]
    assert "bar E1 loss_* p99" in got["checked"]
    assert got["notes"][0].startswith("not checked") and "no bar applies" not in got["notes"][0]


def test_a_bar_on_a_fitted_metric_follows_it():
    """A ladder bar written on a fitted metric's own name still finds it under fitted:, instead of failing on
    zero scored errors."""
    got = probe("""
import json
from chatlmp.agent.ops import run_op
from chatlmp_markets.backcast import Bar
from chatlmp_markets.commands import markets as M
M._bars = lambda m, rung, source: [Bar("E2", "generation:*", "max", 1e12, min_n=1)]
print(json.dumps(run_op("markets.backcast", {"market": "fx_masked", "rung": "E2"})))
""")
    bar = got["bars"][0]
    assert bar["metric"] == "fitted:generation:*" and bar["n"] > 0 and bar["ok"] is True, got["bars"]


def test_backcast_carries_e1_notes(docs):
    """`markets backcast` kept E1's reasons and dropped its notes, which `markets sf` shows."""
    doc = docs["gapped_e1"]
    assert any("DNI_LIMIT left out" in n and n.startswith("2026-") for n in doc["notes"]), doc["notes"]


def test_too_few_binding_intervals_to_hold_out_is_a_reason():
    """The base's own rule: constraints that bind too few times to hold any of them out leave the shift
    factors untested, which is too little to test, not a pass (and not "nothing to test")."""
    c = S.case("pjm")
    ivs = sorted(c.frame.interval_end.unique())[1:4]  # three intervals, each with a binding constraint
    frame, cons = c.frame[c.frame.interval_end.isin(ivs)], c.constraints[c.constraints.interval_end.isin(ivs)]
    r = check_e1(c.market, E1Spec(allow_unidentified=True), check_e0(c.market, e0_spec(c.market), frame), cons)
    assert r.ok is False and any(x.startswith("holdout: only 3 of 3 intervals") for x in r.reasons), r.reasons
    asked = check_e1(c.market, E1Spec(holdout_every=1), S.run_e0(c), c.constraints)  # in sample by the market's choice
    assert asked.ok is True and "congestion" in asked.checked and asked.congestion["scope"] == "in-sample"


def test_an_in_sample_loss_residual_is_labelled_in_sample():
    """With nothing held out, the loss residual was still scored as `loss_heldout`."""
    c = S.case("pjm")
    e0 = S.run_e0(c)
    r = check_e1(c.market, E1Spec(holdout_every=1), e0, c.constraints)
    metrics = set(r.errors.metric)
    assert "loss_insample" in metrics and "loss_heldout" not in metrics
    assert r.loss["scope"] == "in-sample"


def test_report_only_checks_are_scored_never_a_reason():
    """A market that wanted a residual reported but not barred had to set its bar to 1e9, so
    the same residuals passed one market's E1 and failed another's. `report_only` names such checks; a rung whose
    defining check is report-only is not checked."""
    c = S.case("pjm")
    canon = S.run_e0(c).canonical.copy()
    noise = np.random.default_rng(4).uniform(-1.0, 1.0, len(canon))
    canon["congestion"] += np.where(canon["congestion"].abs() > 0, noise, 0.0)  # what no shift factor explains
    strict = check_e1(c.market, E1Spec(), canon, c.constraints)
    assert strict.ok is False and any(x.startswith("congestion:") for x in strict.reasons)
    lax = check_e1(c.market, E1Spec.from_config({"report_only": ["congestion", "losses"]}), canon, c.constraints)
    assert lax.reasons == () and lax.ok is None
    assert any(n.startswith("congestion: report-only") for n in lax.notes), lax.notes
    with pytest.raises(ValueError, match="report_only"):
        E1Spec(report_only=("bias",))


def test_projection_is_tested_on_held_out_intervals():
    """The minimum-norm projection reproduces every value it is fitted on, and E1 scored it in sample: random
    shift factors that change every hour passed with a residual of $0."""
    rng = np.random.default_rng(1)
    w = S.world(seed=1, n=6, k=30, T=24, loss=False)
    mu = rng.uniform(5, 50, (24, 30)) * (rng.random((24, 30)) < 0.5)
    w.mu = np.round(mu, 2)
    sf_t = rng.uniform(-1, 1, (24, 6, 30))
    cong = -np.einsum("tk,tnk->tn", w.mu, sf_t)
    E = w.energy()
    m = S.pjm().market
    cols = {"system_energy_price_da": E, "marginal_loss_price_da": 0.0 * E, "congestion_price_da": cong,
            "total_lmp_da": E + cong}
    e0 = check_e0(m, e0_spec(m), S._frame(w, cols))
    prior = pd.DataFrame({"location": ["N00"], "constraint": ["C0"], "sf": [0.0]})
    r = check_e1(m, E1Spec(method="projection", losses=False), e0, S._constraints(w), prior=prior)
    assert r.congestion["scope"] == "held-out"
    assert r.ok is False and any("congestion" in x for x in r.reasons), r.summary()
    assert r.fit.exact  # the shipped projection still reproduces every interval


def test_a_factor_left_at_its_prior_is_named():
    """The projection counted pinned directions on the whole matrix, so a location with no value where a
    constraint binds kept its prior factor while the report said every direction was pinned."""
    T = 12
    M = np.zeros((T, 2))
    M[:6, 0] = np.linspace(5, 30, 6)
    M[6:, 1] = np.linspace(4, 24, 6)
    true = np.array([[0.3, -0.2], [-0.5, 0.4]])
    Y = np.column_stack([-(M @ true[i]) for i in range(2)])
    Y[:6, 1] = np.nan
    prior = np.array([[0.1, -0.1], [-0.1, 0.1]])
    f = shift.project(prior, Y, M, ("K0", "K1"), ("A", "B"))
    assert f.left_at_prior == (("B", "K0"),)
    assert f.sf[1, 0] == pytest.approx(-0.1)


# ---- E2: what its aggregates and its price errors measure ------------------------------------------------------------
def test_e2_marks_the_aggregates_its_inference_was_fitted_to():
    """E2 scored generation, capacity and reserves against the published figures its commitment inference was
    fitted to, unmarked, so a near-zero error read as model skill."""
    import masked_world as W
    from chatlmp_markets.backcast.e2 import E2Model, E2Options

    model = E2Model(W.MaskedSource(W.masked_case()))
    fitted = model.fitted_metrics("inferred")
    assert {"generation:*", "capacity_available:*", "reserves:*"} <= set(fitted)
    assert model.fitted_metrics("all_on") == ()
    assert "capacity_available:*" not in E2Model(W.MaskedSource(W.masked_case()), variants={
        "inferred": E2Options(inference=replace(E2Options().inference, fit_capacity=False))}).fitted_metrics("inferred")


def test_markets_backcast_names_fitted_metrics():
    """Through the op, fitted aggregates are scored under `fitted:` and said to measure the fit."""
    got = probe("""
import json
from chatlmp.agent.ops import run_op
print(json.dumps(run_op("markets.backcast", {"market": "fx_masked", "rung": "E2", "limit": 1000})))
""")
    metrics = {s["metric"] for s in got["scores"]}
    assert any(x.startswith("fitted:generation:") for x in metrics) and not any(x.startswith("generation:") for x in metrics)
    assert any(n.startswith("fitted:") and "fit" in n for n in got["notes"]), got["notes"]


def test_net_interchange_is_not_scored_where_generation_was_fitted_from_it():
    """Where generation is unpublished the inference fits demand + net interchange, and net interchange was
    then scored as model generation − demand: the fit, not an out-of-sample read."""
    import masked_world as W
    from chatlmp_markets.backcast.commitment import infer_commitment, score_aggregates
    from chatlmp_markets.backcast.masked import SupplyMap

    case = W.masked_case()
    pub = case.published.copy()
    pub["net_interchange"] = pub["generation"] - pub["demand"]
    pub["generation"] = np.nan
    got = infer_commitment(case.stack, pub, SupplyMap.of(case.areas, None, case.stack), products=(W.SPIN,))
    frame = score_aggregates(got, pub, lambda h: "normal")
    assert not any(m.startswith("net_interchange:") for m in frame.metric), sorted(set(frame.metric))
    assert any("net_interchange" in n and "fitted" in n for n in got.notes), got.notes


def test_hours_the_model_priced_at_its_cap_are_counted():
    """A model short of supply priced 43% of hours at the cap and the median read inside target; nothing in
    the rows or the result marked those hours."""
    import masked_world as W
    from chatlmp_markets.backcast.e2 import E2Model, E2Options

    case = W.masked_case()
    starved = replace(case, demand={h: {a: v * 3.0 for a, v in d.items()} for h, d in case.demand.items()})
    model = E2Model(W.MaskedSource(starved), variants={"all_on": E2Options(commitment="all_on")}, default_variant="all_on")
    rows = pd.DataFrame(model.run_hours("all_on", starved.day, list(starved.hours)))
    at = rows[[c for c in rows if c.startswith("at_cap:")]]
    assert len(at.columns) == len(case.areas)
    assert at.to_numpy().any()
    sb_rows = from_rows(rows, "E2", model.scored_metrics(), "hour_class")
    assert len(sb_rows)


def test_from_rows_leaves_out_hours_that_did_not_solve():
    """`from_rows` scored every row whatever its solve status, while the op said such hours were left out."""
    rows = pd.DataFrame({"hour": [1, 2, 3], "hour_class": "normal", "solve_status": ["Optimal", "Infeasible", "Optimal"],
                         "lam:A": [10.0, 2000.0, 12.0], "pub_lam:A": [10.5, 30.0, 12.5]})
    got = from_rows(rows, "E2", {"lambda:A": ("lam:A", "pub_lam:A")})
    assert len(got) == 2 and got.error.abs().max() == pytest.approx(0.5)


# ---- the network calibration ---------------------------------------------------------------------------------------
NO_NETWORK = "the network package (or its test fixtures) is not in this tree yet"


def _network():
    return pytest.importorskip("chatlmp_markets.network", reason=NO_NETWORK)


def _network_world():
    _network()
    return pytest.importorskip("network_world", reason=NO_NETWORK)


def _pair(key, element, branch):
    net = _network()
    return net.Pair(key, element, branch, 1.0, (), np.arange(10), np.zeros(10))


def test_the_hold_out_never_splits_one_monitored_branch():
    """The hold-out drew elements, and a constraint published without an element name is its own element, so
    one branch under several contingencies landed on both sides of the split."""
    net = _network()

    pairs = [_pair(f"k{b}|c{c}", f"k{b}|c{c}", b) for b in range(6) for c in range(3)]
    split = False
    for seed in range(20):
        tr, te, _ = net.holdout_split(pairs, net.Method(holdout=0.3, seed=seed))
        train_b, test_b = {pairs[i].branch for i in tr}, {pairs[i].branch for i in te}
        split |= bool(train_b & test_b)
        assert len(te) > 0
    assert not split


def test_a_fit_that_did_not_converge_is_not_tiered_calibrated():
    """The fit returned its last iterate whatever the optimiser said, and every branch it moved was tiered
    `calibrated`."""
    nw = _network_world()
    net = _network()

    w = nw.build("offset")
    res = net.calibrate(w.case, nw.Adapter(w), method=net.Method(maxiter=2))
    assert res.summary["fit"]["shipped"]["success"] is False
    assert int(res.calibrated.sum()) == 0 and not (res.tier == "calibrated").any()
    assert "converge" in res.summary["withheld"]


def test_the_pair_table_reports_held_out_pairs_from_the_fit_that_did_not_see_them():
    """A pair marked held out was reported from the fit on every pair, as a standard deviation, while the
    summary's held-out figures came from the fit without it and removed the mean only for an offset reference."""
    nw = _network_world()
    net = _network()
    from chatlmp_markets.network.calibrate import fill_references, fit_identified, holdout_split, pair_metrics, setup

    w = nw.build("load")
    res = net.calibrate(w.case, nw.Adapter(w))
    method = net.Method()
    pairs = fill_references([p for p in w.pairs if len(p.buses) >= method.min_buses], w.reference)
    obj, group, sig_g, sourced = setup(w.case, pairs, method=method)
    tr, te, _ = holdout_split(pairs, method)
    th_cv = fit_identified(obj, sig_g, sourced, tr)[0]
    by_key = {r["key"]: r for r in res.pair_rows}
    for i in te:
        row = by_key[pairs[i].key]
        assert row["heldout"] is True
        assert row["rms_heldout"] == pytest.approx(pair_metrics(obj, th_cv, [i])["rms_mean"], abs=1e-4)
        assert row["rms_prior"] == pytest.approx(pair_metrics(obj, np.zeros(obj.ng), [i])["rms_mean"], abs=1e-4)
    assert all(r["rms_heldout"] is None for r in res.pair_rows if not r["heldout"])


def test_a_bar_on_a_correlation_is_a_floor():
    """Every calibration bar was read as lower-is-better, so a correlation bar of 0.9 passed a fit at 0.2."""
    _network()
    from chatlmp_markets.network.targets import Published, _judge

    pub = Published("shift_factors", bars={"corr_median": 0.9, "rms_median": 0.05})
    assert _judge(pub, {"corr_median": 0.2, "rms_median": 0.01}) is False
    assert _judge(pub, {"corr_median": 0.95, "rms_median": 0.01}) is True
    assert _judge(pub, {"corr_median": 0.95, "rms_median": 0.2}) is False
