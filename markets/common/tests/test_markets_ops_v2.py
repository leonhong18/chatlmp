"""The generic `markets.*` ops (M9) reading markets written with interface version 2's forms, as a CLI process each,
the way an agent runs them: penalty bands named by a parameter key are filled on the day, `MARKET_ON` picks the day's
definition, and references and products without a response window are reported as they are."""
from __future__ import annotations

import json
import subprocess
import sys

from conftest import SANDBOX, sandbox_env

PLUGINS = "chatlmp_markets.plugin,fx_mkt_full,fx_mkt_dated"
FX_ROOT = SANDBOX / "dated-markets"
FIRST, SECOND = "2026-01-05", "2026-01-06"


def cli(*args: str, **extra) -> tuple[int, dict]:
    env = sandbox_env(CHATLMP_PLUGINS=PLUGINS, FX_MARKETS_ROOT=str(FX_ROOT), **extra)
    p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", *args], capture_output=True, text=True, env=env,
                       timeout=300, stdin=subprocess.DEVNULL)
    assert p.stdout.strip(), p.stderr[-2000:]
    return p.returncode, json.loads(p.stdout.strip().splitlines()[-1])


def test_a_band_key_flags_the_same_rows_as_a_stated_band():
    code, stated = cli("markets", "constraints", "--market", "fx_full", "--day", FIRST)
    assert code == 0, stated
    assert stated["penalty_priced_rows"] >= 1
    code, keyed = cli("markets", "constraints", "--market", "fx_dated", "--day", FIRST)
    assert code == 0, keyed
    assert keyed["penalty_priced_rows"] == stated["penalty_priced_rows"]
    assert keyed["penalty_prices"][0]["prices"] == stated["penalty_prices"][0]["prices"]


def test_the_days_definition_comes_from_market_on():
    assert cli("markets", "constraints", "--market", "fx_dated", "--day", FIRST)[1]["penalty_prices"][0]["class"] == "vrl"
    assert cli("markets", "constraints", "--market", "fx_dated", "--day", SECOND)[1]["penalty_prices"][0]["class"] == \
        "vrl_new"


def test_a_band_key_with_no_row_on_the_day_is_refused_with_the_reason():
    code, doc = cli("markets", "constraints", "--market", "fx_dated", "--day", FIRST, FX_DATED_FROM="2026-06-01")
    assert code == 4, doc
    assert doc["error"]["code"] == "unavailable" and "penalty.vrl.price" in doc["error"]["message"]


def test_the_price_ops_read_a_dated_market():
    code, doc = cli("markets", "decompose", "--market", "fx_dated", "--day", FIRST, "--limit", "5")
    assert code == 0, doc
    code, doc = cli("markets", "backcast", "--market", "fx_dated", "--rung", "E0")
    assert code == 0, doc


def test_params_reads_a_key_reference_and_names_other_references():
    code, doc = cli("markets", "params", "--market", "fx_dated", "--at", SECOND)
    assert code == 0, doc
    by = {r["id"]: r for r in doc["requirements"]}
    assert by["spin_rto"]["quantity"] == 1350 and by["spin_rto"]["source"] == "parameter"
    assert by["spin_rule"]["quantity"] is None and by["spin_rule"]["source"] == "a market rule (builder)"


def test_params_carry_the_tables_notice():
    """A table's `notice:` header (a rights holder's notice that travels with its content, IESO's for one) reached
    `markets params` only through the market's credit: the result carries the tables' notices, which the table form
    prints whole, and a table without one has none."""
    note = ("Synthetic notice of the invented operator: its content is reproduced unmodified, under its own terms, and "
            "is not covered by this package's licence")
    code, doc = cli("markets", "params", "--market", "fx_dated", "--at", SECOND, FX_PARAMS_NOTICE=note)
    assert code == 0, doc
    assert doc["notices"] == [note] and not any("extra columns" in w for w in doc["warnings"]), doc
    env = sandbox_env(CHATLMP_PLUGINS=PLUGINS, FX_MARKETS_ROOT=str(FX_ROOT), FX_PARAMS_NOTICE=note)
    p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", "markets", "params", "--market", "fx_dated", "--at",
                        SECOND, "--format", "table"], capture_output=True, text=True, env=env, timeout=300,
                       stdin=subprocess.DEVNULL)
    assert p.returncode == 0 and note in p.stdout, p.stdout[-2000:]
    code, plain = cli("markets", "params", "--market", "fx_dated", "--at", SECOND)
    assert code == 0 and plain["notices"] == [], plain


def test_params_answers_on_a_day_a_band_key_has_no_row():
    code, doc = cli("markets", "params", "--market", "fx_dated", "--at", SECOND, FX_DATED_FROM="2026-06-01")
    assert code == 0, doc


def test_a_day_before_the_markets_definition_is_refused_with_its_first_day():
    """`markets params --market ieso --at 2024-06-01` (before the renewed market of 2025-05-01) answered code
    `internal`, "report it against the market's package". A `MARKET_ON` that raises `registry.NotDefinedOn` is a
    refusal: `unavailable`, naming the first day it describes."""
    code, doc = cli("markets", "params", "--market", "fx_dated", "--at", "2024-06-01")
    assert code == 4, doc
    err = doc["error"]
    assert err["code"] == "unavailable", err
    assert "2025-05-01" in err["fix"] and "report it" not in err["fix"]
    assert err["details"]["since"] == "2025-05-01"
    assert cli("markets", "params", "--market", "fx_dated", "--at", "2025-05-01")[0] == 0


def test_list_shows_a_missing_response_window_and_the_band_keys():
    code, doc = cli("markets", "list", "--market", "fx_dated")
    assert code == 0, doc
    m = doc["markets"][0]
    assert m["products"][0]["response_min"] is None
    assert m["penalty_classes"][0]["bands"] == []
    assert m["penalty_classes"][0]["band_keys"] == [[0.0, "penalty.vrl.price"]]
