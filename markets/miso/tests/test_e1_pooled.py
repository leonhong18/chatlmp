"""E1 on a congested day: more binding constraints than one day's training hours, through this package's
surfaces (`run_rung`, `chatlmp markets backcast --rung E1`, `chatlmp markets sf`).

The synthetic world (`tests/fixtures/miso_world.py`) is built here with 24 binding constraints in place of its three, on
the same fixed network both days. One day holds 18 training hours (every fourth of 24 is held out), so 24 constraints
cannot be identified from one day; pooled with the day before (`ladder.E1_POOL_DAYS` = 2), 42 hours can."""
from __future__ import annotations

import json
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from conftest import PLUGINS, sandbox_env

import miso_world as W
from chatlmp_markets.backcast import check_e0, check_e1, e0_spec, e1_spec
from chatlmp_miso.backcast import ladder as L
from chatlmp_miso.backcast.data import MisoData
from chatlmp_miso.backcast.run import run_rung
from chatlmp_miso.market import market_on

CLI = Path(sys.executable).with_name("chatlmp")
K = 24  # binding constraints, more than the 18 training hours of one day


@pytest.fixture(scope="module")
def congested(tmp_path_factory):
    many = tuple((str(300001 + k), f"SYNC{k:02d} FLO SYNX", f"SYNC{k:02d} SYNX_1 1 (LN/SYN/SYN)", "SYNX 345")
                 for k in range(K))
    mp = pytest.MonkeyPatch()
    mp.setattr(W, "_CONSTRAINTS", many)
    try:
        root = tmp_path_factory.mktemp("miso-congested")
        w = W.build()
        W.write(w, root / "archive", root / "masked")
    finally:
        mp.undo()
    return w, MisoData(root / "archive", root / "masked", root / "results"), root


def _e1(d: MisoData, day, pool_days: int, before=()):
    m = market_on(day)
    rep = check_e0(m, e0_spec(m), d.price_frame(day, L.SCORING_SOURCE), day=day)
    return check_e1(m, replace(e1_spec(m), pool_days=pool_days), rep, d.constraint_frame(day), before=list(before))


def test_a_congested_day_is_not_identified_from_its_own_hours(congested):
    """The failure: one day of 18 training hours cannot pin 24 constraints, and the reason now says so
    (too few hours), not that the prices are inconsistent."""
    w, d, _ = congested
    day = w.dates[1]
    alone = _e1(d, day, pool_days=1)
    assert alone.ok is False
    why = next(r for r in alone.reasons if r.startswith("identifiability"))
    assert "too few hours" in why and "pool_days" in why, why


def test_pooled_with_the_day_before_the_congested_day_is_identified(congested):
    """The ladder pools two days (`E1Spec.pool_days` = 2), and `run_rung` passes the day before as the ops do,
    so the congested day's 24 constraints are identified and its held-out residual is the known answer (0 within
    rounding). E1 is report-only, so with no failed check its verdict is "not checked", never a fail."""
    w, d, _ = congested
    assert e1_spec(market_on(w.dates[1])).pool_days == L.E1_POOL_DAYS == 2
    res = run_rung("E1", days=list(w.dates), data=d)
    first, second = [r for r in res.reports if type(r).__name__ == "E1Report"]
    assert not second.reasons, second.reasons
    assert second.ok is None and second.identifiability.unidentified == ()
    assert second.congestion.get("pooled_intervals", 0) == 24
    assert second.congestion["median"] <= 0.01 and second.congestion["p99"] <= 0.05  # the known answer
    assert any(n.startswith(f"{w.dates[1]}: E1 pooled the price day(s) {w.dates[0]}") for n in res.notes), res.notes
    # the first day has no day before it to pool: it is still the too-few-hours failure, and says so
    assert first.ok is False and any("too few hours" in r for r in first.reasons), first.reasons


def test_a_damaged_earlier_day_is_not_pooled_and_does_not_stop_e1(congested, tmp_path):
    """Pooling: `run_rung` read the day before through the archive reader, and a
    damaged file there (a cut CSV) raised `unavailable` and stopped E1 for a day the caller asked about, where the op
    notes "E1 could not pool <day>" and goes on. It is now skipped with that note, as the op skips it."""
    import shutil

    w, d, root = congested
    archive = tmp_path / "archive"
    shutil.copytree(root / "archive", archive)
    f = next((archive / "da_exante_lmp" / w.dates[0].isoformat()).glob("*.csv"))
    f.write_bytes(f.read_bytes()[: len(f.read_bytes()) // 2])  # cut short: no final line break
    res = run_rung("E1", days=[w.dates[1]], data=MisoData(archive, root / "masked", tmp_path / "results"))
    assert res.days == [w.dates[1]]
    assert any(n.startswith(f"{w.dates[1]}: E1 could not pool {w.dates[0]}") and f.name in n for n in res.notes), \
        res.notes


def test_the_op_pools_the_congested_day_and_names_the_day_pooled(congested):
    """The same through the op an agent calls: no identifiability reason on the congested day, the pooled day named."""
    w, d, root = congested
    env = sandbox_env(CHATLMP_PLUGINS=PLUGINS, CHATLMP_MISO_ARCHIVE=str(root / "archive"),
                      CHATLMP_MISO_MASKED=str(root / "masked"), CHATLMP_DATA=str(root / "op-data"))
    p = subprocess.run([str(CLI), "markets", "backcast", "--market", "miso", "--rung", "E1", "--start",
                        w.dates[1].isoformat(), "--days", "1"], env=env, capture_output=True, text=True, timeout=600)
    out = json.loads(p.stdout)
    assert p.returncode == 0, out
    assert not any("identifiability" in r for r in out["reasons"]), out["reasons"]
    assert out["ok"] is None  # report-only: not checked, never a pass
    assert any(str(w.dates[0]) in n and "pool" in n for n in out["notes"]), out["notes"]
