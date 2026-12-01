"""What the market packages needed from the shared package, settled once here: a report-only switch for E0's hub
check, and one name for an E2 metric the model's own inputs fix. Synthetic data only.
"""
from __future__ import annotations

from dataclasses import replace

import pytest

import schemas as S


# ---- asked by MISO's market package: a report-only switch for E0's hub check -----------------------------------------
def test_a_report_only_hub_check_is_scored_and_listed_but_never_a_reason():
    """MISO's ladder calls its hub recompute report-only, but E0 had no switch for it (`E1Spec.report_only` had no E0
    counterpart), so a hub miss was always a reason and MISO could only invent a documented residual. The fixture: PJM's
    Western Hub recomputed with equal weights where it is published with 0.4/0.3/0.2/0.1, so it misses. Enforced, that
    is a reason and `checked` names the check; with `aggregates_report_only` the same miss is scored and listed (status
    fail, the same largest residual) and said in a note, but it is no reason, `checked` leaves it out (its scores are
    ungated), and the rest of E0 still holds."""
    from chatlmp_markets.backcast import E0Spec, check_e0, e0_spec

    c = S.BROKEN["pjm-hub-weights"]()
    strict = S.run_e0(c)
    hub = next(a for a in strict.aggregates if a.id == "WESTERN HUB")
    assert hub.status == "fail" and any(r.startswith("aggregate WESTERN HUB: recomputed") for r in strict.reasons)
    assert "aggregates" in strict.checked and not strict.ok

    spec = replace(e0_spec(c.market), location=S.location_col(c), aggregates_report_only=True)
    lenient = check_e0(c.market, spec, c.frame, aggregates=c.aggregates, unconstrained=c.unconstrained)
    same = next(a for a in lenient.aggregates if a.id == "WESTERN HUB")
    assert same.status == "fail" and same.max_abs == pytest.approx(hub.max_abs) and same.intervals == hub.intervals
    assert not any(r.startswith("aggregate") for r in lenient.reasons), lenient.reasons
    assert any(n.startswith("aggregate WESTERN HUB: recomputed") and "report-only" in n for n in lenient.notes)
    assert lenient.ok and lenient.report_only == ("aggregates",)
    assert "aggregates" not in lenient.checked and "identity" in lenient.checked
    assert [r for r in strict.reasons if not r.startswith("aggregate")] == list(lenient.reasons)


def _backcast(market: str, plugins: str) -> dict:
    import json
    import subprocess
    import sys

    from conftest import SANDBOX, sandbox_env

    env = sandbox_env(CHATLMP_PLUGINS=plugins, FX_MARKETS_ROOT=str(SANDBOX / "fixture-report-only"))
    p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", "markets", "backcast", "--market", market, "--rung",
                        "E2", "--limit", "500"], capture_output=True, text=True, env=env, timeout=600,
                       stdin=subprocess.DEVNULL)
    assert p.returncode == 0, (p.stdout[-2000:], p.stderr[-2000:])
    return json.loads(p.stdout)


# ---- asked by SPP's market package: one name for an E2 metric the model's own inputs fix ------------------------------
def test_a_metric_the_inputs_fix_is_scored_as_balance_whatever_the_variant():
    """SPP's plate fixes demand and net interchange from the published row, so its generation is their sum under every
    variant and its error is the published balance gap, not the commitment's; the shared op knew only `fitted:` (a
    figure the commitment inference was fitted to, under an inferred variant), so SPP renamed the metric itself
    (`balance:generation:<area>`) while every other market read `fitted:generation`. The shared op now takes an hour
    model's `balance_metrics(variant)` and scores them as `balance:<metric>`, ahead of `fitted:`, with a note. On the
    same masked day: the plain market scores generation as fitted:, the market whose model names it as an identity
    scores it as balance:, and its other fitted metrics (capacity, reserves) keep fitted:."""
    plain = _backcast("fx_masked", "chatlmp_markets.plugin,fx_mkt_masked")
    bal = _backcast("fx_balance", "chatlmp_markets.plugin,fx_mkt_balance")
    names = lambda doc: {r["metric"] for r in doc["scores"]}  # noqa: E731
    assert {"fitted:generation:N", "fitted:generation:S"} <= names(plain), sorted(names(plain))
    assert {"balance:generation:N", "balance:generation:S"} <= names(bal), sorted(names(bal))
    assert not any(x.startswith("fitted:generation") for x in names(bal))
    assert any(x.startswith("fitted:") for x in names(bal)), sorted(names(bal))  # the rest of the fit keeps its label
    said = [n for n in bal["notes"] if n.startswith("balance: ")]
    assert said and "generation:N" in said[0] and "gap in the published inputs" in said[0], bal["notes"]
    assert not any(n.startswith("balance: ") for n in plain["notes"])
    # the ladder's bar on the bare name `generation:*` scores the balance: metrics, never a name nothing carries
    bar_metrics = {b["metric"] for b in bal["bars"]}
    assert "balance:generation:*" in bar_metrics and "generation:*" not in bar_metrics, bal["bars"]


def test_the_switch_is_read_from_a_source_or_the_rung_and_never_from_a_markets_own_report_only():
    """The switch is read from a source entry, or from the rung's top level for every source. It has a name of its
    own: MISO's and NYISO's E0 rungs already keep a `report_only` dict of their report-only bars at the top level (read
    by their own packages, never here), and the rung must still read as before (a first version of this switch used that
    key and would have refused both rungs)."""
    from chatlmp_markets.backcast import E0Spec
    from chatlmp_markets.model import Rung

    assert E0Spec.from_config({"source": "da", "price": "lmp", "aggregates_report_only": True}).aggregates_report_only
    with pytest.raises(ValueError, match="aggregates_report_only must be true or false"):
        E0Spec(source="da", price="lmp", aggregates_report_only="yes")
    own = {"aggregate:*": {"stat": "max", "le": 0.05, "status": "inferred"}}  # NYISO's, in shape
    rung = Rung("E0", "t", "t", (), {"sources": ({"source": "da", "price": "lmp"}, {"source": "rt", "price": "lmp"}),
                                     "default_source": "da", "report_only": own})
    assert E0Spec.from_rung(rung).aggregates_report_only is False and E0Spec.from_rung(rung, "rt").source == "rt"
    wide = Rung("E0", "t", "t", (), {**rung.config, "aggregates_report_only": True})
    assert E0Spec.from_rung(wide).aggregates_report_only and E0Spec.from_rung(wide, "rt").aggregates_report_only
