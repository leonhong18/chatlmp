"""The requests the market packages made of this shared package. A test for a change made here failed before it; a
test for a request an earlier change had already met shows it met at the op where the fault first showed. Synthetic
data only."""
from __future__ import annotations

import json
import math
import subprocess
import sys

import pytest

from conftest import SANDBOX, sandbox_env
from reserve_toys import Toy

from chatlmp_markets.clearing import Chain, RunError
from chatlmp_markets.model import Run

PLUGINS = "chatlmp_markets.plugin,fx_mkt_full,fx_mkt_dated,fx_mkt_either,fx_mkt_congested"
FX_ROOT = SANDBOX / "fx-integration"
FIRST = "2026-01-05"


def cli(*args: str, **extra) -> tuple[int, dict]:
    env = sandbox_env(CHATLMP_PLUGINS=PLUGINS, FX_MARKETS_ROOT=str(FX_ROOT), **extra)
    p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", *args], capture_output=True, text=True, env=env,
                       timeout=600, stdin=subprocess.DEVNULL)
    assert p.stdout.strip(), p.stderr[-2000:]
    return p.returncode, json.loads(p.stdout.strip().splitlines()[-1])


# ---- a market caps each published MCP -------------------------------------------------------------------------------
RT = Run("rt", "dispatch", (), "t", "free", None, {"lmp"})


def _short_reserves():
    """One area, 100 MW of load on a $20 unit that offers no reserve, and two requirements nothing meets: `reg_req`
    (reg only, 50 MW, $2,000/MW short) and `op_req` (reg or spin, 100 MW, $1,500/MW short)."""
    return (Toy().node("n", 100.0).product("reg").product("spin").unit("g", "n", 500.0, 20.0)
            .req("reg_req", {"reg"}, 50.0, 2000.0).req("op_req", {"reg", "spin"}, 100.0, 1500.0).build())


def test_a_market_caps_each_published_mcp():
    """Found in MISO's market package, caused here. MISO caps every MCP after the solve: each is the
    sum of its parts, capped at VOLL (BPM-002 r25 Att. B 9.2.1-9.2.6, pp. 269-270). The shared core published an MCP as the uncapped sum of requirement duals and
    gave a market no cap to set, so a shortage under a circuit breaker published reserve prices above the cap.

    Hand solve: no reserve MW is offered, so both requirements are short in full and each dual is its shortage price.
    reg counts in both: MCP_reg = 2,000 + 1,500 = $3,500/MW; spin counts in op_req only: MCP_spin = $1,500/MW. Under a
    $3,000 cap on each product the published reg price is $3,000 and spin stays $1,500. The LMP is the $20 unit's
    (no reserve takes MW from it), and the dual sum stays readable (`capped=False`)."""
    caps = {"reg": 3000.0, "spin": 3000.0}
    res = Chain([RT], tables={"t": None}, mcp_caps=caps).solve(_short_reserves())
    assert res.mcp("reg", "n") == pytest.approx(3000.0)
    assert res.mcp("spin", "n") == pytest.approx(1500.0)
    assert res.mcp("reg", "n", capped=False) == pytest.approx(3500.0)
    assert res.prices()["n"]["lmp"] == pytest.approx(20.0)
    plain = Chain([RT], tables={"t": None}).solve(_short_reserves())
    assert plain.mcp("reg", "n") == pytest.approx(3500.0)  # no cap set: the dual sum, as before


def test_a_cap_must_be_a_number():
    for bad in (math.nan, math.inf, "3500"):
        with pytest.raises(RunError, match="mcp_caps"):
            Chain([RT], tables={"t": None}, mcp_caps={"reg": bad})


def test_the_pass_graph_gives_every_pass_the_caps():
    """`PassGraph(mcp_caps=)` reaches the chain of every pass it builds, so the price-setting pass's `result.mcp` is
    capped (MISO's `rules.runs.graph` builds a `PassGraph`)."""
    from chatlmp_markets.clearing import PassGraph
    from test_passes import nyiso_market

    g = PassGraph(nyiso_market(), "da", tables={"t": None}, mcp_caps={"reg": 3000.0})
    assert g.chains and all(c.mcp_caps == {"reg": 3000.0} for c in g.chains.values())


# ---- a day before a key's first row (the shared half) ---------------------------------------------------------------
def test_a_day_before_a_keys_first_row_is_refused_with_that_day():
    """MISO's market package fixed its own half; this is the shared one. `markets decompose` on a day before a
    dated key's first row told the agent to "add the key's row to the market's parameter tables", which is wrong where
    a market's tables start later on purpose (its rule rows begin after the first day it has prices for).
    It now names the first day the tables give the key and asks for a day from it. A day after the key's last row
    ended is a gap in the tables, and still asks for the row."""
    code, doc = cli("markets", "decompose", "--market", "fx_dated", "--day", FIRST, "--limit", "5",
                    FX_DATED_FROM="2026-06-01")
    assert code == 4, doc
    err = doc["error"]
    assert err["code"] == "unavailable" and "penalty.vrl.price" in err["message"], err
    assert "2026-06-01" in err["fix"] and "add the key's row" not in err["fix"], err
    assert err["details"]["since"] == "2026-06-01" and err["details"]["key"] == "penalty.vrl.price"
    code, doc = cli("markets", "decompose", "--market", "fx_dated", "--day", FIRST, "--limit", "5",
                    FX_DATED_FROM="2025-01-01", FX_DATED_UNTIL="2025-12-31")
    assert code == 4 and "add the key's row" in doc["error"]["fix"], doc


# ---- more binding constraints than one day's training hours ---------------------------------------------------------
SECOND = "2026-01-06"


def test_one_day_with_more_constraints_than_hours_says_so_and_names_the_pool():
    """Found in MISO's market package, caused here. E1 is fitted one day at a time: 24
    hourly intervals, every fourth binding (and non-binding) one held out, so a day pins at most as many shift
    factors as it has training hours with a binding constraint. `fx_congested` binds 20 constraints a day, so every
    day failed for identifiability, read as inconsistent prices. Unpooled it still fails, and the reason now says the
    day has too few hours and names `E1Spec.pool_days`."""
    code, doc = cli("markets", "sf", "--market", "fx_congested", "--day", SECOND)
    assert code == 0, doc
    assert doc["ok"] is False
    reason = next(r for r in doc["reasons"] if r.startswith("identifiability"))
    assert "too few hours" in reason and "pool_days" in reason, reason


def test_pooled_days_pin_the_shift_factors_and_test_only_the_day():
    """With `pool_days` 2 in the E1 rung, day two is fitted on day one's intervals and its own training hours, and
    tested on its own held-out hours only: the world's shift factors are exact, so the fit is identified and the
    held-out residual is within rounding. `markets backcast` gives day two the same E1 as `markets sf`; day one, with
    no earlier day on file, still has too few hours."""
    code, sf = cli("markets", "sf", "--market", "fx_congested", "--day", SECOND, FX_E1_POOL="2")
    assert code == 0, sf
    assert sf["ok"] is True, sf["reasons"]
    assert any("pool" in n and FIRST in n for n in sf["notes"]), sf["notes"]
    assert sf["identifiability"]["unidentified"] == []
    assert sf["intervals"] == 24 and sf["congestion"]["pooled_intervals"] == 24  # the counts are day two's own
    code, bc = cli("markets", "backcast", "--market", "fx_congested", "--rung", "E1", "--start", FIRST, "--days", "2",
                   FX_E1_POOL="2")
    assert code == 0, bc
    assert bc["ok"] is False  # day one alone cannot pin 20 constraints
    assert any(FIRST in r and "too few hours" in r for r in bc["reasons"]), bc["reasons"]
    assert not any(SECOND in r for r in bc["reasons"]), bc["reasons"]
    code, one = cli("markets", "backcast", "--market", "fx_congested", "--rung", "E1", "--start", SECOND, "--days", "1",
                    FX_E1_POOL="2")
    assert code == 0 and one["ok"] is True, one["reasons"]


def test_constraints_binding_only_on_a_pooled_day_are_not_this_days_reason():
    """Pooled, the identifiability check once ran on the whole fit, so constraints that
    bound only on the earlier day (and were not pinned) failed a day that passes alone. Day two binds C0 and C1 only:
    it passes unpooled and must pass pooled, the earlier day's unpinned constraints left as a note."""
    for pool in ("", "2"):
        code, sf = cli("markets", "sf", "--market", "fx_congested", "--day", SECOND, FX_E1_POOL=pool,
                       FX_CONGESTED_DAY2="two")
        assert code == 0, sf
        assert sf["ok"] is True, (pool, sf["reasons"])
        assert not any(r.startswith("identifiability") for r in sf["reasons"]), sf["reasons"]
    assert any("only on the pooled earlier day" in n for n in sf["notes"]), sf["notes"]


def test_a_quiet_day_after_a_binding_day_is_not_checked_pooled_or_not():
    """The hold-out test once read the pooled intervals' binding, so a day on which nothing binds,
    after one that binds, failed "holdout: only 0 of 24 intervals have a binding constraint" when pooled, while
    `markets sf` said not checked. Both ops must say not checked (null), pooled or not."""
    for pool in ("", "2"):
        code, bc = cli("markets", "backcast", "--market", "fx_congested", "--rung", "E1", "--start", SECOND, "--days",
                       "1", FX_E1_POOL=pool, FX_CONGESTED_DAY2="quiet")
        assert code == 0, bc
        assert bc["ok"] is None, (pool, bc["reasons"])
        code, sf = cli("markets", "sf", "--market", "fx_congested", "--day", SECOND, FX_E1_POOL=pool,
                       FX_CONGESTED_DAY2="quiet")
        assert code == 0 and sf["ok"] is None, (pool, sf.get("reasons"))


def test_the_pooled_days_files_are_part_of_the_job_key(plugin_set, monkeypatch):
    """A pooled E1 result depends on the earlier days' files, so their vintages join `markets.sf`'s and
    `markets.backcast`'s job keys (else a refiled earlier day would leave a stale result current). Unpooled, the
    keys are as they were."""
    import datetime as dt

    from chatlmp_markets.commands import markets as M

    monkeypatch.setenv("FX_MARKETS_ROOT", str(FX_ROOT))
    for pool, want in (("2", ["2026-01-05"]), ("", None)):
        monkeypatch.setenv("FX_E1_POOL", pool)
        plugin_set("chatlmp_markets.plugin", "fx_mkt_congested")
        sf = M._sf_extra(M.SfIn(market="fx_congested", day=dt.date(2026, 1, 6)))
        bc = M._backcast_extra(M.BackcastIn(market="fx_congested", rung="E1", start=dt.date(2026, 1, 6), days=1))
        assert [p["day"] for p in sf.get("pooled", [])] == (want or [])
        assert [p["day"] for p in bc.get("pooled", [])] == (want or [])
        assert ("pooled" in sf) is bool(want) and ("pooled" in bc) is bool(want)


# ---- a constraint type that posts either sign, shown at the op ------------------------------------------------------
def test_markets_sf_keeps_an_either_sign_row_type_and_passes_it_by():
    """For a market some of whose constraint types post either sign, `markets sf` failed with "a market that posts −μ
    needs shadow_sign=-1", advice already in force. The optional `either_sign` column closes the shared half; this
    shows it through the op. `fx_either` posts −μ (shadow_sign −1) except on one constraint whose rows post the other
    sign. Marked `either_sign`, the rows stay in the fit (exact, by shift factors of the other sign) and the sign test
    passes them by; unmarked, the reason says the market's shadow_sign is already −1 and names the marker, not the
    setting."""
    code, marked = cli("markets", "sf", "--market", "fx_either", "--day", FIRST)
    assert code == 0, marked
    assert not any("negative canonical" in r for r in marked["reasons"]), marked["reasons"]
    assert marked["ok"] is True, marked["reasons"]
    assert any("either sign" in n for n in marked["notes"]), marked["notes"]
    code, plain = cli("markets", "sf", "--market", "fx_either", "--day", FIRST, FX_EITHER_MARK="0")
    assert code == 0, plain
    reason = next(r for r in plain["reasons"] if "negative canonical" in r)
    assert "already -1" in reason and "either_sign=true" in reason and "needs shadow_sign=-1" not in reason
