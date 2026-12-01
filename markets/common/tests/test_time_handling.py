"""Time handling, held where an agent meets it.

The CLI tests run the op as its own process, the way an agent runs it,
with the sandbox environment and the fixture markets of `tests/fixtures/markets_world.py`; a test that depends on the
machine's clock zone sets `TZ` on that process only.
"""
from __future__ import annotations

import subprocess
import sys

import pytest

from conftest import SANDBOX, sandbox_env
from test_markets_ops import check_error, document

PLUGINS = "chatlmp_markets.plugin,fx_mkt_full,fx_mkt_bare"
FX_ROOT = SANDBOX / "fixture-markets"


def cli(*args: str, tz: str = "UTC", **extra: str) -> dict:
    env = sandbox_env(CHATLMP_PLUGINS=PLUGINS, FX_MARKETS_ROOT=str(FX_ROOT), TZ=tz, **extra)
    p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", *args], capture_output=True, text=True, env=env,
                       timeout=300, stdin=subprocess.DEVNULL)
    return {"argv": ["chatlmp", *args], "code": p.returncode, "stdout": p.stdout, "stderr": p.stderr}


# ---- --interval without an offset is UTC, as the help says ----------------------------------------------------------
ZONES = ["UTC", "America/Chicago", "Asia/Tokyo", "Pacific/Auckland"]


@pytest.mark.parametrize("tz", ZONES)
@pytest.mark.parametrize("op", ["decompose", "constraints"])
def test_an_interval_without_an_offset_is_read_as_utc_on_any_machine(op, tz):
    """The help says `--interval` is an end in ISO, UTC. Before the fix a time with no offset
    was read in the machine's zone: 12:00 picked 18:00Z under America/Chicago and was refused under Asia/Tokyo."""
    doc = document(cli("markets", op, "--market", "fx_full", "--day", "2026-01-05", "--interval",
                       "2026-01-05T12:00:00", "--limit", "1", tz=tz))
    assert doc["interval"] == "2026-01-05T12:00:00+00:00", (tz, doc.get("interval"), doc.get("error"))
    with_offset = document(cli("markets", op, "--market", "fx_full", "--day", "2026-01-05", "--interval",
                               "2026-01-05T06:00:00-06:00", "--limit", "1", tz=tz))
    assert with_offset["interval"] == "2026-01-05T12:00:00+00:00"


def test_the_interval_help_says_a_time_without_an_offset_is_utc():
    """The statement the fix makes true is in the help an agent reads."""
    from chatlmp_markets.commands.markets import INTERVAL_HELP
    assert "without an offset" in INTERVAL_HELP and "UTC" in INTERVAL_HELP


@pytest.mark.parametrize("rung", ["E0", "E2"])
def test_a_window_from_start_is_calendar_days_and_lists_each_one_without_data(rung):
    """`--start D --days N` is N calendar days from D (the help's words), never the next N days that
    have data. fx_full has data on 2026-01-05 and 01-06 only. Before the fix `--start 2026-01-04 --days 1` scored
    2026-01-05, a day outside the window, with `days_without_data: []`; `--start 2026-01-06 --days 3` scored one day
    and listed nothing.

    Joined with the no-data refusal: a window holding no day with data at all is
    `not_found` (exit 3) with the data's range ("exit 3 when the whole window has no
    scored day"), so `--start 2026-01-04 --days 1` is refused, still without scoring 2026-01-05; a window that reaches a
    day with data lists the days before it."""
    none = check_error(cli("markets", "backcast", "--market", "fx_full", "--rung", rung, "--start", "2026-01-04",
                           "--days", "1"), "not_found")["error"]
    assert none["details"]["first"] == "2026-01-05" and none["details"]["start"] == "2026-01-04", none
    one = document(cli("markets", "backcast", "--market", "fx_full", "--rung", rung, "--start", "2026-01-04", "--days", "2"))
    assert one["days"] == ["2026-01-05"] and [x["day"] for x in one["days_without_data"]] == ["2026-01-04"], one
    assert all("before the first day" in x["reason"] for x in one["days_without_data"])
    assert one["ok"] is False
    tail = document(cli("markets", "backcast", "--market", "fx_full", "--rung", rung, "--start", "2026-01-06", "--days", "3"))
    assert tail["days"] == ["2026-01-06"]
    assert [x["day"] for x in tail["days_without_data"]] == ["2026-01-07", "2026-01-08"]
    assert all("after the newest day" in x["reason"] for x in tail["days_without_data"])
    assert tail["ok"] is False and any("2 of 3 days" in r for r in tail["reasons"]), tail["reasons"]
    both = document(cli("markets", "backcast", "--market", "fx_full", "--rung", rung, "--start", "2026-01-05", "--days", "2"))
    assert both["days"] == ["2026-01-05", "2026-01-06"] and both["days_without_data"] == []


def test_the_window_job_key_names_the_days_its_reasons_name():
    """A day without data says "after the newest day with published prices (2026-01-06)"; that day
    can lie outside the window, so the job key carries the data's first and last day, and a day filed later re-runs
    the job instead of replaying a reason that is no longer true."""
    doc = probe("""
import json
from chatlmp.agent.ops import get
from chatlmp_markets.commands.markets import BackcastIn
op = get("markets.backcast")
w = op.hash_extra(BackcastIn(market="fx_full", rung="E0", start="2026-01-06", days=3))
n = op.hash_extra(BackcastIn(market="fx_full", rung="E0", days=3))
print(json.dumps({"with": w.get("data_span"), "without": n.get("data_span", "absent")}, default=str))
""", PLUGINS)
    assert doc == {"with": ["2026-01-05", "2026-01-06"], "without": "absent"}


def test_a_window_without_start_is_still_the_newest_days_with_data():
    """The other half of the help: without --start, `--days N` is the newest N days that have data."""
    doc = document(cli("markets", "backcast", "--market", "fx_full", "--rung", "E0", "--days", "7"))
    assert doc["days"] == ["2026-01-05", "2026-01-06"] and doc["days_without_data"] == []


def probe(code: str, plugins: str) -> dict:
    """Run Python in a fresh process with the plug-ins loaded; it prints one JSON document last."""
    import json

    env = sandbox_env(CHATLMP_PLUGINS=plugins, FX_MARKETS_ROOT=str(SANDBOX / "fx-time-probe"), TZ="UTC")
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, timeout=300,
                       stdin=subprocess.DEVNULL)
    assert p.returncode == 0, p.stderr[-3000:]
    return json.loads(p.stdout.strip().splitlines()[-1])


def test_an_unknown_interval_end_is_still_refused():
    check_error(cli("markets", "decompose", "--market", "fx_full", "--day", "2026-01-05", "--interval",
                    "2026-01-05T12:30:00"), "not_found")
