"""What E0 can see in a MISO price file, through `chatlmp markets backcast --market miso --rung E0` on copies of the
synthetic world. MISO publishes LMP, MCC and MLC; MEC is the remainder, so the identity holds by construction and the
test is one MEC per interval."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from conftest import PLUGINS, sandbox_env

import miso_world as W

CLI = Path(sys.executable).with_name("chatlmp")


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    root = tmp_path_factory.mktemp("miso-e0-world")
    w = W.build()
    W.write(w, root / "archive", root / "masked")
    return w, root


@pytest.fixture
def copy(world, tmp_path):
    w, root = world
    shutil.copytree(root / "archive", tmp_path / "archive")
    return w, tmp_path / "archive", tmp_path / "op-data"


def _e0(archive: Path, data: Path, day) -> dict:
    env = sandbox_env(CHATLMP_PLUGINS=PLUGINS, CHATLMP_MISO_ARCHIVE=str(archive), CHATLMP_DATA=str(data))
    p = subprocess.run([str(CLI), "markets", "backcast", "--market", "miso", "--rung", "E0", "--start", day.isoformat(),
                        "--days", "1"], env=env, capture_output=True, text=True, timeout=600)
    return {"code": p.returncode, **json.loads(p.stdout)}


def _rewrite(archive: Path, day, keep_row) -> Path:
    """The day's ex-ante file with each data line passed through `keep_row(cells) -> cells or None`."""
    f = next((archive / "da_exante_lmp" / day.isoformat()).glob("*.csv"))
    out = []
    for line in f.read_text().split("\n"):
        c = line.split(",")
        if len(c) >= 27 and c[2] in ("LMP", "MCC", "MLC"):
            c = keep_row(c)
            if c is None:
                continue
            line = ",".join(c)
        out.append(line)
    f.write_text("\n".join(out))
    return f


def test_the_clean_world_passes_e0(copy):
    w, archive, data = copy
    out = _e0(archive, data, w.dates[0])
    assert out["code"] == 0 and out["ok"] is True, out["reasons"]


def test_a_one_node_file_is_not_a_pass(copy):
    """With one location, an interval's MEC is one value whatever the file says (one node at +$999 passed,
    ok true, min_n 1). Such a file is now unreadable as a price file, and the day is not scored, with the reason."""
    w, archive, data = copy
    day = w.dates[0]
    keep = W.HUB
    f = _rewrite(archive, day, lambda c: c if c[0] == keep else None)
    out = _e0(archive, data, day)
    assert out["ok"] is not True
    said = json.dumps(out)
    assert f.name in said and "location" in said and "MEC" in said, out


def test_swapped_congestion_and_loss_columns_fail_where_both_reports_are_filed(copy):
    """Swapped MCC and MLC labels kept one MEC per interval (the remainder is the same) and passed. Where both
    constraint reports are filed, the intervals nothing binds must carry no congestion, and the swapped 'MCC' (the
    loss) does, so E0 fails and says where."""
    w, archive, data = copy
    day = w.dates[0]

    def swap(c):
        c[2] = {"MCC": "MLC", "MLC": "MCC"}.get(c[2], c[2])
        return c

    _rewrite(archive, day, swap)
    out = _e0(archive, data, day)
    assert out["ok"] is False
    assert any("unconstrained" in r and "priced away from the energy price" in r for r in out["reasons"]), out["reasons"]


def test_a_hub_the_file_no_longer_carries_is_named(copy):
    """Through this package: a hub with known members that the price file does not price was dropped from E0
    with no note (ok true, the aggregate metric gone). The joined E0 names it in the notes; it is not a reason (some
    sources never publish some hubs)."""
    w, archive, data = copy
    day = w.dates[0]
    _rewrite(archive, day, lambda c: None if c[0] == W.HUB else c)
    out = _e0(archive, data, day)
    assert any(W.HUB in n and "publishes no price" in n for n in out["notes"]), out["notes"]


def _congest(node: str):
    """Add $5 of congestion at `node` in every hour, LMP with it, so MEC (LMP - MLC - MCC) stays one value."""
    def edit(c):
        if c[0] == node and c[2] in ("LMP", "MCC"):
            c[3:27] = [f"{float(v) + 5:.2f}" for v in c[3:27]]
        return c
    return edit


@pytest.mark.parametrize("rung", ["E0", "E1"])
def test_run_rung_judges_a_day_as_the_op_does(copy, tmp_path, rung):
    """`run_rung` (the recorded-day test's entry) read only its hard bars: its board passed E0 and E1 on a day
    whose own checks failed (congestion priced where nothing binds; the probe also had 437 of 456 rows unscorable),
    while `markets backcast` on the same archive answered ok false. Its result now carries `ok` and `reasons` judged as
    the op judges a window: a failed bar, any reason a day's report gives, and nothing scored."""
    from chatlmp_miso.backcast.data import MisoData
    from chatlmp_miso.backcast.run import run_rung

    w, archive, data = copy
    day = w.dates[0]
    _rewrite(archive, day, _congest("SYN.C01"))
    op = _e0(archive, data, day)
    assert op["ok"] is False and any("unconstrained" in r for r in op["reasons"]), op["reasons"]
    res = run_rung(rung, [day], MisoData(archive, tmp_path / "masked", tmp_path / "results"))
    assert res.days == [day]
    assert res.board.ok is not False  # the hard bars alone: what the recorded-day test used to read
    assert res.ok is False, res.reasons
    assert any(str(day) in r and "unconstrained" in r and "priced away from the energy price" in r
               for r in res.reasons), res.reasons


def test_run_rung_passes_a_clean_day_and_says_when_nothing_was_checked(copy, tmp_path):
    """The other side of that: the clean world passes E0 (its one MEC per interval was tested), and E1, report-only,
    is not checked (null), never a pass and never a failure, as the op says."""
    from chatlmp_miso.backcast.data import MisoData
    from chatlmp_miso.backcast.run import run_rung

    w, archive, data = copy
    d = MisoData(archive, tmp_path / "masked", tmp_path / "results")
    e0 = run_rung("E0", list(w.dates), d)
    assert e0.ok is True and e0.reasons == [], e0.reasons
    e1 = run_rung("E1", list(w.dates), d)
    assert e1.reasons == [] and e1.ok is not False, e1.reasons


def test_a_hub_its_members_miss_is_a_note_not_a_reason(copy):
    """The ladder labels the hub recompute report-only (hub membership is not public, so no bar is measured for it),
    so a hub whose members' equal-weight mean misses the published hub must not be a reason (ok false). The rung sets
    the shared switch `E0Spec.aggregates_report_only`: the hub is still
    recomputed and scored, and a miss is a note, never a reason, and leaves `checked`. The hub here is moved $5 in its
    LMP and MLC together, so MEC (LMP - MLC - MCC) stays one value per interval and nothing else fails."""
    w, archive, data = copy
    day = w.dates[0]

    def move_hub(c):
        if c[0] == W.HUB and c[2] in ("LMP", "MLC"):
            c[3:27] = [f"{float(v) + 5:.2f}" for v in c[3:27]]
        return c

    _rewrite(archive, day, move_hub)
    out = _e0(archive, data, day)
    assert out["code"] == 0 and out["ok"] is True, out["reasons"]
    assert not any("aggregate" in r for r in out["reasons"]), out["reasons"]
    said = [n for n in out["notes"] if W.HUB in n and "aggregates_report_only" in n]
    assert said and "misses the published" in said[0], out["notes"]
    assert not any("aggregate" in c for c in out["checked"]), out["checked"]
    assert f"E0 aggregate:{W.HUB}" in out["ungated"], out["ungated"]
